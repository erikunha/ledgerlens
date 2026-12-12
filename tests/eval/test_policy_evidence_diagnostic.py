"""Check the offline policy rows against the frozen report and separate trace controls."""

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from ledgerlens.observability.trace_event import TraceEvent
from ledgerlens.schemas import ToolCallRecord
from ledgerlens.tools.envelope import EVIDENCE_ID, error, ok
from scripts.report_evidence_stages import UNPARSEABLE_TOOL_RESULT

DATA = Path(__file__).resolve().parents[2] / "data" / "eval"
FEE = "policy:fees-and-pricing#chargeback-fee"
CHECKLIST = "policy:chargeback-handling#evidence-checklist"
ALTERNATIVE = "policy:chargeback-handling#evidence-nrc"
WRONG_FEE = "The fixed chargeback fee is 25.00 in the settlement currency."
RIGHT_FEE = "The fixed chargeback fee is 15.00 in the settlement currency."
PROOF = "Attach signed proof of delivery and the promised delivery time."
OMITTED_IDS = "…+2 items"


def _call(step, ids=(), *, error=None, tool="search_policies"):
    return ToolCallRecord(
        step=step, tool=tool, input={}, ok=error is None, evidence_ids=list(ids), error_code=error, duration_ms=1
    )


def _trace(*, candidate=None, delivered=None, answer=None):
    records = []
    if candidate is not None:
        envelope = ok([item for item in candidate if EVIDENCE_ID.fullmatch(item)], {})
        envelope["evidence_ids"] = candidate
        records.append(("span.ended", {"name": "search_policies", "outputs": envelope}))
    if delivered is not None:
        messages = [{"type": "tool", "content": json.dumps(ok(delivered, {}))}]
        records.append(("span.started", {"name": "model", "inputs": {"messages": messages}}))
    if answer is not None:
        records.append(("span.ended", {"name": "investigate", "outputs": {"answer": answer}}))
    return [
        TraceEvent("synthetic", seq, "2026-01-01T00:00:00Z", event, payload)
        for seq, (event, payload) in enumerate(records, 1)
    ]


def test_frozen_targets_keep_the_mixed_legacy_score_and_full_cohort():
    from scripts.policy_evidence_diagnostic import policy_report

    cases = [json.loads(line) for line in (DATA / "eval_cases.jsonl").read_text().splitlines()]
    report = json.loads((DATA / "routing_comparison_3arms.json").read_text())
    before = deepcopy(report)

    diagnostic = policy_report(cases, report)

    assert report == before
    assert diagnostic["cohort_digest"] == report["cohort"]["digest"]
    assert diagnostic["case_count"] == 31
    assert diagnostic["policy_case_count"] == 7
    assert diagnostic["target_row_count"] == diagnostic["legacy_missing_target_count"] == 63
    rows = diagnostic["rows"]
    assert diagnostic["mapping_issues"] == []
    assert {row["identity"]["case_id"] for row in rows} == {"EC-06", *(f"EC-{n}" for n in range(25, 31))}
    assert len({tuple(row["identity"].values()) for row in rows}) == len(rows) == 63
    for row in rows:
        key = row["identity"]
        assert key["cohort_digest"] == report["cohort"]["digest"]
        assert key["diagnostic_version"] == "1"
        assert set(key) == {"cohort_digest", "arm", "run_index", "case_id", "target_id", "diagnostic_version"}
        assert row["provenance"] == "historical_summary"
        assert row["legacy"]["textual_target_missing"] is True
        assert row["legacy"]["correctness"] == (0.5 if key["case_id"] == "EC-06" else 0)
        assert row["legacy"]["missing_facts"] == [row["legacy"]["expected_fact"]]
        assert row["legacy"]["reference"] == key["target_id"]
        assert row["tool"] == {"status": "unknown", "first_error_code": None}
        assert [row[stage] for stage in ("candidate", "delivered", "cited")] == ["unknown"] * 3
        assert all(value is None for value in row["assessment"].values())
        assert row["limits"]["unknown_reason"] == "summary_has_no_trace_or_adjudication"
        assert row["limits"]["review_action"] is None
        assert row["limits"]["first_observable_loss"] is None


