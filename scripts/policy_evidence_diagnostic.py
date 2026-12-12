"""Describe policy evidence without treating text scores as proof of support."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from ledgerlens.observability.trace import ANSWER_KEY
from ledgerlens.observability.trace_event import TraceEvent
from ledgerlens.schemas import ToolCallRecord
from ledgerlens.verify.claims import _BULLET, _SENTENCE_END, _citations, extract_claims
from scripts.report_evidence_stages import (
    COMPACTED_TEXT,
    EVIDENCE_IDS_KEY,
    INVESTIGATION_SPAN,
    POLICY_PREFIX,
    POLICY_TOOL,
    SPAN_ENDED,
    STAGES,
    SUCCESS_KEY,
    EvidenceStages,
    Observation,
    _aggregate,
    _envelope_ids,
    observe_stages,
)

DIAGNOSTIC_VERSION = "1"
UNKNOWN = "unknown"
PRESENT = "present"
ABSENT = "absent"
HISTORICAL_SUMMARY = "historical_summary"
SYNTHETIC = "synthetic"
CHUNK_SEPARATOR = "#"
END_PUNCTUATION = (".", "!", "?")
CANDIDATE, DELIVERED, CITED = STAGES
PRESENCE = {True: PRESENT, False: ABSENT, None: UNKNOWN}


@dataclass(frozen=True)
class IndependentPolicyJudgment:
    """An independent review of the selected claim and resolution."""

    factual_support: bool | None = None
    resolution: bool | None = None
    review_action: Literal["accepted_alternate", "rejected_alternate"] | None = None


def _text_list(value: object, case_id: str, field: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"case {case_id} {field} must be a list of strings")
    return value


def _targets(case: dict) -> tuple[list[tuple[str, str]], list[dict]]:
    case_id = case["id"]
    lines = case.get("lines")
    if not isinstance(lines, list):
        raise ValueError(f"case {case_id} lines must be a list")
    references: set[str] = set()
    for index, line in enumerate(lines):
        if not isinstance(line, dict):
            raise ValueError(f"case {case_id} lines[{index}] must be an object")
        references.update(_text_list(line.get("evidence", []), case_id, f"lines[{index}].evidence"))
    expected = [
        (fact, POLICY_PREFIX + fact.removeprefix(POLICY_PREFIX))
        for fact in _text_list(case.get("expected_facts"), case_id, "expected_facts")
    ]
    counts = Counter(target for _, target in expected)
    targets = []
    issues = []
    for fact, target in expected:
        if target in references and counts[target] == 1:
            targets.append((fact, target))
        elif target in references:
            issues.append(dict(case_id=case_id, expected_fact=fact, reason="ambiguous_policy_target"))
        elif fact.startswith(POLICY_PREFIX) or CHUNK_SEPARATOR in fact:
            issues.append(dict(case_id=case_id, expected_fact=fact, reason="missing_policy_reference"))
    return targets, issues


def _assessment(
    explicit: bool | None = None, associated: bool | None = None, judgment: IndependentPolicyJudgment | None = None
) -> dict:
    return dict(
        explicit_inline_reference=explicit,
        parser_associated_reference=associated,
        factual_support=judgment.factual_support if judgment else None,
        resolution=judgment.resolution if judgment else None,
    )


def _historical_row(digest: str, arm: str, run: int, recorded_case: dict, fact: str, target: str) -> dict:
    case_id = recorded_case["case"]
    missing = _text_list(recorded_case.get("missing_facts"), case_id, "missing_facts")
    return {
        "identity": dict(
            cohort_digest=digest,
            arm=arm,
            run_index=run,
            case_id=case_id,
            target_id=target,
            diagnostic_version=DIAGNOSTIC_VERSION,
        ),
        "provenance": HISTORICAL_SUMMARY,
        "legacy": dict(
            expected_fact=fact,
            reference=target,
            textual_target_missing=fact in missing,
            missing_facts=list(missing),
            correctness=recorded_case["correctness"],
        ),
        "tool": dict(status=UNKNOWN, first_error_code=None),
        CANDIDATE: UNKNOWN,
        DELIVERED: UNKNOWN,
        CITED: UNKNOWN,
        "assessment": _assessment(),
        "limits": dict(
            first_observable_loss=None,
            unknown_reason="summary_has_no_trace_or_adjudication",
            review_action=None,
            review_candidate=None,
            alternate_references=[],
        ),
    }


def policy_report(cases: list[dict], report: dict) -> dict:
    """Emit target rows after the caller has verified the cohort and run identities."""
    digest = report["cohort"]["digest"]
    targets, mapping_issues = {}, []
    for case in cases:
        targets[case["id"]], issues = _targets(case)
        mapping_issues.extend(issues)

    rows = [
        _historical_row(digest, arm, run["run"], recorded_case, fact, target)
        for arm, results in sorted(report["arms"].items())
        for run in results["runs"]
        for recorded_case in run["cases"]
        for fact, target in targets[recorded_case["case"]]
    ]
    return dict(
        cohort_digest=digest,
        case_count=len(cases),
        policy_case_count=sum(bool(case_targets) for case_targets in targets.values()),
        target_row_count=len(rows),
        legacy_missing_target_count=sum(row["legacy"]["textual_target_missing"] for row in rows),
        mapping_issues=mapping_issues,
        rows=rows,
    )


def _tool_outcome(calls: Sequence[ToolCallRecord] | None) -> tuple[dict, Observation | None]:
    if calls is None:
        return dict(status=UNKNOWN, first_error_code=None), None
    searches = sorted((call for call in calls if call.tool == POLICY_TOOL), key=lambda call: call.step)
    first_error = next((call for call in searches if not call.ok), None)
    successes = [call for call in searches if call.ok]
    if not searches:
        status = "not_called"
    elif not successes:
        status = "error"
    elif first_error and first_error.step < successes[-1].step:
        status = "ok_after_retry"
    else:
        status = "ok"
    # Unreadable attempts cannot establish absence, even when another attempt returns no IDs.
    candidates = (
        _aggregate(
            _envelope_ids(
                {SUCCESS_KEY: call.ok, EVIDENCE_IDS_KEY: call.evidence_ids, "error": {"code": call.error_code}}
            )
            for call in searches
        )
        if searches
        else Observation(frozenset())
    )
    return dict(status=status, first_error_code=first_error.error_code if first_error else None), candidates


def _contains(observation: Observation | None, target: str) -> bool | None:
    return observation.contains(target) if observation is not None else None


def _answer(events: Sequence[TraceEvent]) -> str | None:
    for event in reversed(events):
        if event.event_type == SPAN_ENDED and event.payload.get("name") == INVESTIGATION_SPAN:
            output = event.payload.get("outputs")
            answer = output.get(ANSWER_KEY) if isinstance(output, dict) else None
            return answer if isinstance(answer, str) else None
    return None


def _sentence_text(text: str) -> str:
    return text if text.endswith(END_PUNCTUATION) else text + END_PUNCTUATION[0]


def _citation_observations(answer: str | None, claim_text: str | None) -> tuple[Observation | None, Observation | None]:
    if answer is None or claim_text is None:
        return None, None
    complete = COMPACTED_TEXT.search(answer) is None
    visible_answer = COMPACTED_TEXT.sub("", answer)
    wanted = _sentence_text(claim_text.strip())
    # The verifier can move trailing citations into a sentence. Preserve their actual placement here.
    sentences = (
        _citations(sentence)
        for line in visible_answer.splitlines()
        for sentence in _SENTENCE_END.split(_BULLET.sub("", line).strip())
    )
    own_refs = [ids for text, ids in sentences if _sentence_text(text) == wanted]
    # Repeated wording is ambiguous because a judgment identifies a specific claim.
    if len(own_refs) != 1:
        return None, None
    parsed_refs = [claim.evidence_ids for claim in extract_claims(visible_answer, []) if claim.text == wanted]
    return (
        Observation(frozenset(own_refs[0]), complete),
        Observation(frozenset(parsed_refs[0]), complete) if len(parsed_refs) == 1 else None,
    )


def diagnose_policy_target(
    target_id: str,
    *,
    tool_calls: Sequence[ToolCallRecord] | None = None,
    events: Sequence[TraceEvent] = (),
    claim_text: str | None = None,
    judgment: IndependentPolicyJudgment | None = None,
) -> dict:
    """Inspect one synthetic run with complete tool records when available and ordered trace events."""
    if events and any(event.run_id != events[0].run_id for event in events):
        raise ValueError("synthetic trace events must describe one run")
    if any(before.seq >= after.seq for before, after in pairwise(events)):
        raise ValueError("synthetic trace events must be in event order")
    tool, call_candidates = _tool_outcome(tool_calls)
    recorded = observe_stages(events)
    from_events, from_calls = _contains(recorded.candidate, target_id), _contains(call_candidates, target_id)
    conflict = from_events is not None and from_calls is not None and from_events != from_calls
    candidate = recorded.candidate if from_events is not None else call_candidates
    if conflict:
        candidate = None
    stages = EvidenceStages(candidate, recorded.delivered, recorded.cited)
    seen = {stage: _contains(getattr(stages, stage), target_id) for stage in STAGES}
    # A later positive after an observed absence is evidence of a discontinuity.
    values = list(seen.values())
    conflict = conflict or any(value is False and True in values[index + 1 :] for index, value in enumerate(values))
    outcome = stages.outcome_for(target_id)
    if conflict:
        loss, reason = None, "conflicting_stage_observations"
    elif outcome == UNKNOWN:
        first_unknown = next(stage for stage in STAGES if seen[stage] is None)
        loss, reason = None, f"{first_unknown}_not_fully_observed"
    else:
        loss, reason = (None if outcome == CITED else outcome), None

    explicit, associated = _citation_observations(_answer(events), claim_text)
    assessment = _assessment(_contains(explicit, target_id), _contains(associated, target_id), judgment)
    alternatives = []
    if associated is not None and stages.delivered is not None:
        alternatives = sorted(
            ref for ref in associated.ids & stages.delivered.ids if ref.startswith(POLICY_PREFIX) and ref != target_id
        )
    pending = alternatives and (assessment["factual_support"] is None or assessment["resolution"] is None)
    return {
        "target_id": target_id,
        "provenance": SYNTHETIC,
        "tool": tool,
        **{stage: PRESENCE[value] for stage, value in seen.items()},
        "assessment": assessment,
        "limits": dict(
            first_observable_loss=loss,
            unknown_reason=reason,
            alternate_references=alternatives,
            review_candidate="review_alternate_passage" if pending else None,
            review_action=judgment.review_action if judgment else None,
        ),
    }
