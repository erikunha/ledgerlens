"""Check account translations and scripted question matching."""

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from app import investigation_copy
from ledgerlens import demo
from ledgerlens.api.wiring import build_wired_app
from ledgerlens.sandbox.store import FileBranchStore
from tests.app.test_interactive_views import _button, _page


def test_all_suggested_questions_keep_their_original_case_ids(monkeypatch):
    monkeypatch.setattr(investigation_copy, "is_pt", lambda: True)
    questions = demo.scripted_questions(demo.load_manifest())
    for question in questions:
        localized = investigation_copy.display_question(question)
        assert localized != question
        assert demo.ledger_ids(localized) == demo.ledger_ids(question)
    monkeypatch.setattr(investigation_copy, "is_pt", lambda: False)
    assert [investigation_copy.display_question(q) for q in questions] == questions


def test_localized_display_does_not_change_underlying_question_or_filter():
    page = AppTest.from_string("""
from functools import partial
import streamlit as st
from app.language import is_pt
from app.investigation_copy import display_label, display_question
from app.streamlit_app import fill_draft
from ledgerlens import demo
question = demo.planted(demo.load_manifest())[0].question
st.button(display_question(question), on_click=fill_draft, args=(question, ["TX-2048"]))
st.text_input("draft", key="draft")
st.selectbox("period", list(demo.PERIODS), key="f_period", format_func=partial(display_label, portuguese=is_pt()))
""")
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert not page.exception
    assert page.button[0].label.startswith("Por que")
    assert page.selectbox[0].options == ["Todas as datas", "Últimos 30 dias", "Últimos 7 dias"]
    page.button[0].click().run()
    assert page.text_input[0].value == page.button[0].label
    assert page.session_state["selected"] == ["TX-2048"]
    page.selectbox[0].set_value("Last 7 days").run()
    assert page.session_state["f_period"] == "Last 7 days"
    assert page.selectbox[0].value == "Last 7 days"
    page.query_params["lang"] = "en"
    page.run()
    assert not page.exception
    assert page.selectbox[0].value == "Last 7 days"
    assert page.selectbox[0].options == list(demo.PERIODS)
    assert page.button[0].label == demo.planted(demo.load_manifest())[0].question
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert not page.exception
    assert page.selectbox[0].value == "Last 7 days"
    assert page.selectbox[0].options[-1] == "Últimos 7 dias"


def test_presentation_formatting_and_unknown_values(monkeypatch):
    monkeypatch.setattr(investigation_copy, "is_pt", lambda: True)
    assert investigation_copy.display_value("BRL 29,992.87") == "BRL 29.992,87"
    assert investigation_copy.display_value("Oct 15, 2026, 09:12 UTC") == "15/10/2026, 09:12 UTC"
    assert investigation_copy.display_label("Partially refunded") == "Parcialmente reembolsado"
    assert investigation_copy.display_value("TX-2048") == "TX-2048"
    assert investigation_copy.display_value("unknown") == "unknown"
    assert investigation_copy.display_question("Custom user question") == "Custom user question"


def test_scripted_answers_translate_with_original_citations_and_numbers():
    import re

    manifest = demo.load_manifest()
    translated = []
    for scenario in manifest["scenarios"]:
        script = demo.offline_script(scenario["questions"][0], manifest, scenario["id"])
        if script is None:
            continue
        original = script[0][-1].content
        localized = investigation_copy.translated_answer(original)
        assert localized is not None, scenario["id"]
        assert localized != original
        assert re.findall(r"\[[^\]]+\]", localized) == re.findall(r"\[[^\]]+\]", original)
        assert demo.ledger_ids(localized) == demo.ledger_ids(original)

        # Compare ordered numeric tokens, including equivalent ISO and Brazilian dates.
        english = re.sub(r"\[[^\]]+\]", "", original)
        portuguese = re.sub(r"\[[^\]]+\]", "", localized)
        portuguese = re.sub(r"(\d{2})/(\d{2})/(\d{4})", r"\3-\2-\1", portuguese)
        portuguese = re.sub(r"\d[\d.]*,\d+", lambda m: m[0].replace(".", "").replace(",", "."), portuguese)
        assert re.findall(r"\d+(?:\.\d+)?", portuguese) == re.findall(r"\d+(?:\.\d+)?", english)
        assert investigation_copy.translated_answer(original + " ") is None
        assert investigation_copy.translated_answer(original.replace("[sql:1", "[sql:2")) is None
        translated.append(localized)
    assert len(translated) == 10
    assert investigation_copy.translated_answer("A live answer [sql:1]") is None


def test_merchant_tabs_keep_selection_after_filtering_and_can_recover():
    from pathlib import Path

    page = AppTest.from_file(str(Path("app/streamlit_app.py").resolve()), default_timeout=60).run()
    page.selectbox(key="account").set_value("M-03").run()
    for locale, reset in (("en", "Clear filters"), ("pt-BR", "Limpar filtros")):
        page.query_params["lang"] = locale
        page.run()
        assert len(page.tabs) == 4
        for index in range(len(page.tabs)):
            page.session_state["activity_tabs"] = page.tabs[index].label
            page.text_input(key="f_search").set_value("NO-MATCH").run()
            assert not page.exception
            assert page.session_state["activity_tabs"] == page.tabs[index].label
            assert page.tabs[index].label.endswith("(0)")
            assert page.button(key="activity-reset").label == reset
            page.button(key="activity-reset").click().run()
            assert page.text_input(key="f_search").value == ""
            assert page.session_state["activity_tabs"] == page.tabs[index].label


