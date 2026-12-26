"""Keep the editable investigation ahead of optional examples so the next action is visible."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tests.app.test_streamlit import ask_button

APP = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"


def test_narrow_dropdown_wraps_labels_without_resizing_virtual_rows():
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    style = next(item.proto.body for item in page.get("html") if "<style>" in item.proto.body)
    mobile = " ".join(style.split()).split("@media (max-width: 640px) {", 1)[1].split("@media", 1)[0]
    row = '[data-testid="stSelectboxVirtualDropdown"] [role="option"]:not([aria-setsize])'
    assert f"{row} {{ height: auto; min-height: 2.5rem; }}" in mobile
    assert f"{row} [data-item-hl] {{ height: auto; white-space: normal; overflow-wrap: anywhere;" in mobile


def test_rerun_hides_only_stale_outputs_and_actions():
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    style = next(item.proto.body for item in page.get("html") if "<style>" in item.proto.body)
    selector = (
        '.block-container:has(.st-key-review-top, .st-key-brand) .stElementContainer[data-stale="true"]'
        ":not( [data-retained], .st-key-demo-navigation *, "
        ":has(input, textarea, select, .stSpinner, .stCacheSpinner, .stProgress))"
    )
    compact = " ".join(style.split())
    assert f"{selector} {{ display: none; }}" in compact
    stale_chat = '.st-key-chat .stChatMessage:has(.stElementContainer[data-stale="true"]:not([data-retained]))'
    assert f"{stale_chat} {{ display: none; }}" in compact
    stale_preview = '.st-key-simulator-decision .stElementContainer[data-stale="true"]:not([data-retained])'
    assert f"{stale_preview} {{ display: none; }}" in compact


@pytest.mark.parametrize("view", ["recordings", "proof-artifacts", "project-details"])
def test_artifact_rerun_hides_stale_results_and_controls(view):
    page = AppTest.from_file(str(APP), default_timeout=60)
    page.query_params["view"] = view
    page.run()
    assert not page.exception
    if view == "recordings":
        anchor = page.radio(key="recording_kind")
    else:
        anchor = page.selectbox(key="proof_recording")
    style = next(item.proto.body for item in page.get("html") if "<style>" in item.proto.body)
    scopes = ".st-key-recording_kind, .st-key-proof_recording"
    assert f".st-key-{anchor.key}" in scopes.split(", ")
    selector = (
        f'.block-container:has({scopes}) .stElementContainer[data-stale="true"]'
        ":not( [data-retained], .st-key-demo-navigation *, "
        ":has(h1, .stSpinner, .stCacheSpinner, .stProgress))"
    )
    compact = " ".join(style.split())
    assert f"{selector} {{ display: none; }}" in compact
    stale_panel = (
        f'.block-container:has({scopes}) [data-testid="stExpander"]:has(.stElementContainer)'
        ':not([data-retained], :has( .stElementContainer:not([data-stale="true"]), '
        "[data-retained], .stSpinner, .stCacheSpinner, .stProgress))"
    )
    assert f"{stale_panel} {{ display: none; }}" in compact


def test_featured_draft_and_composer_precede_more_questions():
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    featured = page.button(key="featured")
    assert featured.label == "Use this question"
    controls = list(page.main)
    assert controls.index(page.text_area(key="draft")) < controls.index(page.button(key="suggestion-0"))
    question = next(heading.value for heading in page.subheader if "TX-2048" in heading.value)
    page.text_area(key="draft").set_value("My unsent draft").run()
    page.button(key="featured").click().run()
    assert page.text_area(key="draft").value == question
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
        page.text_area(key="draft").set_value(starting_draft).run()
        assert page.text_area(key="draft").value == starting_draft
    assert not page.chat_message
    page.text_area(key="draft").set_value(question)
    page.button(key="send").click().run()
    assert not page.exception
    turn = page.session_state["turns"][0]
    assert turn["question"] == question
    assert turn["selected"] == selected
    assert ("They picked TX-2048" in turn["context"]) == bool(selected)


def test_sending_the_unchanged_refund_draft_keeps_its_record():
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    ask_button(page, "R-0731", tab="refunds").click().run()
    assert "R-0731" not in page.text_area(key="draft").value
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


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_composer_stays_above_answer_and_preserves_edited_draft(locale):
    page = AppTest.from_file(str(APP), default_timeout=60)
    page.query_params["lang"] = locale
    page.run()
    page.text_area(key="draft").set_value("Draft").run()
    page.button(key="featured").click().run()
    suggestion = page.text_area(key="draft").value
    assert suggestion != "Draft"
    edited = suggestion + "?"
    page.text_area(key="draft").set_value(edited).run()
    assert page.text_area(key="draft").value == edited
    page.button(key="featured").click().run()
    assert page.text_area(key="draft").value == suggestion
    page.button(key="send").click().run()
    assert not page.exception
    controls = list(page.main)
    assert controls.index(page.text_area(key="draft")) < controls.index(page.chat_message[0])


def test_all_page_expanders_start_open():
    import ast

    closed = []
    for path in sorted(APP.parent.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "expander":
                if not any(
                    kw.arg == "expanded" and isinstance(kw.value, ast.Constant) and kw.value.value is True
                    for kw in node.keywords
                ):
                    closed.append(f"{path.name}:{node.lineno}")
    assert not closed, f"All page expanders must start open: {', '.join(closed)}"


def test_account_statement_starts_below_investigation_at_full_width():
    import ast

    tree = ast.parse(APP.read_text(encoding="utf-8"))
    payments = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "render_payments")
    help_row = next(
        node
        for node in payments.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and getattr(node.value.func, "attr", "") == "container"
        and any(
            kw.arg == "key" and isinstance(kw.value, ast.Constant) and kw.value.value == "help"
            for kw in node.value.keywords
        )
    )
    statement_row = next(
        node
        for node in payments.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and getattr(node.value.func, "attr", "") == "container"
        and any(
            kw.arg == "key" and isinstance(kw.value, ast.Constant) and kw.value.value == "account-statement"
            for kw in node.value.keywords
        )
    )
    assert help_row.lineno < statement_row.lineno, "The statement must follow the investigation on its own row"


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_statement_and_active_account_sections(locale):
    page = AppTest.from_file(str(APP), default_timeout=60)
    page.query_params["lang"] = locale
    page.run()
    assert not page.exception
    sections = [list(section) for section in page.main.children.values()]
    draft = page.text_area(key="draft")
    search = page.text_input(key="f_search")
    account_metric = page.metric[0]
    composer_section = next(i for i, section in enumerate(sections) if draft in section)
    statement_section = next(i for i, section in enumerate(sections) if search in section)
    account_section = next(i for i, section in enumerate(sections) if account_metric in section)
    assert composer_section < statement_section, "The statement must follow the investigation on its own row"
    assert account_section < statement_section
    account_id = page.session_state["account"]
    identities = [markdown for markdown in page.markdown if f", {account_id}]" in markdown.value]
    assert len(identities) == 1
    picker = page.selectbox(key="account")
    if locale == "pt-BR":
        assert page.get("popover")[0].proto.popover.label == "Trocar conta"
    picker_section = next(section for section in sections if picker in section)
    assert identities[0] in picker_section, "The active account belongs beside the account switcher"
    ask_button(page, "TX-2048").click().run()
    assert page.text_area(key="draft").value
    assert not page.chat_message


def test_page_switch_reveals_navigation_once():
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    page.button(key="nav-recordings").click().run()
    assert not page.exception
    assert any("scrollTo(" in item.proto.body for item in page.get("html"))
    page.run()
    assert not any("scrollTo(" in item.proto.body for item in page.get("html"))


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_multiline_question_and_examples_share_only_the_input_row(locale):
    page = AppTest.from_file(str(APP), default_timeout=60)
    page.query_params["lang"] = locale
    page.run()
    editor = next(col for col in page.columns if page.text_area(key="draft") in list(col))
    examples = next(col for col in page.columns if page.button(key="featured") in list(col))
    assert editor is not examples
    assert page.button(key="send") in list(editor)
    assert page.toggle(key="observer") in list(editor)
    assert page.button(key="suggestion-0") in list(examples)
    draft = "TX-2048\nEUR 100\nBRL 549,31"
    page.text_area(key="draft").set_value(draft).run()
    assert page.text_area(key="draft").value == draft
    assert not page.chat_message
    page.button(key="send").click().run()
    assert page.session_state["turns"][0]["question"] == draft
    assert all(page.chat_message[0] not in list(col) for col in page.columns)
