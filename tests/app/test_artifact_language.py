"""Check translated views against the original published artifacts."""

import json

import pytest
from streamlit.testing.v1 import AppTest

from app import artifact_views
from ledgerlens.replay.bundle import EVENTS_FILE, MANIFEST_FILE


def fixture_recording(catalog, scenario, record):
    """Read the published recording to isolate presentation behavior."""
    bundle = artifact_views.SITE / catalog / record["bundle_path"]
    files = {name: (bundle / name).read_bytes() for name in (MANIFEST_FILE, EVENTS_FILE)}
    return files, [json.loads(line) for line in files[EVENTS_FILE].splitlines()]


def test_project_language_keeps_research_quotes_and_scores(monkeypatch):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string("from app.project_view import render_project\nrender_project()", default_timeout=30)
    page.run()
    assert not page.exception
    scores = [metric.value for metric in page.tabs[0].metric]
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert not page.exception
    assert not page.error
    assert page.title[0].value == "Detalhes do projeto"
    assert [tab.label for tab in page.tabs] == ["Como funciona", "Avaliação", "Evidências", "Engenharia"]
    assert scores[0] == "81.67%"
    assert [metric.value for metric in page.tabs[0].metric] == ["81,67%", *scores[1:]]
    assert page.tabs[1].metric[0].value == "81,67%"
    research = next(item.value for item in page.tabs[1].markdown if "Precisão por afirmação" in item.value)
    assert research.count("Trecho original em inglês:") == 4
    assert "the reliability of agent behavior over multiple trials" in research
    assert "Erros do verificador OpenAI" in [item.value for item in page.tabs[1].subheader]
    assert "Veredito registrado" in [item.value for item in page.tabs[2].subheader]
    assert page.tabs[3].selectbox[0].options[0] == "Proteção de consultas"
    assert page.tabs[3].selectbox[0].proto.set_value
    assert page.tabs[3].selectbox[0].proto.raw_value == "Proteção de consultas"
    assert any("Valida" in item.value for item in page.tabs[3].markdown)
    assert page.tabs[2].selectbox[0].options[0] == "S01 · Roteirizada · Margem cambial do reembolso"
    assert "Margem cambial do reembolso" in [item.value for item in page.tabs[2].markdown]
    assert page.tabs[0].metric[2].label == "Perguntas sobre políticas resolvidas na reavaliação"
    assert any(
        "Dois modelos atribuíram os rótulos em uma avaliação cega" in item.value for item in page.tabs[0].caption
    )


@pytest.mark.parametrize("locale, catalog", [("en", "Real model"), ("pt-BR", "Modelo real")])
@pytest.mark.parametrize("view", ["replay", "proof"])
def test_closed_selector_hides_only_the_previous_result(monkeypatch, locale, catalog, view):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string(f"from app.artifact_views import render_{view}\nrender_{view}()")
    page.query_params["lang"] = locale
    page.run()
    proof = view == "proof"
    key = "proof_recording" if proof else "recording_scenario"
    prefix = f"S02 · {catalog} ·" if proof else "S02 ·"
    if not proof:
        page.radio[0].set_value("Real-model recording").run()
    page.selectbox(key=key).select(("replay-real", "S02") if proof else "S02").run()
    assert not page.exception
    selector = page.selectbox(key=key)
    label = selector.options[selector.index]
    assert label.startswith(prefix)
    condition = (
        f'.block-container:has(.st-key-{key} input[role="combobox"][aria-expanded="false"]'
        f'[value]:not([value^="{prefix}"]))'
    )
    targets = [f".st-key-{view}_result"]
    if proof:
        targets.append(".st-key-open_proof_recording")
    styles = [element.proto.body for element in page.get("html") if condition in element.proto.body]
    assert len(styles) == 1
    style = styles[0]
    for target in targets:
        assert f"{condition} {target}" in style
    assert "display: none" in style
    assert label not in style
    if not proof:
        radio = '.block-container:has(.st-key-recording_kind input[type="radio"]:checked:not([value="1"]))'
        assert f"{radio} .st-key-replay_result" in style


def test_recording_selector_rejects_unsafe_css_prefix(monkeypatch):
    records = artifact_views._recordings("replay")
    invalid = 'S01"]</style>'
    record = {**records["S01"], "id": invalid}
    monkeypatch.setattr(artifact_views, "_recordings", lambda catalog: {invalid: record})
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()").run()
    assert not page.exception
    assert page.button(key="open_recording_proof")
    assert not any(invalid in element.proto.body for element in page.get("html"))


