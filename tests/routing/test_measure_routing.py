"""The measurement of the routes: three arms, several runs per case, and the money of the registry (ADR-110).

What they guarantee, and why: (a) the three arms are the ones ADR-110 names, and the arm of ADR-109 is written
down slot by slot instead of read from the router, because the router now routes the new split and an arm read
from it would measure the new route twice; (b) the numbers of the runs are aggregated into a mean, a minimum and a
maximum, each with the runs and the cases behind it, and a run whose money is unknown never enters the money of
the arm as a zero; (c) the money is computed from the tokens of the trace with the verified prices of the
registry, and the estimate printed before the spending uses the same prices; (d) the script refuses to spend
without `--yes`, and it prints the estimate before it calls anything; (e) the runs of one case do not share the
memory of the case, because a run that recalls the answer of the run before measures the memory and not the route.

Everything here runs offline, with no key and with no network: the models are scripted and report their own usage.
"""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from ledgerlens.byok.registry import ALLOWLIST, Pricing, ProviderRegistry
from ledgerlens.config import Settings
from ledgerlens.eval.dataset import EvalCase, build_sample_ledger, load_cases
from ledgerlens.eval.routing_comparison import (
    ARM_CASCADE_SQL,
    ARM_CASCADE_V1,
    ARM_ONE_MODEL,
    Arm,
    ArmResult,
    ArmRuns,
    CaseOutcome,
    _money_of,
    build_multi_report,
    build_world,
    estimate_cost,
    render_markdown,
    run_arm,
    run_arm_runs,
    three_arms_of,
)
from ledgerlens.offline import ScriptedChatModel

ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = ROOT / "data" / "eval" / "eval_cases.jsonl"
CASCADE = ("openai:gpt-4.1-mini", "openai:gpt-4.1")
MINI = "openai:gpt-4.1-mini"
FULL = "openai:gpt-4.1"
# The tokens one scripted call reports, and what they cost at the verified prices of the registry:
# mini: 1000 * 0.40 / 1e6 + 100 * 1.60 / 1e6 = 0.00056 and gpt-4.1: 1000 * 2.00 / 1e6 + 100 * 8.00 / 1e6 = 0.0028.
CALL_INPUT, CALL_OUTPUT = 1000, 100
MINI_CALL_USD = Decimal("0.00056")
FULL_CALL_USD = Decimal("0.0028")


class UsageModel(ScriptedChatModel):
    """A scripted model that says which model it is, so the trace names it and the registry can price it."""

    model_name: str = ""


def _usage_models(arm: Arm) -> dict[str, Any]:
    """One scripted model per slot of the arm, each one reporting the usage of every call it answers."""
    reply = AIMessage(
        content="No answer.",
        usage_metadata={
            "input_tokens": CALL_INPUT,
            "output_tokens": CALL_OUTPUT,
            "total_tokens": CALL_INPUT + CALL_OUTPUT,
        },
    )
    return {
        slot: UsageModel(script=[reply] * 8, model_name=model.split(":", 1)[-1]) for slot, model in arm.models.items()
    }


@pytest.fixture(scope="module")
def cases() -> list[EvalCase]:
    """The first cases of the evaluation, the ones the published comparison measured."""
    return load_cases(CASES_PATH)[:2]


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory):
    """The ledger of the comparison, built once."""
    root = tmp_path_factory.mktemp("measure")
    return build_world(root, db_path=build_sample_ledger(root / "ledger.db"))


def _outcome(
    case_id: str,
    *,
    correctness: float,
    input_tokens: int,
    output_tokens: int = 0,
    latency_ms: int = 1000,
) -> CaseOutcome:
    """An outcome whose money comes out of the registry, the way the run computes it, and not from the test."""
    calls = {"gpt-4.1-mini": 1}
    usd, reason, unpriced = _money_of(
        ProviderRegistry(), calls, {"gpt-4.1-mini": input_tokens}, {"gpt-4.1-mini": output_tokens}
    )
    return CaseOutcome(
        case_id=case_id,
        intent="refund_discrepancy",
        correctness=correctness,
        missing_facts=(),
        calls=calls,
        input_tokens={"gpt-4.1-mini": input_tokens},
        output_tokens={"gpt-4.1-mini": output_tokens},
        latency_ms=latency_ms,
        usd=usd,
        money_reason=reason,
        unpriced_models=unpriced,
    )


def _mini_arm() -> Arm:
    slots = ("agent", "triage", "sql", "policy")
    return Arm(name=ARM_ONE_MODEL, description="mini", models={slot: MINI for slot in slots})


