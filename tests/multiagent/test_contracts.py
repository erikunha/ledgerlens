"""Pin the shared review envelope and independently verified publication boundary."""

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ledgerlens.multiagent.auditor import audit
from ledgerlens.multiagent.consensus import decide
from ledgerlens.multiagent.facts import answer_for, source_claims
from ledgerlens.multiagent.state import AuditRequest, Envelope, Event, Origin, Vote, dossier
from ledgerlens.schemas import Coherence, Evidence, InvestigationResult


def source():
    return Evidence(
        id="calc:fx_gap_breakdown:TX-2048",
        source_type="calc",
        tool="calculate",
        retrieved_at=datetime.now(UTC),
        ref="TX-2048",
        content=json.dumps(
            {
                "transaction_id": "TX-2048",
                "operation": "fx_gap_breakdown",
                "result": {"gap": "17.48"},
                "units": {"gap": "BRL"},
            }
        ),
    )


def proposal(evidence):
    claims = source_claims(evidence, locale="pt-BR")
    return InvestigationResult(
        session_id="session",
        question="What was the refund difference on TX-2048?",
        answer=answer_for(claims, locale="pt-BR"),
        claims=claims,
        evidence=[evidence],
        verdicts=[],
        coherence=Coherence(passed=True),
        recommended_action="explain_to_customer",
        requires_human_review=False,
    )


def test_contract_keeps_existing_result_readable():
    result = proposal(source())
    envelope = Envelope(run_id="r", revision=1, status="completed", result=result)
    assert InvestigationResult.model_validate(envelope.model_dump()["result"]) == result
    with pytest.raises(ValidationError):
        Event(run_id="r", sequence=1, revision=1, origin=Origin.AUDITOR, event="auditoria_recebida", raw="secret")


def test_auditor_independently_reopens_each_claim_and_checks_edited_text():
    evidence = source()
    result = proposal(evidence)
    request = dossier(result, account_id="C-0412", case_id="EC-01", revision=1, evidence_version="v1")
    assert isinstance(request, AuditRequest)
    assert "tool_trace" not in request.model_dump() and "vote" not in request.model_dump()
    resolve = {evidence.id: evidence}.get
    assert audit(request, resolve, locale="pt-BR").vote == Vote.RELEASE
    result.answer += " I issued the refund."
    edited = dossier(result, account_id="C-0412", case_id="EC-01", revision=2, evidence_version="v1")
    assert request.proposal_digest != edited.proposal_digest
    assert audit(edited, resolve, locale="pt-BR").vote == Vote.ESCALATE


def test_missing_evidence_blocks_release():
    req = dossier(proposal(source()), account_id="C-0412", case_id="EC-11", revision=1, evidence_version="v1")
    audit_vote = audit(req, lambda _: None, locale="pt-BR")
    assert audit_vote.vote == Vote.ESCALATE
    decision = decide(req, Vote.RELEASE, audit_vote)
    assert not decision.release and decision.escalate_points == 2
    assert not decide(req, Vote.RELEASE, None).release


def test_consensus_binds_revision_and_money_unit():
    e = source()
    result = proposal(e)
    req = dossier(result, account_id="C-0412", case_id="EC-01", revision=1, evidence_version="v1")
    opinion = audit(req, lambda _: e, locale="pt-BR")
    assert decide(req, Vote.RELEASE, opinion).release_points == 3
    assert not decide(req, Vote.RELEASE, opinion.model_copy(update={"revision": 2})).release
    assert result.claims[0].numeric.expected == Decimal("17.48")
    result.claims[0].numeric.unit = "EUR"
    changed = dossier(result, account_id="C-0412", case_id="EC-01", revision=1, evidence_version="v1")
    assert audit(changed, lambda _: e, locale="pt-BR").vote == Vote.ESCALATE


@pytest.mark.parametrize(
    "question",
    [
        "What was the refund difference on TX-9999?",
        "What was the refund difference on TX-2048 and when will I get my credit?",
        "What was the refund difference on TX-2048 and how many days until my card is credited?",
    ],
)
def test_an_unanswered_part_blocks_the_audit(question):
    evidence = source()
    result = proposal(evidence)
    result.question = question
    req = dossier(result, account_id="C-0412", case_id="EC-01", revision=1, evidence_version="v1")
    opinion = audit(req, {evidence.id: evidence}.get, locale="pt-BR")
    from ledgerlens.multiagent.state import Reason

    assert Reason.INTENT in {finding.code for finding in opinion.findings}


def test_refund_question_cites_exchange_rules_instead_of_duplicate_charge_policy():
    from ledgerlens.multiagent.investigator import investigate_case
    from ledgerlens.multiagent.profile import load_profile
    from ledgerlens.multiagent.workbench import open_workbench

    with open_workbench(load_profile(), account_id="C-0412", case_id="EC-01") as bench:
        result = investigate_case(bench)
    refs = {ref for claim in result.claims for ref in claim.evidence_ids if ref.startswith("policy:")}
    assert "policy:cross-currency-refunds#fx-at-refund-date" in refs
    assert all(not ref.startswith("policy:duplicate-charges") for ref in refs)
