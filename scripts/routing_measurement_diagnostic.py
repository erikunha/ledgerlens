"""Recompute routing measurements offline from their recorded case rows and prices."""

from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from math import inf
from typing import Any

from ledgerlens.byok.registry import TOKENS_PER_MILLION
from ledgerlens.eval.latency import METHOD, percentile
from ledgerlens.eval.routing_comparison import (
    ARM_CASCADE_SQL,
    ARM_CASCADE_V1,
    ARM_ONE_MODEL,
    KIND_MULTI_RUN,
    _money_text,
    _spread_of_money,
    _spread_of_numbers,
)

ARMS = (ARM_ONE_MODEL, ARM_CASCADE_V1, ARM_CASCADE_SQL)
CONTROLS = (ARM_ONE_MODEL, ARM_CASCADE_V1)
P95 = 95
COMPLETE_COVERAGE = 1
FIRST_RUN = 1
NO_COMPLETE_CASES = "at least one run had no complete cases"
SOURCE_CASE_ID = "id"
CASE_ID = "case"
RUN_ID = "run"
CORRECTNESS = "correctness"
SOURCE_LATENCY = "latency_ms"
MODEL_SPAN_SUM = "model_span_sum_ms"
WALL_TIME = "request_wall_time_ms"
RECORDED_COST = "cost_usd"
CALLS = "calls_by_model"
INPUT_TOKENS = "input_tokens_by_model"
OUTPUT_TOKENS = "output_tokens_by_model"
INPUT_PRICE = "input_per_1m_usd"
OUTPUT_PRICE = "output_per_1m_usd"


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _keyed_rows(rows: Any, key: str, label: str) -> dict[str, dict[str, Any]]:
    if not isinstance(rows, list):
        raise ValueError(f"expected a list of {label} rows")
    indexed = {}
    for row in rows:
        identity = row.get(key) if isinstance(row, dict) else None
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError(f"missing {label} ID")
        if identity in indexed:
            raise ValueError(f"duplicate {label} ID: {identity}")
        indexed[identity] = row
    return indexed


def _money(value: Any, label: str) -> Decimal:
    try:
        parsed = Decimal(value) if isinstance(value, str) else None
    except InvalidOperation as exc:
        raise ValueError(f"invalid {label}") from exc
    if parsed is None or not parsed.is_finite() or parsed < 0:
        raise ValueError(f"invalid {label}")
    return parsed


def _price(prices: dict[str, Any], model: str) -> tuple[Decimal, Decimal]:
    price = prices.get(model)
    if not isinstance(price, dict):
        raise ValueError(f"missing price for {model}")
    return (
        _money(price.get(INPUT_PRICE), f"price for {model} ({INPUT_PRICE})"),
        _money(price.get(OUTPUT_PRICE), f"price for {model} ({OUTPUT_PRICE})"),
    )


def _usage(row: dict[str, Any], field: str) -> dict[str, int]:
    values = row.get(field)
    if not isinstance(values, dict) or any(type(count) is not int or count < 0 for count in values.values()):
        raise ValueError(f"invalid token usage in {field}")
    return values


def _case_cost(row: dict[str, Any], prices: dict[str, Any]) -> Decimal:
    recorded = row.get(RECORDED_COST)
    if recorded is None or row.get("unpriced_models"):
        raise ValueError("unknown cost in recorded case")
    calls, inputs, outputs = (_usage(row, field) for field in (CALLS, INPUT_TOKENS, OUTPUT_TOKENS))
    if calls.keys() != inputs.keys() or calls.keys() != outputs.keys() or not all(calls.values()):
        raise ValueError("inconsistent token usage by model")
    if not (sum(inputs.values()) + sum(outputs.values())):
        raise ValueError("unknown cost: no recorded token usage")

    cost = Decimal(0)
    for model in calls:
        input_rate, output_rate = _price(prices, model)
        cost += (inputs[model] * input_rate + outputs[model] * output_rate) / TOKENS_PER_MILLION
    if cost != _money(recorded, "recorded cost"):
        raise ValueError("recorded cost disagrees with token usage and archived prices")
    return cost


