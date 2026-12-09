"""Keep the editable investigation ahead of optional examples so the next action is visible."""

from pathlib import Path

from streamlit.testing.v1 import AppTest


def test_featured_draft_and_composer_precede_more_questions():
    app_path = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"
    page = AppTest.from_file(str(app_path), default_timeout=60).run()
    featured = page.button(key="featured")
    assert featured.label == "Use this question"
    controls = list(page.main)
    assert controls.index(page.text_input(key="draft")) < controls.index(page.button(key="suggestion-0"))
    featured.click().run()
    assert page.text_input(key="draft").value
    assert not page.chat_message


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
