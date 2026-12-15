"""Keep the editable investigation ahead of optional examples so the next action is visible."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tests.app.test_streamlit import ask_button

APP = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"


def test_featured_draft_and_composer_precede_more_questions():
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    featured = page.button(key="featured")
    assert featured.label == "Use this question"
    controls = list(page.main)
    assert controls.index(page.text_input(key="draft")) < controls.index(page.button(key="suggestion-0"))
    question = next(heading.value for heading in page.subheader if "TX-2048" in heading.value)
    page.text_input(key="draft").set_value("My unsent draft").run()
    page.button(key="featured").click().run()
    assert page.text_input(key="draft").value == question
    assert not page.chat_message


def test_prefilled_question_has_no_separate_selection_controls():
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    page.button(key="featured").click().run()
    assert not any("from your activity" in caption.value for caption in page.caption)
    assert not any(button.key == "clear-selection" for button in page.button)


@pytest.mark.parametrize(
    ("starting_draft", "question", "selected"),
    [
        (None, "What is the status of refund R-0731?", []),
        (None, "When was TX-2048 paid?", ["TX-2048"]),
        (None, "How are refund amounts calculated?", []),
        ("", "When was TX-2048 paid?", []),
    ],
)
def test_sending_an_edited_question_uses_only_its_current_selection(starting_draft, question, selected):
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    ask_button(page, "TX-2048").click().run()
    if starting_draft is not None:
        page.text_input(key="draft").set_value(starting_draft).run()
        assert page.text_input(key="draft").value == starting_draft
    assert not page.chat_message
    page.text_input(key="draft").set_value(question)
    page.button(key="send").click().run()
    assert not page.exception
    turn = page.session_state["turns"][0]
    assert turn["question"] == question
    assert turn["selected"] == selected
    assert ("They picked TX-2048" in turn["context"]) == bool(selected)


def test_sending_the_unchanged_refund_draft_keeps_its_record():
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    ask_button(page, "R-0731", tab="refunds").click().run()
    assert "R-0731" not in page.text_input(key="draft").value
    page.button(key="send").click().run()
    turn = page.session_state["turns"][0]
    assert "They picked R-0731" in turn["context"]


def _horizontal_with_blocks(tree):
    import ast

    for node in ast.walk(tree):
        if isinstance(node, ast.With):
            for item in node.items:
                call = item.context_expr
                if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "container":
                    if any(
                        kw.arg == "horizontal" and getattr(kw.value, "value", False) is True for kw in call.keywords
                    ):
                        yield node


def test_featured_actions_share_one_row():
    import ast

    app_path = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"
    tree = ast.parse(app_path.read_text(encoding="utf-8"))
    for block in _horizontal_with_blocks(tree):
        keys = {
            kw.value.value
            for node in ast.walk(block)
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "button"
            for kw in node.keywords
            if kw.arg == "key" and isinstance(kw.value, ast.Constant)
        }
        if {"featured", "explore-featured"} <= keys:
            return
    raise AssertionError("'Use this question' and 'Explore data' must sit in one horizontal container")