def test_proof_selector_distinguishes_catalogs_before_case_name_in_both_languages(monkeypatch):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string("from app.artifact_views import render_proof\nrender_proof()").run()
    page.selectbox[0].select(("replay-real", "S02")).run()
    for locale, scripted, real, name in (
        ("en", "Scripted", "Real model", "Duplicate charge"),
        ("pt-BR", "Roteirizada", "Modelo real", "Cobrança duplicada"),
    ):
        page.query_params["lang"] = locale
        page.run()
        selector = page.selectbox(key="proof_recording")
        assert selector.value == ("replay-real", "S02")
        assert f"S02 · {scripted} · {name}" in selector.options
        assert f"S02 · {real} · {name}" in selector.options
        assert selector.options[selector.index] == f"S02 · {real} · {name}"
        if locale == "pt-BR":
            assert selector.proto.raw_value == f"S02 · {real} · {name}"
        assert name in [item.value for item in page.markdown]


def test_proof_claim_verdicts_follow_language_and_keep_selection(monkeypatch):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string("from app.artifact_views import render_proof\nrender_proof()").run()
    page.selectbox[0].select(("replay", "S03")).run()
    assert page.selectbox[1].options == [
        "CL1 · Insufficient evidence",
        "CL2 · Supported",
        "CL3 · Insufficient evidence",
    ]
    page.selectbox[1].select_index(1).run()
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert page.selectbox[1].options == [
        "CL1 · Evidência insuficiente",
        "CL2 · Sustentado",
        "CL3 · Evidência insuficiente",
    ]
    assert page.selectbox[1].value["claim_id"] == "CL2"
    assert page.selectbox[1].proto.raw_value == "CL2 · Sustentado"


@pytest.mark.parametrize("scenario", ["S07", "S11"])
def test_real_model_commentary_stays_with_original_record(monkeypatch, scenario):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    catalog = "replay-real"
    record = artifact_views._recordings(catalog)[scenario]
    _, events = fixture_recording(catalog, scenario, record)
    result = events[-1]["payload"]["outputs"]
    original = result["answer"]
    final = original.split("\n\nFinal answer: ")[1]
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()")
    page.query_params["lang"] = "pt-BR"
    page.run()
    page.radio[0].set_value("Real-model recording").run()
    page.selectbox[0].select(scenario).run()
    assert final in [item.value for item in page.markdown]
    assert len(page.warning) == 1
    assert "**Revisão humana necessária**" in page.warning[0].value
    assert "evidência insuficiente" in page.warning[0].value
    details = next(box for box in page.expander if box.label == "Detalhes originais da gravação")
    assert not any(details in col.expander for col in page.columns)
    assert original in [item.value for item in details.text]
    assert result["summary"] in [item.value for item in details.text]


def test_review_outcome_uses_recorded_flag_even_when_all_claims_supported(monkeypatch):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()").run()
    page.selectbox[0].select("S13").run()
    assert page.warning[0].value == "**Human review required** · 6 supported claims"
    page.selectbox[0].select("S02").run()
    assert page.warning[0].value == "**No human review required** · 2 supported claims · 1 insufficient evidence claim"
    page.selectbox[0].select("S01").run()
    assert page.info[0].value == "**No human review required** · 6 supported claims"


def test_recording_keeps_ambiguous_answer_intact_without_inventing_review(monkeypatch):
    original = "First paragraph.\n\nFinal answer: one.\n\nFinal answer: two."

    def recording(*args):
        files, events = fixture_recording(*args)
        events[-1]["payload"]["outputs"] = {"answer": original}
        return files, events

    monkeypatch.setattr(artifact_views, "_recording", recording)
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()").run()
    assert original in [item.value for item in page.markdown]
    assert not any("human review" in item.value.lower() for item in (*page.warning, *page.info))


def test_recording_language_keeps_selected_artifact_and_trace(monkeypatch):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()", default_timeout=30)
    page.run()
    assert page.selectbox[0].options[0] == "S01 · Fx markup refund"
    page.radio[0].set_value("Real-model recording").run()
    page.selectbox[0].select("S02").run()
    page.selectbox[1].select(7).run()
    event = page.json[0].value
    assert next(box for box in page.expander if box.json).label == "Event timeline"
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert not page.exception
    assert not page.error
    assert page.title[0].value == "Gravações"
    assert page.radio[0].options == ["Gravação roteirizada", "Gravação com modelo real"]
    assert page.radio[0].value == "Real-model recording"
    assert page.radio[0].proto.set_value
    assert page.radio[0].proto.raw_value == "Gravação com modelo real"
    assert page.selectbox[0].value == "S02"
    assert page.selectbox[0].options[1] == "S02 · Cobrança duplicada"
    assert page.selectbox[0].proto.set_value
    assert page.selectbox[0].proto.raw_value == "S02 · Cobrança duplicada"
    assert page.selectbox[1].value == 7
    assert page.json[0].value == event
    assert page.button[0].label == "Abrir evidências desta gravação"