def test_multiple_targets_are_independent_and_mapping_gaps_are_reported():
    from scripts.policy_evidence_diagnostic import policy_report

    case = {
        "id": "mixed",
        "expected_facts": [FEE.removeprefix("policy:"), CHECKLIST, "different#missing", "rejected"],
        "lines": [{"evidence": [FEE]}, {"evidence": [CHECKLIST]}, {"evidence": [ALTERNATIVE]}],
    }
    run_case = {"case": "mixed", "correctness": 0.5, "missing_facts": [CHECKLIST, "different#missing"]}
    report = {"cohort": {"digest": "matched"}, "arms": {"test": {"runs": [{"run": 3, "cases": [run_case]}]}}}

    result = policy_report([case], report)

    assert result["case_count"] == result["policy_case_count"] == result["legacy_missing_target_count"] == 1
    assert result["target_row_count"] == 2
    assert result["mapping_issues"] == [
        {"case_id": "mixed", "expected_fact": "different#missing", "reason": "missing_policy_reference"}
    ]
    one, two = result["rows"]
    assert one["identity"]["run_index"] == two["identity"]["run_index"] == 3
    assert [item["identity"]["target_id"] for item in result["rows"]] == [FEE, CHECKLIST]
    assert [item["legacy"]["textual_target_missing"] for item in result["rows"]] == [False, True]
    assert one["legacy"]["missing_facts"] == two["legacy"]["missing_facts"] == run_case["missing_facts"]

    case["expected_facts"].append(FEE)
    result = policy_report([case], report)
    assert [item["identity"]["target_id"] for item in result["rows"]] == [CHECKLIST]
    assert {issue["reason"] for issue in result["mapping_issues"]} == {
        "missing_policy_reference",
        "ambiguous_policy_target",
    }


@pytest.mark.parametrize(
    ("field", "bad_value", "field_path"),
    [
        ("lines", None, r"lines\b"),
        ("lines", {}, r"lines\b"),
        ("lines", [None], r"lines\[0\]"),
        ("expected_facts", FEE, r"expected_facts\b"),
        ("expected_facts", [None], r"expected_facts\b"),
        ("evidence", FEE, r"lines\[0\]\.evidence"),
        ("evidence", None, r"lines\[0\]\.evidence"),
        ("missing_facts", FEE, r"missing_facts\b"),
    ],
)
def test_malformed_case_fields_are_rejected_before_scoring(field, bad_value, field_path):
    from scripts.policy_evidence_diagnostic import policy_report

    line = {"evidence": [FEE]}
    case = {"id": "fee", "expected_facts": [FEE], "lines": [line]}
    record = {"case": "fee", "correctness": 0, "missing_facts": [FEE]}
    report = {"cohort": {"digest": "matched"}, "arms": {"test": {"runs": [{"run": 1, "cases": [record]}]}}}
    locations = {"lines": case, "expected_facts": case, "evidence": line, "missing_facts": record}
    locations[field][field] = bad_value

    with pytest.raises(ValueError, match=rf"case fee.*{field_path}"):
        policy_report([case], report)


def test_case_line_without_evidence_does_not_prevent_other_lines_from_mapping():
    from scripts.policy_evidence_diagnostic import policy_report

    case = {
        "id": "fee",
        "expected_facts": [FEE],
        "lines": [{"text": "A fact with no evidence."}, {"evidence": [FEE], "other": "unrelated"}],
    }
    record = {"case": "fee", "correctness": 1, "missing_facts": []}
    report = {"cohort": {"digest": "matched"}, "arms": {"test": {"runs": [{"run": 1, "cases": [record]}]}}}

    diagnostic = policy_report([case], report)

    assert diagnostic["mapping_issues"] == []
    [row] = diagnostic["rows"]
    assert row["identity"]["target_id"] == FEE


