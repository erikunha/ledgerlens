"""Exercise the shipped recordings and receipts through their Streamlit controls."""

import hashlib
import json
import shutil
from pathlib import Path

import psycopg
import pytest
from streamlit.testing.v1 import AppTest

from ledgerlens.replay.bundle import EVENTS_FILE, MANIFEST_FILE

SITE = Path(__file__).resolve().parents[2] / "site"


@pytest.fixture(autouse=True)
def app_imports(monkeypatch):
    monkeypatch.syspath_prepend(str(SITE.parent / "app"))


def view(name):
    return AppTest.from_string(f"from artifact_views import render_{name}\nrender_{name}()", default_timeout=30).run()


def test_replay_selects_each_recording_and_event():
    page = view("replay")
    for index, catalog in enumerate(("replay", "replay-real")):
        page.radio[0].set_value(page.radio[0].options[index]).run()
        record = json.loads((SITE / catalog / "index.json").read_text())[1]
        page.selectbox[0].select(record["id"]).run()
        assert record["question"] in [item.value for item in page.subheader]
        events = (SITE / catalog / record["bundle_path"] / "events.jsonl").read_text().splitlines()
        page.selectbox[1].select(len(events)).run()
        assert json.loads(page.json[0].value)["seq"] == len(events)
        assert not page.exception


def test_recording_uses_postgres_for_the_manifest_events_and_downloads(monkeypatch, tmp_path):
    import artifact_views

    source = SITE / "replay"
    record = json.loads((source / "index.json").read_bytes())[0]
    original = source / record["bundle_path"]
    manifest = (original / MANIFEST_FILE).read_bytes()
    events = (original / EVENTS_FILE).read_bytes()
    assert hashlib.sha256(manifest).hexdigest() == record["bundle_digest"]
    mirror = tmp_path / "replay"
    shutil.copytree(source, mirror, ignore=shutil.ignore_patterns(MANIFEST_FILE, EVENTS_FILE))
    bundled = mirror / record["bundle_path"]
    (bundled / EVENTS_FILE).write_text('{"seq": 999, "payload": {"outputs": {"answer": "Modified local answer"}}}')
    monkeypatch.setattr(artifact_views, "SITE", tmp_path)
    downloads = {}

    def download(label, data, *, file_name, mime, on_click):
        assert on_click == "ignore"
        downloads[file_name] = data

    monkeypatch.setattr(artifact_views.st, "download_button", download)
    page = view("replay")
    assert not page.exception
    assert not page.error
    assert all("Modified local answer" not in str(item.value) for item in page.markdown)
    assert json.loads(page.json[0].value) == json.loads(events.splitlines()[0])
    assert downloads == {MANIFEST_FILE: manifest, EVENTS_FILE: events}


def test_recording_reports_postgres_failure_without_falling_back_to_site(monkeypatch):
    from ledgerlens.replay import postgres

    def unreachable(_dsn):
        raise psycopg.OperationalError("connection detail")

    monkeypatch.setattr(postgres, "_connect", unreachable)
    page = view("replay")
    assert not page.exception
    assert "PostgreSQL" in page.error[0].value
    assert "connection detail" not in page.error[0].value
    assert not page.get("download_button")


@pytest.mark.parametrize("name", ["evaluation", "proof", "engineering"])
def test_source_views_allow_selection(name):
    page = view(name)
    assert not page.exception
    assert len(page.selectbox[0].options) > 1
    page.selectbox[0].select_index(1).run()
    assert not page.exception
    assert page.get("download_button")


def test_missing_catalog_reports_error(monkeypatch, tmp_path):
    import artifact_views

    monkeypatch.setattr(artifact_views, "SITE", tmp_path)
    page = view("replay")
    assert page.error
    assert not page.exception


def test_calculation_and_recording_specific_proof():
    page = AppTest.from_string(
        """
import streamlit as st
from artifact_views import render_proof, render_replay
if st.session_state.get("go_to") == "proof-artifacts":
    render_proof()
else:
    render_replay()
""",
        default_timeout=30,
    ).run()
    assert any("17.48" in item.value and "3.40" in item.value and "14.08" in item.value for item in page.markdown)
    page.radio[0].set_value("Real-model recording").run()
    page.selectbox[0].select("S02").run()
    page.button(key="open_recording_proof").click().run()
    assert page.selectbox[0].value == ("replay-real", "S02")
    assert not page.exception


def test_replay_restores_recording_and_event_after_leaving_workspace():
    page = AppTest.from_string(
        """
import streamlit as st
from artifact_views import render_replay
if st.checkbox("Show replay", value=True):
    render_replay()
""",
        default_timeout=30,
    ).run()
    page.radio[0].set_value("Real-model recording").run()
    page.selectbox[0].select("S02").run()
    page.selectbox[1].select(7).run()
    page.checkbox[0].uncheck().run()
    page.checkbox[0].check().run()
    assert page.radio[0].value == "Real-model recording"
    assert page.selectbox[0].value == "S02"
    assert page.selectbox[1].value == 7


def test_evaluation_identifies_each_verifier():
    page = view("evaluation")
    candidate = json.loads((SITE.parent / "data/eval/report_openai_verifier.json").read_text())
    metric = next(item for item in page.metric if item.label == "OpenAI verifier accuracy · held-out set")
    assert metric.value == f"{candidate['correct']} / {candidate['total']}"
    assert "DeBERTa baseline confusion matrix" in [item.value for item in page.subheader]
    labels = {
        case["id"]: case["label"]
        for case in map(json.loads, (SITE.parent / "data/eval/verification_heldout.jsonl").read_text().splitlines())
    }
    expected = {
        row["id"]: (labels[row["id"]], row["prediction"])
        for row in candidate["predictions"]
        if labels[row["id"]] != row["prediction"]
    }
    actual = {row["Case"]: (row["Expected"], row["Predicted"]) for row in page.table[0].value.to_dict("records")}
    assert actual == expected