def test_portuguese_recording_calculation_and_proof_round_trip(monkeypatch):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string(
        """
import streamlit as st
from app.artifact_views import render_proof, render_replay
if st.session_state.get("go_to") == "proof-artifacts":
    render_proof()
else:
    render_replay()
""",
        default_timeout=30,
    )
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert any("BRL 17,48" in item.value and "BRL 3,40" in item.value for item in page.markdown)
    page.button(key="open_recording_proof").click().run()
    assert any("sustentadas" in item.value for item in page.markdown)
    assert page.selectbox[0].value == ("replay", "S01")
    assert any("Linhas retornadas: 2" in item.value for item in page.text)
    page.button(key="open_proof_recording").click().run()
    assert page.selectbox[0].value == "S01"
    assert page.radio[0].value == "Scripted recording"


def test_invalid_recording_shows_recovery_without_connection_diagnosis(monkeypatch):
    def invalid(*args):
        raise artifact_views.BundleError("internal detail")

    monkeypatch.setattr(artifact_views, "_recording", invalid)
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()")
    for locale, message in [("en", "could not be verified"), ("pt-BR", "validar a gravação")]:
        page.query_params["lang"] = locale
        page.run()
        assert not page.exception
        assert message in page.error[0].value
        assert "internal detail" not in page.error[0].value
        assert "PostgreSQL" not in page.error[0].value
        assert not page.get("download_button")


def test_recording_separates_evidence_from_answer_in_both_languages(monkeypatch):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()", default_timeout=30)
    for locale, title in (("en", "Supporting records"), ("pt-BR", "Registros de apoio")):
        page.query_params["lang"] = locale
        page.run()
        assert not page.exception
        assert title in [h.value for h in page.subheader]
        assert page.button(key="open_recording_proof")
        assert not any(col.button for col in page.columns)
        timeline = next(box for box in page.expander if box.json)
        assert not any(timeline in col.expander for col in page.columns)
        controls, event = timeline.get("column")
        assert controls.selectbox[0].value == page.selectbox[1].value
        assert controls.get("download_button")
        assert len(event.json) == 1


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_recording_tools_use_independent_rows_below_timeline(monkeypatch, locale):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()", default_timeout=30)
    page.query_params["lang"] = locale
    page.run()
    assert not page.exception and not page.error
    timeline = next(box for box in page.expander if box.selectbox and box.json)
    assert len(timeline.selectbox) == 1
    assert len(timeline.json) == 1
    tool_columns = [col for col in page.columns if any(" · " in box.label for box in col.expander)]
    assert len(tool_columns) == 4
    assert all(len(col.expander) == 1 and len(col.json) == 1 for col in tool_columns)
    assert all(box.proto.expanded for box in page.expander)
    ledger_title = "Ledger reads" if locale == "en" else "Consultas ao livro-razão"
    provenance_title = "Recording provenance" if locale == "en" else "Proveniência da gravação"
    assert any([box.label for box in col.expander] == [ledger_title] for col in page.columns)
    assert any([box.label for box in col.expander] == [provenance_title] for col in page.columns)

    page.selectbox[0].select("S04").run()
    single = next(box for box in page.expander if " · " in box.label)
    assert not any(single in col.expander for col in page.columns)
    assert single.proto.expanded


def test_project_overview_places_evaluation_before_the_flow_in_both_languages():
    from app.language import EN, LANGUAGE, PT

    for language, scores_title, links_title, flow_title, modes_title, simulator_link in (
        (
            EN,
            "Published scores",
            "Evidence and references",
            "From public data to an investigation",
            "Scripted, recorded and live",
            "?view=case-simulator",
        ),
        (
            PT,
            "Pontuações publicadas",
            "Evidências e referências",
            "Dos dados públicos à investigação",
            "Roteirizado, gravado e ao vivo",
            "?view=case-simulator&lang=pt-BR",
        ),
    ):
        page = AppTest.from_string("from app.project_view import render_project\nrender_project()", default_timeout=30)
        page.query_params[LANGUAGE] = language
        page.run()

        assert not page.exception
        evaluation, flow = page.tabs[0].get("column")
        assert [item.value for item in evaluation.header] == [scores_title, links_title]
        assert len(evaluation.metric) == 3
        references = "\n".join(item.value for item in evaluation.markdown)
        assert "/docs/evaluation.md" in references
        assert "/docs/architecture.md" in references
        assert [item.value for item in flow.header] == [flow_title, modes_title]
        assert not flow.metric
        assert simulator_link in "\n".join(item.value for item in flow.markdown)