@pytest.mark.parametrize(
    ("calls", "status", "first_error", "candidate", "reason"),
    [
        (None, "unknown", None, "unknown", "candidate_not_fully_observed"),
        ([], "not_called", None, "absent", None),
        ([_call(1, tool="query_ledger")], "not_called", None, "absent", None),
        ([_call(1, error="INDEX_ERROR")], "error", "INDEX_ERROR", "absent", None),
        ([_call(1)], "ok", None, "absent", None),
        ([_call(1, [OMITTED_IDS])], "ok", None, "unknown", "candidate_not_fully_observed"),
        ([_call(1, [FEE, OMITTED_IDS])], "ok", None, "present", "delivered_not_fully_observed"),
        (
            [_call(3, [FEE]), _call(2, error="SECOND_ERROR"), _call(1, error="FIRST_ERROR")],
            "ok_after_retry",
            "FIRST_ERROR",
            "present",
            "delivered_not_fully_observed",
        ),
        (
            [_call(1, [FEE]), _call(2, error="LATE_ERROR")],
            "ok",
            "LATE_ERROR",
            "present",
            "delivered_not_fully_observed",
        ),
    ],
)
def test_policy_tool_attempts_distinguish_error_retry_and_empty_results(calls, status, first_error, candidate, reason):
    from scripts.policy_evidence_diagnostic import diagnose_policy_target

    row = diagnose_policy_target(FEE, tool_calls=calls)

    assert row["tool"] == {"status": status, "first_error_code": first_error}
    assert row["candidate"] == candidate
    assert row["limits"]["unknown_reason"] == reason
    assert row["provenance"] == "synthetic"


@pytest.mark.parametrize(
    ("retry", "status", "candidate", "unknown_reason"),
    [
        (None, "error", "unknown", "candidate_not_fully_observed"),
        ([], "ok_after_retry", "unknown", "candidate_not_fully_observed"),
        ([FEE], "ok_after_retry", "present", "delivered_not_fully_observed"),
    ],
)
def test_unreadable_policy_result_stays_unknown_unless_retry_exposes_target(retry, status, candidate, unknown_reason):
    from scripts.policy_evidence_diagnostic import diagnose_policy_target

    unreadable = TraceEvent(
        "synthetic",
        1,
        "2026-01-01T00:00:00Z",
        "span.ended",
        {"name": "search_policies", "outputs": error(UNPARSEABLE_TOOL_RESULT, "Unreadable recording.", False)},
    )
    calls = [_call(1, error=UNPARSEABLE_TOOL_RESULT)]
    events = [unreadable]
    if retry is not None:
        calls.append(_call(2, retry))
        events.extend(replace(event, seq=2) for event in _trace(candidate=retry))

    row = diagnose_policy_target(FEE, tool_calls=calls, events=events)

    assert row["tool"] == {"status": status, "first_error_code": UNPARSEABLE_TOOL_RESULT}
    assert row["candidate"] == candidate
    assert row["limits"]["unknown_reason"] == unknown_reason
    assert row["limits"]["first_observable_loss"] is None


@pytest.mark.parametrize(
    ("candidate_ids", "delivered_ids", "answer", "states", "loss", "reason"),
    [
        (
            [ALTERNATIVE, OMITTED_IDS],
            [ALTERNATIVE],
            "A different detail.",
            ("unknown", "absent", "absent"),
            None,
            "candidate_not_fully_observed",
        ),
        ([FEE, OMITTED_IDS], [], "A different detail.", ("present", "absent", "absent"), "candidate_dropped", None),
        ([FEE], [FEE], f"The fee has a fixed amount [{FEE}]…+4 chars", ("present", "present", "present"), None, None),
        (
            [FEE],
            [FEE],
            "The fee has a fixed amount…+4 chars",
            ("present", "present", "unknown"),
            None,
            "cited_not_fully_observed",
        ),
        ([FEE], [FEE], WRONG_FEE, ("present", "present", "absent"), "delivered_uncited", None),
        ([], [], WRONG_FEE, ("absent", "absent", "absent"), "missing_candidate", None),
        ([], [FEE], WRONG_FEE, ("absent", "present", "absent"), None, "conflicting_stage_observations"),
        (
            [FEE],
            [],
            f"The fee has a fixed amount [{FEE}].",
            ("present", "absent", "present"),
            None,
            "conflicting_stage_observations",
        ),
        (
            [],
            None,
            f"The fee has a fixed amount [{FEE}].",
            ("absent", "unknown", "present"),
            None,
            "conflicting_stage_observations",
        ),
    ],
)
def test_stage_losses_distinguish_known_absence_partial_and_conflicting_traces(
    candidate_ids, delivered_ids, answer, states, loss, reason
):
    from scripts.policy_evidence_diagnostic import diagnose_policy_target

    row = diagnose_policy_target(FEE, events=_trace(candidate=candidate_ids, delivered=delivered_ids, answer=answer))

    assert tuple(row[stage] for stage in ("candidate", "delivered", "cited")) == states
    assert row["limits"]["first_observable_loss"] == loss
    assert row["limits"]["unknown_reason"] == reason


