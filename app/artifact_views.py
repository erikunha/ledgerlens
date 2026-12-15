"""Display recordings from PostgreSQL alongside published investigation artifacts."""

import ast
import json
import re
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

import psycopg
import streamlit as st

from ledgerlens.replay.bundle import EVENTS_FILE, MANIFEST_FILE, BundleError
from ledgerlens.replay.postgres import StoredRecording, validated_recording

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
OPENAI_REPORT = ROOT / "data/eval/report_openai_verifier.json"
CATALOGS = {"Scripted recording": "replay", "Real-model recording": "replay-real"}
MODULES = {
    "Query guard": "ledgerlens/tools/sql_guard.py",
    "Scoped ledger copy": "ledgerlens/api/accounts.py",
    "Decimal calculator": "ledgerlens/tools/calculator.py",
    "Deterministic simulator": "ledgerlens/sim/pipeline.py",
    "Verifier": "ledgerlens/verify/checks.py",
    "Trace recorder": "ledgerlens/observability/trace.py",
}


@contextmanager
def _artifact_errors():
    try:
        yield
    except (BundleError, psycopg.Error):
        st.error("Could not load this recording from PostgreSQL. Check the connection and the published catalog.")
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        st.error("The selected artifact is missing or unreadable. Check the files in this installation.")


def _read(path):
    return json.loads(path.read_bytes())


def _download(path, label, mime="application/json"):
    st.download_button(label, path.read_bytes(), file_name=path.name, mime=mime)


CATALOG_LABELS = {slug: name for name, slug in CATALOGS.items()}
TOOL_LABELS = {
    "query_ledger": "Ledger query",
    "calculate": "Calculation",
    "get_reference_fx": "Reference exchange rate",
    "search_policies": "Payment policy",
}
VERDICT_LABELS = {
    "supported": "Supported",
    "contradicted": "Contradicted",
    "not_enough_evidence": "Insufficient evidence",
}


def _recordings(catalog):
    if catalog not in CATALOG_LABELS:
        raise ValueError("Unknown recording")
    return {row["id"]: row for row in _read(SITE / catalog / "index.json")}


def _recording(catalog, scenario, record):
    if not re.fullmatch(r"S[0-9]+", scenario) or record["bundle_path"] != scenario.lower():
        raise ValueError("Unknown recording")
    manifest, files = validated_recording(StoredRecording(record["bundle_digest"]))
    if manifest.scenario != scenario or manifest.run_id != f"{catalog}-{scenario.lower()}":
        raise BundleError("the recording does not match the selected catalog entry")
    events = [json.loads(line) for line in files[EVENTS_FILE].splitlines() if line.strip()]
    return files, events


def _tool_results(events):
    for event in events:
        payload = event["payload"]
        if payload.get("run_type") == "tool" and payload.get("outputs"):
            yield event["seq"], payload["name"], payload["outputs"]


def _formula(data):
    result = data.get("result")
    if data.get("operation") == "fx_markup_check" and isinstance(result, dict):
        st.write(
            f"Payment **{result['charge']}** · Refund **{result['refund']}**\n\n"
            f"Difference **{result['gap']}** = exchange-rate movement **{result['rate_move']}** "
            f"+ markup **{result['markup']}**."
        )
    if data.get("formula"):
        st.code(data["formula"], language=None, wrap_lines=True)


def _open_proof(catalog, scenario):
    st.session_state["proof_target"] = (catalog, scenario)
    st.session_state["go_to"] = "proof-artifacts"