@pytest.mark.parametrize(
    ("locale", "singular", "plural"),
    [
        ("en", "1 tool result · 31 recorded events", "4 tool results · 60 recorded events"),
        (
            "pt-BR",
            "1 resultado de ferramenta · 31 eventos gravados",
            "4 resultados de ferramentas · 60 eventos gravados",
        ),
    ],
)
def test_recording_counts_use_singular_and_plural(monkeypatch, locale, singular, plural):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()", default_timeout=30)
    page.query_params["lang"] = locale
    page.run()
    assert plural in [item.value for item in page.caption]
    page.selectbox[0].select("S04").run()
    assert singular in [item.value for item in page.caption]


@pytest.mark.parametrize(
    ("locale", "query", "policy", "rate"),
    [
        ("en", "Rows returned: 2", "Policy excerpts", "1 EUR = 5.6339 BRL"),
        ("pt-BR", "Linhas retornadas: 2", "Trechos de políticas", "1 EUR = 5,6339 BRL"),
    ],
)
def test_recording_evidence_summaries_keep_original_tool_outputs(monkeypatch, locale, query, policy, rate):
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()", default_timeout=30)
    page.query_params["lang"] = locale
    page.run()
    assert not page.error
    summaries = "\n".join(item.value for item in page.text)
    assert query in summaries
    assert policy in summaries
    assert rate in summaries
    record = artifact_views._recordings("replay")["S01"]
    _, events = fixture_recording("replay", "S01", record)
    raw = [json.loads(item.value) for item in page.json]
    assert all(output in raw for _, _, output in artifact_views._tool_results(events))


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_optional_manifest_fields_do_not_block_downloads(monkeypatch, locale):
    def recording(*args):
        files, events = fixture_recording(*args)
        manifest = json.loads(files[MANIFEST_FILE])
        for field in ("recorded_at", "model_profile"):
            manifest.pop(field, None)
        files[MANIFEST_FILE] = json.dumps(manifest).encode()
        return files, events

    monkeypatch.setattr(artifact_views, "_recording", recording)
    page = AppTest.from_string("from app.artifact_views import render_replay\nrender_replay()", default_timeout=30)
    page.query_params["lang"] = locale
    page.run()
    assert not page.exception and not page.error
    assert len(page.get("download_button")) == 2
    assert [len(item.json) for item in page.expander[-3:]] == [1, 1, 1]


@pytest.mark.parametrize("data", [{"settlement": {"id": "S-1"}}, {"merchant_id": "M-1"}, {}])
def test_ledger_summary_only_displays_available_identifiers(monkeypatch, data):
    messages = []
    monkeypatch.setattr(artifact_views.st, "text", messages.append)
    artifact_views._tool_summary("get_ledger_record", {"ok": True, "data": data})
    if data:
        assert messages[0].endswith(("S-1", "M-1"))
    else:
        assert not messages


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_unavailable_scores_do_not_describe_missing_results(monkeypatch, locale):
    from app import project_view

    def unavailable(path):
        raise FileNotFoundError

    monkeypatch.setattr(project_view, "_read", unavailable)
    page = AppTest.from_string("from app.project_view import _render_scores\n_render_scores()")
    page.query_params["lang"] = locale
    page.run()
    assert page.error and not page.caption