def test_disagreement_between_tool_records_and_event_candidates_is_flagged():
    from scripts.policy_evidence_diagnostic import diagnose_policy_target

    row = diagnose_policy_target(FEE, tool_calls=[_call(1, [FEE])], events=_trace(candidate=[]))

    assert row["candidate"] == "unknown"
    assert row["limits"]["unknown_reason"] == "conflicting_stage_observations"


def test_trace_does_not_join_events_from_two_runs_or_accept_ambiguous_order():
    from scripts.policy_evidence_diagnostic import diagnose_policy_target

    events = _trace(candidate=[FEE], delivered=[FEE])
    with pytest.raises(ValueError, match="one run"):
        diagnose_policy_target(FEE, events=[events[0], replace(events[1], run_id="other")])
    with pytest.raises(ValueError, match="event order"):
        diagnose_policy_target(FEE, events=list(reversed(events)))


@pytest.mark.parametrize(
    ("claim", "answer", "support", "resolution", "explicit", "associated"),
    [
        (WRONG_FEE, f"{WRONG_FEE[:-1]} [{FEE}].", False, False, True, True),
        (RIGHT_FEE, RIGHT_FEE, True, True, False, False),
        (RIGHT_FEE, f"{RIGHT_FEE} See the fee policy for details [{FEE}].", None, None, False, True),
        (RIGHT_FEE, f"{RIGHT_FEE}\n\nOther claims cite this policy [{FEE}].", None, None, False, False),
        (RIGHT_FEE, f"{RIGHT_FEE}\n\n[{FEE}]", None, None, False, True),
        (RIGHT_FEE, f"{RIGHT_FEE} [{FEE}]", None, None, False, True),
        (RIGHT_FEE, f"{RIGHT_FEE[:-1]} [{FEE}-different].", None, None, False, False),
        (RIGHT_FEE, f"{RIGHT_FEE}…+4 chars", None, None, None, None),
        (RIGHT_FEE, f"{RIGHT_FEE[:-1]} [{FEE}]…+4 chars", None, None, True, True),
        (RIGHT_FEE, f"{RIGHT_FEE[:-1]} [{FEE}]. {RIGHT_FEE}", None, None, None, None),
    ],
)
def test_claim_citation_and_independent_assessment_are_separate(
    claim, answer, support, resolution, explicit, associated
):
    from scripts.policy_evidence_diagnostic import IndependentPolicyJudgment, diagnose_policy_target

    judgment = (
        IndependentPolicyJudgment(factual_support=support, resolution=resolution) if support is not None else None
    )
    row = diagnose_policy_target(FEE, events=_trace(answer=answer), claim_text=claim, judgment=judgment)

    assert row["assessment"] == {
        "explicit_inline_reference": explicit,
        "parser_associated_reference": associated,
        "factual_support": support,
        "resolution": resolution,
    }
    assert answer not in json.dumps(row)


def test_alternate_passage_is_a_review_candidate_and_does_not_replace_frozen_target():
    from scripts.policy_evidence_diagnostic import IndependentPolicyJudgment, diagnose_policy_target

    events = _trace(candidate=[ALTERNATIVE], delivered=[ALTERNATIVE], answer=f"{PROOF[:-1]} [{ALTERNATIVE}].")
    pending = diagnose_policy_target(CHECKLIST, events=events, claim_text=PROOF)
    reviewed = diagnose_policy_target(
        CHECKLIST,
        events=events,
        claim_text=PROOF,
        judgment=IndependentPolicyJudgment(factual_support=True, resolution=True, review_action="accepted_alternate"),
    )

    assert pending["target_id"] == reviewed["target_id"] == CHECKLIST
    assert pending["assessment"]["factual_support"] is None
    assert pending["limits"]["review_candidate"] == "review_alternate_passage"
    assert pending["limits"]["review_action"] is None
    assert pending["limits"]["alternate_references"] == [ALTERNATIVE]
    assert reviewed["assessment"]["factual_support"] is True
    assert reviewed["assessment"]["explicit_inline_reference"] is False
    assert reviewed["cited"] == "absent"
    assert reviewed["limits"]["review_action"] == "accepted_alternate"