def render_replay():
    """Show the recorded answer, its calculation and links to the same recording's proof."""
    st.title("Recordings")
    target = st.session_state.pop("replay_target", None)
    if target and target[0] in CATALOG_LABELS:
        st.session_state["recording_kind"] = CATALOG_LABELS[target[0]]
        st.session_state["recording_scenario"] = target[1]
    elif "last_recording" in st.session_state:
        last_catalog, last_scenario = st.session_state["last_recording"]
        st.session_state.setdefault("recording_kind", CATALOG_LABELS[last_catalog])
        st.session_state.setdefault("recording_scenario", last_scenario)
    left, right = st.columns(2)
    catalog = CATALOGS[left.radio("Recording", CATALOGS.keys(), horizontal=True, key="recording_kind")]
    with _artifact_errors():
        records = _recordings(catalog)
        scenario = right.selectbox("Scenario", records.keys(), key="recording_scenario")
        st.session_state["last_recording"] = (catalog, scenario)
        record = records[scenario]
        files, events = _recording(catalog, scenario, record)
        bundle = SITE / catalog / record["bundle_path"]
        result = events[-1]["payload"].get("outputs") or {}
        st.subheader(record["question"])
        st.write(result.get("answer") or "This recording has no final answer.")
        if result.get("summary"):
            st.caption(result["summary"])

        tools = list(_tool_results(events))
        for seq, name, output in tools:
            if name == "calculate" and output.get("ok"):
                st.subheader("Recorded calculation")
                _formula(output["data"])
                st.caption(f"Event {seq} · {', '.join(output.get('evidence_ids', []))}")

        st.button(
            "Open proof for this recording",
            on_click=_open_proof,
            args=(catalog, scenario),
            key="open_recording_proof",
            type="primary",
        )
        st.subheader("Supporting records")
        for seq, name, output in tools:
            with st.expander(f"{TOOL_LABELS.get(name, name)} · event {seq}", expanded=True):
                st.json(output, expanded=True)
        with st.expander("Ledger reads", expanded=True):
            st.json(_read(bundle / "ledger.json"), expanded=True)
        with st.expander("Recording provenance", expanded=True):
            st.json(_read(bundle / "provenance.json"), expanded=True)
            st.json(json.loads(files[MANIFEST_FILE]))
            st.download_button(
                "Download recording manifest", files[MANIFEST_FILE], file_name=MANIFEST_FILE, mime="application/json"
            )
        with st.expander("Event timeline", expanded=True):
            by_sequence = {event["seq"]: event for event in events}

            def event_label(sequence):
                event = by_sequence[sequence]
                return f"{sequence}. {event['payload'].get('name', '')} · {event['event_type']}"

            trace_key = f"{catalog}-{scenario}"
            history = st.session_state.setdefault("recording_events", {})
            first_event = next(iter(by_sequence))
            if target:
                st.session_state[trace_key] = first_event
            else:
                st.session_state.setdefault(trace_key, history.get(trace_key, first_event))
            selected = st.selectbox("Trace event", by_sequence.keys(), format_func=event_label, key=trace_key)
            history[trace_key] = selected
            st.json(by_sequence[selected])
            st.download_button(
                "Download recorded events", files[EVENTS_FILE], file_name=EVENTS_FILE, mime="application/x-ndjson"
            )


def render_evaluation(*, embedded=False):
    """Compare published measurements while keeping their denominators and purposes visible."""
    if not embedded:
        st.title("Evaluation")
    with _artifact_errors():
        path = SITE / "eval" / "index.json"
        report = _read(path)
        tuning, heldout = report["evaluation"], report["verification"]
        left, right = st.columns(2)
        left.metric("Agent correctness · tuning set", tuning["correctness_mean"])
        left.caption(f"{tuning['denominator']} cases · {tuning['repeats']} repeats")
        candidate = _read(OPENAI_REPORT)
        right.metric("OpenAI verifier accuracy · held-out set", f"{candidate['correct']} / {candidate['total']}")
        right.caption(f"DeBERTa baseline: {heldout['correct']}/{heldout['denominator']} on the same cases.")
        with st.expander("How to interpret the scores", expanded=True):
            st.write(tuning["restriction"].capitalize() + ".")
            st.write(heldout["restriction"].capitalize() + ".")
        corpus = ROOT / "data/eval/verification_heldout.jsonl"
        cases = {case["id"]: case for case in map(json.loads, corpus.read_text().splitlines())}
        mismatches = [
            (cases[row["id"]], row["prediction"])
            for row in candidate["predictions"]
            if cases[row["id"]]["label"] != row["prediction"]
        ]
        st.subheader("OpenAI verifier errors")
        st.table(
            [
                {"Case": case["id"], "Claim": case["claim"], "Expected": case["label"], "Predicted": prediction}
                for case, prediction in mismatches
            ]
        )
        matrix = report["confusion_matrix"]
        _download(OPENAI_REPORT, "Download OpenAI verifier predictions")
        st.subheader("DeBERTa baseline confusion matrix")
        st.caption("Each row groups the reader’s labels. The remaining columns count the verifier’s decisions.")
        # Compact headers keep every decision visible on narrow screens.
        short = {"supported": "Yes", "contradicted": "No", "not_enough_evidence": "Unsure"}
        labels = matrix["labels"]
        st.table(
            [
                {"Reader": short[label], **{short[col]: matrix["counts"][label][col] for col in labels}}
                for label in labels
            ]
        )
        st.caption("Yes = supported · No = contradicted · Unsure = insufficient evidence")
        failures = {f"{row['set_name']} · {row['id']}": row for row in report["failed_cases"]}
        if failures:
            st.subheader("Other evaluation failures")
            st.caption("These examples come from the verification_live and eval_cases datasets.")
            chosen = st.selectbox("Inspect a failed case", failures.keys())
            case = failures[chosen]
            st.write(case["claim"])
            st.caption(f"Expected: {case['expected']} · Recorded: {case['got']}")
            with st.expander("Evidence for this case", expanded=True):
                st.text(case["evidence"])
        _download(path, "Download evaluation report")


