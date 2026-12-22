"""Verify released answers cover the question with independently sourced facts."""

import json
from functools import partial
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_from_dict, messages_to_dict

from ledgerlens.multiagent.auditor import audit
from ledgerlens.multiagent.facts import answer_for
from ledgerlens.multiagent.investigator import investigate_case
from ledgerlens.multiagent.locale_data import text
from ledgerlens.multiagent.profile import load_profile
from ledgerlens.multiagent.service import InvestigationService, Principal
from ledgerlens.multiagent.state import Notice, Reason, Vote, dossier
from ledgerlens.multiagent.workbench import open_workbench
from ledgerlens.offline import ScriptedChatModel, tool_call_message

ACCOUNT = "C-0412"
TX = "TX-2048"
AMOUNT_QUESTION = f"What was the original purchase amount of {TX}?"
STATUS_QUESTION = f"What is the recorded status of {TX}?"
REFUND_QUESTION = f"What was the refund difference on {TX}?"
FEE_POLICY_QUESTION = "What is the payment processing fee policy?"
_PT_BR_SCENARIO_PATH = Path(__file__).resolve().parents[2] / "profiles" / "tests" / "pt-BR" / "question_coverage.json"
_PT_BR_SCENARIOS = json.loads(_PT_BR_SCENARIO_PATH.read_text(encoding="utf-8"))
_PT_BR_REVIEW = _PT_BR_SCENARIOS["review"]
_PT_BR_RELEASE = _PT_BR_SCENARIOS["release"]


def _audit(result, bench):
    request = dossier(result, account_id=ACCOUNT, case_id="free", revision=1, evidence_version=bench.evidence_version)
    return audit(request, bench.resolve, locale=bench.locale)


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_original_amount_requires_ledger_amount(locale):
    question = AMOUNT_QUESTION if locale == "en" else text("test_original_amount_question", locale, id=TX)
    with open_workbench(load_profile(), account_id=ACCOUNT, question=question) as bench:
        bench.locale = locale
        result = investigate_case(bench)
        amount = next((claim for claim in result.claims if "100.00 EUR" in claim.text.replace(",", ".")), None)
        assert amount is not None, result.answer
        assert amount.evidence_ids == [f"api:transaction:{TX}"]
        assert _audit(result, bench).vote == Vote.RELEASE


def test_audit_rejects_truthful_but_incomplete_answer():
    with open_workbench(load_profile(), account_id=ACCOUNT, question=STATUS_QUESTION) as bench:
        bench.locale = "en"
        result = investigate_case(bench)
        result.claims = [claim for claim in result.claims if claim.text.startswith("Status of")]
        result.answer = answer_for(result.claims)
        assert _audit(result, bench).vote == Vote.RELEASE
        for question in (
            AMOUNT_QUESTION,
            f"{STATUS_QUESTION[:-1]} and who authorized it?",
            f"Give the status and authorization code for {TX}.",
        ):
            result.question = question
            opinion = _audit(result, bench)
            assert opinion.vote == Vote.ESCALATE, question
            assert Reason.INTENT in {finding.code for finding in opinion.findings}


def test_private_history_sink_reconstructs_tool_pairs():
    called = tool_call_message("get_ledger_record", {"id": TX}, call_id="read-record")
    called.content = [{"type": "reasoning", "reasoning": "hidden-marker"}]
    called.additional_kwargs = {"reasoning": "hidden-marker"}
    called.response_metadata = {"provider_request": "hidden-marker"}
    model = ScriptedChatModel(script=[called, AIMessage(content="discarded model text")])
    history = []
    with open_workbench(load_profile(), account_id=ACCOUNT, question=STATUS_QUESTION) as bench:
        result = investigate_case(bench, model=model, history_sink=history.extend)

    question, decision, receipt, final = history
    assert isinstance(question, HumanMessage) and question.content == STATUS_QUESTION
    assert isinstance(decision, AIMessage) and isinstance(receipt, ToolMessage)
    assert decision.tool_calls[0]["id"] == receipt.tool_call_id == "read-record"
    assert receipt.name == "get_ledger_record" and f"api:transaction:{TX}" in receipt.text
    assert isinstance(final, AIMessage) and final.content == result.answer
    assert "hidden-marker" not in str(messages_to_dict(history))
    assert "discarded model text" not in str(messages_to_dict(history))

    replay = ScriptedChatModel(script=["Stop."])
    with open_workbench(load_profile(), account_id=ACCOUNT, question=AMOUNT_QUESTION) as bench:
        investigate_case(bench, model=replay, history=messages_from_dict(messages_to_dict(history)))
    _, earlier_question, earlier_decision, earlier_receipt, earlier_answer, active_question = replay.calls[0]
    assert earlier_question.content == STATUS_QUESTION and active_question.content == AMOUNT_QUESTION
    assert earlier_decision.tool_calls[0]["id"] == earlier_receipt.tool_call_id == "read-record"
    assert earlier_answer.content == result.answer


