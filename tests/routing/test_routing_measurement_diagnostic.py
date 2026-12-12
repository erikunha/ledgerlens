"""Exercise offline routing measurements against the frozen cohort and malformed inputs."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest

from ledgerlens.eval.routing_comparison import ARM_CASCADE_SQL, ARM_CASCADE_V1, ARM_ONE_MODEL
from scripts.routing_measurement_diagnostic import routing_report

DATA = Path(__file__).resolve().parents[2] / "data" / "eval"
MINI = "openai:gpt-4.1-mini"


@pytest.fixture
def snapshot() -> tuple[bytes, dict]:
    """Read the same archived inputs as the diagnostic."""
    return (
        (DATA / "eval_cases.jsonl").read_bytes(),
        json.loads((DATA / "routing_comparison_3arms.json").read_bytes()),
    )


def test_reproduces_cost_coverage_completion_and_nearest_rank_for_all_runs(snapshot: tuple[bytes, dict]) -> None:
    cases, report = snapshot
    archived_case = report["arms"][ARM_CASCADE_SQL]["runs"][0]["cases"][0]
    for arm in report["arms"].values():
        arm["summary"] = {}
        for run in arm["runs"]:
            run["latency_p95_ms"]["value"] = -1

    diagnostic = routing_report(cases, report)
    assert json.loads(json.dumps(diagnostic, allow_nan=False)) == diagnostic
    assert diagnostic["cohort"] == {
        "digest": sha256(cases).hexdigest(),
        "independent_case_ids": 31,
        "repeats_per_case": 3,
    }
    expected = {
        ARM_ONE_MODEL: ([18, 17, 16], 0.6480, "0.007431", [11443, 11140, 13881], 12154.7),
        ARM_CASCADE_V1: ([16, 17, 16], 0.6269, "0.032073", [8635, 8242, 8397], 8424.7),
        ARM_CASCADE_SQL: ([17, 17, 17], 0.6503, "0.008101", [8835, 11277, 11747], 10619.7),
    }
    for name, (counts, coverage, unit_cost, latencies, mean_p95) in expected.items():
        arm = diagnostic["arms"][name]
        assert [run["complete_cases"] for run in arm["runs"]] == counts
        assert [run["model_span_p95_ms"] for run in arm["runs"]] == latencies
        assert [run["request_wall_p95_ms"] for run in arm["runs"]] == [None, None, None]
        assert arm["summary"]["complete_attempts"] == sum(counts)
        assert arm["summary"]["attempts"] == 93
        assert arm["summary"]["mean_factual_coverage"]["mean"] == coverage
        assert arm["summary"]["cost_per_complete_case_usd"]["mean"] == unit_cost
        assert arm["summary"]["model_span_p95_ms"] == {
            "mean": mean_p95, "min": min(latencies), "max": max(latencies),
        }
        assert arm["summary"]["request_wall_p95_ms"] == {
            "mean": None, "min": None, "max": None, "runs_known": 0,
        }
    assert archived_case["latency_ms"] == 8053
    assert diagnostic["arms"][ARM_CASCADE_SQL]["runs"][0]["cases"][0] == {
        "case": "EC-01",
        "correctness": 0.25,
        "cost_usd": "0.0066036",
        "model_span_sum_ms": 8053,
        "request_wall_time_ms": None,
    }


def test_case_pairs_keep_repeats_and_compare_both_controls(snapshot: tuple[bytes, dict]) -> None:
    cases, report = snapshot
    for arm in report["arms"].values():
        arm["runs"].reverse()
        for run in arm["runs"]:
            run["cases"].reverse()

    diagnostic = routing_report(cases, report)
    mini = diagnostic["comparisons"][ARM_ONE_MODEL]
    previous = diagnostic["comparisons"][ARM_CASCADE_V1]
    assert (mini["wins"], mini["ties"], mini["losses"], mini["complete_attempt_delta"]) == (1, 29, 1, 0)
    assert (previous["wins"], previous["ties"], previous["losses"], previous["complete_attempt_delta"]) == (
        2, 28, 1, 2,
    )
    assert mini["cases"]["EC-01"]["complete_attempt_delta"] == 1
    assert mini["cases"]["EC-03"]["complete_attempt_delta"] == -1
    assert len(mini["cases"]) == len(previous["cases"]) == 31
    assert diagnostic["limits"]["significance_estimated"] is False
    assert diagnostic["limits"]["production_change_recommended"] is False


def test_undefined_unit_cost_and_overlapping_call_times(snapshot: tuple[bytes, dict]) -> None:
    cases, report = snapshot
    runs = report["arms"][ARM_ONE_MODEL]["runs"]
    for case in runs[0]["cases"]:
        case["correctness"] = 0.5

    # Two overlapping calls run during a request observed from 0 to 120 ms.
    model_spans = [(10, 90), (30, 110)]
    for case in runs[0]["cases"]:
        case["latency_ms"] = sum(end - start for start, end in model_spans)
        case["request_wall_time_ms"] = 120

    arm = routing_report(cases, report)["arms"][ARM_ONE_MODEL]
    assert arm["runs"][0]["complete_cases"] == 0
    assert arm["runs"][0]["mean_factual_coverage"] == 0.5
    assert arm["runs"][0]["cost_per_complete_case_usd"] is None
    assert arm["runs"][0]["total_cost_usd"] == "0.129739"
    assert arm["runs"][0]["model_span_p95_ms"] == 160
    assert arm["runs"][0]["request_wall_p95_ms"] == 120
    assert arm["runs"][0]["request_wall_cases"] == 31
    assert arm["summary"]["request_wall_p95_ms"] == {"mean": 120, "min": 120, "max": 120, "runs_known": 1}
    unit_cost = arm["summary"]["cost_per_complete_case_usd"]
    assert unit_cost["per_run"] == [None, "0.007462", "0.007622"]
    assert unit_cost["runs_known"] == 2
    assert (unit_cost["mean"], unit_cost["min"], unit_cost["max"], unit_cost["sum"]) == (None, None, None, None)
    assert "no complete cases" in unit_cost["unknown_reason"]


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("digest", "cohort digest"),
        ("kind", "source report kind"),
        ("cohort_cases", "cohort case count"),
        ("cohort_ids", "duplicate report cohort case ID"),
        ("missing_arm", "routing arms"),
        ("duplicate_run", "duplicate run"),
        ("invalid_run", "run index"),
        ("missing_run", "expected run indices"),
        ("duplicate_case", "duplicate run case ID"),
        ("missing_case", "case IDs do not match"),
        ("missing_price", "missing price"),
        ("bad_rate", "invalid price"),
        ("unknown_cost", "unknown cost"),
        ("different_cost", "recorded cost disagrees"),
        ("unmatched_usage", "token usage"),
        ("wrong_arm", "arm identity"),
        ("bad_coverage", "correctness"),
        ("bad_latency", "latency_ms"),
        ("bad_wall_time", "request_wall_time_ms"),
    ],
)
def test_refuses_inconsistent_recorded_inputs(field: str, message: str, snapshot: tuple[bytes, dict]) -> None:
    cases, report = snapshot
    arm = report["arms"][ARM_ONE_MODEL]
    run = arm["runs"][0]
    record = run["cases"][0]
    match field:
        case "digest":
            report["cohort"]["digest"] = "0" * 64
        case "kind":
            report["kind"] = "future_shape"
        case "cohort_cases":
            report["cohort"]["cases"] -= 1
        case "cohort_ids":
            report["cohort"]["ids"][-1] = report["cohort"]["ids"][0]
        case "missing_arm":
            del report["arms"][ARM_CASCADE_V1]
        case "duplicate_run":
            arm["runs"][1]["run"] = run["run"]
        case "invalid_run":
            run["run"] = True
        case "missing_run":
            arm["runs"].pop()
        case "duplicate_case":
            run["cases"][-1]["case"] = record["case"]
        case "missing_case":
            run["cases"].pop()
        case "missing_price":
            report["prices"][MINI] = None
        case "bad_rate":
            report["prices"][MINI]["input_per_1m_usd"] = "NaN"
        case "unknown_cost":
            record["cost_usd"] = None
        case "different_cost":
            record["cost_usd"] = "0"
        case "unmatched_usage":
            del record["output_tokens_by_model"][MINI]
        case "wrong_arm":
            run["arm"]["name"] = ARM_CASCADE_SQL
        case "bad_coverage":
            record["correctness"] = 1.01
        case "bad_latency":
            record["latency_ms"] = -1
        case "bad_wall_time":
            record["request_wall_time_ms"] = True
    with pytest.raises(ValueError, match=message):
        routing_report(cases, report)


def test_rejects_duplicate_source_case_even_with_matching_digest(snapshot: tuple[bytes, dict]) -> None:
    cases, report = snapshot
    duplicated = cases + cases.splitlines(keepends=True)[0]
    report["cohort"]["digest"] = sha256(duplicated).hexdigest()

    with pytest.raises(ValueError, match="duplicate source case ID"):
        routing_report(duplicated, report)


def test_rejects_repeat_count_larger_than_recorded_rows_without_expanding_it(snapshot: tuple[bytes, dict]) -> None:
    cases, report = snapshot
    report["runs"] = 10**40

    with pytest.raises(ValueError, match="expected run indices"):
        routing_report(cases, report)


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ((), "source report must be an object"),
        (("cohort",), "cohort must be an object"),
        (("arms",), "routing arms must be an object"),
        (("arms", ARM_ONE_MODEL), "arm one_model must be an object"),
        (("arms", ARM_ONE_MODEL, "arm"), "arm identity for one_model must be an object"),
        (("arms", ARM_ONE_MODEL, "runs"), "runs in one_model must be a list"),
        (("arms", ARM_ONE_MODEL, "runs", 0), "run in one_model must be an object"),
    ],
)
def test_malformed_containers_have_a_validation_error(
    path: tuple[str | int, ...], message: str, snapshot: tuple[bytes, dict],
) -> None:
    cases, report = snapshot
    if path:
        parent = report
        for key in path[:-1]:
            parent = parent[key]
        parent[path[-1]] = None
    else:
        report = None

    with pytest.raises(ValueError, match=message):
        routing_report(cases, report)
