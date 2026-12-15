"""Delegate an investigation and an independent audit, then bind any human decision to the audited proposal."""

from __future__ import annotations

from collections.abc import Callable
from inspect import Parameter, signature
from typing import Any, TypedDict

from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ledgerlens.multiagent.a2a import AuditTransport
from ledgerlens.multiagent.auditor import audit_graph
from ledgerlens.multiagent.consensus import decide
from ledgerlens.multiagent.facts import answer_for
from ledgerlens.multiagent.history import private_exchange
from ledgerlens.multiagent.locale_data import text
from ledgerlens.multiagent.state import (
    COMPLETED,
    WITH_PENDING,
    AuditOpinion,
    AuditRequest,
    Consensus,
    Envelope,
    Notice,
    Origin,
    Reason,
    Vote,
    dossier,
)
from ledgerlens.schemas import Coherence, Evidence, InvestigationResult, Verdict


class GraphState(TypedDict, total=False):
    run_id: str
    case_id: str
    question: str
    strategy: str
    revision: int
    proposal: dict
    audit_request: dict
    opinion: dict | None
    consensus: dict
    investigator_vote: str
    review_action: str
    forced_review: bool
    envelope: dict
    notices: list[list]
    private_history: list[dict]


def _notice(state: GraphState, name: Notice, origin: Origin) -> list[list]:
    return [*state.get("notices", []), [state["revision"], name.value, origin.value]]


def publishable_result(
    result: InvestigationResult, opinion: AuditOpinion | None, consensus: Consensus, *, locale: str
) -> InvestigationResult | None:
    if opinion is None:
        return None
    invalid = {f.claim_id for f in opinion.findings if f.claim_id}
    bad_refs = {ref for f in opinion.findings if f.code == Reason.MISSING for ref in f.evidence_ids}
    ids = set(opinion.evidence_ids) - bad_refs
    claims = [c for c in result.claims if c.id not in invalid and c.evidence_ids and set(c.evidence_ids) <= ids]
    if not claims:
        return None
    refs = {ref for c in claims for ref in c.evidence_ids}
    evidence = [
        Evidence(
            id=e.id,
            source_type=e.source_type,
            tool=e.tool,
            ref=e.id,
            retrieved_at=e.retrieved_at,
            content=" ".join(c.text for c in claims if e.id in c.evidence_ids),
        )
        for e in result.evidence
        if e.id in refs
    ]
    missing = [] if consensus.release else [text("incomplete_evidence", locale)]
    verdicts = [
        Verdict(
            claim_id=c.id, label="supported", method="numeric" if c.numeric else "rule", evidence_ids=c.evidence_ids
        )
        for c in claims
    ]
    return InvestigationResult(
        session_id=result.session_id,
        question=result.question,
        answer=answer_for(claims, missing, locale=locale),
        claims=claims,
        evidence=evidence,
        verdicts=verdicts,
        coherence=Coherence(passed=True),
        missing_information=missing,
        recommended_action="explain_to_customer" if consensus.release else "escalate_to_human",
        requires_human_review=not consensus.release,
    )


