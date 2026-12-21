"""Check language selection across reruns and independent browser sessions."""

from streamlit.testing.v1 import AppTest

from app.language import EN, LANGUAGE, PT, SELECTOR

SCRIPT = """
import streamlit as st
from app.language import language_selector, tr
language_selector()
st.title(tr("Payment review", "Revisão do parecer"))
st.text_area("Draft",key="draft")
"""


def test_language_switch_keeps_url_and_draft():
    page = AppTest.from_string(SCRIPT)
    page.query_params.update(view="langgraph-review", caso="EC-11", thread="a", x=["one", "two"])
    page.run()
    assert page.title[0].value == "Payment review"
    page.text_area(key="draft").set_value("EUR 100").run()
    page.segmented_control(key=SELECTOR).set_value(PT).run()
    assert not page.exception
    assert page.title[0].value == "Revisão do parecer"
    assert page.query_params == {
        "view": "langgraph-review",
        "caso": "EC-11",
        "thread": "a",
        "x": ["one", "two"],
        LANGUAGE: PT,
    }
    assert page.text_area(key="draft").value == "EUR 100"
    other = AppTest.from_string(SCRIPT).run()
    assert other.title[0].value == "Payment review"
    page.segmented_control(key=SELECTOR).set_value(EN).run()
    assert page.title[0].value == "Payment review"
    assert page.text_area(key="draft").value == "EUR 100"


def test_validated_language_link():
    page = AppTest.from_string(SCRIPT)
    page.query_params[LANGUAGE] = PT
    page.run()
    assert page.title[0].value == "Revisão do parecer"
    page.query_params[LANGUAGE] = "unknown"
    page.run()
    assert page.title[0].value == "Payment review"


def test_switch_portal_language_keeps_account_and_draft(monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    app = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"
    page = AppTest.from_file(str(app), default_timeout=120).run()
    page.selectbox(key="account").set_value("M-03").run()
    page.text_area(key="draft").set_value("TX-2048").run()
    page.segmented_control(key=SELECTOR).set_value(PT).run()
    assert page.selectbox(key="account").value == "M-03"
    assert page.text_area(key="draft").value == "TX-2048"
    for slug, title in (
        ("explore-data", "Explorar dados"),
        ("recordings", "Gravações"),
        ("project-details", "Detalhes do projeto"),
        ("case-simulator", "Simulador de casos"),
        ("investigations", "Investigações"),
    ):
        page.button(key=f"nav-{slug}").click().run()
        assert not page.exception
        assert page.title[0].value == title
        assert page.query_params[LANGUAGE] == PT
    assert page.selectbox(key="account").value == "M-03"


def test_change_language_preserves_selected_data_scope(monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    app = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"
    page = AppTest.from_file(str(app), default_timeout=120).run()
    page.button(key="nav-explore-data").click().run()
    scope = page.radio(key="data_scope").value
    page.segmented_control(key=SELECTOR).set_value(PT).run()
    assert not page.exception
    selected = page.radio(key="data_scope")
    assert selected.value == scope
    assert selected.proto.set_value
    assert selected.proto.raw_value == "Base de dados completa"


def test_change_language_keeps_project_section_and_translates_link():
    page = AppTest.from_string(
        "from app.project_view import render_project\n"
        "from app.language import language_selector\nlanguage_selector()\nrender_project()"
    ).run()
    page.session_state["project_tabs"] = "Engineering"
    page.segmented_control(key=SELECTOR).set_value(PT).run()
    assert not page.exception
    assert page.session_state["project_tabs"] == "Engenharia"
    assert any("?view=case-simulator&lang=pt-BR" in item.value for item in page.markdown)
    page.segmented_control(key=SELECTOR).set_value(EN).run()
    assert page.session_state["project_tabs"] == "Engineering"


def test_portuguese_reply_preserves_original_in_evidence(monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    app = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"
    page = AppTest.from_file(str(app), default_timeout=120)
    page.query_params[LANGUAGE] = PT
    page.run()
    page.button(key="featured").click().run()
    page.button(key="send").click().run()
    assert not page.exception
    assert "BRL 17,48" in page.chat_message[-1].markdown[0].value
    original = page.session_state["turns"][-1]["result"].answer
    assert "BRL 17.48" in original
    assert "[sql:" not in page.chat_message[-1].expander[0].text[0].value
    page.toggle(key="observer").set_value(True).run()
    assert page.chat_message[-1].expander[-1].text[0].value == original


def test_direct_portuguese_sample_resolves_without_a_prior_button(monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    app = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"
    page = AppTest.from_file(str(app), default_timeout=120)
    page.query_params[LANGUAGE] = PT
    page.run()
    sample = next(h.value for h in page.subheader if "TX-2048" in h.value)
    page.text_area(key="draft").set_value(sample)
    page.button(key="send").click().run()
    assert not page.exception
    assert "BRL 17,48" in page.chat_message[-1].markdown[0].value
