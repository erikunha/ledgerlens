"""Check account isolation when navigating away from Payments and returning."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"


def test_returning_to_payments_preserves_the_selected_account(monkeypatch):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.selectbox(key="account").set_value("M-03").run()
    for label in ("Recordings", "Project details", "Explore data", "Investigations"):
        next(button for button in page.button if button.label == label).click().run()
        assert page.query_params["view"] == label.lower().replace(" ", "-")
        assert not page.exception
    assert page.selectbox(key="account").value == "M-03"


def test_featured_refund_opens_an_editable_draft_and_matching_recorded_proof(monkeypatch):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.button(key="featured").click().run()
    assert "TX-2048" in page.text_area(key="draft").value
    assert not page.session_state["turns"]
    page.button(key="recording-link").click().run()
    assert page.selectbox(key="recording_scenario").value == "S01"
    page.button(key="open_recording_proof").click().run()
    assert page.selectbox(key="proof_recording").value == ("replay", "S01")
    assert not page.exception


@pytest.mark.parametrize("lang", ["en", "pt-BR"])
def test_missing_payment_hides_unrelated_case_links(monkeypatch, lang):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params["lang"] = lang
    page.run()
    assert page.selectbox(key="account").value == "C-0412"
    assert page.button(key="recording-link")
    assert page.button(key="sandbox-link")
    next(button for button in page.button if "TX-9999" in button.label).click().run()
    page.button(key="send").click().run()
    assert not page.exception
    assert "TX-9999" in page.chat_message[-1].markdown[0].value
    assert {"recording-link", "sandbox-link"}.isdisjoint(button.key for button in page.button)


@pytest.mark.parametrize("lang", ["en", "pt-BR"])
@pytest.mark.parametrize("destination", ["recording-link", "sandbox-link"])
def test_case_links_open_the_selected_scenario(monkeypatch, lang, destination):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params["lang"] = lang
    page.run()
    page.button(key="featured").click().run()
    page.button(key="send").click().run()
    assert page.button(key="recording-link")
    assert page.button(key="sandbox-link")
    page.button(key="sandbox-link").click().run()
    assert page.selectbox(key="sandbox_case").value == "S01"
    page.button(key="nav-investigations").click().run()
    page.selectbox(key="account").set_value("M-05").run()
    next(button for button in page.button if "TX-2030" in button.label).click().run()
    page.button(key="send").click().run()
    page.button(key=destination).click().run()
    assert not page.exception
    selector = "recording_scenario" if destination == "recording-link" else "sandbox_case"
    assert page.selectbox(key=selector).value == "S07"


def test_dispute_links_to_a_recording_without_promising_a_calculation(monkeypatch):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.selectbox(key="account").set_value("M-09").run()
    link = page.button(key="recording-link")
    assert link.label == "See the recording"
    link.click().run()
    assert page.selectbox(key="recording_scenario").value == "S03"


def test_both_modes_share_the_editable_payment_question(monkeypatch):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.button(key="featured").click().run()
    page.text_area(key="draft").set_value("My edited refund question").run()
    assert page.button(key="use-openai").label == "Why is OpenAI unavailable?"
    assert not any("connect your OpenAI key" in item.value for item in page.caption)
    page.button(key="use-openai").click().run()
    assert page.text_area(key="draft").value == "My edited refund question"
    assert page.session_state["investigation_mode"] == "Scripted demo"
    assert any("Scripted demo · No API charges" in item.value for item in page.markdown)
    assert not page.button(key="send").disabled
    assert page.session_state["turns"] == []


@pytest.mark.parametrize("unknown", ["Replay", "Live", "Payments", "invalid"])
def test_unknown_view_falls_back_to_investigations(monkeypatch, unknown):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params["view"] = unknown
    page.run()
    assert page.session_state["investigation_mode"] == "Scripted demo"
    assert page.selectbox(key="account").value == "C-0412"
    assert page.button(key="featured")
    assert not page.button(key="send").disabled
    assert page.query_params["view"] == "investigations"


def test_paid_turns_keep_edited_questions_answers_and_account(monkeypatch):
    import streamlit as st

    from app import interactive_views

    submitted = []
    results = {}
    monkeypatch.setattr(interactive_views, "render_live_settings", lambda **_: True)

    def submit(scenario, account, question):
        submitted.append((scenario, account, question))
        run = str(len(submitted))
        st.session_state["live_run"] = run
        return run

    def status():
        if result := results.get(st.session_state.get("live_run")):
            st.write(result["answer"])
        return result

    monkeypatch.setattr(interactive_views, "submit_live_question", submit)
    monkeypatch.setattr(interactive_views, "render_live_status", status)
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.button(key="featured").click().run()
    page.session_state["credential"] = {"handle": "test"}
    page.session_state["live_settings"] = {"limits": {}}
    page.button(key="use-openai").click().run()
    page.text_area(key="draft").set_value("My edited question")
    assert page.button(key="send").label == "Send to OpenAI"
    page.button(key="send").click().run()
    assert submitted == [("S01", "C-0412", "My edited question")]
    assert page.selectbox(key="account").disabled
    assert next(button for button in page.button if button.label == "Switch to demo").disabled
    assert next(button for button in page.button if button.label == "Configure OpenAI").disabled
    assert page.button(key="send").disabled
    results["1"] = {"status": "completed", "answer": "First answer"}
    page.run()
    assert not page.selectbox(key="account").disabled
    page.text_area(key="draft").set_value("A follow-up")
    page.button(key="send").click().run()
    results["2"] = {"status": "completed", "answer": "Second answer"}
    page.run()
    assert [turn["live_result"]["answer"] for turn in page.session_state["turns"]] == ["First answer", "Second answer"]
    assert not page.exception
    page.button(key="recording-link").click().run()
    assert page.selectbox(key="recording_scenario").value == "S01"
    page.button(key="nav-investigations").click().run()
    page.selectbox(key="account").set_value("M-09").run()
    assert page.session_state["turns"] == []
    assert not any("First answer" in item.value or "Second answer" in item.value for item in page.markdown)


def test_rejected_paid_question_remains_in_the_composer(monkeypatch):
    from app import interactive_views

    monkeypatch.setattr(interactive_views, "render_live_settings", lambda **_: True)
    monkeypatch.setattr(interactive_views, "submit_live_question", lambda *_: None)
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.session_state["credential"] = {"handle": "test"}
    page.session_state["live_settings"] = {"limits": {}}
    page.button(key="use-openai").click().run()
    page.text_area(key="draft").set_value("Keep my words")
    page.button(key="send").click().run()
    assert page.text_area(key="draft").value == "Keep my words"
    assert page.session_state["turns"] == []


def test_paid_secondary_account_disables_send_for_featured_case(monkeypatch):
    from app import interactive_views

    monkeypatch.setattr(interactive_views, "render_live_settings", lambda **_: True)
    monkeypatch.setattr(interactive_views, "render_live_status", lambda: None)
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.selectbox(key="account").set_value("M-09").run()
    page.button(key="featured").click().run()
    original = page.text_area(key="draft").value
    page.session_state["credential"] = {"handle": "test"}
    page.session_state["live_settings"] = {"limits": {}}
    page.button(key="use-openai").click().run()
    assert any("OpenAI · Using your key" in item.value for item in page.markdown)
    assert page.button(key="send").disabled
    assert any("scripted answers for this account" in item.value for item in page.info)
    next(button for button in page.button if button.label == "Switch to demo").click().run()
    assert not page.button(key="send").disabled
    assert page.text_area(key="draft").value == original
    assert not page.session_state["turns"]


def test_test_message_gets_a_visible_reply_without_starting_an_investigation(monkeypatch):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.text_area(key="draft").set_value("teste")
    page.button(key="send").click().run()
    assert "Ask about a payment" in page.chat_message[-1].markdown[0].value
    assert "result" not in page.session_state["turns"][-1]


def test_featured_explorer_starts_at_payment_and_resets_on_account_switch(monkeypatch):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.button(key="explore-featured").click().run()
    assert page.query_params["view"] == "explore-data"
    assert "draft" not in [widget.key for widget in page.text_area]
    assert page.session_state["explore_payment"] == "TX-2048"
    page.button(key="nav-explore-data").click().run()
    assert page.radio(key="data_scope").value == "Current demo account"
    assert next(item.value for item in page.selectbox if item.label == "Payment scope") == "TX-2048"
    page.selectbox(key="account").set_value("M-03").run()
    assert "explore_payment" not in page.session_state
    assert not page.exception


def test_test_message_does_not_require_a_paid_snapshot_or_provider(monkeypatch):
    from app import interactive_views

    monkeypatch.setattr(interactive_views, "render_live_settings", lambda **_: True)
    monkeypatch.setattr(interactive_views, "submit_live_question", lambda *_: pytest.fail("unexpected provider call"))
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.selectbox(key="account").set_value("M-09").run()
    page.session_state["credential"] = {"handle": "test"}
    page.session_state["live_settings"] = {"limits": {}}
    page.button(key="use-openai").click().run()
    page.text_area(key="draft").set_value("teste").run()
    assert not page.button(key="send").disabled
    page.button(key="send").click().run()
    assert not page.exception
    assert "Ask about a payment" in page.chat_message[-1].markdown[0].value


def test_data_navigation_defaults_to_the_complete_sample(monkeypatch):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30).run()
    page.button(key="nav-explore-data").click().run()
    assert not page.exception
    assert page.session_state["data_scope"] == "Full sample database"
    payment = next(widget for widget in page.selectbox if widget.label == "Payment scope")
    assert len(payment.options) == 2117
    assert "nav-evaluation" not in [item.key for item in page.button]
    page.button(key="nav-project-details").click().run()
    assert page.query_params["view"] == "project-details"
    assert not page.exception


@pytest.mark.parametrize(
    "slug",
    [
        "investigations",
        "explore-data",
        "recordings",
        "project-details",
        "case-simulator",
        "evaluation",
        "proof-artifacts",
        "engineering",
    ],
)
def test_canonical_view_preserves_case(monkeypatch, slug):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params.update(view=slug, case="S01")
    page.run()
    assert page.query_params["view"] in (slug, [slug])
    assert page.query_params["case"] in ("S01", ["S01"])
    assert not page.exception


def test_legacy_simulator_keeps_case_and_marks_its_navigation_active():
    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params.update(view="visitor-sandbox", case="S03")
    page.run()
    assert not page.exception
    assert page.query_params["view"] == "case-simulator"
    assert page.selectbox[0].value == "S03"
    assert page.button(key="nav-case-simulator").proto.type == "primary"
    assert page.title[0].value == "Case simulator"


@pytest.mark.parametrize("view", ["evaluation", "proof-artifacts", "engineering"])
def test_project_detail_routes_highlight_project_navigation(view):
    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params["view"] = view
    page.run()
    assert not page.exception
    assert page.button(key="nav-project-details").proto.type == "primary"
