#!/usr/bin/env python3
"""Measures what the routes of the deployment cost against one model for the whole run, with several runs per case.

Why it exists: the router of ADR-078 chooses the model of each slot of a run by the task the slot does, and the
repository has to say what that choice costs. The first measurement (2026-11-25) ran two arms once per case and
priced one of the two models at an unknown price. ADR-110 asks for a second measurement, because the price of the
capable model was verified on 2026-12-08 and made the route of ADR-109 cost 3.4 times the model alone for the same
accuracy. This script runs three arms over the same cohort of cases and the same ledger, several runs per case:

- `one_model`: the light model in the four slots;
- `cascade_v1`: the route of ADR-109, the SQL and the answer on the capable model;
- `cascade_sql`: the route of ADR-110, only the SQL on the capable model.

For each arm it writes the accuracy, the correct cases, the cost per correct case, the total money and the p95 of the
latency, each one as the mean, the minimum and the maximum across the runs, with the runs and the cases behind it.
The money is the tokens of the trace times the verified prices of the registry, and the prices are in the report.

The measurement spends money and a network, so it asks first. Before it calls any model it prints the estimated cost
in dollars, and it spends nothing unless `--yes` is on the command line. It refuses offline, and it says why, because
a comparison over scripted answers measures the plumbing and not the routing.

The script writes two files and nothing else: `routing_comparison_3arms.json`, the numbers with their denominators,
and `routing_comparison_3arms.md`, the same numbers as prose. A run limited with `--cases` writes files with
`_smoke` in the name, so a cheap run is never mistaken for the measurement. The published comparison of 2026-11-25
(`routing_comparison.json`) is evidence of its day and is never rewritten.

Usage:

```bash
# the estimate only, nothing is spent
LEDGERLENS_OFFLINE=0 LEDGERLENS_MODEL=gpt-4.1-mini LEDGERLENS_MODEL_CASCADE="gpt-4.1-mini,gpt-4.1" \
  uv run python scripts/measure_routing.py --runs 3

# the smoke run over the first two cases, then the full measurement (OPENAI_API_KEY comes from the environment)
... uv run python scripts/measure_routing.py --runs 1 --cases 2 --yes
... uv run python scripts/measure_routing.py --runs 3 --yes
```

Exit code 0 when the comparison was measured and written, 1 when it could not be or when the spending was not
confirmed.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ledgerlens.byok.registry import ProviderRegistry  # noqa: E402  (the path is set up before the import)
from ledgerlens.config import get_settings, model_cascade  # noqa: E402
from ledgerlens.eval.dataset import CASES_PATH, load_cases  # noqa: E402
from ledgerlens.eval.routing_comparison import (  # noqa: E402
    build_multi_report,
    build_world,
    estimate_cost,
    reference_tokens_of,
    render_markdown,
    run_arm_runs,
    three_arms_of,
)

__all__ = ["DEFAULT_OUT", "DEFAULT_RUNS", "main", "measure"]

# Where the numbers of the comparison go. The files are the evidence of the measurement, and they are read by
# the page of the routing.
DEFAULT_OUT = ROOT / "data" / "eval"

# The number of runs of every case when the command line says nothing. One run cannot tell the route from the day of
# the provider, and three is the smallest number that gives a minimum and a maximum that are not the whole sample.
DEFAULT_RUNS = 3

# The published comparison whose tokens the estimate prices. It is read and never written.
REFERENCE_PATH = DEFAULT_OUT / "routing_comparison.json"

# The note that travels with the numbers. It says what was measured and what the numbers are not.
NOTE = (
    "Real runs of the three arms over the same cohort of cases, over the same ledger, with the deterministic judge "
    "of the repository, several runs per case. The mean, the minimum and the maximum are across the runs, and every "
    "number carries the runs and the cases behind it: they are a trend and not a statistical significance. The "
    "money is the tokens of the trace at the verified prices of the registry, with the cached input at the full "
    "input price, so it can only overestimate. The judge of the arms is the deterministic one with the stub of the "
    "NLI of the repository, and the client of the exchange runs on the fixtures of the repository: the absolute "
    "numbers are not the numbers of the published online report, and the three arms are the ones that are "
    "comparable with each other."
)
_CENTS_PLACES = Decimal("0.01")
SMOKE_NOTE = " This is a smoke run over {cases} of the cases: it checks the plumbing and it is not the measurement."


def measure(
    out_dir: Path,
    *,
    runs: int = DEFAULT_RUNS,
    case_limit: int | None = None,
    confirmed: bool = False,
    cases_path: Path = CASES_PATH,
    reference_path: Path = REFERENCE_PATH,
    registry: ProviderRegistry | None = None,
) -> tuple[Path, Path]:
    """Runs the three arms `runs` times over the cohort and writes the two files of the measurement.

    Why the estimate comes before the first model is built: the arms build their models when they run, so a refusal
    before the loop is a refusal before any call. Why the refusal is an error and not a prompt: the script runs in
    a terminal and in a pipeline, and a question nobody answers is a script that waits or spends.
    """
    settings = get_settings()
    if settings.offline:
        raise RuntimeError(
            "the comparison calls a real model, so it cannot run offline: set LEDGERLENS_OFFLINE=0 and a key"
        )
    cascade = model_cascade(settings)
    if not cascade:
        raise RuntimeError("the deployment declares no model: set LEDGERLENS_MODEL and LEDGERLENS_MODEL_CASCADE")
    one_model = settings.model or cascade[0]
    arms = three_arms_of(cascade, one_model=one_model)
    cases = load_cases(cases_path)
    cohort = cases[:case_limit] if case_limit else cases
    registry = registry or ProviderRegistry()

    if not reference_path.is_file():
        raise RuntimeError(f"no reference tokens at {reference_path}, so the cost cannot be estimated")
    reference = reference_tokens_of(json.loads(reference_path.read_text(encoding="utf-8")))
    estimate = estimate_cost(arms, cases=len(cohort), runs=runs, reference=reference, registry=registry)
    by_arm = ", ".join(f"{name} {money.quantize(_CENTS_PLACES)}" for name, money in estimate.per_arm.items())
    print(
        f"estimated cost: USD {estimate.total.quantize(_CENTS_PLACES)} for {len(arms)} arms x {len(cohort)} cases "
        f"x {runs} runs ({by_arm})"
    )
    print(f"basis: {estimate.basis}")
    if not confirmed:
        raise RuntimeError(
            "nothing was called: the measurement spends the money of the key in the environment, "
            "so run it again with --yes to spend it"
        )

    with tempfile.TemporaryDirectory(prefix="ledgerlens_routing_") as work:
        world = build_world(Path(work))
        results = [run_arm_runs(arm, cohort, world, runs=runs, registry=registry) for arm in arms]
        note = NOTE + (SMOKE_NOTE.format(cases=f"{len(cohort)} of {len(cases)}") if case_limit else "")
        report = build_multi_report(
            results,
            cohort=cohort,
            world=world,
            cases_path=cases_path,
            note=note,
            limited_to=case_limit or None,
            registry=registry,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    stem = "routing_comparison_3arms" + ("_smoke" if case_limit else "")
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


def _positive(text: str) -> int:
    """A whole number of one or more, because zero runs or zero cases would write a report with no measurement."""
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    """Runs the measurement and returns the exit code of the answer."""
    parser = argparse.ArgumentParser(description="Measures three routes over the same cases, several runs per case.")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="folder the numbers of the comparison go to")
    parser.add_argument("--runs", type=_positive, default=DEFAULT_RUNS, help="runs of every case (default 3)")
    parser.add_argument("--cases", type=_positive, default=None, help="limit the cohort to the first N cases")
    parser.add_argument(
        "--yes", action="store_true", help="spend the money of the estimate; nothing is called without it"
    )
    args = parser.parse_args(argv)

    try:
        json_path, md_path = measure(Path(args.out), runs=args.runs, case_limit=args.cases, confirmed=args.yes)
    except RuntimeError as exc:
        print(f"measure_routing: {exc}", file=sys.stderr)
        return 1
    print(f"the comparison is in {json_path}")
    print(f"the prose of the comparison is in {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
