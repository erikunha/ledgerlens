"""Streamlit page: shows the answer with the agent's trace, and keeps the conversation.

What they guarantee, and why: (a) a question typed in the chat becomes an answer under a live trace of the
investigation (the run tree: triage, each model and tool call, the verdict per claim and escalation), which
shows a summary above the expanded details and stays with the message; (b) the second question of the same session
continues the first (the history stays on screen and the conversation uses the same `thread_id`); (c) the Help panel
identifies the scripted demo when Live is enabled; (d) a suggestion fills the field, and the submitted text
goes to the agent; (e) the page reads like a portal: the signed-in account's statement, an "Ask" per
line that only fills the box, the account and the line picked reaching the agent as context, and, after an answer,
the trace with the generated SQL and a mark on the lines the agent read. The agent comes in through
`session_state`, with the scripted model, so the test depends on no model and no network.
"""

from __future__ import annotations

from pathlib import Path

import psycopg
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from ledgerlens.agents import integrator as integrator_module
from ledgerlens.classic_store import DATABASE_ENV
from ledgerlens.offline import text_message
from ledgerlens.schemas import InvestigationResult
from ledgerlens.sim.projector import create_database
from tests.agents.test_integrator import (  # noqa: F401  (reused fixtures)
    S01,
    cases,
    embeddings,
    index_root,
    integrator_for,
    ledger_db,
    s01_script,
    supporting_verifier,
)

APP = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"
QUESTION = S01["questions"][0]


def send(app: AppTest, text: str) -> AppTest:
    """Types in the question box and presses Send."""
    app.text_area(key="draft").set_value(text)
    return app.button(key="send").click().run()


def draft(app: AppTest) -> str:
    return app.text_area(key="draft").value


def suggestion(app: AppTest, text: str):
    return next(b for b in app.button if b.label == text)


def page_text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption] + [w.value for w in at.warning]
    return "\n".join(parts).replace("\\_", "_")  # trace names come with `_` escaped for Markdown


def answer_of(app: AppTest, index: int = 1) -> str:
    """The answer text in an assistant message: the first Markdown outside the trace."""
    message = app.chat_message[index]
    inside = {id(m) for status in message.status for m in status.markdown}
    return next(m.value for m in message.markdown if id(m) not in inside)


def trace_headers(app: AppTest, index: int = 1) -> str:
    """The headers of the trace nodes in an assistant message (`run_type · name · latency`)."""
    return "\n".join(m.value for m in app.chat_message[index].status[0].markdown).replace("\\_", "_")


def trace_json(app: AppTest, index: int = 1) -> str:
    """The JSON of every span of the trace, together."""
    return "\n".join(j.value for j in app.chat_message[index].status[0].json)


def verifier(result: InvestigationResult, *, nli=None) -> InvestigationResult:
    """Supports the turn with evidence; a turn with no tool (just conversation) has no claims."""
    return supporting_verifier([])(result) if result.evidence else result


@pytest.fixture
def at(ledger_db: Path, index_root: Path, cases) -> AppTest:  # noqa: F811
    script = s01_script() + [text_message("It was TX-2048.")]
    agent = integrator_for(ledger_db, index_root, cases, script, verifier=verifier)
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.session_state["agent"] = agent
    app.session_state["observer"] = True  # "Show the agent trace", the default
    return app.run()


def test_the_page_starts_empty_with_the_mode_and_examples(at: AppTest) -> None:
    assert not at.exception
    text = page_text(at)
    assert "scripted demo · no api charges" in text.lower()
    assert any(QUESTION == h.value for h in at.subheader)
    assert len(at.chat_message) == 0