# --- the arms ---------------------------------------------------------------------------------------------------


def test_the_three_arms_are_one_model_the_route_of_adr_109_and_the_sql_only_route() -> None:
    """ADR-110 names three arms, and the arm of ADR-109 keeps the agent on the capable model by its own definition.

    Regression it catches: reading the cascade arm from the router, which now sends the agent to the light model,
    would make `cascade_v1` and `cascade_sql` the same route and the comparison would measure one route twice.
    """
    one, v1, sql_only = three_arms_of(CASCADE, one_model=MINI)

    assert [arm.name for arm in (one, v1, sql_only)] == [ARM_ONE_MODEL, ARM_CASCADE_V1, ARM_CASCADE_SQL]
    assert [ARM_ONE_MODEL, ARM_CASCADE_V1, ARM_CASCADE_SQL] == ["one_model", "cascade_v1", "cascade_sql"]
    assert dict(one.models) == {"agent": MINI, "triage": MINI, "sql": MINI, "policy": MINI}
    assert dict(v1.models) == {"agent": FULL, "triage": MINI, "sql": FULL, "policy": MINI}
    assert dict(sql_only.models) == {"agent": MINI, "triage": MINI, "sql": FULL, "policy": MINI}


def test_a_cascade_of_one_model_gives_three_arms_that_run_the_same_model() -> None:
    """With one model in the cascade there is nothing to route, and no arm may invent a second model."""
    arms = three_arms_of((MINI,), one_model=MINI)

    assert {model for arm in arms for model in arm.models.values()} == {MINI}