def _duration(row: dict[str, Any], field: str, *, optional: bool = False) -> int | float | None:
    value = row.get(field)
    if value is None and optional:
        return None
    if type(value) not in (int, float) or not 0 <= value < inf:
        raise ValueError(f"invalid {field}")
    return value


def _measure_run(
    run: dict[str, Any], cohort: dict[str, Any], prices: dict[str, Any],
) -> tuple[dict[str, Any], Decimal]:
    rows = _keyed_rows(run.get("cases"), CASE_ID, "run case")
    if rows.keys() != cohort.keys():
        raise ValueError("run case IDs do not match the source cohort")
    cases = []
    total = Decimal(0)
    for identity in cohort:
        row = rows[identity]
        score = row.get(CORRECTNESS)
        if type(score) not in (int, float) or not 0 <= score <= COMPLETE_COVERAGE:
            raise ValueError(f"invalid correctness for {identity}")
        try:
            total += _case_cost(row, prices)
        except ValueError as exc:
            raise ValueError(f"{identity}: {exc}") from exc
        cases.append({
            CASE_ID: identity,
            CORRECTNESS: score,
            RECORDED_COST: row[RECORDED_COST],
            MODEL_SPAN_SUM: _duration(row, SOURCE_LATENCY),
            WALL_TIME: _duration(row, WALL_TIME, optional=True),
        })

    coverage = [row[CORRECTNESS] for row in cases]
    complete = coverage.count(COMPLETE_COVERAGE)
    wall_times = [row[WALL_TIME] for row in cases if row[WALL_TIME] is not None]
    return {
        RUN_ID: run[RUN_ID],
        "cases": cases,
        "complete_cases": complete,
        "mean_factual_coverage": sum(coverage) / len(coverage),
        "model_span_p95_ms": percentile([row[MODEL_SPAN_SUM] for row in cases], P95),
        "request_wall_cases": len(wall_times),
        "request_wall_p95_ms": percentile(wall_times, P95),
        "total_cost_usd": _money_text(total),
        "cost_per_complete_case_usd": _money_text(total / complete) if complete else None,
    }, total


def _measure_arm(
    arm_name: str,
    arm: Any,
    cohort: dict[str, Any],
    repeats: int,
    prices: dict[str, Any],
) -> dict[str, Any]:
    arm = _object(arm, f"arm {arm_name}")
    identity = _object(arm.get("arm"), f"arm identity for {arm_name}")
    if identity.get("name") != arm_name:
        raise ValueError(f"invalid arm identity for {arm_name}")
    models = identity.get("models")
    if not isinstance(models, dict) or not models or any(not isinstance(model, str) for model in models.values()):
        raise ValueError(f"missing model declarations for {arm_name}")
    for model in models.values():
        _price(prices, model)

    recorded_runs = arm.get("runs")
    if not isinstance(recorded_runs, list):
        raise ValueError(f"runs in {arm_name} must be a list")
    indexed = {}
    for run in recorded_runs:
        run = _object(run, f"run in {arm_name}")
        index = run.get(RUN_ID)
        if type(index) is not int or not FIRST_RUN <= index <= repeats:
            raise ValueError(f"invalid run index in {arm_name}: {index}")
        if index in indexed:
            raise ValueError(f"duplicate run in {arm_name}: {index}")
        if run.get("arm") != identity:
            raise ValueError(f"run arm identity disagrees with {arm_name}: {index}")
        indexed[index] = run
    if len(indexed) != repeats:
        raise ValueError(f"expected run indices {FIRST_RUN} through {repeats} in {arm_name}")

    runs, totals = zip(*(_measure_run(indexed[index], cohort, prices) for index in sorted(indexed)), strict=True)
    unit_costs = [
        Decimal(value) if (value := run["cost_per_complete_case_usd"]) is not None else None for run in runs
    ]
    unit_cost_summary = _spread_of_money(unit_costs, reason=NO_COMPLETE_CASES)
    if None in unit_costs:
        # The complete-case cost describes all runs only if every run has a denominator.
        unit_cost_summary.update(mean=None, min=None, max=None, sum=None)
    wall_times = [run["request_wall_p95_ms"] for run in runs if run["request_wall_p95_ms"] is not None]
    return {
        "runs": list(runs),
        "summary": {
            "attempts": len(cohort) * len(runs),
            "complete_attempts": sum(run["complete_cases"] for run in runs),
            "mean_factual_coverage": _spread_of_numbers([run["mean_factual_coverage"] for run in runs], digits=4),
            "total_cost_usd": _spread_of_money(totals, reason=""),
            "cost_per_complete_case_usd": unit_cost_summary,
            "model_span_p95_ms": _spread_of_numbers([run["model_span_p95_ms"] for run in runs], digits=1),
            "request_wall_p95_ms": {**_spread_of_numbers(wall_times, digits=1), "runs_known": len(wall_times)},
        },
    }