@pytest.mark.parametrize(
    ("page", "data_scope", "read", "recovered_control"),
    [
        ("investigations", None, "ledgerlens.api.accounts.account_statement", "Signed in as"),
        ("explore-data", "Full sample database", "app.data_explorer.explore_rows", "Payment scope"),
        ("explore-data", "Current demo account", "app.data_explorer.explore_rows", "Payment scope"),
    ],
)
def test_portal_recovers_when_postgres_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, page: str, data_scope: str | None, read: str, recovered_control: str
) -> None:
    from importlib import import_module

    module_name, read_name = read.rsplit(".", maxsplit=1)
    module = import_module(module_name)
    read_ledger = getattr(module, read_name)
    available = False
    connection_detail = "connection failed at test-ledger.invalid:5432"

    def read_during_outage(*args, **kwargs):
        if not available:
            raise psycopg.OperationalError(connection_detail)
        return read_ledger(*args, **kwargs)

    monkeypatch.setattr(module, read_name, read_during_outage)
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.query_params["view"] = page
    if data_scope is not None:
        app.session_state["data_scope"] = data_scope
    app.run()

    assert not app.exception, [error.message for error in app.exception]
    assert len(app.error) == 1
    assert "Check the PostgreSQL connection" in app.error[0].value
    assert connection_detail not in app.error[0].value
    assert not app.button(key="nav-project-details").disabled

    available = True
    suggestion(app, "Retry").click().run()
    assert not app.error and not app.exception
    assert app.query_params["view"] == page
    assert any(widget.label == recovered_control for widget in app.selectbox)
    assert not any(button.label == "Retry" for button in app.button)


def test_explorer_recovers_after_record_click_when_postgres_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ledgerlens.api import accounts

    read_statement = accounts.account_statement
    available = True
    connection_detail = "connection lost at test-ledger.invalid:5432"

    def read_during_outage(*args, **kwargs):
        if not available:
            raise psycopg.OperationalError(connection_detail)
        return read_statement(*args, **kwargs)

    monkeypatch.setattr(accounts, "account_statement", read_during_outage)
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.query_params["view"] = "explore-data"
    app.session_state["data_scope"] = "Current demo account"
    app.session_state["explore_payment"] = "TX-2048"
    app.run()
    record = next(widget for widget in app.selectbox if widget.label == "Record to inspect")
    record.select("TX-2048").run()

    available = False
    suggestion(app, "Ask about this record").click().run()
    assert not app.exception, [error.message for error in app.exception]
    assert app.query_params["view"] == "explore-data"
    assert len(app.error) == 1
    assert "Ask about this record again" in app.error[0].value
    assert connection_detail not in app.error[0].value

    available = True
    suggestion(app, "Ask about this record").click().run()
    assert not app.exception and not app.error
    assert app.query_params["view"] == "investigations"
    assert "TX-2048" in draft(app)
    app.button(key="explore-featured").click().run()
    assert not app.exception and not app.error


@pytest.mark.parametrize("page", ["investigations", "explore-data"])
def test_portal_handles_unavailable_postgres_configuration(monkeypatch: pytest.MonkeyPatch, page: str) -> None:
    monkeypatch.delenv(DATABASE_ENV, raising=False)
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.query_params["view"] = page
    app.run()

    assert not app.exception, [error.message for error in app.exception]
    assert len(app.error) == 1
    assert "Check the PostgreSQL connection" in app.error[0].value
    assert not suggestion(app, "Retry").disabled


@pytest.mark.parametrize("page", ["investigations", "explore-data"])
def test_account_pages_show_when_no_demo_accounts_are_available(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, page: str
) -> None:
    monkeypatch.setenv(DATABASE_ENV, "postgresql://unused.invalid/demo")
    monkeypatch.setattr("ledgerlens.eval.dataset.build_sample_ledger", lambda _: tmp_path / "sample.ref.json")
    monkeypatch.setattr("ledgerlens.api.accounts.load_accounts", lambda *_: [])
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.query_params["view"] = page
    app.session_state["data_scope"] = "Current demo account"
    app.run()

    assert not app.exception, [error.message for error in app.exception]
    assert not app.error
    assert [notice.value for notice in app.warning] == ["No demo accounts are available in the sample ledger."]
    assert not any(widget.label == "Signed in as" for widget in app.selectbox)


