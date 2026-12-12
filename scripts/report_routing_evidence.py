"""Print evidence diagnostics for a saved routing measurement without running an investigation."""

import argparse
import hashlib
import json
from pathlib import Path

from scripts.policy_evidence_diagnostic import policy_report
from scripts.routing_measurement_diagnostic import routing_report

DATA = Path(__file__).resolve().parents[1] / "data/eval"
CASES = DATA / "eval_cases.jsonl"
MEASUREMENT = DATA / "routing_comparison_3arms.json"


def main() -> None:
    """Validate the cohort before associating policy targets with recorded attempts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--measurement", type=Path, default=MEASUREMENT)
    args = parser.parse_args()
    try:
        case_bytes = args.cases.read_bytes()
        report_bytes = args.measurement.read_bytes()
        measurement = json.loads(report_bytes)
        routing = routing_report(case_bytes, measurement)
        cases = [json.loads(line) for line in case_bytes.splitlines() if line.strip()]
        policy = policy_report(cases, measurement)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps({
        "sources": {
            "cases_sha256": hashlib.sha256(case_bytes).hexdigest(),
            "measurement_sha256": hashlib.sha256(report_bytes).hexdigest(),
        },
        "routing": routing,
        "policy": policy,
    }, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
