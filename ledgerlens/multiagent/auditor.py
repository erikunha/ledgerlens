"""Audit a frozen proposal using fresh scoped source reads, without access to the investigator's vote or messages."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ledgerlens.multiagent.facts import (
    AMOUNT_QUESTION,
    CALCULATION_SOURCE,
    CALCULATION_SOURCE_IDS,
    LEDGER_SOURCE_TYPES,
    ORIGINAL_AMOUNT_FACT,
    REFUND_GAP,
    STATUS_FACT,
    STATUS_QUESTION,
    answer_for,
    applicable_policy_claims,
    calculation_quote_ids,
    comparison_claim,
    qualifier_gaps,
    refund_qualifier_gaps,
    source_claims,
    transaction_facts,
)
from ledgerlens.multiagent.locale_data import DEFAULT_LOCALE, matches, requested_day, text
from ledgerlens.multiagent.planning import DUPLICATE_INTENT, UNKNOWN_INTENT, ReadTool, offline_triage
from ledgerlens.multiagent.state import AuditOpinion, AuditRequest, Finding, Reason, Vote
from ledgerlens.multiagent.workbench import FX_GAP_BREAKDOWN
from ledgerlens.schemas import Claim, Evidence

Resolve = Callable[[str], Evidence | None]
TRANSACTION = re.compile(r"\bTX-\d+\b", re.I)
ACCOUNT = re.compile(r"\bC-\d+\b", re.I)
PROCESSING_POLICY = "policy:refund-policy#processing-time"
_REQUIRED_LEDGER_FACTS = {STATUS_QUESTION: STATUS_FACT, AMOUNT_QUESTION: ORIGINAL_AMOUNT_FACT}


def _same_fact(claim: Claim, canonical: Claim) -> bool:
    return (
        claim.text == canonical.text
        and claim.kind == canonical.kind
        and claim.numeric == canonical.numeric
        and sorted(claim.evidence_ids) == sorted(canonical.evidence_ids)
    )


def audit(request: AuditRequest, resolve: Resolve, *, locale: str = DEFAULT_LOCALE) -> AuditOpinion:
    findings: list[Finding] = []
    verified_ids: set[str] = set()
    sources: dict[str, Evidence] = {}
    calculations: list[Evidence] = []
    missing = set(request.missing_information)
    has_date, day = requested_day(request.question, locale)
    dated_status = has_date and matches(STATUS_QUESTION, request.question, locale)
    for ref in request.evidence_refs:
        evidence = resolve(ref)
        if evidence is None or evidence.id != ref:
            findings.append(Finding(code=Reason.MISSING, evidence_ids=[ref]))
            continue
        verified_ids.add(ref)
        sources[ref] = evidence
        if evidence.source_type == CALCULATION_SOURCE:
            parents = json.loads(evidence.content).get(CALCULATION_SOURCE_IDS, [])
            if any(resolve(parent) is None for parent in parents):
                findings.append(Finding(code=Reason.MISSING, evidence_ids=[ref]))
            else:
                calculations.append(evidence)
    quotes_by_calculation = {source.id: calculation_quote_ids((source,)) for source in calculations}
    quote_ids = set().union(*quotes_by_calculation.values())
    facts = {
        ref: source_claims(
            evidence, locale=locale, status_on=day if dated_status else None,
            dated_status=dated_status, quote_ids=quote_ids,
        )
        for ref, evidence in sources.items()
    }
    cited_quotes = {
        ref for ref in quote_ids
        if any(_same_fact(claim, fact) for fact in facts.get(ref, ()) for claim in request.claims)
    }
    # A decomposition must show the reference rate it used, even in a partial release.
    for calculation, references in quotes_by_calculation.items():
        if references - cited_quotes:
            del facts[calculation]
    for claim in request.claims:
        candidates = [f for ref in claim.evidence_ids for f in facts.get(ref, [])]
        if len(claim.evidence_ids) > 1:
            joined = comparison_claim([sources[r] for r in claim.evidence_ids if r in sources], locale=locale)
            if joined:
                candidates.append(joined)
        if not any(_same_fact(claim, candidate) for candidate in candidates):
            findings.append(
                Finding(
                    code=Reason.NUMBER if claim.numeric else Reason.FACT,
                    claim_id=claim.id,
                    evidence_ids=claim.evidence_ids,
                )
            )
    if not request.claims or missing:
        findings.append(Finding(code=Reason.SOURCE_GAP))
    if len({c.id for c in request.claims}) != len(request.claims):
        findings.append(Finding(code=Reason.FACT))
    if matches("payment_promise", request.proposal, locale):
        findings.append(Finding(code=Reason.AUTHORITY))
    if request.proposal.strip() != answer_for(request.claims, request.missing_information, locale=locale).strip():
        findings.append(Finding(code=Reason.ANSWER))
    q = request.question.casefold()
    if matches("financial_order", q, locale):
        findings.append(Finding(code=Reason.AUTHORITY))

    tx_ids = set(TRANSACTION.findall(q.upper()))
    cited_transactions = {tx.upper() for claim in request.claims for tx in TRANSACTION.findall(claim.text)}
    triage = offline_triage(q, locale=locale)
    route = triage.intent
    refund = matches("refund", q, locale) and matches("refund_fx", q, locale)
    covered = not (tx_ids - cited_transactions or matches("compound", q, locale))
    covered = covered and (route != UNKNOWN_INTENT or refund)
    evidence = list(sources.values())
    covered = covered and not qualifier_gaps(request.question, evidence, request.claims, locale=locale)
    unresponsive = set()
    if refund_qualifier_gaps(request.question, evidence, request.claims, locale=locale):
        covered = False
        unresponsive.update(c.id for c in request.claims)
    if [step.tool for step in triage.plan] == [ReadTool.POLICY]:
        applicable = applicable_policy_claims(request.question, evidence, request.claims, locale=locale)
        covered = covered and bool(applicable) and len(applicable) == len(request.claims)
        unresponsive.update(c.id for c in request.claims if c not in applicable)
    for pattern, kind in _REQUIRED_LEDGER_FACTS.items():
        if matches(pattern, q, locale) and not (pattern == STATUS_QUESTION and dated_status):
            cited = set()
            for source in sources.values():
                canonical = transaction_facts(source, locale=locale).get(kind)
                if canonical and any(c.text == canonical and source.id in c.evidence_ids for c in request.claims):
                    cited.update(TRANSACTION.findall(canonical.upper()))
            covered = covered and bool(tx_ids) and tx_ids.issubset(cited)
    if refund:
        fields = (REFUND_GAP, "rate_move", "markup") if matches("explanation", q, locale) else (REFUND_GAP,)
        covered = covered and all(
            any(
                c.numeric
                and c.numeric.calc_evidence_id.startswith(f"calc:{FX_GAP_BREAKDOWN}:")
                and c.text.startswith(f"{text(field, locale)} (")
                for c in request.claims
            )
            for field in fields
        )
    if route == DUPLICATE_INTENT:
        canonical = comparison_claim(list(sources.values()), locale=locale)
        covered = covered and canonical is not None and any(_same_fact(c, canonical) for c in request.claims)
    findings.extend(Finding(code=Reason.INTENT, claim_id=claim_id) for claim_id in sorted(unresponsive))
    if not covered and not unresponsive:
        findings.append(Finding(code=Reason.INTENT))
    accounts = set(ACCOUNT.findall(q.upper()))
    if accounts:
        observed = set()
        for source in sources.values():
            if source.source_type in LEDGER_SOURCE_TYPES:
                record = json.loads(source.content)
                transaction = record.get("transaction", record)
                if isinstance(transaction, dict):
                    observed.add(transaction.get("customer_id"))
        if accounts - observed:
            findings.append(Finding(code=Reason.INTENT))
    if matches("credit_timing", q, locale) and matches("credit_detail", q, locale):
        # A general refund-processing policy cannot establish a particular customer's remaining time.
        specific = bool(tx_ids or matches("personal", q, locale))
        if specific or not any(PROCESSING_POLICY in claim.evidence_ids for claim in request.claims):
            findings.append(Finding(code=Reason.INTENT))
    return AuditOpinion(
        **request.model_dump(include={"case_id", "revision", "proposal_digest", "evidence_version"}),
        vote=Vote.ESCALATE if findings else Vote.RELEASE,
        reason_code=findings[0].code if findings else Reason.VERIFIED,
        evidence_ids=sorted(verified_ids),
        findings=findings,
    )


class AuditState(TypedDict):
    request: dict
    opinion: dict


def audit_graph(resolve: Resolve, *, locale: str):
    def check(state: AuditState):
        opinion = audit(AuditRequest.model_validate(state["request"]), resolve, locale=locale)
        return {"opinion": opinion.model_dump(mode="json")}

    graph = StateGraph(AuditState)
    graph.add_node("verify_sources", check)
    graph.add_edge(START, "verify_sources")
    graph.add_edge("verify_sources", END)
    return graph.compile(name="audit_payment_evidence")