def test_every_arm_asks_the_provider_for_the_model_of_its_slots_and_is_priced_by_the_registry(
    cases: list[EvalCase], world, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The money of a case is the calls of each model at the verified price of that model.

    Why the scripted usage is the same on every call: the expected money is then the number of calls of each
    model times the price of one call, computed by hand above, and it does not come out of the code under test.
    """
    from ledgerlens.eval import routing_comparison

    monkeypatch.setattr(routing_comparison, "_models_of", _usage_models)
    one, v1, sql_only = three_arms_of(CASCADE, one_model=MINI)

    for arm, expects_capable_calls in ((one, False), (v1, True), (sql_only, False)):
        result = run_arm(arm, cases, world)
        for outcome in result.cases:
            full = outcome.calls.get("gpt-4.1", 0)
            mini = outcome.calls.get("gpt-4.1-mini", 0)
            assert (full > 0) is expects_capable_calls, arm.name
            assert mini > 0
            assert outcome.usd == MINI_CALL_USD * mini + FULL_CALL_USD * full, arm.name


# --- the runs ---------------------------------------------------------------------------------------------------


def test_the_runs_of_a_case_do_not_share_the_memory_of_the_case(
    cases: list[EvalCase], world, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every run of every arm has its own folder of memory, so a run never recalls the answer of the run before.

    Regression it catches: one folder for the case, which the second run of the case reads as a lead from the
    first run and measures the memory and not the route.
    """
    from ledgerlens.eval import routing_comparison
    from ledgerlens.memory import long_term

    roots: list[Path] = []
    original = long_term.CaseMemory

    def spy(root: Path, *args: Any, **kwargs: Any) -> Any:
        roots.append(Path(root))
        return original(root, *args, **kwargs)

    monkeypatch.setattr(long_term, "CaseMemory", spy)
    monkeypatch.setattr(routing_comparison, "_models_of", _usage_models)

    runs = run_arm_runs(_mini_arm(), cases, world, runs=3)

    assert len(runs.runs) == 3
    assert len(roots) == 3 * len(cases)
    assert len(set(roots)) == len(roots)


# --- the aggregation --------------------------------------------------------------------------------------------


def _three_runs() -> ArmRuns:
    """Three runs of two cases with known tokens, so the aggregate can be written down by hand.

    The money per case at the prices of the registry (mini 0.40 in and 1.60 out per million): run one costs 1.20
    for each case (1M in, 500k out), run two costs 0.20 (500k in), run three costs 0.40 and 0.05.
    """
    arm = _mini_arm()
    run_one = ArmResult(
        arm=arm,
        cases=(
            _outcome("EC-01", correctness=1.0, input_tokens=1_000_000, output_tokens=500_000, latency_ms=1000),
            _outcome("EC-02", correctness=0.5, input_tokens=1_000_000, output_tokens=500_000, latency_ms=3000),
        ),
    )
    run_two = ArmResult(
        arm=arm,
        cases=(
            _outcome("EC-01", correctness=1.0, input_tokens=500_000, latency_ms=2000),
            _outcome("EC-02", correctness=1.0, input_tokens=500_000, latency_ms=4000),
        ),
    )
    run_three = ArmResult(
        arm=arm,
        cases=(
            _outcome("EC-01", correctness=0.0, input_tokens=1_000_000, latency_ms=1500),
            _outcome("EC-02", correctness=0.5, input_tokens=125_000, latency_ms=2500),
        ),
    )
    return ArmRuns(arm=arm, runs=(run_one, run_two, run_three))


def test_the_report_gives_the_mean_the_minimum_and_the_maximum_over_the_runs_with_their_denominators(
    cases: list[EvalCase], world
) -> None:
    """Accuracy, correct cases, money per correct case, total money and p95 each carry the runs and the cases.

    The run without a correct case has no money per correct case, and it stays out of that mean: the mean of the
    money per correct case is over the two runs that have one, and the report says so with `runs_known`.
    """
    report = build_multi_report([_three_runs()], cohort=cases, world=world, cases_path=CASES_PATH)
    summary = report["arms"][ARM_ONE_MODEL]["summary"]

    assert report["runs"] == 3
    assert summary["accuracy"] == {"mean": 0.6667, "min": 0.25, "max": 1.0, "runs": 3, "cases": 2}
    assert summary["correct_cases"] == {"mean": 1.0, "min": 0, "max": 2, "runs": 3, "of": 2}
    cost = summary["cost_per_correct_case_usd"]
    assert cost["per_run"] == ["2.400000", "0.200000", None]
    assert (cost["mean"], cost["min"], cost["max"]) == ("1.300000", "0.200000", "2.400000")
    assert (cost["runs_known"], cost["runs"]) == (2, 3)
    assert cost["correct_cases_per_run"] == [1, 2, 0]
    total = summary["total_usd"]
    assert total["per_run"] == ["2.400000", "0.400000", "0.450000"]
    assert (total["mean"], total["min"], total["max"], total["sum"]) == ("1.083333", "0.400000", "2.400000", "3.250000")
    assert (total["runs_known"], total["runs"]) == (3, 3)
    p95 = summary["latency_p95_ms"]
    assert p95["per_run"] == [3000, 4000, 2500]
    assert (p95["mean"], p95["min"], p95["max"], p95["runs"], p95["cases"]) == (3166.7, 2500, 4000, 3, 2)


def test_every_run_keeps_the_fields_of_the_single_run_report(cases: list[EvalCase], world) -> None:
    """Each run of the report is a report of the old shape, so a reader of the old fields still finds them."""
    report = build_multi_report([_three_runs()], cohort=cases, world=world, cases_path=CASES_PATH)
    first = report["arms"][ARM_ONE_MODEL]["runs"][0]

    assert first["run"] == 1
    assert first["accuracy"] == {"accuracy": 0.75, "cases": 2}
    assert first["correct_cases"] == {"cases": 1, "of": 2}
    assert first["cost_per_correct_case"]["usd"] == "2.400000"
    assert first["latency_p95_ms"] == {"value": 3000, "cases": 2}
    assert report["cohort"]["ids"] == [case.id for case in cases]
    assert report["judge"]["runs_per_case"] == 3


def test_a_run_whose_money_is_unknown_is_never_a_zero_in_the_money_of_the_arm(cases: list[EvalCase], world) -> None:
    """A run with an unpriced model has no money, and the arm counts the runs that have it instead of adding a zero."""
    registry = ProviderRegistry(
        tuple(
            replace(profile, pricing=Pricing("unknown", None, None, None)) if profile.model_id == "gpt-4.1" else profile
            for profile in ALLOWLIST
        )
    )
    unpriced = CaseOutcome(
        case_id="EC-01",
        intent="x",
        correctness=1.0,
        missing_facts=(),
        calls={"gpt-4.1": 1},
        input_tokens={"gpt-4.1": 1000},
        output_tokens={"gpt-4.1": 10},
        latency_ms=1000,
        usd=_money_of(registry, {"gpt-4.1": 1}, {"gpt-4.1": 1000}, {"gpt-4.1": 10})[0],
        money_reason=_money_of(registry, {"gpt-4.1": 1}, {"gpt-4.1": 1000}, {"gpt-4.1": 10})[1],
    )
    arm = _mini_arm()
    priced_run = ArmResult(arm=arm, cases=(_outcome("EC-01", correctness=1.0, input_tokens=1_000_000),))
    unknown_run = ArmResult(arm=arm, cases=(unpriced,))
    report = build_multi_report(
        [ArmRuns(arm=arm, runs=(priced_run, unknown_run))], cohort=cases[:1], world=world, cases_path=CASES_PATH
    )
    total = report["arms"][ARM_ONE_MODEL]["summary"]["total_usd"]

    assert unpriced.usd is None
    assert total["per_run"] == ["0.400000", None]
    assert (total["runs_known"], total["runs"]) == (1, 2)
    assert total["mean"] == "0.400000"
    assert "never verified" in total["unknown_reason"]


def test_the_prices_that_priced_the_money_are_published_with_the_report(cases: list[EvalCase], world) -> None:
    """The report names the price of each model of the arms and the day it was verified, so the money can be redone."""
    one, v1, _ = three_arms_of(CASCADE, one_model=MINI)
    runs = [ArmRuns(arm=arm, runs=()) for arm in (one, v1)]
    report = build_multi_report(runs, cohort=cases, world=world, cases_path=CASES_PATH, registry=ProviderRegistry())

    assert report["prices"]["openai:gpt-4.1"] == {
        "input_per_1m_usd": "2.00",
        "output_per_1m_usd": "8.00",
        "last_verified": "2026-12-08",
        "source": "provider",
    }
    assert report["prices"][MINI]["input_per_1m_usd"] == "0.40"
    assert json.loads(json.dumps(report)) == report


def test_the_prose_of_a_multi_run_report_names_every_arm_with_its_spread(cases: list[EvalCase], world) -> None:
    """The markdown tells the mean and the spread of every arm, and says that the runs are the denominator."""
    report = build_multi_report([_three_runs()], cohort=cases, world=world, cases_path=CASES_PATH)
    text = render_markdown(report)

    assert ARM_ONE_MODEL in text
    assert "3 runs" in text
    assert "min 0.200000" in text and "max 2.400000" in text
    assert "2 of 3 runs" in text


# --- the estimate and the refusal to spend ----------------------------------------------------------------------


def _reference() -> dict[str, Any]:
    """The tokens of a published measurement, by arm and model, over 10 cases."""
    return {
        "one_model": {"cases": 10, "models": {MINI: {"input": 10_000_000, "output": 5_000_000}}},
        "cascade": {
            "cases": 10,
            "models": {
                FULL: {"input": 1_000_000, "output": 500_000},
                MINI: {"input": 2_000_000, "output": 0},
            },
        },
    }


def test_the_estimate_prices_the_published_tokens_per_case_at_the_verified_prices() -> None:
    """Two cases and three runs are six case runs of each arm, priced model by model with the registry.

    By hand: one model 6M in * 0.40 + 3M out * 1.60 = 7.20. The cascade of ADR-109: gpt-4.1 600k in * 2.00 + 300k
    out * 8.00 = 3.60 and mini 1.2M in * 0.40 = 0.48. The SQL only arm has no published tokens of its own, so it is
    priced as the cascade of ADR-109, an upper bound, and the estimate says so.
    """
    arms = three_arms_of(CASCADE, one_model=MINI)
    estimate = estimate_cost(arms, cases=2, runs=3, reference=_reference(), registry=ProviderRegistry())

    assert estimate.per_arm == {
        ARM_ONE_MODEL: Decimal("7.20"),
        ARM_CASCADE_V1: Decimal("4.08"),
        ARM_CASCADE_SQL: Decimal("4.08"),
    }
    assert estimate.total == Decimal("15.36")
    assert "upper bound" in estimate.basis


def test_the_estimate_refuses_a_model_whose_price_nobody_verified() -> None:
    """An estimate that skipped the unpriced model would be a cost of zero, and the script refuses it."""
    registry = ProviderRegistry(
        tuple(
            replace(profile, pricing=Pricing("unknown", None, None, None)) if profile.model_id == "gpt-4.1" else profile
            for profile in ALLOWLIST
        )
    )
    with pytest.raises(RuntimeError, match="never verified"):
        estimate_cost(
            three_arms_of(CASCADE, one_model=MINI), cases=2, runs=3, reference=_reference(), registry=registry
        )


def test_the_estimate_refuses_when_the_reference_has_no_tokens_for_an_arm() -> None:
    """No published tokens means no honest estimate, and the script says what is missing."""
    with pytest.raises(RuntimeError, match="no reference"):
        estimate_cost(
            three_arms_of(CASCADE, one_model=MINI),
            cases=2,
            runs=3,
            reference={"one_model": _reference()["one_model"]},
            registry=ProviderRegistry(),
        )


@pytest.fixture
def online(monkeypatch: pytest.MonkeyPatch):
    """The script with an online configuration that declares the cascade, and no model it could call."""
    from scripts import measure_routing

    monkeypatch.setattr(
        measure_routing,
        "get_settings",
        lambda: Settings(offline=False, model="gpt-4.1-mini", model_cascade=("gpt-4.1-mini", "gpt-4.1")),
    )
    return measure_routing


def test_the_script_prints_the_estimate_and_refuses_to_spend_without_yes(
    online, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without `--yes` the script prints the estimated dollars, calls no model and writes nothing.

    Regression it catches: a default that spends. The check that no model was built is the check that nothing was
    called, because the arms build their models only when they run.
    """
    from ledgerlens.eval import routing_comparison

    def refuse(arm: Arm) -> dict[str, Any]:
        raise AssertionError("a model was built before the spending was confirmed")

    monkeypatch.setattr(routing_comparison, "_models_of", refuse)

    out = tmp_path / "out"
    code = online.main(["--out", str(out), "--cases", "2", "--runs", "2"])
    captured = capsys.readouterr()

    assert code != 0
    assert "estimated cost: USD" in captured.out
    # The line says what it prices, so the sum can be checked by eye.
    assert "3 arms x 2 cases x 2 runs" in captured.out
    assert "--yes" in captured.err
    assert not out.exists()


def test_the_default_is_three_runs_and_no_spending(online, monkeypatch: pytest.MonkeyPatch) -> None:
    """`--runs` defaults to 3 and the confirmation defaults to off."""
    seen: dict[str, Any] = {}

    def fake(out_dir: Path, **kwargs: Any) -> tuple[Path, Path]:
        seen.update(kwargs)
        return Path("a.json"), Path("a.md")

    monkeypatch.setattr(online, "measure", fake)
    assert online.main([]) == 0
    assert seen["runs"] == 3
    assert seen["confirmed"] is False
    assert seen["case_limit"] is None

    online.main(["--yes", "--runs", "5", "--cases", "4"])
    assert (seen["runs"], seen["confirmed"], seen["case_limit"]) == (5, True, 4)


@pytest.mark.parametrize("bad", ["0", "-1"])
def test_a_number_of_runs_or_cases_below_one_is_refused(online, bad: str) -> None:
    """Zero runs would write a report with no measurement in it."""
    with pytest.raises(SystemExit):
        online.main(["--runs", bad])
    with pytest.raises(SystemExit):
        online.main(["--cases", bad])


def test_a_confirmed_smoke_run_writes_the_three_arms_to_files_that_do_not_replace_the_published_ones(
    online, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--yes` with `--cases 2 --runs 2` measures every arm twice over two cases and writes a smoke report.

    The smoke files have their own names, because a cheap run over two cases must never be mistaken for the
    measurement of the cohort, and the published comparison of 2026-11-25 is never rewritten.
    """
    from ledgerlens.eval import routing_comparison

    monkeypatch.setattr(routing_comparison, "_models_of", _usage_models)

    json_path, md_path = online.measure(tmp_path, runs=2, case_limit=2, confirmed=True)
    report = json.loads(json_path.read_text(encoding="utf-8"))

    assert json_path.name == "routing_comparison_3arms_smoke.json"
    assert md_path.name == "routing_comparison_3arms_smoke.md"
    assert set(report["arms"]) == {ARM_ONE_MODEL, ARM_CASCADE_V1, ARM_CASCADE_SQL}
    assert report["runs"] == 2
    assert report["cohort"]["cases"] == 2
    assert report["cohort"]["ids"] == [case.id for case in load_cases(CASES_PATH)[:2]]
    assert report["cohort"]["limited_to"] == 2
    for arm in report["arms"].values():
        assert len(arm["runs"]) == 2
        assert arm["summary"]["total_usd"]["runs_known"] == 2
    assert "smoke" in report["note"]
    assert md_path.read_text(encoding="utf-8").startswith("# The comparison of the routes")


def test_the_full_measurement_writes_the_files_of_the_three_arms(
    online, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without `--cases` the cohort is the whole file, and the files carry the plain names of the three arms."""
    from ledgerlens.eval import routing_comparison

    monkeypatch.setattr(routing_comparison, "_models_of", _usage_models)
    one_case = tmp_path / "one_case.jsonl"
    one_case.write_text(CASES_PATH.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")

    json_path, _ = online.measure(tmp_path / "out", runs=1, confirmed=True, cases_path=one_case)

    assert json_path.name == "routing_comparison_3arms.json"
    assert "limited_to" not in json.loads(json_path.read_text(encoding="utf-8"))["cohort"]
