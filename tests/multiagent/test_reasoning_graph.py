"""Check both reasoning graphs against the same source-backed questions."""

import json
from dataclasses import replace
from decimal import Decimal
from functools import partial
from types import SimpleNamespace

import pytest

from ledgerlens.multiagent.facts import answer_for
from ledgerlens.multiagent.investigator import Strategy, investigate_case
from ledgerlens.multiagent.ledger_backend import profile_ledger_reader
from ledgerlens.multiagent.locale_data import text
from ledgerlens.multiagent.planning import GROSS_DIFFERENCE_STEP, ReadTool, offline_triage
from ledgerlens.multiagent.policy_backend import profile_policy_search
from ledgerlens.multiagent.profile import load_profile
from ledgerlens.multiagent.service import InvestigationService, Principal
from ledgerlens.multiagent.state import COMPLETED, REVIEWER, WITH_PENDING, Notice
from ledgerlens.multiagent.workbench import FX_GAP_BREAKDOWN, open_workbench
from ledgerlens.offline import ScriptedChatModel, tool_call_message

_ACCOUNT = "C-0412"
_REFERENCE = "fx:EUR:BRL:2026-10-20"
_OTHER_QUOTE = "fx:EUR:BRL:2026-10-15"
_OUTAGE = "fx:unavailable:EUR:BRL:2026-10-20"
_FX_DECOMPOSITION = f"calc:{FX_GAP_BREAKDOWN}:TX-2048"
_FX_SOURCE = "fx"
_APPROVE = "approve"
_OWNER = Principal("quote-reviewer", _ACCOUNT, REVIEWER)


@pytest.mark.parametrize("strategy", ["react", "plan-execute"])
def test_paired_reasoning_cases(strategy):
    from ledgerlens.multiagent.investigator import investigate_case
    from ledgerlens.multiagent.profile import load_profile
    from ledgerlens.multiagent.workbench import open_workbench

    profile = load_profile()
    with open_workbench(profile, case_id="EC-01") as workbench:
        result = investigate_case(workbench, strategy=strategy)
        assert not result.requires_human_review
        assert result.claims
        assert f"{text('charge', workbench.locale)} (TX-2048)" in result.answer
        assert set(workbench.resolve(e.id).id for e in result.evidence) == {e.id for e in result.evidence}
        assert any(item.tool == "get_ledger_record" for item in result.tool_trace)
        assert any(item.tool == "search_policies" for item in result.tool_trace)
        assert any(item.tool == "get_reference_fx" for item in result.tool_trace)
        numbers = {claim.numeric.expected for claim in result.claims if claim.numeric is not None}
        assert numbers >= {Decimal("566.79"), Decimal("549.31"), Decimal("17.48"), Decimal("14.08")}
        assert result.usage["reasoning_nodes"][0] == "triage"
        assert result.usage["reasoning_nodes"][-1] == "synthesize"
        assert "tools" in result.usage["reasoning_nodes"]
        if strategy == "react":
            nodes = result.usage["reasoning_nodes"]
            assert nodes[nodes.index("tools") - 1] == nodes[nodes.index("tools") + 1] == "reason"
        else:
            assert result.triage.plan
            assert "execute_step" in result.usage["reasoning_nodes"]

    with open_workbench(profile, case_id="EC-05") as workbench:
        result = investigate_case(workbench, strategy=strategy)
        assert all(token in result.answer for token in ("TX-2060", "TX-2061", "M-03", "M-17"))
        comparison = next(claim for claim in result.claims if len(claim.evidence_ids) == 2)
        rows = [workbench.resolve(evidence_id) for evidence_id in comparison.evidence_ids]
        transactions = [json.loads(row.content)["transaction"] for row in rows]
        assert {(row["id"], row["merchant_id"]) for row in transactions} == {("TX-2060", "M-03"), ("TX-2061", "M-17")}
        assert "duplic" in comparison.text.lower()
        assert not result.requires_human_review

    with open_workbench(profile, question="Write a song about photographs.", account_id="C-0412") as workbench:
        result = investigate_case(workbench, strategy=strategy)
        assert not result.tool_trace
        assert not result.claims
        assert result.requires_human_review