def test_a_question_shows_answer_tool_calls_and_verdicts(at: AppTest) -> None:
    send(at, QUESTION)
    assert not at.exception
    text = page_text(at)
    truth = S01["truth"]
    assert QUESTION in text
    assert truth["refund_brl"] in text  # the answer
    for tool in S01["expected_tools"]:  # the tool calls, in order
        assert tool in text
    assert text.index("query_ledger") < text.index("calculate")
    assert "**CL1** · :green[supported]" in text  # the verdict, in the trace


def test_the_second_turn_keeps_the_first_on_screen(at: AppTest) -> None:
    send(at, QUESTION)
    send(at, "And which transaction did I just ask about?")
    assert not at.exception
    text = page_text(at)
    assert QUESTION in text and "And which transaction" in text
    assert len(at.chat_message) == 4  # two questions and two answers
    assert len(at.session_state["turns"]) == 2
    first, second = (turn["result"].session_id for turn in at.session_state["turns"])
    assert first == second  # the same session


def test_a_suggestion_fills_the_input_and_does_not_investigate(at: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(integrator_module, "investigate", lambda agent, question, **kw: calls.append(question))
    at.button(key="featured").click().run()
    assert not at.exception
    assert draft(at) == QUESTION
    assert calls == [] and at.session_state["turns"] == []
    assert len(at.chat_message) == 0


def test_an_edited_suggestion_is_sent_as_edited_and_the_input_clears(
    at: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    investigate = integrator_module.investigate

    def spy(agent, question, **kw):
        sent.append(question)
        return investigate(agent, question, **kw)

    monkeypatch.setattr(integrator_module, "investigate", spy)
    at.button(key="featured").click().run()
    edited = QUESTION + " Detail the rate."
    send(at, edited)
    assert not at.exception
    assert sent == [edited]
    assert draft(at) == ""
    assert S01["truth"]["refund_brl"] in page_text(at)


def test_free_typed_text_is_sent_as_typed(at: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    investigate = integrator_module.investigate
    monkeypatch.setattr(
        integrator_module,
        "investigate",
        lambda agent, q, **kw: (sent.append(q), investigate(agent, q, **kw))[1],
    )
    send(at, "  And the deadline?  ")
    assert sent == ["And the deadline?"]
    assert draft(at) == ""


def test_an_empty_input_sends_nothing(at: AppTest) -> None:
    send(at, "   ")
    assert any("Type a question" in i.value for i in at.info)
    assert not at.exception
    assert at.session_state["turns"] == []


def test_suggested_ids_exist_in_the_sample_manifest(at: AppTest) -> None:
    import json
    import re

    manifest = json.loads((APP.parents[1] / "data" / "scenarios.json").read_text(encoding="utf-8"))
    known = {i for ids in manifest["reserved_ids"].values() for i in ids}
    labels = [b.label for b in at.button if b.key and b.key.startswith("suggestion-")]
    assert QUESTION not in labels
    labels.append(next(h.value for h in at.subheader if h.value == QUESTION))
    assert 2 <= len(labels) <= 4
    for label in labels:
        for ident in re.findall(r"\b(?:TX|CB|ST|C|M|R)-\d{2,4}\b", label):
            assert ident in known, (ident, label)


def test_payments_stays_scripted_when_live_is_enabled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def unexpected(*args, **kwargs):
        pytest.fail("Payments must never request configured inference.")

    configured_db = tmp_path / "operator.ref.json"
    create_database(configured_db).close()
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    monkeypatch.setenv("LEDGERLENS_LEDGER_DB", str(configured_db))
    for target in (
        "ledgerlens.agents.integrator.get_chat_model",
        "ledgerlens.tools.policies.get_chat_model",
        "ledgerlens.tools.policies.get_embeddings",
        "ledgerlens.memory.long_term.get_embeddings",
        "ledgerlens.verify.nli.get_nli",
    ):
        monkeypatch.setattr(target, unexpected)
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    assert not page.exception
    assert "Try a suggested question for a scripted answer" in page_text(page)
    send(page, QUESTION)
    assert not page.exception
    assert S01["truth"]["refund_brl"] in page_text(page)
    send(page, "Unscripted question")
    assert "only answer the suggested questions" in page_text(page)


def test_without_an_injected_agent_the_offline_page_answers_the_example_and_refuses_the_rest() -> None:
    app = AppTest.from_file(str(APP), default_timeout=300)
    app.session_state["observer"] = True
    app.run()
    assert not app.exception
    send(app, QUESTION)
    assert not app.exception
    text = page_text(app)
    assert S01["truth"]["refund_brl"] in text and ":green[supported]" in text and "`tool` · **calculate**" in text
    send(app, "What is the weather today?")
    assert not app.exception
    assert "only answer the suggested questions" in page_text(app)


def test_the_question_is_on_screen_while_the_agent_investigates(at: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Online the investigation takes tens of seconds and the question only showed up when it finished."""
    shown: list[str] = []
    markdown = st.markdown

    def record(body, *args, **kwargs):
        shown.append(str(body))
        return markdown(body, *args, **kwargs)

    on_screen_when_called: list[list[str]] = []
    investigate = integrator_module.investigate

    def spy(agent, question, **kw):
        on_screen_when_called.append(list(shown))
        return investigate(agent, question, **kw)

    monkeypatch.setattr(st, "markdown", record)
    monkeypatch.setattr(integrator_module, "investigate", spy)

    send(at, QUESTION)

    assert not at.exception
    assert len(on_screen_when_called) == 1
    assert QUESTION in on_screen_when_called[0]  # already on screen when the agent starts


def test_a_suggestion_sent_is_on_screen_while_the_agent_investigates(
    at: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown: list[str] = []
    markdown = st.markdown
    monkeypatch.setattr(st, "markdown", lambda body, *a, **k: (shown.append(str(body)), markdown(body, *a, **k))[1])
    on_screen_when_called: list[list[str]] = []
    investigate = integrator_module.investigate

    def spy(agent, question, **kw):
        on_screen_when_called.append(list(shown))
        return investigate(agent, question, **kw)

    monkeypatch.setattr(integrator_module, "investigate", spy)
    at.button(key="featured").click().run()
    send(at, draft(at))
    assert QUESTION in on_screen_when_called[0]


def test_every_turn_is_drawn_once_in_order_after_the_second_question(at: AppTest) -> None:
    send(at, QUESTION)
    send(at, "And which transaction did I just ask about?")
    assert not at.exception
    assert [m.name for m in at.chat_message] == ["user", "assistant", "user", "assistant"]
    users = [m.markdown[0].value for m in at.chat_message if m.name == "user"]
    assert users == [QUESTION, "And which transaction did I just ask about?"]
    assert S01["truth"]["refund_brl"] in answer_of(at, 1)  # the answer sits under its question


# ---- the portal: account, statement, "Ask" per line, what the agent read -----------------------------------


def ask_button(app: AppTest, record_id: str, tab: str = "activity"):
    return app.button(key=f"ask-{tab}-{record_id}")


def asks(app: AppTest, tab: str = "activity") -> list[str]:
    prefix = f"ask-{tab}-"
    return [b.key.removeprefix(prefix) for b in app.button if b.key and b.key.startswith(prefix)]


def row_text(app: AppTest, record_id: str) -> str:
    """The label of the record's line: amount, title, date, status pill and marks (the id is in its details)."""
    return next((e.label for e in app.expander if any(f"`{record_id}`" in m.value for m in e.markdown)), "")


def sign_in(app: AppTest, account_id: str) -> AppTest:
    return app.selectbox(key="account").set_value(account_id).run()


def find(app: AppTest, record_id: str) -> AppTest:
    """Types the id in the statement's search box, as a person looking for one line among many."""
    return app.text_input(key="f_search").set_value(record_id).run()


def test_the_signed_in_customer_sees_only_their_own_statement(at: AppTest) -> None:
    assert at.selectbox(key="account").value == "C-0412"
    assert set(asks(at)) == {"TX-2048", "R-0731"}  # the payment and its refund, nothing from another customer
    assert asks(at, "refunds") == ["R-0731"] and asks(at, "disputes") == []
    assert not asks(at, "payouts")  # a customer has no payouts tab
    assert "Mariana Albuquerque Costa" in page_text(at)
    payment = row_text(at, "TX-2048")
    assert "Lumen Travel GmbH" in payment and "EUR 100.00" in payment and "Refunded" in payment
    assert "Oct 15, 2026" in payment
    assert any(m.value == "BRL 549.31" for m in at.markdown)  # the refund's detail: what was paid back
    assert any("1 EUR = 5.4931 BRL" in m.value for m in at.markdown)  # and the FX rate applied to it


def test_ask_on_a_line_fills_the_box_marks_the_line_and_sends_nothing(
    at: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(integrator_module, "investigate", lambda agent, question, **kw: calls.append(question))
    ask_button(at, "TX-2048").click().run()
    assert not at.exception
    assert draft(at) == QUESTION  # the planted complaint for this line, ready to edit
    assert calls == [] and at.session_state["turns"] == []
    assert "asked about" in row_text(at, "TX-2048")
    assert "asked about" not in row_text(at, "R-0731")


def test_the_account_and_the_line_picked_reach_the_agent_as_context(
    at: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    contexts: list[str | None] = []
    investigate = integrator_module.investigate

    def spy(agent, question, **kw):
        contexts.append(kw.get("context"))
        return investigate(agent, question, **kw)

    monkeypatch.setattr(integrator_module, "investigate", spy)
    ask_button(at, "TX-2048").click().run()
    send(at, draft(at))
    assert not at.exception
    assert len(contexts) == 1
    assert "customer C-0412" in contexts[0] and "TX-2048" in contexts[0]
    assert "only this account's records" in contexts[0]


def test_after_an_answer_the_trace_the_sql_and_the_lines_read_appear(at: AppTest) -> None:
    ask_button(at, "TX-2048").click().run()
    send(at, draft(at))
    assert not at.exception
    headers = trace_headers(at)
    for tool in S01["expected_tools"]:
        assert f"`tool` · **{tool}**" in headers
    sql = [c.value for c in at.chat_message[1].status[0].code if c.language == "sql"]
    assert sql and sql[0].startswith("SELECT")  # the SQL the model wrote, in view
    sql_blocks = [c for c in at.chat_message[1].status[0].code if c.language == "sql"]
    assert all(c.proto.wrap_lines for c in sql_blocks)  # long queries wrap inside the narrow Help panel
    assert '"evidence_ids"' in trace_json(at) and '"sql:1"' in trace_json(at)  # each tool's envelope
    assert any(c.value.startswith("Ledger records read: TX-2048") for c in at.chat_message[1].caption)
    assert "read by assistant" in row_text(at, "TX-2048")  # the statement line the agent read is marked
    assert "read by assistant" not in row_text(at, "R-0731")
    assert not any(e.label in ("What the assistant checked", "Evidence") for e in at.expander)  # they are in the trace


def test_the_answer_carries_a_trace_that_starts_expanded_and_survives_a_rerun(at: AppTest) -> None:
    """The processing was hidden; now each answer carries the run tree, like LangSmith's."""
    send(at, QUESTION)
    assert not at.exception
    status = at.chat_message[1].status[0]
    assert status.label.startswith("Checked 4 sources in ") and "1 claim supported" in status.label
    assert status.state == "complete" and status.proto.expanded
    headers = trace_headers(at)
    for header in (
        "`chain` · **investigate**",
        "`chain` · **triage**",
        "`chain` · **agent**",
        "`llm` · **",
        "`verifier` · **verify**",
        "`verifier` · **CL1** · :green[supported]",
        "`verifier` · **escalation**",
    ):
        assert header in headers, header
    assert headers.index("**query_ledger**") < headers.index("**calculate**") < headers.index("**verify**")
    assert ":gray[│ │ ]" in headers  # nested nodes are indented, one bar per level
    assert all(j.expanded for j in status.json)
    assert S01["truth"]["refund_brl"] in answer_of(at)  # the answer comes below the trace
    spans = at.session_state["turns"][0]["trace"]
    assert spans[0].name == "investigate" and spans[0].outputs["summary"] == status.label

    at.run()  # another run of the page: the message is drawn from the history
    assert at.chat_message[1].status[0].label == status.label
    assert "**query_ledger**" in trace_headers(at)


def test_a_failed_investigation_shows_the_error_and_keeps_the_page(
    at: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exception in the agent marks the trace as failed and leaves the conversation usable."""

    def boom(agent, question, **kw):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(integrator_module, "investigate", boom)
    send(at, QUESTION)
    assert not at.exception
    assert any("The investigation failed" in e.value for e in at.error)
    assert all("model unavailable" not in e.value for e in at.error)
    assert draft(at) == QUESTION
    at.run()
    assert at.session_state["turns"][-1]["question"] == QUESTION
    assert "Please try again" in at.chat_message[-1].markdown[0].value


@pytest.mark.parametrize(
    ("account", "record", "question"),
    [
        ("C-0412", "TX-2048", QUESTION),
        ("M-17", "TX-2048", QUESTION),
        (
            "C-0733",
            "TX-2052",
            "I was charged twice for the same amount, TX-2051 and TX-2052. Was it a duplicate charge?",
        ),
        ("M-09", "CB-0310", "What is the deadline for dispute CB-0310 and what do we need to do?"),
        ("C-0291", "CB-0310", "What is the deadline for my dispute CB-0310 and what happens next?"),
        ("M-03", "ST-0044", "How was payout ST-0044 for merchant M-03 calculated and when is it paid?"),
    ],
)
def test_each_planted_complaint_is_one_sign_in_and_one_click_away(
    at: AppTest, account: str, record: str, question: str
) -> None:
    sign_in(at, account)
    find(at, record)
    ask_button(at, record, "payouts" if record.startswith("ST-") else "activity").click().run()
    assert not at.exception
    assert draft(at) == question


def test_switching_account_starts_a_new_conversation(at: AppTest) -> None:
    send(at, QUESTION)
    first_thread = at.session_state["thread_id"]
    sign_in(at, "M-03")
    assert not at.exception
    assert at.session_state["turns"] == [] and at.session_state["thread_id"] != first_thread
    assert len(at.chat_message) == 0
    assert "Casa Verde Foods" in page_text(at)


def test_statement_filters_and_tabs_narrow_the_lines(at: AppTest) -> None:
    sign_in(at, "M-09")
    assert asks(at, "disputes") and all(i.startswith("CB-") for i in asks(at, "disputes"))
    assert asks(at, "payouts") and all(i.startswith("ST-") for i in asks(at, "payouts"))
    at.multiselect(key="f_status").set_value(["Action needed"]).run()
    shown = asks(at)
    assert "CB-0310" in shown and all(i.startswith("CB-") for i in shown)


def test_trace_is_opt_in_and_preserves_the_original_evidence(
    ledger_db: Path,  # noqa: F811  (fixtures imported from the integrator tests)
    index_root: Path,  # noqa: F811
    cases,  # noqa: F811
) -> None:
    script = s01_script()
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.session_state["agent"] = integrator_for(ledger_db, index_root, cases, script, verifier=verifier)
    app.run()
    assert app.toggle(key="observer").value is False
    app.toggle(key="observer").set_value(True).run()
    ask_button(app, "TX-2048").click().run()
    send(app, draft(app))
    assert not app.exception
    assert app.chat_message[1].status[0].label.startswith("Checked ")
    app.toggle(key="observer").set_value(False).run()  # without the trace: a support reply
    answer = answer_of(app)
    assert S01["truth"]["refund_brl"] in answer and "[sql:" not in answer and "[calc:" not in answer
    assert len(app.chat_message[1].status) == 0
    assert "read by assistant" not in row_text(app, "TX-2048") and "asked about" not in row_text(app, "TX-2048")
    assert app.session_state["turns"][0]["trace"]  # the trace stays stored with the message
    app.toggle(key="observer").set_value(True).run()
    assert app.chat_message[1].status[0].label.startswith("Checked ")
    assert "read by assistant" in row_text(app, "TX-2048")


def test_an_id_that_is_on_no_statement_is_offered_as_a_question_to_try(at: AppTest) -> None:
    labels = [b.label for b in at.button if b.key and b.key.startswith("suggestion-")]
    assert "What is the status of TX-9999?" in labels
    assert "TX-9999" not in asks(at)


def test_offline_ask_is_offered_only_on_lines_with_a_scripted_answer() -> None:
    """Offline, a line whose question has no script would only get the refusal: its button is disabled."""
    app = AppTest.from_file(str(APP), default_timeout=300).run()
    sign_in(app, "M-09")
    assert ask_button(app, "CB-0310", "disputes").disabled is False
    others = [k for k in asks(app, "disputes") if k != "CB-0310"]
    assert others and all(ask_button(app, k, "disputes").disabled for k in others)


def test_ask_confirms_where_the_question_went(at: AppTest) -> None:
    ask_button(at, "TX-2048").click().run()
    assert any("Your question is ready to review" in c.value for c in at.caption)
    assert any("Review your question" in t.value for t in at.toast)


def test_after_sending_the_line_picked_is_cleared(at: AppTest) -> None:
    ask_button(at, "TX-2048").click().run()
    send(at, draft(at))
    assert at.session_state["selected"] == []
    assert at.session_state["turns"][0]["selected"] == ["TX-2048"]


def test_offline_an_id_on_no_statement_is_answered_as_absent_with_a_scripted_triage() -> None:
    app = AppTest.from_file(str(APP), default_timeout=300).run()
    app.toggle(key="observer").set_value(True).run()
    suggestion(app, "What is the status of TX-9999?").click().run()
    send(app, draft(app))
    assert not app.exception
    assert "TX-9999" in answer_of(app)
    assert "was not found and does not exist in the ledger" in trace_json(app)
    assert "was not found in the available data" in answer_of(app)
    assert "Ledger records read" not in page_text(app)
    assert "Not on this account" not in page_text(app)
    assert '"intent": "status_lookup"' in trace_json(app)  # offline, triage is scripted too


def test_a_review_reason_is_shown_once(
    ledger_db: Path,  # noqa: F811  (fixtures imported from the integrator tests)
    index_root: Path,  # noqa: F811
    cases,  # noqa: F811
) -> None:
    """With no escalation reason, the review reason is the missing information: it used to show twice, as "Review"
    and as "Missing information". Now it lives only in the trace, in the reasons of the `escalation` span."""
    missing = "Missing evidence for: the reference rate on the payment date."

    def unsupported(result: InvestigationResult, *, nli=None) -> InvestigationResult:
        return verifier(result).model_copy(update={"missing_information": [missing], "requires_human_review": True})

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.session_state["agent"] = integrator_for(ledger_db, index_root, cases, s01_script(), verifier=unsupported)
    app.session_state["observer"] = True
    send(app.run(), QUESTION)
    assert not app.exception
    assert not [c.value for c in app.caption if missing in c.value]
    escalation = next(s for s in app.session_state["turns"][0]["trace"] if s.name == "escalation")
    assert escalation.outputs["reasons"] == [missing] and '"requires_human_review": true' in trace_json(app)


def test_repeating_a_script_keeps_the_citations_and_verdicts_aligned():
    app = AppTest.from_file(str(APP), default_timeout=60)
    app.session_state["observer"] = True
    app.run()
    app.button(key="featured").click().run()
    send(app, draft(app))
    send(app, QUESTION)
    assert not app.exception
    first, repeated = [turn["result"] for turn in app.session_state["turns"]]
    assert first.answer == repeated.answer
    for result in (first, repeated):
        assert {e.id for e in result.evidence} >= {"sql:1", "calc:1"}
        assert [v.label for v in result.verdicts] == ["supported"] * 6
        assert not result.requires_human_review


def test_missing_and_unavailable_ids_do_not_disclose_other_accounts():
    app = AppTest.from_file(str(APP), default_timeout=60)
    app.session_state["observer"] = True
    app.run()
    sign_in(app, "C-0733")
    send(app, "What is the status of TX-9999?")
    assert "TX-9999 was not found in the available data" in answer_of(app)
    assert "Ledger records read" not in page_text(app)
    assert "Not on this account" not in page_text(app)
    send(app, QUESTION)
    assert S01["truth"]["refund_brl"] not in answer_of(app, 3)
    assert "Not on this account" not in page_text(app)


def test_each_script_starts_with_a_fresh_calculator(monkeypatch, tmp_path):
    from app import streamlit_app

    monkeypatch.setattr(streamlit_app, "account_ledger", lambda _: tmp_path / "sample.ref.json")
    app = AppTest.from_string("""
import streamlit as st
from app.streamlit_app import ask_agent
from ledgerlens import demo
question = demo.account_questions("C-0412", demo.load_manifest())[0]
agent = ask_agent(question, "C-0412")
tool = next(t for t in agent.tools if t.name == "calculate")
messages, _ = demo.offline_script(question, demo.load_manifest())
args = next(c["args"] for m in messages for c in m.tool_calls if c["name"] == "calculate")
st.write(tool.invoke(args)["evidence_ids"][0])
if "previous" in st.session_state:
    st.write(str(agent.graph.checkpointer is st.session_state["previous"]))
st.session_state["previous"] = agent.graph.checkpointer
""")
    app.run()
    assert app.markdown[0].value == "calc:1"
    app.run()
    assert app.markdown[0].value == "calc:1"

    assert app.markdown[1].value == "True"


def test_other_accounts_cannot_replay_a_known_script(monkeypatch, tmp_path):
    from app import streamlit_app

    monkeypatch.setattr(streamlit_app, "account_ledger", lambda _: tmp_path / "sample.ref.json")
    app = AppTest.from_string("""
import streamlit as st
from app.streamlit_app import ask_agent
from ledgerlens import demo
question = demo.account_questions("C-0412", demo.load_manifest())[0]
ask_agent(question, "C-0733")
model = st.session_state["agents"]["C-0733"]["model"]
st.write(model.script[0].content)
""").run()
    assert app.markdown[0].value == streamlit_app.OFFLINE_REFUSAL


@pytest.mark.parametrize(("case_id", "account"), [("S01", "C-0412"), ("S13", "C-0951")])
def test_alternate_scripted_questions_follow_scenario_ownership(case_id, account):
    from app.streamlit_app import OFFLINE_REFUSAL, prepare_offline_turn
    from ledgerlens import demo
    from ledgerlens.offline import ScriptedChatModel

    manifest = demo.load_manifest()
    question = demo.scenario_of(manifest, case_id)["questions"][1]
    for owner in (account, "C-0733"):
        session = {name: ScriptedChatModel(script=[]) for name in ("triage_model", "model", "query_model")}
        prepare_offline_turn(session, question, owner)
        if owner == account:
            messages, sql = demo.offline_script(question, manifest)
            assert session["model"].script[-1].content == messages[-1].content
            assert session["query_model"].script == sql
        else:
            assert session["model"].script[0].content == OFFLINE_REFUSAL
            assert not session["query_model"].script