def test_refund_difference_requires_the_gap_claim():
    question = f"What was the refund difference on {TX}?"
    with open_workbench(load_profile(), account_id=ACCOUNT, question=question) as bench:
        bench.locale = "en"
        result = investigate_case(bench)
        result.claims = [claim for claim in result.claims if claim.numeric and claim.text.startswith("Payment ")]
        assert len(result.claims) == 1
        result.answer = answer_for(result.claims)
        opinion = _audit(result, bench)
        assert opinion.vote == Vote.ESCALATE
        assert Reason.INTENT in {finding.code for finding in opinion.findings}


@pytest.mark.parametrize(
    ("locale", "date_request", "iso_date", "status"),
    [
        ("pt-BR", "test_historical_long_date", "2026-10-15", "captured"),
        ("pt-BR", "15/10/2026", "2026-10-15", "captured"),
        ("en", "2026-10-15", "2026-10-15", "captured"),
        ("en", "October 20, 2026", "2026-10-20", "refunded"),
    ],
)
@pytest.mark.parametrize("strategy", ["react", "plan-execute"])
def test_status_date_requires_ledger_event(locale, date_request, iso_date, status, strategy):
    from ledgerlens.multiagent.locale_data import reasoning_locale

    if locale == "pt-BR":
        question = text("test_historical_status_question", locale, id=TX, date=text(date_request, locale))
    else:
        question = f"What was the status of {TX} on {date_request}?"
    with open_workbench(load_profile(), account_id=ACCOUNT, question=question) as bench:
        bench.locale = locale
        result = investigate_case(bench, strategy=strategy)
        evidence_id = f"api:events:{TX}"
        historical = next((claim for claim in result.claims if claim.evidence_ids == [evidence_id]), None)
        assert historical is not None, result.answer
        label = reasoning_locale(locale)["statuses"].get(status, status)
        assert iso_date in historical.text and label in historical.text
        assert bench.resolve(evidence_id) is not None
        assert _audit(result, bench).vote == Vote.RELEASE


@pytest.mark.parametrize(
    ("locale", "currency_request"),
    [
        ("pt-BR", "test_original_currency_reais"),
        ("pt-BR", "BRL"),
        ("en", "Brazilian reais"),
        ("en", "brl"),
        ("en", "R$"),
    ],
)
@pytest.mark.parametrize("strategy", ["react", "plan-execute"])
def test_original_amount_currency_requires_applied_charge(locale, currency_request, strategy):
    if locale == "pt-BR":
        question = text(
            "test_original_currency_question", locale, id=TX, currency=text(currency_request, locale)
        )
    else:
        question = f"What was the original purchase amount of {TX} in {currency_request}?"
    with open_workbench(load_profile(), account_id=ACCOUNT, question=question) as bench:
        bench.locale = locale
        result = investigate_case(bench, strategy=strategy)
        converted = next((claim for claim in result.claims if "566.79 BRL" in claim.text.replace(",", ".")), None)
        assert converted is not None, result.answer
        assert converted.evidence_ids == [f"calc:original_charge_amount:{TX}"]
        assert converted.numeric.unit == "BRL"
        assert _audit(result, bench).vote == Vote.RELEASE