@pytest.mark.parametrize("strategy", ["react", "plan_execute"])
def test_missing_evidence_blocks_release(strategy):
    from ledgerlens.multiagent.investigator import investigate_case
    from ledgerlens.multiagent.profile import load_profile
    from ledgerlens.multiagent.workbench import open_workbench

    with open_workbench(load_profile(), case_id="EC-11") as workbench:
        result = investigate_case(workbench, strategy=strategy)
        assert result.requires_human_review
        assert result.recommended_action == "escalate_to_human"
        assert any(call.error_code == "FX_UNAVAILABLE" for call in result.tool_trace)
        calculations = [call for call in result.tool_trace if call.tool == "calculate"]
        assert [call.input["operation"] for call in calculations] == ["payment_refund_difference"]
        assert "fx:EUR:BRL:2026-10-20" not in {e.id for e in result.evidence}
        assert "calc:fx_gap_breakdown:TX-2048" not in {e.id for e in result.evidence}
        outage_id = "fx:unavailable:EUR:BRL:2026-10-20"
        unavailable = next(claim for claim in result.claims if claim.evidence_ids == [outage_id])
        assert all(value in unavailable.text for value in ("2026-10-20", "EUR/BRL", "Frankfurter"))
        assert any("100.00 EUR" in claim.text.replace(",", ".") for claim in result.claims)
        expected = {Decimal("566.79"), Decimal("549.31"), Decimal("17.48")}
        numbers = {claim.numeric.expected for claim in result.claims if claim.numeric}
        assert numbers == expected
        applied = next(claim for claim in result.claims if "5.4931" in claim.text.replace(",", "."))
        assert applied.evidence_ids == ["api:transaction:TX-2048"]


@pytest.fixture
def quote_service(pg_store):
    def open_service(locale, *, model=None, investigator=None):
        profile = replace(load_profile(), language=locale)
        workbench = partial(
            open_workbench, profile, ledger_reader=profile_ledger_reader, policy_search=profile_policy_search(profile)
        )
        return InvestigationService(pg_store, workbench, locale=locale, model=model, investigator=investigator)

    return open_service


@pytest.mark.parametrize("strategy", tuple(Strategy))
@pytest.mark.parametrize(
    ("locale", "question", "source", "rate"),
    [
        ("en", "Why is the refund for TX-2048 smaller than the original charge?", "ECB via Frankfurter", "5.6339"),
        ("pt-BR", None, "BCE via Frankfurter", "5,6339"),
    ],
)
@pytest.mark.parametrize("read_other_quote", [False, True], ids=["expected-read", "unrelated-read"])
def test_verified_reference_quote_reaches_published_result(
    quote_service, strategy, locale, question, source, rate, read_other_quote
):
    question = question or load_profile().cases["EC-01"].question
    model = None
    if read_other_quote:
        steps = [
            tool_call_message(ReadTool.LEDGER, {"id": "TX-2048"}),
            tool_call_message(ReadTool.POLICY, {"query": text("refund_policy_query", locale), "k": 2}),
            tool_call_message(ReadTool.FX, {"from_currency": "EUR", "to_currency": "BRL", "date": "2026-10-15"}),
            tool_call_message(ReadTool.CALCULATOR, {"operation": FX_GAP_BREAKDOWN, "transaction_id": "TX-2048"}),
        ]
        if strategy == Strategy.PLAN_EXECUTE:
            triage = offline_triage(question, locale=locale)
            triage.plan = [step for step in triage.plan if step.id != GROSS_DIFFERENCE_STEP]
            steps.insert(0, triage.model_dump_json())
        else:
            steps.append("Stop.")
        model = ScriptedChatModel(script=steps)

    output = quote_service(locale, model=model).start(
        _OWNER, "reference", case_id="EC-01", question=question, strategy=strategy
    )
    assert output["status"] == COMPLETED, output.get("pending")
    assert output["consensus"]["release"]
    result = output["result"]
    sources = {
        item["id"]: item["content"] for item in result["evidence"] if item["source_type"] == _FX_SOURCE
    }
    assert set(sources) == {_REFERENCE}
    statement = sources[_REFERENCE]
    assert statement.endswith(f"({source}, 2026-10-20): {rate} BRL/EUR.")
    assert f"{statement} [{_REFERENCE}]" in result["answer"]
    assert _OTHER_QUOTE not in result["answer"]
    assert [claim["text"] for claim in result["claims"] if claim["evidence_ids"] == [_REFERENCE]] == [statement]
    assert any(
        verdict["label"] == "supported" and verdict["evidence_ids"] == [_REFERENCE] for verdict in result["verdicts"]
    )


