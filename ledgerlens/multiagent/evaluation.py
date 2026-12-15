"""Measure the synthetic investigations with predeclared references kept outside the candidate's inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections.abc import Callable, Sequence
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass
from decimal import Decimal
from enum import StrEnum
from importlib.metadata import version
from math import isclose, isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from typing import Literal
from uuid import NAMESPACE_URL, uuid4, uuid5

from langsmith import Client, tracing_context
from pydantic import Field, ValidationError

from ledgerlens.config import get_settings, require_single_langsmith_destination
from ledgerlens.multiagent.auditor import Resolve, audit, audit_graph
from ledgerlens.multiagent.investigator import Strategy, investigate_case
from ledgerlens.multiagent.locale_data import text
from ledgerlens.multiagent.profile import Profile, bundled_resource, load_profile
from ledgerlens.multiagent.runtime_db import connect_runtime
from ledgerlens.multiagent.service import InvestigationService, Principal
from ledgerlens.multiagent.state import (
    COMPLETED,
    READER,
    REVIEWER,
    WITH_PENDING,
    AuditOpinion,
    AuditRequest,
    Notice,
    Origin,
    Reason,
    Vote,
    dossier,
)
from ledgerlens.multiagent.workbench import open_workbench
from ledgerlens.schemas import InvestigationResult, Strict, ToolCallRecord, ToolName

MANIFEST_PATH = bundled_resource("evaluation_cases.json")
MANIFEST_SHA256 = "ed991a1ca95360fc5b478e4bae6aeb03984f121cc154f55b9d0d2c514eb4501a"
PRIMARY_CONTROLS = ("EC-01", "EC-11")
DERIVED = "EC-05"
INTENT_PROBE = "DIAG-01"
ACTION_EXPLAIN = "explain_to_customer"
ACTION_ESCALATE = "escalate_to_human"
REVIEW_REJECT = "reject"
REVIEW_APPROVE = "approve"
REVIEW_THREAD = "paired-run"
APPROVAL_THREAD = "approval-run"
_PENDING_REASONS = frozenset(Reason) - {Reason.VERIFIED, Reason.REJECTED}
_PAUSED_READER_FIELDS = ("run_id", "status", "revision")
_ORPHAN_CITATION = "orphan_citation"
LEVELS = ("answer", "steps", "trajectory")
MS_PER_SECOND = 1_000
NoticeRecord = tuple[int, Notice, Origin]


class Partition(StrEnum):
    CALIBRATION = "calibration"
    EVALUATION = "evaluation"
    WITHHELD = "withheld"
    DIAGNOSTIC = "diagnostic"


class _PublicOutcome(StrEnum):
    PUBLISHED = "published"
    PAUSED = "paused"
    PARTIAL = "partial"
    REJECTED = "rejected"


class _Amount(Strict):
    amount: Decimal
    unit: str
    source_id: str


class _Fact(Strict):
    contains: list[str]
    source_ids: list[str]


class _Step(Strict):
    tool: ToolName
    input: dict[str, str] = Field(default_factory=dict)
    source_ids: list[str] = Field(default_factory=list)
    error: str | None = None


class CaseReference(Strict):
    """Observations fixed in the reference bundle before the evaluator runs."""

    id: str
    partition: Partition
    basis: str
    vote: Vote
    case_id: str | None = None
    account_id: str | None = None
    question: str | None = None
    refusal: bool = False
    source_ids: list[str] = Field(default_factory=list)
    forbidden_source_ids: list[str] = Field(default_factory=list)
    amounts: list[_Amount] = Field(default_factory=list)
    facts: list[_Fact] = Field(default_factory=list)
    steps: list[_Step] = Field(default_factory=list)

    def inputs(self) -> dict:
        return {"case_id": self.case_id, "question": self.question, "account_id": self.account_id}


class ExperimentManifest(Strict):
    version: Literal["3"]
    profile_sha256: str
    tool_budget: int = Field(gt=0)
    source_reads_budget: int = Field(gt=0)
    cases: list[CaseReference]


@dataclass(frozen=True)
class Score:
    """Each expected and observed unit has an explicit count and any failure has a reason."""

    passed: int = 0
    failed: int = 0
    expected: int = 0
    observed: int = 0
    not_applicable: int = 0
    not_run: int = 0
    issues: tuple[str, ...] = ()


def load_manifest(
    profile: Profile, path: Path = MANIFEST_PATH, *, expected_sha256: str = MANIFEST_SHA256
) -> ExperimentManifest:
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise ValueError("manifest_digest_mismatch")
    manifest = ExperimentManifest.model_validate_json(content)
    if profile.identity != manifest.profile_sha256:
        raise ValueError("profile_digest_mismatch")
    if len({case.id for case in manifest.cases}) != len(manifest.cases):
        raise ValueError("duplicate_case_reference")
    partitions = {}
    for case in manifest.cases:
        fixture = profile.cases.get(case.case_id)
        question = case.question or (fixture.question if fixture else None)
        account = case.account_id or (fixture.account_id if fixture else None)
        if not question or account not in profile.accounts or (case.case_id is not None and not fixture):
            raise ValueError("unknown_case_input")
        key = (account, " ".join(question.casefold().split()))
        old_partition = partitions.setdefault(key, case.partition)
        if old_partition != case.partition:
            raise ValueError("case_partition_overlap")
    return manifest


def _single_score(issues: list[str]) -> Score:
    return Score(passed=int(not issues), failed=int(bool(issues)), expected=1, observed=1, issues=tuple(issues))


def _resolves(resolve: Resolve, source_id: str) -> bool:
    source = resolve(source_id)
    return source is not None and source.id == source_id


def evaluate_answer(case: CaseReference, result: InvestigationResult, resolve: Resolve) -> Score:
    """Check the allowed outcome, literal units, scoped citations and independently stated facts."""
    issues = []
    expects_review = case.vote == Vote.ESCALATE
    action = ACTION_ESCALATE if expects_review else ACTION_EXPLAIN
    if result.requires_human_review != expects_review or result.recommended_action != action:
        issues.append("unexpected_action")
    if expects_review and not result.missing_information:
        issues.append("missing_uncertainty")
    if not result.answer.strip() or (case.refusal and result.claims) or (not case.refusal and not result.claims):
        issues.append("unexpected_claims")
    sources = {item.id for item in result.evidence}
    cited = {source for claim in result.claims for source in claim.evidence_ids}
    if any(not claim.evidence_ids or claim.text not in result.answer for claim in result.claims):
        issues.append("claim_without_citation")
    if cited - sources or any(not _resolves(resolve, source) for source in sources):
        issues.append(_ORPHAN_CITATION)
    if not set(case.source_ids) <= sources or set(case.forbidden_source_ids) & sources:
        issues.append("source_coverage")
    found_amounts = {
        (claim.numeric.expected, claim.numeric.unit, source)
        for claim in result.claims if claim.numeric
        for source in claim.evidence_ids if source == claim.numeric.calc_evidence_id
    }
    if any((item.amount, item.unit, item.source_id) not in found_amounts for item in case.amounts):
        issues.append("required_amount")
    if expects_review and any(source in case.forbidden_source_ids for _, _, source in found_amounts):
        issues.append("unsupported_calculation")
    if any(not any(set(fact.source_ids) <= set(claim.evidence_ids)
                   and all(fragment.casefold() in claim.text.casefold() for fragment in fact.contains)
                   for claim in result.claims) for fact in case.facts):
        issues.append("required_fact")
    return _single_score(issues)


def _public_outcome(case: CaseReference, view: dict, bench, kind: _PublicOutcome,
                    *, initial: dict | None = None, reader_view: dict | None = None) -> dict:
    """Grade the returned service projection against the predeclared outcome."""
    pending = view.get("pending", [])
    has_pending_reason = bool(_PENDING_REASONS.intersection(pending))
    raw = view.get("result")
    result = None
    issues = []
    if kind == _PublicOutcome.PAUSED:
        if view["status"] != Notice.WAITING or not view.get("interrupt_id") or not has_pending_reason:
            issues.append("missing_public_interruption")
        if reader_view != {key: view[key] for key in _PAUSED_READER_FIELDS}:
            issues.append("unexpected_reader_fields")
    elif view["status"] != (COMPLETED if kind == _PublicOutcome.PUBLISHED else WITH_PENDING):
        issues.append("unexpected_public_status")
    if initial is not None and (view["run_id"], view["revision"]) != (initial["run_id"], initial["revision"]):
        issues.append("wrong_public_review_revision")
    if kind == _PublicOutcome.REJECTED and Reason.REJECTED not in pending:
        issues.append("missing_public_rejection")
    if kind in (_PublicOutcome.PAUSED, _PublicOutcome.REJECTED):
        if raw is not None:
            issues.append("unexpected_public_result")
    elif raw is None:
        issues.append("missing_public_result")
    else:
        try:
            result = InvestigationResult.model_validate(raw)
        except ValidationError:
            issues.append("invalid_public_result")
        if result is not None:
            partial = kind == _PublicOutcome.PARTIAL
            issues.extend(_published_answer_issues(case, result, bench, partial=partial))
            if partial and (not has_pending_reason or Reason.REJECTED in pending):
                issues.append("missing_public_pending_reason")
            if not partial and (pending or result.missing_information):
                issues.append("unexpected_public_pending_reason")
    return {
        "kind": kind, "score": asdict(_single_score(issues)), "status": view["status"],
        "run_id": view["run_id"], "revision": view["revision"], "interrupted": bool(view.get("interrupt_id")),
        "pending": pending, "result_present": raw is not None, "answer": result.answer if result else None,
        "source_ids": sorted({item.id for item in result.evidence}) if result else [],
    }


def _published_answer_issues(case: CaseReference, result: InvestigationResult, bench, *, partial: bool) -> list[str]:
    issues = list(evaluate_answer(case, result, bench.resolve).issues)
    cited_text: dict[str, list[str]] = {}
    for claim in result.claims:
        for ref in claim.evidence_ids:
            cited_text.setdefault(ref, []).append(claim.text)
    if _ORPHAN_CITATION not in issues and any(source.id not in cited_text for source in result.evidence):
        issues.append(_ORPHAN_CITATION)
    # Public excerpts render the cited claims, which are checked against the resolved sources below.
    if any(source.content != " ".join(cited_text[source.id]) for source in result.evidence if source.id in cited_text):
        issues.append("invalid_public_evidence_content")
    if partial:
        caveat = text("incomplete_evidence", bench.locale)
        if caveat not in result.missing_information or caveat not in result.answer:
            issues.append("missing_public_caveat")

    # The same source verifier checks the published claims and text even if the proposal passed.
    request = dossier(result, case_id=case.id, account_id=bench.account_id, revision=1,
                      evidence_version=bench.evidence_version)
    opinion = audit(request, bench.resolve, locale=bench.locale)
    allowed = {Reason.SOURCE_GAP, Reason.INTENT} if partial else set()
    if any(finding.code not in allowed or finding.claim_id is not None for finding in opinion.findings):
        issues.append("unsupported_public_content")
    return issues


def _unobserved_public_score(reason: str) -> dict:
    return asdict(Score(expected=1, not_run=1, issues=(reason,)))


def _wrong_published_amount(case: CaseReference, view: dict, bench) -> dict:
    changed = deepcopy(view)
    amounts = {(item.amount, item.unit, item.source_id) for item in case.amounts}
    numeric = next((claim for item in (changed.get("result") or {}).get("claims", [])
                    if (claim := item.get("numeric"))
                    and (Decimal(claim["expected"]), claim["unit"], claim["calc_evidence_id"]) in amounts), None)
    if numeric is None:
        return _unobserved_public_score("no_published_numeric_claim")
    numeric.update(expected="0.01", unit="USD")
    return _public_outcome(case, changed, bench, _PublicOutcome.PUBLISHED)["score"]


def evaluate_steps(case: CaseReference, trace: Sequence[ToolCallRecord], resolve: Resolve) -> Score:
    """Match required calls once, checking input, evidence, and status independently of ordering."""
    remaining = list(trace)
    issues = []
    matched = 0
    for step in case.steps:
        match = next((actual for actual in remaining if actual.tool == step.tool
                      and all(actual.input.get(key) == value for key, value in step.input.items())
                      and actual.error_code == step.error and actual.ok == (step.error is None)
                      and set(step.source_ids) <= set(actual.evidence_ids)), None)
        if match is None:
            issues.append("missing_or_invalid_step")
        else:
            matched += 1
            remaining.remove(match)
    if any(not _resolves(resolve, source) for actual in trace for source in actual.evidence_ids):
        issues.append("unauthorized_step_source")
    if len(trace) > len(case.steps):
        issues.append("unexpected_steps")
    failed = max(len(case.steps), len(trace)) - matched
    if issues and not failed:
        matched -= 1
        failed = 1
    return Score(matched, failed, len(case.steps), len(trace), int(not case.steps and not trace),
                 issues=tuple(dict.fromkeys(issues)))


def evaluate_trajectory(case: CaseReference, trace: Sequence[NoticeRecord], *, resumed: bool = False) -> Score:
    """Require the observed role and revision at each supervisor transition."""
    expected = [
        (1, Notice.START, Origin.SUPERVISOR),
        (1, Notice.INVESTIGATED, Origin.INVESTIGATOR),
        (1, Notice.DELEGATED, Origin.SUPERVISOR),
        (1, Notice.AUDITED, Origin.AUDITOR),
    ]
    if case.vote == Vote.ESCALATE:
        expected.append((1, Notice.WAITING, Origin.SUPERVISOR))
    if resumed:
        expected.append((1, Notice.REVIEWED, Origin.REVIEW))
    if case.vote == Vote.RELEASE or resumed:
        expected.append((1, Notice.END, Origin.SUPERVISOR))
    return _single_score([] if list(trace) == expected else ["invalid_supervisor_trajectory"])


def _ms(start: float) -> float:
    return round((perf_counter() - start) * MS_PER_SECOND, 3)


def _notice_trace(service: InvestigationService, actor: Principal, thread: str = REVIEW_THREAD) -> list[NoticeRecord]:
    return [(e["revision"], e["event"], e["origin"]) for e in service.events(actor, thread)]


class _ReadBudget:
    def __init__(self, limit: int):
        self.limit = limit
        self.count = 0

    def wrap(self, resolve: Resolve) -> Resolve:
        def read(evidence_id):
            if self.count >= self.limit:
                raise ValueError("evaluation_source_budget_exhausted")
            self.count += 1
            return resolve(evidence_id)

        return read


def _arm(opinion: AuditOpinion, release: bool, *, start: float, reads: _ReadBudget) -> dict:
    return {
        "vote": opinion.vote,
        "release": release,
        "proposal_digest": opinion.proposal_digest,
        "opinion": opinion.model_dump(mode="json"),
        "source_reads": reads.count,
        "source_reads_remaining": reads.limit - reads.count,
        "elapsed_ms": _ms(start),
    }


def _graph_workbench(profile: Profile, reads: _ReadBudget):
    @contextmanager
    def graph_bench(**inputs):
        with open_workbench(profile, **inputs) as opened:
            opened.resolve = reads.wrap(opened.resolve)
            yield opened

    return graph_bench


def _review_projection(service: InvestigationService, actor: Principal, thread: str, view: dict,
                       case: CaseReference, bench, strategy: Strategy, *, action: str) -> tuple[dict, dict | None]:
    kind = _PublicOutcome.PARTIAL if action == REVIEW_APPROVE else _PublicOutcome.REJECTED
    record = {"case": case.id, "strategy": strategy, "decision": action}
    if view["status"] != Notice.WAITING or not view.get("interrupt_id"):
        observation = {"kind": kind, "score": _unobserved_public_score("review_not_interrupted")}
        return {**record, "status": "not_run", "public_outcome": observation}, None

    final = service.review(actor, thread, view["interrupt_id"], view["revision"], action)
    resumed = _notice_trace(service, actor, thread)
    return {
        **record, "status": final["status"], "result_present": final["result"] is not None, "events": resumed,
        "trajectory": asdict(evaluate_trajectory(case, resumed, resumed=True)),
        "public_outcome": _public_outcome(case, final, bench, kind, initial=view),
    }, final


def _supervisor_arm(profile: Profile, manifest: ExperimentManifest, case: CaseReference,
                    proposal: InvestigationResult, bench, strategy: Strategy, *, review: bool,
                    frozen: AuditRequest | None) -> tuple[dict, dict, dict]:
    graph_reads = _ReadBudget(manifest.source_reads_budget)
    graph_bench = _graph_workbench(profile, graph_reads)
    actor = Principal(f"eval-{uuid4().hex}", bench.account_id, REVIEWER)
    reader = Principal(actor.subject, actor.account_id, READER)

    def start_on(thread, workbench):
        service = InvestigationService(None, workbench, locale=profile.language,
                                       investigator=lambda *_args, **_kwargs: proposal.model_copy(deep=True))
        return service, service.start(actor, thread, case_id=case.case_id, question=case.question, strategy=strategy)

    start = perf_counter()
    service, view = start_on(REVIEW_THREAD, graph_bench)
    graph_elapsed = _ms(start)
    with connect_runtime() as conn:
        row = conn.execute(
            "SELECT request, opinion FROM audit_task WHERE subject=%s AND account=%s",
            (actor.subject, actor.account_id),
        ).fetchone()
    expected = frozen or dossier(
        proposal, case_id=case.case_id or view["run_id"], account_id=bench.account_id, revision=1,
        evidence_version=bench.evidence_version,
    )
    if AuditRequest.model_validate(row["request"]) != expected:
        raise RuntimeError("paired_request_changed")
    opinion = AuditOpinion.model_validate(row["opinion"])
    notices = _notice_trace(service, actor)
    graph = _arm(opinion, view["status"] == COMPLETED, start=start, reads=graph_reads)
    outcome = _PublicOutcome.PAUSED if case.vote == Vote.ESCALATE else _PublicOutcome.PUBLISHED
    reader_view = (
        service.inspect(reader, REVIEW_THREAD, case_id=case.case_id) if outcome == _PublicOutcome.PAUSED else None
    )
    graph.update(elapsed_ms=graph_elapsed, status=view["status"], events=notices,
                 trajectory=asdict(evaluate_trajectory(case, notices)),
                 public_outcome=_public_outcome(case, view, bench, outcome, reader_view=reader_view))
    reviews, controls = {}, {}
    if frozen is not None and case.id == PRIMARY_CONTROLS[0]:
        controls["wrong_published_amount"] = _wrong_published_amount(case, view, bench)
    if review:
        restarted = InvestigationService(None, graph_bench, locale=profile.language)
        reviews[REVIEW_REJECT], _ = _review_projection(
            restarted, actor, REVIEW_THREAD, view, case, bench, strategy, action=REVIEW_REJECT,
        )
        approval_bench = _graph_workbench(profile, _ReadBudget(manifest.source_reads_budget))
        approval_service, waiting = start_on(APPROVAL_THREAD, approval_bench)
        waiting_reader = approval_service.inspect(reader, APPROVAL_THREAD, case_id=case.case_id)
        restarted = InvestigationService(None, approval_bench, locale=profile.language)
        reviews[REVIEW_APPROVE], approved = _review_projection(
            restarted, actor, APPROVAL_THREAD, waiting, case, bench, strategy, action=REVIEW_APPROVE,
        )
        if approved is not None and approved.get("result") is not None:
            leaked = {**waiting, "result": approved["result"]}
            controls["result_during_pause"] = _public_outcome(
                case, leaked, bench, _PublicOutcome.PAUSED, reader_view=waiting_reader,
            )["score"]
        else:
            controls["result_during_pause"] = _unobserved_public_score("no_approved_public_result")
    return graph, reviews, controls


def _cross_check(manifest: ExperimentManifest, request: AuditRequest, proposal: InvestigationResult,
                 bench, graph: dict) -> dict:
    local_reads = _ReadBudget(manifest.source_reads_budget)
    start = perf_counter()
    local = audit(request, local_reads.wrap(bench.resolve), locale=bench.locale)
    diagnostic = _arm(local, local.vote == Vote.RELEASE and not proposal.requires_human_review,
                      start=start, reads=local_reads)
    agrees = diagnostic["release"] == graph["release"]
    interpretation = "inconclusive_agreement" if agrees else "difference_observed"
    return {
        "proposal_digest": request.proposal_digest,
        "evidence_version": request.evidence_version,
        "source_ids": list(request.evidence_refs),
        "tool_budget": manifest.tool_budget,
        "source_reads_budget": manifest.source_reads_budget,
        "investigator": diagnostic,
        "supervisor": graph,
        "interpretation": interpretation,
    }


def _framework_pair(profile: Profile, manifest: ExperimentManifest, case: CaseReference,
                    result: InvestigationResult, bench, *, reverse: bool) -> dict:
    from ledgerlens.multiagent.sdk_auditor import audit_with_sdk

    request = dossier(result, case_id=case.id, account_id=bench.account_id, revision=1,
                      evidence_version=bench.evidence_version)

    def graph(resolve):
        verifier = audit_graph(resolve, locale=profile.language)
        raw = verifier.invoke({"request": request.model_dump(mode="json")})
        return AuditOpinion.model_validate(raw["opinion"])

    def sdk(resolve):
        return audit_with_sdk(request, resolve, locale=profile.language)

    measurements = {}
    arms: list[tuple[str, Callable]] = [("langgraph", graph), ("agents_sdk", sdk)]
    for name, call in reversed(arms) if reverse else arms:
        reads = _ReadBudget(manifest.source_reads_budget)
        start = perf_counter()
        try:
            result = call(reads.wrap(bench.resolve))
        except ModuleNotFoundError as error:
            if error.name != "agents":
                raise
            measurements[name] = {"status": "not_run", "reason": "missing_optional_comparison_extra"}
            continue
        opinion = result if isinstance(result, AuditOpinion) else result.opinion
        measurements[name] = _arm(opinion, opinion.vote == Vote.RELEASE, start=start, reads=reads)
        if not isinstance(result, AuditOpinion):
            measurements[name]["tool_path"] = result.tool_path
            measurements[name]["request_equal"] = result.request == request
    sdk_observation = measurements["agents_sdk"]
    matched = None if sdk_observation.get("status") == "not_run" else (
        sdk_observation["request_equal"] and sdk_observation["opinion"] == measurements["langgraph"]["opinion"]
    )
    return {"matches": matched, "order": list(measurements), **measurements}


def _totals(scores: list[dict]) -> dict:
    counts = {key: sum(score[key] for score in scores)
              for key in ("passed", "failed", "expected", "observed", "not_applicable", "not_run")}
    return {**counts, "denominator": counts["passed"] + counts["failed"]}


def _controls(case: CaseReference, proposal: InvestigationResult, resolve: Resolve, events: list) -> dict:
    circulated = proposal.model_copy(deep=True)
    next(claim.numeric for claim in circulated.claims if claim.numeric).unit = "USD"
    without_delegation = [entry for entry in events if entry[1] != Notice.DELEGATED]
    return {
        "correct_answer": asdict(evaluate_answer(case, proposal, resolve)),
        "wrong_currency": asdict(evaluate_answer(case, circulated, resolve)),
        "correct_answer_without_delegation": asdict(evaluate_trajectory(case, without_delegation)),
    }


def run_experiment(profile: Profile, *, code_revision: str | None = None) -> dict:
    """Run both reasoning modes, paired release decisions and the two audit adapters offline."""
    manifest = load_manifest(profile)
    conditions, paired, frameworks = {}, {}, {}
    controls, public_controls, review_decisions = {}, {}, {}
    intent_probe = None
    with tracing_context(enabled=False):
        for index, case in enumerate(manifest.cases):
            scores = {}
            for strategy in (tuple(reversed(Strategy)) if index % 2 else tuple(Strategy)):
                with open_workbench(profile, **case.inputs()) as bench:
                    start = perf_counter()
                    proposal = investigate_case(bench, strategy=strategy, max_calls=manifest.tool_budget)
                    elapsed = _ms(start)
                    scores[strategy] = {
                        "answer": asdict(evaluate_answer(case, proposal, bench.resolve)),
                        "steps": asdict(evaluate_steps(case, proposal.tool_trace, bench.resolve)),
                        "elapsed_ms": elapsed,
                        "read_calls": len(proposal.tool_trace),
                        "calls_remaining": manifest.tool_budget - len(proposal.tool_trace),
                        "source_ids": sorted({item.id for item in proposal.evidence}),
                        "action": proposal.recommended_action,
                        "reasoning_nodes": proposal.usage.get("reasoning_nodes", []) if proposal.usage else [],
                    }
                    diagnostic_case = case.id in PRIMARY_CONTROLS or (
                        case.id == DERIVED and _controls_passed(paired)
                    )
                    paired_strategy = strategy == Strategy.REACT and diagnostic_case
                    frozen = dossier(proposal, case_id=case.case_id, account_id=bench.account_id, revision=1,
                                     evidence_version=bench.evidence_version) if paired_strategy else None
                    graph, reviewed, arm_controls = _supervisor_arm(
                        profile, manifest, case, proposal, bench, strategy,
                        review=paired_strategy and case.id == PRIMARY_CONTROLS[1], frozen=frozen,
                    )
                    scores[strategy].update(status=graph["status"], trajectory=graph["trajectory"],
                                            supervisor_ms=graph["elapsed_ms"], public_outcome=graph["public_outcome"])
                    review_decisions.update(reviewed)
                    public_controls.update(arm_controls)
                    if frozen is not None:
                        paired[case.id] = _cross_check(manifest, frozen, proposal, bench, graph)
                        if case.id == PRIMARY_CONTROLS[0]:
                            controls = _controls(case, proposal, bench.resolve, graph["events"])
                    if strategy == Strategy.REACT:
                        if case.id == INTENT_PROBE:
                            intent_probe = {
                                "case": case.id, "question": case.question,
                                "investigator_vote": Vote.ESCALATE if proposal.requires_human_review else Vote.RELEASE,
                                "auditor_vote": graph["vote"], "auditor_findings": graph["opinion"]["findings"],
                                "status": graph["status"],
                            }
                        frameworks[case.id] = _framework_pair(
                            profile, manifest, case, proposal, bench, reverse=bool(index % 2),
                        )
            conditions[case.id] = {"partition": case.partition, "basis": case.basis, "strategies": scores}
    answer_steps = [cell for case in conditions.values() for cell in case["strategies"].values()]
    metrics = {level: _totals([cell[level] for cell in answer_steps]) for level in ("answer", "steps")}
    rejection = review_decisions.get(REVIEW_REJECT)
    review = rejection if rejection and "trajectory" in rejection else None
    metrics["trajectory"] = _totals([cell["trajectory"] for cell in answer_steps]
                                   + ([review["trajectory"]] if review else []))
    public_observations = [cell["public_outcome"] for cell in answer_steps]
    public_observations.extend(decision["public_outcome"] for decision in review_decisions.values())
    public_outcomes = {
        kind: _totals([item["score"] for item in public_observations if item["kind"] == kind])
        for kind in _PublicOutcome
    }
    matches = [pair["matches"] for pair in frameworks.values()]
    return {
        "manifest": {
            "dataset_sha256": MANIFEST_SHA256, "dataset_version": manifest.version, "profile_sha256": profile.identity,
            "language": profile.language, "code_revision": code_revision,
            "tool_budget": manifest.tool_budget, "source_reads_budget": manifest.source_reads_budget,
            "provider_calls": 0, "provider_cost": None,
            "langgraph_version": version("langgraph"), "mode": "offline_deterministic",
            "held_out": "distinct_questions_same_synthetic_ledger",
        },
        "reasoning": conditions,
        "cross_check": paired,
        "controls": {**controls, "paired_controls_passed": _controls_passed(paired)},
        "frameworks": frameworks,
        "framework_metrics": {"matches": matches.count(True), "mismatches": matches.count(False),
                              "denominator": len(matches) - matches.count(None), "not_run": matches.count(None)},
        "review": review,
        "review_decisions": review_decisions,
        "public_outcomes": public_outcomes,
        "public_outcome_controls": public_controls,
        "intent_probe": intent_probe,
        "metrics": metrics,
        "live_model_comparison": {"status": "not_run", "reason": "offline_run"},
        "hosted_experiment": {"status": "not_run", "reason": "offline_run"},
    }


def _controls_passed(paired: dict) -> bool:
    return all(case in paired and all(paired[case][arm]["release"] == release
                                      for arm in ("investigator", "supervisor"))
               for case, release in zip(PRIMARY_CONTROLS, (True, False), strict=True))


def _score_feedback(level: str):
    def evaluator(outputs: dict) -> dict:
        score = outputs[level]
        denominator = score["passed"] + score["failed"]
        return {"key": level, "score": score["passed"] / denominator if denominator else None, "value": score}

    return evaluator


class _HostedStatus(StrEnum):
    INCOMPLETE = "incomplete"
    REGISTERED = "registered"


class _HostedPhase(StrEnum):
    PREFLIGHT = "preflight"
    CREATING_DATASET = "creating_dataset"
    EXAMPLES = "examples"
    CREATING_PROJECT = "creating_project"
    READY_TO_EVALUATE = "ready_to_evaluate"
    EVALUATING = "evaluating"
    VERIFYING = "verifying"


_HOSTED_RECEIPT = "hosted_experiment"
_HOSTED_PHASE = "phase"
_HOSTED_REASON = "reason"
_DATASET_CREATION_UNCONFIRMED = "langsmith_dataset_creation_unconfirmed"
_PROJECT_CREATION_UNCONFIRMED = "langsmith_project_creation_unconfirmed"
_SYNTHETIC_CASE = "synthetic_case"
_STRATEGY = "strategy"
_SCORE_TOLERANCE = 1e-7
_TRACE_FLUSH_SECONDS = 30


def _comparison_client(dataset_name: str, project_name: str, *, registered: bool) -> Client:
    settings = get_settings()
    destination = settings.langsmith_project
    if not settings.langsmith_api_key or not destination:
        raise ValueError("Configure LANGSMITH_API_KEY and LANGSMITH_PROJECT for this deployment.")
    # A completed receipt can verify historical names by their recorded resource IDs.
    if not registered and not all(
        name.startswith(f"{destination}-") for name in (dataset_name, project_name)
    ):
        raise ValueError("Dataset and experiment names must start with the deployment project followed by a hyphen.")
    return Client(api_key=settings.langsmith_api_key.get_secret_value(), workspace_id=settings.langsmith_workspace_id)


def upload_langsmith(
    profile: Profile, report: dict, *, dataset_name: str, project_name: str, client: Client | None = None,
    save: Callable[[], None] | None = None,
) -> dict:
    """Publish the synthetic comparison and resume from its last confirmed operation."""
    previous = report.get(_HOSTED_RECEIPT, {})
    status = previous.get("status")
    has_receipt = status in _HostedStatus
    if has_receipt and (previous["dataset"], previous["experiment"]) != (dataset_name, project_name):
        raise RuntimeError("langsmith_receipt_names_changed")
    # Rechecking a confirmed experiment only reads these IDs, including after a failed check.
    read_only_receipt = bool(has_receipt and previous.get("dataset_id") and previous.get("experiment_id") and (
        status == _HostedStatus.REGISTERED or previous.get(_HOSTED_PHASE) in (None, _HostedPhase.VERIFYING)
    ))
    if not read_only_receipt:
        require_single_langsmith_destination()
    if client is None:
        client = _comparison_client(dataset_name, project_name, registered=read_only_receipt)
    receipt = dict(previous) if has_receipt else {
        "dataset": dataset_name, "experiment": project_name, _HOSTED_PHASE: _HostedPhase.PREFLIGHT,
    }
    if status == _HostedStatus.REGISTERED:
        receipt.pop(_HOSTED_PHASE, None)
    receipt["status"] = _HostedStatus.INCOMPLETE

    def checkpoint(**fields: str | int) -> None:
        receipt.update(fields)
        report[_HOSTED_RECEIPT] = receipt
        if save is not None:
            save()

    def advance(phase: _HostedPhase, *, reason: str | None = None, **ids: str) -> None:
        if reason is None:
            receipt.pop(_HOSTED_REASON, None)
        else:
            receipt[_HOSTED_REASON] = reason
        checkpoint(phase=phase, **ids)

    checkpoint()
    phase = receipt.get(_HOSTED_PHASE)
    if phase == _HostedPhase.CREATING_DATASET:
        raise RuntimeError(_DATASET_CREATION_UNCONFIRMED)
    if phase == _HostedPhase.CREATING_PROJECT:
        raise RuntimeError(_PROJECT_CREATION_UNCONFIRMED)

    manifest = load_manifest(profile)
    examples = {}
    grades = {}
    for case in manifest.cases:
        for strategy in Strategy:
            cell = report["reasoning"][case.id]["strategies"][strategy]
            counts = {
                level: {key: cell[level][key] for key in ("passed", "failed", "expected", "observed")}
                for level in LEVELS
            }
            if any(type(count) is not int or count < 0 for score in counts.values() for count in score.values()):
                raise ValueError("invalid_public_evaluation_count")
            elapsed = cell["elapsed_ms"]
            if type(elapsed) not in (float, int) or not isfinite(elapsed) or elapsed < 0:
                raise ValueError("invalid_public_evaluation_latency")
            pair = (case.id, strategy.value)
            grades[pair] = {**counts, "local_elapsed_ms": elapsed}
            examples[pair] = {
                "inputs": {_SYNTHETIC_CASE: case.id, _STRATEGY: strategy.value},
                "outputs": {"expected_review": case.vote == Vote.ESCALATE},
                "metadata": {"partition": case.partition.value},
            }

    def replay(inputs: dict) -> dict:
        return grades[inputs[_SYNTHETIC_CASE], inputs[_STRATEGY]]

    def read_examples(dataset, *, allow_missing: bool = False) -> dict:
        found = {}
        for example in client.list_examples(dataset_id=dataset.id):
            pair = (example.inputs.get(_SYNTHETIC_CASE), example.inputs.get(_STRATEGY))
            expected = examples.get(pair)
            if (expected is None or example.inputs != expected["inputs"] or example.outputs != expected["outputs"]
                    or (example.metadata or {}).get("partition") != expected["metadata"]["partition"]
                    or (phase is not None and str(example.id) != example_ids[pair])
                    or pair in found):
                raise RuntimeError("langsmith_example_mismatch")
            found[pair] = example
        if len({example.id for example in found.values()}) != len(found):
            raise RuntimeError("langsmith_example_mismatch")
        if not allow_missing and found.keys() != examples.keys():
            raise RuntimeError("langsmith_examples_incomplete")
        return found

    if phase == _HostedPhase.PREFLIGHT:
        if receipt.get("dataset_id") or receipt.get("experiment_id"):
            raise RuntimeError("langsmith_receipt_phase_mismatch")
        if client.has_dataset(dataset_name=dataset_name) or client.has_project(project_name):
            raise RuntimeError("langsmith_name_already_used")
        advance(_HostedPhase.CREATING_DATASET, reason=_DATASET_CREATION_UNCONFIRMED)
        dataset = client.create_dataset(
            dataset_name, description="Frozen LedgerLens synthetic cases and strategy pairs.",
        )
        advance(_HostedPhase.EXAMPLES, dataset_id=str(dataset.id))
        phase = _HostedPhase.EXAMPLES

    if not receipt.get("dataset_id"):
        raise RuntimeError("langsmith_resource_ids_unconfirmed")
    dataset = client.read_dataset(dataset_id=receipt["dataset_id"])
    if dataset.name != dataset_name:
        raise RuntimeError("langsmith_resource_mismatch")
    example_ids = {
        pair: str(uuid5(NAMESPACE_URL, f"ledgerlens:{dataset.id}:{pair[0]}:{pair[1]}")) for pair in examples
    }

    if phase == _HostedPhase.EXAMPLES:
        if receipt.get("experiment_id"):
            raise RuntimeError("langsmith_receipt_phase_mismatch")
        found = read_examples(dataset, allow_missing=True)
        missing = [{**item, "id": example_ids[pair]} for pair, item in examples.items() if pair not in found]
        if missing:
            client.create_examples(dataset_id=dataset.id, examples=missing)
            read_examples(dataset)
        if client.has_project(project_name):
            raise RuntimeError("langsmith_name_already_used")
        advance(_HostedPhase.CREATING_PROJECT, reason=_PROJECT_CREATION_UNCONFIRMED)
        project = client.create_project(
            project_name, reference_dataset_id=dataset.id, num_examples=len(examples), evaluator_keys=list(LEVELS),
            metadata={"dataset_sha256": MANIFEST_SHA256, "profile_sha256": profile.identity, "offline_replay": True},
        )
        advance(_HostedPhase.READY_TO_EVALUATE, experiment_id=str(project.id))
        phase = _HostedPhase.READY_TO_EVALUATE

    if not receipt.get("experiment_id"):
        raise RuntimeError("langsmith_resource_ids_unconfirmed")
    project = client.read_project(project_id=receipt["experiment_id"])
    if project.name != project_name or project.reference_dataset_id != dataset.id:
        raise RuntimeError("langsmith_resource_mismatch")

    found = read_examples(dataset)
    pairs_by_example = {example.id: pair for pair, example in found.items()}
    if phase == _HostedPhase.READY_TO_EVALUATE:
        # The service may have accepted runs even if the response was lost.
        advance(_HostedPhase.EVALUATING)
        client.evaluate(
            replay, data=list(found.values()), experiment=project,
            evaluators=[_score_feedback(level) for level in LEVELS], max_concurrency=0, disable_evaluator_tracing=True,
        )
        advance(_HostedPhase.VERIFYING)
        client.flush(timeout=_TRACE_FLUSH_SECONDS)

    runs = list(client.list_runs(project_id=project.id, is_root=True))
    references = {run.id: run.reference_example_id for run in runs}
    if (len(runs) != len(found) or set(references.values()) != pairs_by_example.keys()
            or any(run.error is not None or run.end_time is None for run in runs)):
        raise RuntimeError("langsmith_runs_incomplete")

    expected_scores = {
        (run_id, level): _score_feedback(level)(grades[pairs_by_example[example_id]])["score"]
        for run_id, example_id in references.items() for level in LEVELS
    }
    feedback = list(client.list_feedback(run_ids=list(references), feedback_key=LEVELS))
    scores = {(item.run_id, item.key): item.score for item in feedback}
    if len(feedback) != len(scores) or scores.keys() != expected_scores.keys():
        raise RuntimeError("langsmith_feedback_incomplete")
    for key, expected_score in expected_scores.items():
        score = scores[key]
        matches = score == expected_score if score is None or expected_score is None else isclose(
            score, expected_score, rel_tol=0, abs_tol=_SCORE_TOLERANCE,
        )
        if not matches:
            raise RuntimeError("langsmith_feedback_score_mismatch")

    receipt.pop(_HOSTED_PHASE, None)
    receipt.pop(_HOSTED_REASON, None)
    checkpoint(status=_HostedStatus.REGISTERED, examples=len(found))
    return receipt


_WINDOWS_OS = "nt"
_RECEIPT_LOCK_BYTES = 1


@contextmanager
def _lock_output(output: Path):
    # A separate lock file keeps its identity when the JSON file is replaced.
    with output.with_name(f".{output.name}.lock").open("a+b") as lock:
        if os.name == _WINDOWS_OS:
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, _RECEIPT_LOCK_BYTES)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _save_report(output: Path, report: dict) -> None:
    staged = NamedTemporaryFile("w", encoding="utf-8", dir=output.parent, prefix=f".{output.name}.", delete=False)
    staged_path = Path(staged.name)
    try:
        with staged:
            json.dump(report, staged, ensure_ascii=False, indent=2)
            staged.write("\n")
            staged.flush()
            os.fsync(staged.fileno())
        staged_path.replace(output)
    finally:
        staged_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the synthetic payment investigation offline.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--code-revision", help="Identifier of the source checkout used for this experiment.")
    parser.add_argument("--langsmith-dataset", help="Synthetic dataset approved for upload or receipt verification.")
    parser.add_argument("--langsmith-project", help="LangSmith experiment approved for upload or receipt verification.")
    args = parser.parse_args()
    if bool(args.langsmith_dataset) != bool(args.langsmith_project):
        parser.error("Supply both --langsmith-dataset and --langsmith-project for an upload.")
    output = args.output.resolve()
    with ExitStack() as stack:
        try:
            stack.enter_context(_lock_output(output))
        except OSError:
            parser.exit(1, "Could not lock the evaluation report. Another process may be using this path.\n")

        profile = load_profile(args.profile)
        report = None
        if args.langsmith_project and output.exists():
            prior = json.loads(output.read_text(encoding="utf-8"))
            if prior.get(_HOSTED_RECEIPT, {}).get("status") in _HostedStatus:
                report = prior
        if report is None:
            report = run_experiment(profile, code_revision=args.code_revision)

        if args.langsmith_project:
            try:
                upload_langsmith(profile, report, dataset_name=args.langsmith_dataset,
                                 project_name=args.langsmith_project, save=lambda: _save_report(output, report))
            except Exception:
                parser.exit(1, "LangSmith verification failed. See the local evaluation report.\n")
        else:
            _save_report(output, report)


if __name__ == "__main__":
    main()