@pytest.mark.parametrize(
    ("base", "qualified"),
    [
        (STATUS_QUESTION, f"What was the status of {TX} on October 15, 2026?"),
        (AMOUNT_QUESTION, f"What was the original purchase amount of {TX} in BRL?"),
        (AMOUNT_QUESTION, f"What was the original purchase amount of {TX} in US dollars?"),
    ],
)
def test_audit_rejects_qualifier_mismatches(base, qualified):
    with open_workbench(load_profile(), account_id=ACCOUNT, question=base) as bench:
        bench.locale = "en"
        result = investigate_case(bench)
        assert _audit(result, bench).vote == Vote.RELEASE
        result.question = qualified
        opinion = _audit(result, bench)
        assert opinion.vote == Vote.ESCALATE
        assert Reason.INTENT in {finding.code for finding in opinion.findings}


@pytest.mark.parametrize(
    ("question", "qualifier"),
    [
        (f"What was the status of {TX} on 2026-10-01?", "2026-10-01"),
        (f"What was the status of {TX} on 2026-02-30?", "date"),
        (f"What was the status of {TX} yesterday?", "date"),
        (f"What was the status of {TX} during October 2026?", "date"),
        (f"What was the status of {TX} on Oct. 15?", "date"),
        (f"What was the status of {TX} before October 15, 2026?", "date"),
        (f"What was the status of {TX} since October 15, 2026?", "date"),
        (f"What was the status of {TX} on 2026-10-15T09:12Z?", "date"),
        (f"What was the status of {TX} on 2026-10-21?", "2026-10-21"),
        (f"What was the original purchase amount of {TX} on 2026-10-20 in EUR?", "2026-10-20"),
        (f"What was the original purchase amount of {TX} in USD?", "USD"),
    ],
)
def test_unproved_qualifier_is_reported_as_missing(question, qualifier):
    with open_workbench(load_profile(), account_id=ACCOUNT, question=question) as bench:
        bench.locale = "en"
        result = investigate_case(bench)
        assert result.requires_human_review, result.answer
        assert any(qualifier in gap for gap in result.missing_information)
        assert qualifier in result.answer
        assert _audit(result, bench).vote == Vote.ESCALATE


def test_matching_native_currency_and_date_need_no_conversion():
    question = f"What was the original purchase amount of {TX} on 2026-10-15 in EUR?"
    with open_workbench(load_profile(), account_id=ACCOUNT, question=question) as bench:
        bench.locale = "en"
        result = investigate_case(bench)
        assert "100.00 EUR" in result.answer and "2026-10-15" in result.answer
        assert not any(call.tool == "calculate" for call in result.tool_trace)
        assert _audit(result, bench).vote == Vote.RELEASE


def test_unavailable_currency_does_not_trigger_an_unrequested_conversion():
    question = f"What was the original purchase amount of {TX} in USD?"
    with open_workbench(load_profile(), account_id=ACCOUNT, question=question) as bench:
        bench.locale = "en"
        result = investigate_case(bench)
        assert result.requires_human_review
        assert not any(claim.numeric for claim in result.claims)
        assert not any(call.tool == "calculate" for call in result.tool_trace)


@pytest.mark.parametrize(
    ("locale", "question"),
    [
        ("pt-BR", "test_before_refund"),
        ("pt-BR", "test_after_authorization"),
        ("en", "What was the status of {id} prior to the chargeback?"),
        ("en", "What was the recorded state of {id} following authorization?"),
    ],
)
@pytest.mark.parametrize("strategy", ["react", "plan-execute"])
def test_relative_status_requires_temporal_evidence(locale, question, strategy):
    question = text(question, locale, id=TX)
    with open_workbench(load_profile(), account_id=ACCOUNT, question=question) as bench:
        bench.locale = locale
        result = investigate_case(bench, strategy=strategy)
        assert result.requires_human_review
        assert text("status_date_required", locale) in result.missing_information
        assert text("status_date_required", locale) in result.answer
        assert _audit(result, bench).vote == Vote.ESCALATE