def _compare(arms: dict[str, Any], cohort: dict[str, Any]) -> dict[str, Any]:
    counts = {
        arm: Counter(
            row[CASE_ID] for run in metrics["runs"] for row in run["cases"] if row[CORRECTNESS] == COMPLETE_COVERAGE
        )
        for arm, metrics in arms.items()
    }
    sql = counts[ARM_CASCADE_SQL]
    comparisons = {}
    for name in CONTROLS:
        control = counts[name]
        rows = {
            case: {
                "sql_complete_attempts": sql[case],
                "control_complete_attempts": control[case],
                "complete_attempt_delta": sql[case] - control[case],
            }
            for case in cohort
        }
        deltas = [row["complete_attempt_delta"] for row in rows.values()]
        comparisons[name] = {
            "cases": rows,
            "wins": sum(delta > 0 for delta in deltas),
            "ties": deltas.count(0),
            "losses": sum(delta < 0 for delta in deltas),
            "complete_attempt_delta": sum(deltas),
        }
    return comparisons


def routing_report(cases_bytes: bytes, report: dict[str, Any]) -> dict[str, Any]:
    """Verify the full-cohort multi-run source and report descriptive, paired routing measurements."""
    report = _object(report, "source report")
    if report.get("kind") != KIND_MULTI_RUN:
        raise ValueError(f"unsupported source report kind: {report.get('kind')}")
    cohort = _object(report.get("cohort"), "cohort")
    digest = sha256(cases_bytes).hexdigest()
    if cohort.get("digest") != digest:
        raise ValueError("cohort digest does not match the source case bytes")
    source_rows = [json.loads(line) for line in cases_bytes.splitlines() if line.strip()]
    source = _keyed_rows(source_rows, SOURCE_CASE_ID, "source case")
    case_ids = cohort.get("ids")
    if not isinstance(case_ids, list):
        raise ValueError("missing report cohort case IDs")
    recorded = _keyed_rows([{CASE_ID: identity} for identity in case_ids], CASE_ID, "report cohort case")
    declared_count = cohort.get("cases")
    if not source or type(declared_count) is not int or declared_count != len(source):
        raise ValueError("report cohort case count does not match the source")
    if source.keys() != recorded.keys():
        raise ValueError("report cohort case IDs do not match the source")

    repeats = report.get("runs")
    if type(repeats) is not int or repeats < FIRST_RUN:
        raise ValueError("expected a positive number of repeats")
    arms = _object(report.get("arms"), "routing arms")
    if arms.keys() != set(ARMS):
        raise ValueError("expected all three routing arms")
    prices = report.get("prices")
    if not isinstance(prices, dict):
        raise ValueError("missing prices in recorded report")
    metrics = {name: _measure_arm(name, arms[name], source, repeats, prices) for name in ARMS}
    return {
        "cohort": {"digest": digest, "independent_case_ids": len(source), "repeats_per_case": repeats},
        "arms": metrics,
        "comparisons": _compare(metrics, source),
        "limits": {
            "significance_estimated": False,
            "repeats": "Repeats share case identities. Spread across runs is descriptive.",
            "coverage": "Legacy textual coverage with the NLI stub and fixture exchange rates.",
            "cost": "Estimated from archived token usage. Cached input is priced at the full input rate.",
            "latency_method": METHOD,
            "wall_time": "Historical request wall time is unavailable when an independent request timer was absent.",
            "production_change_recommended": False,
            "follow_up": (
                "Use an offline fixture with independent request timing and overlapping spans. "
                "Separately authorize real measurements and compare complete answers and factual precision "
                "on matched cases before changing models."
            ),
        },
    }