def test_account_picker_has_stable_id_first_options_across_languages():
    from pathlib import Path

    page = AppTest.from_file(str(Path("app/streamlit_app.py").resolve()), default_timeout=60).run()
    page.selectbox(key="account").set_value("M-03").run()
    options = page.selectbox(key="account").options
    for locale in ("pt-BR", "en"):
        page.query_params["lang"] = locale
        page.run()
        page.run()
        assert page.selectbox(key="account").options == options
        assert "M-03 · Casa Verde Foods" in options
        assert page.session_state["account"] == "M-03"
        assert len(page.tabs) == 4


def test_customer_can_reset_period_status_and_id_together():
    from pathlib import Path

    for locale in ("en", "pt-BR"):
        page = AppTest.from_file(str(Path("app/streamlit_app.py").resolve()), default_timeout=60)
        page.query_params["lang"] = locale
        page.run()
        page.selectbox(key="f_period").set_value("Last 7 days")
        page.multiselect(key="f_status").set_value(["Refunded"])
        page.text_input(key="f_search").set_value("NO-MATCH").run()
        assert page.session_state["f_status"] == ["Refunded"]
        assert page.session_state["f_period"] == "Last 7 days"
        page.button(key="activity-reset").click().run()
        assert not page.exception
        assert page.session_state["f_period"] == next(iter(demo.PERIODS))
        assert page.session_state["f_status"] == []
        assert page.session_state["f_search"] == ""
        assert page.tabs[0].label.endswith("(2)")
        entries = page.tabs[0].expander
        assert entries and all(entry.proto.expanded for entry in entries)
        assert all(len(entry.columns) == 2 and len(entry.button) == 2 for entry in entries)