def build_supervisor(
    *,
    workbench,
    investigator: Callable,
    exchange: AuditTransport,
    identity: tuple[str, str],
    read_decision: Callable,
    locale: str,
    checkpointer=None,
    model=None,
    history=(),
    human_review: bool = True,
    audit_key: str | None = None,
):
    """Compile the policy around trusted resources. They never come from model-controlled state."""
    verifier = audit_graph(workbench.resolve, locale=locale)

    def audit_specialist(request: dict) -> dict:
        """Audit a frozen dossier and return its independent opinion."""
        req = AuditRequest.model_validate(request)
        return verifier.invoke({"request": req.model_dump(mode="json")})["opinion"]

    auditor = StructuredTool.from_function(audit_specialist)
    accepts_history = any(
        p.name == "history_sink" or p.kind == Parameter.VAR_KEYWORD for p in signature(investigator).parameters.values()
    )

    def investigate_payment(strategy: str) -> dict:
        """Investigate the authenticated account using the requested reasoning strategy."""
        records = []
        capture = {"history_sink": records.extend} if accepts_history else {}
        result = investigator(workbench, strategy=strategy, model=model, history=history, **capture)
        return {"proposal": result.model_dump(mode="json"), "private_history": private_exchange(records)}

    investigation = StructuredTool.from_function(investigate_payment)

    def investigate(state: GraphState):
        result = investigation.invoke({"strategy": state["strategy"]})
        return {**result, "notices": _notice(state, Notice.INVESTIGATED, Origin.INVESTIGATOR)}

    def delegate(state: GraphState):
        result = InvestigationResult.model_validate(state["proposal"])
        req = dossier(
            result,
            account_id=identity[1],
            case_id=state["case_id"],
            revision=state["revision"],
            evidence_version=workbench.evidence_version,
        )
        vote = Vote.ESCALATE if result.requires_human_review or not result.claims else Vote.RELEASE
        return {
            "audit_request": req.model_dump(mode="json"),
            "investigator_vote": vote.value,
            "notices": _notice(state, Notice.DELEGATED, Origin.SUPERVISOR),
        }

    def examine(state: GraphState):
        req = AuditRequest.model_validate(state["audit_request"])

        def run_audit(item):
            return AuditOpinion.model_validate(auditor.invoke({"request": item.model_dump(mode="json")}))

        message_id = f"{audit_key or state['run_id']}:{state['revision']}"
        opinion = exchange.exchange(identity, req, run_audit, message_id=message_id)
        decision = decide(req, Vote(state["investigator_vote"]), opinion)
        return {
            "opinion": opinion.model_dump(mode="json") if opinion else None,
            "consensus": decision.model_dump(mode="json"),
            "notices": _notice(state, Notice.AUDITED, Origin.AUDITOR) if opinion else state["notices"],
        }

    def review(state: GraphState):
        req = AuditRequest.model_validate(state["audit_request"])
        decision_id = interrupt({"revision": req.revision, "proposal_digest": req.proposal_digest})
        record = read_decision(decision_id, state["run_id"], req)
        change: dict[str, Any] = {
            "review_action": record["action"],
            "notices": _notice(state, Notice.REVIEWED, Origin.REVIEW),
        }
        if record["action"] == "edit":
            result = InvestigationResult.model_validate(state["proposal"])
            result.answer = record["edited_text"]
            change.update(
                proposal=result.model_dump(mode="json"),
                revision=req.revision + 1,
                opinion=None,
                consensus={},
                forced_review=True,
            )
        return change

    def publish(state: GraphState):
        consensus = Consensus.model_validate(state["consensus"])
        reasons = list(consensus.reasons)
        opinion = AuditOpinion.model_validate(state["opinion"]) if state["opinion"] else None
        if state.get("review_action") == "reject":
            result = None
            reasons.append(Reason.REJECTED)
        elif not consensus.release and not human_review:
            result = None
        else:
            result = publishable_result(
                InvestigationResult.model_validate(state["proposal"]), opinion, consensus, locale=locale
            )
        envelope = Envelope(
            run_id=state["run_id"],
            revision=state["revision"],
            consensus=consensus,
            status=COMPLETED if result and consensus.release else WITH_PENDING,
            result=result,
            pending=reasons,
        )
        return {"envelope": envelope.model_dump(mode="json"), "notices": _notice(state, Notice.END, Origin.SUPERVISOR)}

    flow = StateGraph(GraphState)
    for name, op in (
        ("investigator", investigate),
        ("delegate", delegate),
        ("auditor", examine),
        ("review", review),
        ("publish", publish),
    ):
        flow.add_node(name, op)
    flow.add_edge(START, "investigator")
    flow.add_edge("investigator", "delegate")
    flow.add_edge("delegate", "auditor")
    flow.add_conditional_edges(
        "auditor",
        lambda s: "review" if human_review and (s.get("forced_review") or not s["consensus"]["release"]) else "publish",
        ["review", "publish"],
    )
    flow.add_conditional_edges(
        "review", lambda s: "delegate" if s["review_action"] == "edit" else "publish", ["delegate", "publish"]
    )
    flow.add_edge("publish", END)
    return flow.compile(checkpointer=checkpointer, name="payment_investigation")
