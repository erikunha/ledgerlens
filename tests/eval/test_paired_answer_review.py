"""Check that the published judgments still describe the complete recorded answers."""

import hashlib
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data/eval"


def test_paired_answers_match_the_source_and_published_counts():
    report = json.loads((DATA / "reports/paired-answer-review.json").read_text())
    for path, digest in report["review_policies"].items():
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == digest
    totals = Counter()
    pairs = set()
    questions = {}
    for row in report["answers"]:
        case = DATA / row["catalog"] / row["scenario"]
        trace = (case / "events.jsonl").read_bytes()
        manifest = json.loads((case / "manifest.json").read_text())
        assert hashlib.sha256(trace).hexdigest() == manifest["files"]["events.jsonl"] == row["trace_sha256"]
        events = [json.loads(line) for line in trace.splitlines()]
        assert {event["run_id"] for event in events} == {row["run_id"]}
        assert row["question"] == events[0]["payload"]["inputs"]["question"]
        answer = events[-1]["payload"]["outputs"]["answer"]
        assert answer == row["answer"]
        assert hashlib.sha256(answer.encode()).hexdigest() == row["answer_sha256"]
        units = row["units"]
        assert " ".join(answer.split()) == " ".join(" ".join(u["text"] for u in units).split())
        questions.setdefault(row["scenario"], row["question"])
        assert questions[row["scenario"]] == row["question"]
        key = row["catalog"], row["scenario"]
        assert key not in pairs
        pairs.add(key)
        for unit in units:
            totals[row["catalog"], "units"] += 1
            for axis in ("factual", "citation"):
                votes = unit[axis]
                assert set(votes) == {"reader_a", "reader_b", "final"}
                assert set(votes.values()) <= {"supported", "failed"}
                totals["agreement", axis] += votes["reader_a"] == votes["reader_b"]
                totals[row["catalog"], axis] += votes["final"] == "supported"
    assert pairs == {(arm, case) for arm in ("replay", "replay-real") for case in ("s02", "s03", "s07", "s08")}
    for group, counts in report["counts"].items():
        assert counts == {metric: totals[group, metric] for metric in counts}
    assert totals["agreement", "factual"] == 20
    assert totals["agreement", "citation"] == 19