@pytest.mark.parametrize(
    ("locale", "label", "original_label"),
    [
        ("en", "Evidence for this case", "Download original evidence"),
        ("pt-BR", "Evidências deste caso", "Baixar evidência original"),
    ],
)
def test_evaluation_failure_evidence_decodes_published_records(monkeypatch, locale, label, original_label):
    import ast

    downloads = {}
    download = artifact_views.st.download_button

    def capture(label, data, **kwargs):
        downloads[label] = data
        return download(label, data, **kwargs)

    monkeypatch.setattr(artifact_views.st, "download_button", capture)
    report = json.loads((artifact_views.SITE / "eval" / "index.json").read_text())
    case = next(item for item in report["failed_cases"] if item["id"] == "lv14")
    records = ast.literal_eval(case["evidence"])
    expected = [{**record, "content": json.loads(record["content"])} for record in records]
    page = AppTest.from_string("from app.artifact_views import render_evaluation\nrender_evaluation()")
    page.query_params["lang"] = locale
    page.run()
    page.selectbox(key="evaluation_failure").select("verification_live · lv14").run()
    assert not page.exception and not page.error
    evidence = next(box for box in page.expander if box.label == label)
    assert [json.loads(item.value) for item in evidence.json] == [expected]
    assert downloads[original_label] == case["evidence"]
    assert original_label in [item.proto.label for item in page.get("download_button")]
    assert len(page.get("download_button")) == 3

    page.selectbox(key="evaluation_failure").select("eval_cases · EC-01").run()
    assert not page.exception and not page.error
    evidence = next(box for box in page.expander if box.label == label)
    assert evidence.text[0].value == ""
    assert not evidence.json
    assert original_label not in [item.proto.label for item in page.get("download_button")]
    assert len(page.get("download_button")) == 2


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ("Raw evidence: Payment was declined.", None),
        ('[{"id": "sql:1", "content": "No records found"}]', [{"id": "sql:1", "content": "No records found"}]),
        ("[{'id': 'sql:1'}]", None),
    ],
)
def test_evaluation_failure_evidence_preserves_unstructured_values(monkeypatch, evidence, expected):
    read = artifact_views._read

    def with_evidence(path):
        data = read(path)
        if path == artifact_views.SITE / "eval" / "index.json":
            data["failed_cases"][0]["evidence"] = evidence
        return data

    monkeypatch.setattr(artifact_views, "_read", with_evidence)
    page = AppTest.from_string("from app.artifact_views import render_evaluation\nrender_evaluation()")
    page.run()
    assert not page.exception and not page.error
    box = next(box for box in page.expander if box.label == "Evidence for this case")
    if expected is None:
        assert box.text[0].value == evidence
        assert not box.json
    else:
        assert json.loads(box.json[0].value) == expected
        assert "Download original evidence" in [item.proto.label for item in page.get("download_button")]


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
@pytest.mark.parametrize("view", ["render_replay", "render_proof", "render_evaluation", "render_engineering"])
def test_repeated_downloads_match_the_selected_artifacts_in_memory(monkeypatch, locale, view):
    from streamlit.runtime.media_file_storage import MediaFileKind
    from streamlit.runtime.memory_media_file_storage import MemoryMediaFileStorage
    from streamlit.testing.v1 import app_test

    # Keep the actual media store accessible after AppTest releases its runtime.
    storage = MemoryMediaFileStorage("/mock/media")
    monkeypatch.setattr(app_test, "MemoryMediaFileStorage", lambda endpoint: storage)
    monkeypatch.setattr(artifact_views, "_recording", fixture_recording)
    page = AppTest.from_string(f"from app.artifact_views import {view}\n{view}()", default_timeout=30)
    page.query_params["lang"] = locale
    page.run()
    assert not page.exception and not page.error
    site = artifact_views.SITE
    if view == "render_replay":
        bundle = site / "replay" / page.selectbox[0].value.lower()
        expected = {
            EVENTS_FILE: ("application/x-ndjson", (bundle / EVENTS_FILE).read_bytes()),
            MANIFEST_FILE: ("application/json", (bundle / MANIFEST_FILE).read_bytes()),
        }
    elif view == "render_proof":
        catalog, scenario = page.selectbox[0].value
        rows = json.loads((site / "proof" / "index.json").read_bytes())["artifacts"]
        row = next(item for item in rows if (item["catalog"], item["scenario_id"]) == (catalog, scenario))
        proof = site / "proof" / f"{row['artifact_id']}.json"
        expected = {proof.name: ("application/json", proof.read_bytes())}
    elif view == "render_evaluation":
        page.selectbox(key="evaluation_failure").select("verification_live · lv05").run()
        report = site / "eval" / "index.json"
        predictions = artifact_views.OPENAI_REPORT
        cases = json.loads(report.read_bytes())["failed_cases"]
        original = next(case["evidence"] for case in cases if case["id"] == "lv05")
        expected = {
            predictions.name: ("application/json", predictions.read_bytes()),
            "lv05-evidence.txt": ("text/plain", original.encode()),
            report.name: ("application/json", report.read_bytes()),
        }
    else:
        module = artifact_views.ROOT / "ledgerlens/tools/sql_guard.py"
        expected = {module.name: ("text/x-python", module.read_bytes())}

    buttons = page.get("download_button")
    assert len(buttons) == len(expected)
    for button in buttons:
        assert button.proto.ignore_rerun and not button.proto.disabled
        media_id = button.proto.url.rsplit("/", 1)[-1]
        for _ in range(3):
            media = storage.get_file(media_id)
            assert media.kind == MediaFileKind.DOWNLOADABLE
            assert (media.mimetype, media.content) == expected[media.filename]
        del expected[media.filename]
    assert not expected