@pytest.mark.parametrize(
    ("locale", "question"),
    [
        ("pt-BR", "test_in_argentine_pesos"),
        ("pt-BR", "test_in_rupees"),
        ("en", "What was the original purchase amount of {id} in Argentine pesos?"),
        ("en", "What was the original purchase amount of {id} expressed in patacas?"),
        ("en", "What was the original purchase amount of {id}, converted to Icelandic krónur?"),
    ],
)
def test_unknown_currency_requires_source(locale, question):
    question = text(question, locale, id=TX)
    with open_workbench(load_profile(), account_id=ACCOUNT, question=question) as bench:
        bench.locale = locale
        result = investigate_case(bench)
        assert result.requires_human_review
        assert text("amount_requested_currency_unproved", locale) in result.missing_information
        assert text("amount_requested_currency_unproved", locale) in result.answer
        assert _audit(result, bench).vote == Vote.ESCALATE


@pytest.mark.parametrize(
    ("base", "qualifier"),
    [
        (STATUS_QUESTION, f"What was the status of {TX} before the refund?"),
        (AMOUNT_QUESTION, f"What was the original purchase amount of {TX} in Argentine pesos?"),
    ],
)
def test_audit_rejects_an_unproved_relative_time_or_currency(base, qualifier):
    with open_workbench(load_profile(), account_id=ACCOUNT, question=base) as bench:
        bench.locale = "en"
        result = investigate_case(bench)
        assert _audit(result, bench).vote == Vote.RELEASE
        result.question = qualifier
        opinion = _audit(result, bench)
        assert opinion.vote == Vote.ESCALATE
        assert Reason.INTENT in {finding.code for finding in opinion.findings}


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (f"What is the current status of {TX} from the ledger?", "refunded"),
        (f"What was the original purchase amount of {TX} in the ledger?", "100.00 EUR"),
        (f"What was the original purchase amount of {TX} in EUR?", "100.00 EUR"),
        (f"What was the original purchase amount of {TX} expressed in BRL?", "566.79 BRL"),
    ],
)
def test_scope_qualifiers_keep_current_status_and_supported_amounts(question, expected):
    with open_workbench(load_profile(), account_id=ACCOUNT, question=question) as bench:
        bench.locale = "en"
        result = investigate_case(bench)
        assert expected in result.answer
        assert _audit(result, bench).vote == Vote.RELEASE


@pytest.mark.parametrize("strategy", ["react", "plan-execute"])
@pytest.mark.parametrize(
    ("question", "unresponsive", "gap", "fields"),
    [
        pytest.param(*_PT_BR_REVIEW["card-policy"], id="card-policy"),
        pytest.param(
            "What is the policy for closing a card account?", "[policy:", "policy_scope_unproved", {},
            id="policy-paraphrase",
        ),
        pytest.param(*_PT_BR_REVIEW["missing-year"], id="missing-year"),
        pytest.param(
            f"What was the recorded state of {TX} on 01/14?", "reembolsado", "status_date_required", {},
            id="missing-year-english",
        ),
        pytest.param(*_PT_BR_REVIEW["missing-year-dotted"], id="missing-year-dotted"),
        pytest.param(*_PT_BR_REVIEW["status-month-year"], id="status-month-year"),
        pytest.param(*_PT_BR_REVIEW["refund-currency"], id="refund-currency"),
        pytest.param(
            f"How much smaller was the money back on {TX}, in US dollars?", " BRL.", "refund_currency_unproved",
            {"currency": "USD"}, id="refund-currency-alias",
        ),
        pytest.param(
            f"Why was the refund in BRL for {TX} smaller than the payment in USD?", " BRL.",
            "refund_base_currency_unproved", {"currency": "USD"}, id="refund-comparison-base",
        ),
        pytest.param(*_PT_BR_REVIEW["refund-date"], id="refund-date"),
        pytest.param(
            f"How much smaller was the refund for {TX} on January 1, 2020?", "2026-10-20", "refund_date_unproved",
            {"date": "2020-01-01"}, id="refund-date-english",
        ),
        pytest.param(*_PT_BR_REVIEW["refund-dotted-day"], id="refund-dotted-day"),
        pytest.param(*_PT_BR_REVIEW["refund-month-year"], id="refund-month-year"),
        pytest.param(
            f"What was the refund difference on {TX} in 2020-01?", "17,48", "refund_date_required", {},
            id="refund-year-month",
        ),
        pytest.param(*_PT_BR_REVIEW["refund-dotted-month-year"], id="refund-dotted-month-year"),
    ],
)
def test_service_holds_unresponsive_claims_for_review(pg_store, strategy, question, unresponsive, gap, fields):
    profile = load_profile()
    service = InvestigationService(pg_store, partial(open_workbench, profile), locale=profile.language)
    review = service.start(Principal("tester", ACCOUNT, "reviewer"), "qualifiers", question=question, strategy=strategy)

    assert review["status"] == Notice.WAITING, review
    assert unresponsive not in review["proposal"]
    assert text(gap, profile.language, **fields) in review["proposal"]