def render_proof(*, embedded=False):
    """Show a selected recording's verdicts and evidence with its original receipt."""
    if not embedded:
        st.title("Proof artifacts")
    with _artifact_errors():
        proofs = _read(SITE / "proof" / "index.json")["artifacts"]
        entries = {(row["catalog"], row["scenario_id"]): row for row in proofs}
        target = st.session_state.pop("proof_target", None)
        if target in entries:
            st.session_state["proof_recording"] = target
        selected = st.selectbox(
            "Investigation",
            entries.keys(),
            key="proof_recording",
            format_func=lambda key: f"{key[1]} · {CATALOG_LABELS[key[0]]}",
        )
        row = entries[selected]
        digest = row["artifact_id"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid proof ID")
        path = SITE / "proof" / f"{digest}.json"
        artifact = _read(path)
        catalog, scenario = selected
        _, events = _recording(catalog, scenario, _recordings(catalog)[scenario])
        verifier = [
            e["payload"]["outputs"]
            for e in events
            if e["payload"].get("run_type") == "verifier"
            and isinstance(e["payload"].get("outputs"), dict)
            and "claim_id" in e["payload"]["outputs"]
        ]
        st.subheader("Recorded verdict")
        counts = Counter(item["label"] for item in verifier)
        st.write(
            " · ".join(f"{count} {VERDICT_LABELS.get(label, label).lower()}" for label, count in counts.items())
            or artifact["verdict_summary"]
        )
        st.write(row["claim"])
        if verifier:
            check = st.selectbox("Inspect a claim", verifier, format_func=lambda item: item["claim_id"])
            refs = check["evidence_ids"]
            st.caption(f"{VERDICT_LABELS.get(check['label'], check['label'])} · {', '.join(refs)}")
            if check.get("note"):
                st.write(check["note"])
            for seq, name, output in _tool_results(events):
                if set(refs).intersection(output.get("evidence_ids", [])):
                    with st.expander(f"{TOOL_LABELS.get(name, name)} · event {seq}", expanded=True):
                        if name == "calculate":
                            _formula(output["data"])
                        st.json(output, expanded=True)
        _download(path, "Download proof JSON")
        with st.expander("Receipt details and limitations", expanded=True):
            for limitation in artifact["known_limitations"]:
                st.write(limitation)
            st.json(artifact, expanded=True)


def render_engineering(*, embedded=False):
    """Show each subsystem's purpose before its full documentation and implementation."""
    if not embedded:
        st.title("Engineering")
    with _artifact_errors():
        name = st.selectbox("Subsystem", MODULES.keys())
        path = ROOT / MODULES[name]
        source = path.read_text(encoding="utf-8")
        description = ast.get_docstring(ast.parse(source)) or name
        purpose, _, details = description.partition("\n\n")
        st.subheader(name)
        st.write(purpose)
        st.caption(MODULES[name])
        _download(path, "Download module", "text/x-python")
        if details:
            with st.expander("Module documentation", expanded=True):
                st.write(details)
        with st.expander("Inspect source", expanded=True):
            st.code(source, language="python")
