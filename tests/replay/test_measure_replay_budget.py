"""Check the public replay budget and the event count of each scenario."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "measure_replay_budget.py"
BUDGET_ADR = "docs/decisions/ADR-049-the-ledger-of-the-full-account.md"
BUDGET_BYTES = 400 * 1024
PUBLISHED = ROOT / "site" / "replay"

__all__ = [
    "test_the_measurement_exits_with_one_when_the_budget_is_tightened",
    "test_the_number_of_events_of_the_recording_is_the_number_the_manifest_declares",
    "test_the_published_set_is_inside_the_public_budget",
]


def _load_script(name: str, path: Path):
    """A script of the repository, loaded as a module so the test can drive its command line."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


measure_replay_budget = _load_script("measure_replay_budget", SCRIPT)


def test_the_published_set_is_inside_the_public_budget(
    capsys: pytest.CaptureFixture[str],
):
    """Check the budget against the published decision that sets the limit."""
    assert "400 kibibytes per scenario" in (ROOT / BUDGET_ADR).read_text(encoding="utf-8")
    assert measure_replay_budget.BUDGET_BYTES == BUDGET_BYTES

    files, scenarios, problems = measure_replay_budget.measure(PUBLISHED)

    assert problems == []
    assert files
    assert [scenario.slug for scenario in scenarios] == [
        "s01",
        "s02",
        "s03",
        "s04",
        "s07",
        "s08",
        "s09",
        "s10",
        "s11",
        "s13",
    ]
    for scenario in scenarios:
        assert 0 < scenario.compressed < measure_replay_budget.BUDGET_BYTES

    assert measure_replay_budget.main(["--site", str(PUBLISHED)]) == 0
    result = capsys.readouterr()
    assert result.err == ""
    assert f"budget: {BUDGET_BYTES} bytes (400 kibibytes) per scenario, from {BUDGET_ADR}" in result.out


def test_the_number_of_events_of_the_recording_is_the_number_the_manifest_declares():
    """Each recording holds the number of events its manifest declares, and the measurement counts them.

    Why every scenario and not only the first: the site publishes ten, and a check that only counted the events of
    the first one would let a recording of the other nine carry a number nobody verified.
    """
    _files, scenarios, problems = measure_replay_budget.measure(PUBLISHED)

    assert problems == []
    assert len(scenarios) == 10
    for scenario in scenarios:
        assert scenario.events > 0
        assert scenario.events == scenario.declared_events


def test_the_measurement_exits_with_one_when_the_budget_is_tightened(
    capsys: pytest.CaptureFixture[str],
):
    """A budget of 1000 bytes is broken by the published set, and the command says so and exits with 1."""
    assert measure_replay_budget.main(["--site", str(PUBLISHED), "--limit", "1000"]) == 1

    refusal = capsys.readouterr().err
    assert "budget" in refusal
    assert "1000" in refusal