@pytest.mark.parametrize(
    ("locale", "use", "field", "connect", "send", "back", "forget", "notice", "consent"),
    [
        (
            "en",
            "Use my OpenAI key",
            "Provider API key",
            "Connect key",
            "Send to OpenAI",
            "Switch to demo",
            "Forget key",
            (
                "all views, including demo mode, until you select Forget key or the key expires",
                "Closing or reloading the page stops signals from this tab",
                "Reloading starts a session without the key",
                "within {minutes} minutes of the last use or signal from this tab",
                "sooner if the key or session expires",
            ),
            "I agree to send my key to the investigation API and pay for each investigation I send to OpenAI "
            "with this key.",
        ),
        (
            "pt-BR",
            "Usar minha chave OpenAI",
            "Chave de API do provedor",
            "Conectar chave",
            "Enviar para OpenAI",
            "Voltar à demonstração",
            "Esquecer chave",
            (
                "todas as telas, inclusive no modo de demonstração, até você selecionar Esquecer chave "
                "ou a chave expirar",
                "Fechar ou recarregar a página interrompe os sinais de atividade desta aba",
                "Ao recarregar, você inicia uma sessão sem a chave",
                "em até {minutes} minutos após o último uso ou sinal de atividade desta aba",
                "antes disso se a chave ou a sessão expirar",
            ),
            "Concordo em enviar minha chave à API de investigação e pagar por cada investigação que eu enviar "
            "à OpenAI com essa chave.",
        ),
    ],
)
@pytest.mark.parametrize("origin", ["http://127.0.0.1", "https://testserver"])
def test_optional_key_can_be_forgotten_after_switching_to_demo(
    monkeypatch,
    tmp_path,
    locale,
    origin,
    use,
    field,
    connect,
    send,
    back,
    forget,
    notice,
    consent,
):
    from pathlib import Path

    from fastapi.testclient import TestClient

    from ledgerlens.api.wiring import build_wired_app
    from ledgerlens.byok.vault import DEFAULT_IDLE_SECONDS, CredentialVault
    from ledgerlens.sandbox.store import FileBranchStore

    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    vault = CredentialVault()
    api = build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"), vault=vault)
    with TestClient(api, base_url=origin) as client:
        requests = []
        client.event_hooks["request"].append(lambda request: requests.append(request.url.path))
        page = AppTest.from_file(str(Path("app/streamlit_app.py").resolve()), default_timeout=60)
        page.session_state["_visitor_http"] = client
        page.query_params["lang"] = locale
        page.run()
        assert not page.exception and not requests
        assert page.button(key="use-openai").label == use
        page.button(key="use-openai").click().run()
        rendered = " ".join(item.value for item in page.markdown)
        for phrase in notice:
            assert phrase.format(minutes=DEFAULT_IDLE_SECONDS // 60) in rendered
        assert page.checkbox(key="live_consent").label == consent
        assert next(item for item in page.text_input if item.label == field).disabled
        assert next(item for item in page.button if item.label == connect).disabled
        page.checkbox(key="live_consent").check().run()
        next(item for item in page.text_input if item.label == field).set_value("fixture-only")
        next(item for item in page.button if item.label == connect).click().run()
        assert not page.exception and len(vault) == 1
        assert page.button(key="send").label == send
        next(item for item in page.button if item.label == back).click().run()
        assert page.button(key="send").label != send
        next(item for item in page.button if item.label == forget).click().run()
        assert not page.exception and len(vault) == 0
        assert "credential" not in page.session_state
        assert "/v1/live-runs" not in requests


def test_account_terms_and_refund_reasons_follow_the_language(monkeypatch):
    translations = {
        "Wallet": "Carteira digital",
        "Other": "Outro",
        "outside_refund_window": "Fora do prazo de reembolso",
        "Customer asked for a full booking refund": "O cliente pediu o reembolso integral da reserva",
        "Product returned": "Produto devolvido",
    }
    monkeypatch.setattr(investigation_copy, "is_pt", lambda: True)
    for value, expected in translations.items():
        assert investigation_copy.display_value(value) == expected
    monkeypatch.setattr(investigation_copy, "is_pt", lambda: False)
    assert investigation_copy.display_value("outside_refund_window") == "Outside the refund window"
    assert investigation_copy.display_value("Wallet") == "Wallet"


def test_trace_summary_is_localized_on_replay_without_changing_the_evidence():
    page = AppTest.from_string("""
import streamlit as st
from app.streamlit_app import trace_summary
from ledgerlens.observability.trace import Span
summary = "Checked 4 sources in 0.2 s: 1 claim supported, 5 without evidence; goes to human review"
root = Span("run", None, "investigate", "chain", "", outputs={"summary": summary})
st.write(trace_summary([root])[0])
st.write(root.outputs["summary"])
""")
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert page.markdown[0].value == (
        "4 fontes consultadas em 0,2 s. 1 afirmação sustentada, 5 sem evidência. Encaminhado para revisão humana."
    )
    page.query_params["lang"] = "en"
    page.run()
    assert page.markdown[0].value == page.markdown[1].value
    assert page.markdown[0].value.startswith("Checked 4 sources")


def test_missing_id_has_no_read_or_ownership_caption():
    page = AppTest.from_string("""
from app.streamlit_app import render_result
from ledgerlens import demo
from tests.test_demo import MANIFEST, _result, _evidence
messages, _ = demo.offline_script(demo.UNKNOWN_ID_QUESTION, MANIFEST)
evidence = _evidence("sql:1", "sql", '{"rows": []}', "SELECT id FROM transactions WHERE id = 'TX-9999'")
result = _result(answer=messages[-1].content, evidence=[evidence])
render_result(result, True, {"TX-2048"})
""")
    for lang, expected in (
        ("en", "TX-9999 was not found in the available data"),
        ("pt-BR", "TX-9999 não foi encontrada nos dados disponíveis"),
    ):
        page.query_params["lang"] = lang
        page.run()
        assert not page.exception
        assert expected in page.markdown[0].value
        assert not page.caption


@pytest.mark.parametrize(
    "locale, manual, provider",
    [
        (
            "en",
            "Price recorded manually and verified on 2026-11-08",
            "Price published by the provider and verified on 2026-12-08",
        ),
        (
            "pt-BR",
            "Preço registrado manualmente e verificado em 08/11/2026",
            "Preço publicado pelo provedor e verificado em 08/12/2026",
        ),
    ],
)
def test_settings_show_price_sources(tmp_path, monkeypatch, locale, manual, provider):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    api = build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))
    with TestClient(api, base_url="https://testserver") as client:
        page = _page("render_live", client)
        page.query_params["lang"] = locale
        page.session_state["open_live_settings"] = True
        page.run()
        captions = " ".join(item.value for item in page.caption)
        assert manual in captions
        assert provider in captions


@pytest.mark.parametrize(
    "locale, connect, warning",
    [
        ("en", "Connect key", "Enter your provider API key."),
        ("pt-BR", "Conectar chave", "Informe a chave de API do provedor."),
    ],
)
@pytest.mark.parametrize("value", ["", "   "])
def test_settings_reject_blank_keys_after_consent(tmp_path, monkeypatch, locale, connect, warning, value):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    api = build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))
    with TestClient(api, base_url="https://testserver") as client:
        page = _page("render_live", client)
        page.query_params["lang"] = locale
        page.session_state["open_live_settings"] = True
        page.run()
        page.checkbox[0].check().run()
        requests = []
        client.event_hooks["request"].append(requests.append)
        key_labels = ("Provider API key", "Chave de API do provedor")
        next(field for field in page.text_input if field.label in key_labels).set_value(value)
        _button(page, connect).click().run()
        assert not any(request.url.path == "/v1/credentials" for request in requests)
        assert [item.value for item in page.warning] == [warning]
        controls = list(page)
        key_field = next(field for field in page.text_input if field.label in key_labels)
        assert controls.index(page.checkbox[0]) < controls.index(page.warning[0]) < controls.index(key_field)
        assert page.checkbox[0].value
        assert "credential" not in page.session_state