@pytest.mark.parametrize("strategy", tuple(Strategy))
@pytest.mark.parametrize("retain_reference", [True, False], ids=["orphan-reference", "no-reference"])
def test_published_fx_decomposition_requires_reference_claim(quote_service, strategy, retain_reference):
    def omit_reference(workbench, **kwargs):
        proposal = investigate_case(workbench, **kwargs)
        assert any(_REFERENCE in claim.evidence_ids for claim in proposal.claims)
        proposal.claims = [claim for claim in proposal.claims if _REFERENCE not in claim.evidence_ids]
        if not retain_reference:
            proposal.evidence = [source for source in proposal.evidence if source.id != _REFERENCE]
        proposal.answer = answer_for(proposal.claims, proposal.missing_information, locale=workbench.locale)
        assert any(_FX_DECOMPOSITION in claim.evidence_ids for claim in proposal.claims)
        assert not proposal.requires_human_review
        return proposal

    service = quote_service("pt-BR", investigator=omit_reference)
    pending = service.start(_OWNER, "uncited-reference", case_id="EC-01", strategy=strategy)
    assert pending["status"] == Notice.WAITING
    assert pending.get("result") is None

    output = service.review(_OWNER, "uncited-reference", pending["interrupt_id"], pending["revision"], _APPROVE)
    assert output["status"] == WITH_PENDING
    assert output["result"]["claims"]
    assert _FX_DECOMPOSITION not in {source["id"] for source in output["result"]["evidence"]}


@pytest.mark.parametrize("strategy", tuple(Strategy))
def test_unavailable_reference_never_publishes_a_rate(quote_service, strategy):
    service = quote_service("pt-BR")
    pending = service.start(_OWNER, "unavailable-reference", case_id="EC-11", strategy=strategy)
    assert pending["status"] == Notice.WAITING

    output = service.review(_OWNER, "unavailable-reference", pending["interrupt_id"], pending["revision"], _APPROVE)
    assert output["status"] == WITH_PENDING
    assert not output["consensus"]["release"]
    result = output["result"]
    outage = text("fx_unavailable_fact", "pt-BR", source="BCE via Frankfurter", pair="EUR/BRL", date="2026-10-20")
    sources = {
        item["id"]: item["content"] for item in result["evidence"] if item["source_type"] == _FX_SOURCE
    }
    assert sources == {_OUTAGE: outage}
    assert f"{outage} [{_OUTAGE}]" in result["answer"]
    assert f"{text('gap', 'pt-BR')} (TX-2048): 17,48 BRL. [calc:payment_refund_difference:TX-2048]" in result["answer"]
    assert "5,4931 BRL/EUR" in result["answer"]
    assert all(token not in result["answer"] for token in (_REFERENCE, "5,6339", "14,08"))


def test_investigator_uses_profile_language_for_abstention():
    from ledgerlens.multiagent.investigator import investigate_case

    bench = SimpleNamespace(
        case_id="case",
        question=text("test_outside_scope_question", "pt-BR"),
        evidence_version="fixture",
        tools={},
        locale="pt-BR",
        resolve=lambda _: None,
    )
    result = investigate_case(bench)
    assert result.requires_human_review
    assert result.answer == text("safe_refusal", "pt-BR")


@pytest.mark.parametrize("strategy", ["react", "plan_execute"])
def test_refund_paraphrase_retrieves_the_same_sources(strategy):
    from ledgerlens.multiagent.investigator import investigate_case
    from ledgerlens.multiagent.profile import load_profile
    from ledgerlens.multiagent.workbench import open_workbench

    profile = load_profile()
    with open_workbench(profile, case_id="EC-01") as original:
        control = investigate_case(original, strategy=strategy)
    with open_workbench(
        profile, question="Why is the amount returned for TX-2048 smaller than I paid?", account_id="C-0412"
    ) as paraphrase:
        result = investigate_case(paraphrase, strategy=strategy)
    assert not result.requires_human_review
    assert [record.tool for record in result.tool_trace] == [record.tool for record in control.tool_trace]
    assert {claim.numeric.expected for claim in result.claims if claim.numeric} >= {Decimal("17.48"), Decimal("14.08")}
