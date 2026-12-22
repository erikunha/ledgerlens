"""Exercise the offline report command against the frozen files and a mismatched cohort."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data/eval"
CASES = DATA / "eval_cases.jsonl"
MEASUREMENT = DATA / "routing_comparison_3arms.json"
# Pin the experiment whose case-level results the regression below reproduces.
DECEMBER_SOURCES = {
    "cases_sha256": "28f16cabcbb7391112ac6a7bbe6567ec877eeba3207dd1caa3c3933761362351",
    "measurement_sha256": "5906c96de24b45c26cd51ebcd331df5e8d09261e2fd8862d959d69118e1bc07b",
}
COMMAND = [sys.executable, "-m", "scripts.report_routing_evidence"]


def test_report_identifies_both_sources_and_leaves_their_bytes_intact():
    paths = {"cases_sha256": CASES, "measurement_sha256": MEASUREMENT}
    before = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in paths.items()}
    result = subprocess.run(COMMAND, cwd=ROOT, capture_output=True, text=True, check=True)
    output = json.loads(result.stdout)
    assert output["sources"] == before == DECEMBER_SOURCES
    source = json.loads(MEASUREMENT.read_bytes())
    for arm_name, arm in source["arms"].items():
        runs = output["routing"]["arms"][arm_name]["runs"]
        assert len(runs) == len(arm["runs"])
        for original, diagnostic in zip(arm["runs"], runs, strict=True):
            assert diagnostic["run"] == original["run"]
            # Compare each archived input even when totals would hide a swapped case.
            expected = {c["case"]: (c["correctness"], c["cost_usd"], c["latency_ms"]) for c in original["cases"]}
            observed = {c["case"]: (c["correctness"], c["cost_usd"], c["model_span_sum_ms"])
                        for c in diagnostic["cases"]}
            assert observed == expected
    assert output["policy"]["cohort_digest"] == before["cases_sha256"]
    for name, path in paths.items():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before[name]


def test_mismatched_case_bytes_produce_no_partial_report(tmp_path):
    changed = tmp_path / CASES.name
    changed.write_bytes(CASES.read_bytes() + b"\n")
    result = subprocess.run([*COMMAND, "--cases", str(changed)], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert "digest" in result.stderr.lower()
    assert result.stdout == ""
