"""Check language selection across reruns and independent browser sessions."""

import shutil
import subprocess

import pytest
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
    page.query_params.update(view="review-cases", caso="EC-11", thread="a", x=["one", "two"])
    page.run()
    assert page.title[0].value == "Payment review"
    page.text_area(key="draft").set_value("EUR 100").run()
    page.segmented_control(key=SELECTOR).set_value(PT).run()
    assert not page.exception
    assert page.title[0].value == "Revisão do parecer"
    assert page.query_params == {
        "view": "review-cases",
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


def test_accessible_names_follow_language_and_late_controls():
    page = AppTest.from_string(SCRIPT).run()

    def script():
        html = next(item.proto for item in page.get("html") if "<script>" in item.proto.body)
        assert html.unsafe_allow_javascript
        return html.body.partition("<script>")[2].partition("</script>")[0]

    page.segmented_control(key=SELECTOR).set_value(PT).run()
    portuguese = script()
    page.segmented_control(key=SELECTOR).set_value(EN).run()
    english = script()
    assert portuguese != english

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to execute the accessibility script")

    # Run the emitted script with the attributes of Streamlit controls.
    fixture = """
    const assert = require("node:assert/strict");
    const controls = [];
    const observers = new Set();
    class MutationObserver {
        constructor(update) { this.update = update; }
        observe() { observers.add(this); }
        disconnect() { observers.delete(this); }
    }
    const window = {};
    const document = {
        body: {},
        querySelector(selector) {
            return selector.includes("stDataFrame") && selector.includes("stElementToolbarButton")
                ? search : null;
        },
        querySelectorAll(selector) {
            return controls.filter(control => control.matches(selector));
        }
    };
    function control(scope, label, text, attributes = {}) {
        const leaf = {nodeType: 3, data: text};
        const item = {
            scope, label, attributes,
            firstChild: text ? leaf : null,
            cellIndex: attributes.index,
            dataset: {key: attributes.key},
            matches(selector) {
                return selector.split(",").some(part =>
                    part.includes(this.scope) && (!part.includes("[aria-label]") || this.label)
                );
            },
            getAttribute(name) {
                return name === "aria-label" ? this.label : attributes[name] ?? null;
            },
            setAttribute(name, value) {
                if (name === "aria-label") this.label = value;
                else attributes[name] = value;
            },
            removeAttribute(name) { delete attributes[name]; }
        };
        leaf.parentElement = item;
        controls.push(item);
        return item;
    }
    const open = control("stSelectbox", "Open");
    const custom = control("stButton", "Open");
    const close = control("stDialog", "Close");
    const columns = control("stElementToolbarButton", "Show/hide columns");
    const download = control("stElementToolbarButton", "Download as CSV");
    const fullscreen = control("stElementToolbarButton", "Fullscreen");
    const next = control("stDateInputCalendar", "Next month");
    const search = control("stElementToolbarButton", "Search: Open");
    const field = control("stDateInputFieldsScroller", "month, Novo prazo", "12", {
        "aria-valuetext": "12 \u2013 December"
    });
    const heading = control("stDateInputCalendar", null, "Choose date, December 2026");
    const day = control("stDateInputCalendar", "Today, Saturday, December 26, 2026 selected");
    const weekday = control("stDateInputCalendar", null, "W", {index: 3});
    const month = control("stDateInputHeaderPickerPopover", null, "December", {key: "12"});
    const data = control("stDataFrame", null, "December");
    const input = control("search-input", null);
    input.value = "Search";
    const result = control("search-result-area", null, "1 of 2 results");
    const select = control("stDataFrameColumnVisibilityMenu", "Select all", "Select all");
    const step = control("stNumberInputStepUp", "Increment");
    const column = control("stDataFrameColumnVisibilityMenu", "Search", "Search");
    """
    defaults = """
    assert.equal(input.label, "Search table");
    assert.equal(input.value, "Search");
    assert.equal(field.label, "month, Novo prazo");
    """
    checks = """
    assert.equal(open.label, "Abrir");
    assert.equal(custom.label, "Open");
    assert.equal(close.label, "Fechar");
    assert.equal(columns.label, "Mostrar ou ocultar colunas");
    assert.equal(download.label, "Baixar CSV");
    assert.equal(fullscreen.label, "Tela cheia");
    assert.equal(next.label, "Próximo mês");
    assert.equal(search.label, "Pesquisar: Open");
    assert.equal(observers.size, 1);
    assert.equal(field.label, "mês, Novo prazo");
    assert.equal(field.attributes["aria-valuetext"], "12 \u2013 dezembro");
    assert.equal(field.firstChild.data, "12");
    assert.equal(heading.firstChild.data, "Escolher data, dezembro de 2026");
    assert.equal(day.label, "Hoje, sábado, 26 de dezembro de 2026, selecionado");
    assert.equal(weekday.firstChild.data, "Q");
    assert.equal(month.firstChild.data, "dezembro");
    assert.equal(data.firstChild.data, "December");
    assert.equal(input.label, "Pesquisar na tabela");
    assert.equal(input.value, "Search");
    assert.equal(result.firstChild.data, "1 de 2 resultados");
    assert.equal(select.label, "Selecionar tudo");
    assert.equal(select.firstChild.data, "Selecionar tudo");
    assert.equal(step.label, "Aumentar");
    assert.equal(column.label, "Search");
    assert.equal(column.firstChild.data, "Search");
    const tip = control('[role="tooltip"] > [data-testid="stTooltipContent"]', null, "Search");
    const tooltip = {firstChild: tip, querySelectorAll: selector => [tip].filter(node => node.matches(selector))};
    for (const observer of observers) observer.update([{type: "childList", addedNodes: [tooltip]}]);
    assert.equal(tip.firstChild.data, "Pesquisar");
    tip.firstChild.data = "Search: Open";
    for (const observer of observers) observer.update([{type: "characterData", target: tip.firstChild}]);
    assert.equal(tip.firstChild.data, "Search: Open");
    tip.firstChild.data = "Search";
    for (const observer of observers) observer.update([{type: "characterData", target: tip.firstChild}]);
    heading.firstChild.data = "January 2027";
    for (const observer of observers) observer.update([{type: "characterData", target: heading.firstChild}]);
    assert.equal(heading.firstChild.data, "janeiro de 2027");
    const date = control("stDateInputCalendarButton", "Choose date");
    for (const observer of observers) observer.update([{type: "childList", addedNodes: [date]}]);
    assert.equal(date.label, "Escolher data");
    fullscreen.label = "Close fullscreen";
    for (const observer of observers) observer.update([{type: "attributes", target: fullscreen}]);
    assert.equal(fullscreen.label, "Sair da tela cheia");
    """
    restored = """
    assert.equal(observers.size, 1);
    assert.equal(input.label, "Search table");
    assert.equal(input.value, "Search");
    assert.equal(result.firstChild.data, "1 of 2 results");
    assert.equal(select.label, "Select all");
    assert.equal(select.firstChild.data, "Select all");
    assert.equal(step.label, "Increment");
    assert.equal(tip.firstChild.data, "Search");
    assert.equal(open.label, "Open");
    assert.equal(search.label, "Search: Open");
    assert.equal(date.label, "Choose date");
    assert.equal(fullscreen.label, "Close fullscreen");
    assert.equal(field.label, "month, Novo prazo");
    assert.equal(field.attributes["aria-valuetext"], "12 \u2013 December");
    assert.equal(heading.firstChild.data, "January 2027");
    assert.equal(day.label, "Today, Saturday, December 26, 2026 selected");
    assert.equal(month.firstChild.data, "December");
    """
    subprocess.run(
        [node], input=fixture + english + defaults + portuguese + portuguese + checks + english + restored,
        text=True, check=True, timeout=10,
    )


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