@pytest.mark.parametrize(
    ("base", "qualified"),
    [
        (FEE_POLICY_QUESTION, "What is the cancellation policy for a payment card?"),
        (STATUS_QUESTION, f"What was the status of {TX} on 01/14?"),
        (STATUS_QUESTION, f"What was the status of {TX} on 14.01?"),
        (STATUS_QUESTION, f"What was the status of {TX} in 1/2020?"),
        (REFUND_QUESTION, f"What was the refund difference on {TX} in USD?"),
        (REFUND_QUESTION, f"What was the refund difference on {TX} on 2020-01-01?"),
        (REFUND_QUESTION, f"What was the refund difference on {TX} on 20.10?"),
        (REFUND_QUESTION, f"What was the refund difference on {TX} in 1/2020?"),
    ],
)
def test_audit_rejects_authentic_claims_for_the_wrong_question(base, qualified):
    with open_workbench(load_profile(), account_id=ACCOUNT, question=base) as bench:
        bench.locale = "en"
        result = investigate_case(bench)
        assert _audit(result, bench).vote == Vote.RELEASE, result.answer
        result.question = qualified

        opinion = _audit(result, bench)
        assert opinion.vote == Vote.ESCALATE, result.answer
        assert Reason.INTENT in {finding.code for finding in opinion.findings}
        if base != STATUS_QUESTION:
            assert {candidate.id for candidate in result.claims} <= {
                finding.claim_id for finding in opinion.findings if finding.code == Reason.INTENT
            }


@pytest.mark.parametrize("strategy", ["react", "plan-execute"])
@pytest.mark.parametrize(
    ("question", "claim_text", "evidence_id"),
    [
        (FEE_POLICY_QUESTION, "2,9%", "policy:fees-and-pricing#processing-fee"),
        pytest.param(*_PT_BR_RELEASE["fee-pt"], id="fee-pt"),
        pytest.param(*_PT_BR_RELEASE["fee-pt-plural"], id="fee-pt-plural"),
        pytest.param(*_PT_BR_RELEASE["fx-rate-pt"], id="fx-rate-pt"),
        pytest.param(*_PT_BR_RELEASE["refund-window"]),
        (
            f"What was the refund difference for {TX} in BRL on 2026-10-20?",
            "17,48 BRL", f"calc:fx_gap_breakdown:{TX}",
        ),
        pytest.param(*_PT_BR_RELEASE["full-slash-date"], id="full-slash-date"),
        pytest.param(*_PT_BR_RELEASE["full-dotted-date"], id="full-dotted-date"),
        pytest.param(*_PT_BR_RELEASE["decimal-rate"], id="decimal-rate"),
    ],
)
def test_service_releases_responsive_evidence(pg_store, strategy, question, claim_text, evidence_id):
    profile = load_profile()
    service = InvestigationService(pg_store, partial(open_workbench, profile), locale=profile.language)
    result = service.start(Principal("tester", ACCOUNT, "reviewer"), "supported", question=question, strategy=strategy)

    assert result["status"] == "completed", result
    claims = result["result"]["claims"]
    assert any(claim_text in claim["text"] and claim["evidence_ids"] == [evidence_id] for claim in claims)
    if evidence_id.startswith("policy:"):
        assert {reference for claim in claims for reference in claim["evidence_ids"]} == {evidence_id}
