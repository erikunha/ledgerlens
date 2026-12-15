"""Session history in PostgreSQL: persistence per session, a token window and a summary that keeps ids.

What they guarantee, and why: each session has its own history and survives a new object (the integrator
keeps state per `thread_id`); when the conversation goes past the token budget, the most recent exchanges
stay verbatim and the old ones become a summary; and the summary does not lose the identifiers or the dates,
because a summary that forgets TX-2048 makes the agent go wrong later.

The test budget is small on purpose: the mechanism is what is under test, and the project default
(`max_tokens` of 2000) is what runs in the integrator.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Event
from uuid import uuid4

import psycopg
import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from ledgerlens.memory.history import PostgresChatHistory, get_session_history
from ledgerlens.offline import ScriptedChatModel

DATABASE_ENV = "LEDGERLENS_DATABASE_URL"

OLD_QUESTION = HumanMessage(
    "I want the full history of TX-2048, with the dates 2026-10-15 and 2026-10-20, every amount and the reason "
    "for the FX difference on the refund."
)
OLD_ANSWER = AIMessage(
    "TX-2048 was captured on 2026-10-15 and refunded on 2026-10-20, with a 17.48 BRL difference in the amount paid."
)
RECENT_QUESTION = HumanMessage("And now?")
RECENT_ANSWER = AIMessage("Done.")


@pytest.fixture
def chat_store() -> str:
    dsn = os.getenv(DATABASE_ENV)
    if not dsn:
        pytest.skip(f"{DATABASE_ENV} is required for PostgreSQL history tests")
    return dsn


def _rows(dsn: str, db_path: Path) -> list[tuple[str, dict]]:
    scope = "path:" + sha256(os.fsencode(db_path.resolve())).hexdigest()
    with psycopg.connect(dsn) as connection:
        return connection.execute(
            "SELECT kind, message FROM ledgerlens_chat.messages WHERE scope = %s AND session_id = %s ORDER BY id",
            (scope, "s1"),
        ).fetchall()


def _history_with_one_condensation(tmp_path: Path) -> PostgresChatHistory:
    """A history with a tight budget and four messages of a long conversation."""
    history = PostgresChatHistory(
        "s1",
        tmp_path / "history.db",
        max_tokens=40,
        model=ScriptedChatModel(script=["Summary of the support session."]),
        keep_recent=2,
    )
    history.add_messages([OLD_QUESTION, OLD_ANSWER, RECENT_QUESTION, RECENT_ANSWER])
    return history


def test_chat_history_survives_reopen_without_creating_a_file(tmp_path: Path, chat_store: str) -> None:
    db_path = tmp_path / "history.db"
    session_id = f"{uuid4().hex}'; DELETE FROM sessions; --"
    first = get_session_history(session_id, db_path=db_path)
    first.add_message(HumanMessage("What happened with TX-2048?"))
    first.add_message(AIMessage("TX-2048 was refunded in BRL."))

    assert not db_path.exists()
    again = get_session_history(session_id, db_path=tmp_path / "alias" / ".." / db_path.name)
    assert [message.content for message in again.messages] == [
        "What happened with TX-2048?",
        "TX-2048 was refunded in BRL.",
    ]

    other = get_session_history("s2", db_path=db_path)
    assert other.messages == []
    assert get_session_history(session_id, db_path=tmp_path / "other.db").messages == []
    with psycopg.connect(chat_store) as connection:
        record = connection.execute(
            "SELECT scope, created_at FROM ledgerlens_chat.sessions WHERE session_id = %s ORDER BY created_at",
            (session_id,),
        ).fetchone()
    assert record[0] == "path:" + sha256(os.fsencode(db_path.resolve())).hexdigest()
    assert record[1].tzinfo is not None


def test_the_factory_has_a_stable_default_scope(
    offline_environment: Path, monkeypatch: pytest.MonkeyPatch, chat_store: str
) -> None:
    session_id = uuid4().hex
    history = get_session_history(session_id)

    history.add_message(HumanMessage("first"))
    assert list(offline_environment.iterdir()) == []
    monkeypatch.setenv("LEDGERLENS_RUNTIME_DIR", str(offline_environment / "another-machine"))
    assert get_session_history(session_id).messages[0].content == "first"
    with psycopg.connect(chat_store) as connection:
        assert connection.execute(
            "SELECT scope FROM ledgerlens_chat.sessions WHERE session_id = %s", (session_id,)
        ).fetchone() == ("default",)


def test_a_conversation_over_the_budget_keeps_the_recent_turns_verbatim(tmp_path: Path, chat_store: str) -> None:
    history = _history_with_one_condensation(tmp_path)

    contents = [str(message.content) for message in history.messages]
    assert RECENT_QUESTION.content in contents
    assert RECENT_ANSWER.content in contents
    assert OLD_QUESTION.content not in contents


def test_the_old_turns_become_a_summary_row(tmp_path: Path, chat_store: str) -> None:
    db_path = tmp_path / "history.db"
    _history_with_one_condensation(tmp_path)

    rows = _rows(chat_store, db_path)
    summaries = [message for kind, message in rows if kind == "summary"]
    assert len(summaries) == 1
    assert summaries[0]["type"] == "system"
    assert summaries[0]["data"]["content"].startswith("Summary of the support session.")


def test_the_summary_keeps_the_named_entities(tmp_path: Path, chat_store: str) -> None:
    """The scripted summary omits the identifiers and dates, so the history adds them back."""
    history = _history_with_one_condensation(tmp_path)

    summary = next(message for message in history.messages if message.type == "system")
    assert "TX-2048" in str(summary.content)
    assert "2026-10-15" in str(summary.content)
    assert "2026-10-20" in str(summary.content)


def test_the_history_below_the_budget_is_not_summarized(tmp_path: Path, chat_store: str) -> None:
    db_path = tmp_path / "history.db"
    history = PostgresChatHistory("s1", db_path, max_tokens=2000)

    history.add_messages([HumanMessage("TX-2048"), AIMessage("Answer.")])

    assert [(kind, msg["type"], msg["data"]["content"]) for kind, msg in _rows(chat_store, db_path)] == [
        ("message", "human", "TX-2048"),
        ("message", "ai", "Answer."),
    ]


def test_clear_removes_only_the_session(tmp_path: Path, chat_store: str) -> None:
    db_path = tmp_path / "history.db"
    PostgresChatHistory("s1", db_path).add_message(HumanMessage("first"))
    history = PostgresChatHistory("s2", db_path)
    history.add_message(HumanMessage("second"))

    history.clear()

    assert history.messages == []
    assert [message.content for message in PostgresChatHistory("s1", db_path).messages] == ["first"]


def test_chat_rejects_a_dsn_as_a_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(DATABASE_ENV, raising=False)
    login = "nobody:example-secret"
    host = "invalid.test"
    for selector in (
        f"postgresql://{login}@{host}/conversation",
        "host=invalid.test user=nobody password=example-secret",
    ):
        with pytest.raises(ValueError, match="db_path") as error:
            get_session_history("s1", db_path=selector)
        assert selector not in str(error.value)


def test_missing_database_configuration_leaves_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "missing" / "history.db"
    monkeypatch.delenv(DATABASE_ENV, raising=False)
    with pytest.raises(ValueError, match=DATABASE_ENV):
        get_session_history("s1", db_path=path)
    assert not path.parent.exists()


def test_chat_tables_are_private(chat_store: str) -> None:
    with psycopg.connect(chat_store) as connection:
        assert connection.execute("SELECT to_regnamespace('ledgerlens_chat')").fetchone()[0] is not None
        roles = connection.execute(
            "SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated', 'service_role')"
        ).fetchall()
        assert {role for (role,) in roles} == {"anon", "authenticated", "service_role"}
        for (role,) in roles:
            assert connection.execute(
                "SELECT has_schema_privilege(%s, 'ledgerlens_chat', 'USAGE'), "
                "has_table_privilege(%s, 'ledgerlens_chat.messages', 'SELECT')",
                (role, role),
            ).fetchone() == (False, False)
        assert connection.execute(
            """
            SELECT has_schema_privilege('ledgerlens_supervisor', 'ledgerlens_chat', 'USAGE'),
                   has_schema_privilege('ledgerlens_supervisor', 'ledgerlens_chat', 'CREATE'),
                   has_function_privilege(
                       'ledgerlens_supervisor', 'ledgerlens_chat.lock_session(text,text)', 'EXECUTE'
                   ),
                   has_column_privilege('ledgerlens_supervisor', 'ledgerlens_chat.sessions', 'session_id', 'INSERT'),
                   has_table_privilege('ledgerlens_supervisor', 'ledgerlens_chat.messages', 'SELECT'),
                   has_table_privilege('ledgerlens_supervisor', 'ledgerlens_chat.messages', 'DELETE'),
                   has_column_privilege('ledgerlens_supervisor', 'ledgerlens_chat.messages', 'message', 'INSERT'),
                   has_column_privilege('ledgerlens_supervisor', 'ledgerlens_chat.messages', 'kind', 'UPDATE'),
                   has_column_privilege('ledgerlens_supervisor', 'ledgerlens_chat.messages', 'legacy_id', 'UPDATE')
            """
        ).fetchone() == (True, False, True, True, True, True, True, True, False)


def test_chat_batch_is_atomic(tmp_path: Path, chat_store: str) -> None:
    history = get_session_history("s1", db_path=tmp_path / "history.db")
    previous = HumanMessage("Stored.")
    history.add_message(previous)
    with pytest.raises(psycopg.errors.UntranslatableCharacter):
        history.add_messages([AIMessage("Valid part of the batch."), HumanMessage("Null character: \x00")])
    assert history.messages == [previous]


def test_chat_preserves_tool_messages(tmp_path: Path, chat_store: str) -> None:
    path = tmp_path / "history.db"
    messages = [
        SystemMessage("Instructions.", id="system-1"),
        HumanMessage([{"type": "text", "text": "Query."}], name="customer"),
        AIMessage("", tool_calls=[{"name": "lookup", "args": {"id": "TX-2048"}, "id": "lookup-1"}]),
        ToolMessage("Result.", tool_call_id="lookup-1", name="lookup", artifact={"reference": "TX-2048"}),
        AIMessage("Completed.", response_metadata={"model": "scripted"}),
    ]
    get_session_history("s1", db_path=path).add_messages(messages)
    assert get_session_history("s1", db_path=path).messages == messages


def test_chat_condensation_retains_messages(tmp_path: Path, chat_store: str) -> None:
    path = tmp_path / "history.db"
    history = PostgresChatHistory("s1", path, max_tokens=5, keep_recent=2)
    call = AIMessage("", tool_calls=[{"name": "lookup", "args": {}, "id": "lookup-1"}])
    result = ToolMessage("Result.", tool_call_id="lookup-1", artifact={"reference": "TX-2048"})
    history.add_messages([OLD_QUESTION, call, result, RECENT_ANSWER])
    assert [message.type for message in history.messages] == ["system", "ai", "tool", "ai"]
    history.add_messages([OLD_ANSWER, RECENT_QUESTION, RECENT_ANSWER, AIMessage("Closed.")])
    rows = _rows(chat_store, path)
    assert [kind for kind, _ in rows].count("summary") == 1
    assert [kind for kind, _ in rows].count("condensed") == 6
    stored_tool = next(item["data"] for kind, item in rows if kind == "condensed" and item["type"] == "tool")
    assert stored_tool["tool_call_id"] == "lookup-1"
    assert stored_tool["artifact"] == {"reference": "TX-2048"}
    assert [message.content for message in history.messages[1:]] == ["Done.", "Closed."]


def test_chat_concurrent_writers(tmp_path: Path, chat_store: str) -> None:
    path = tmp_path / "history.db"
    counting = Event()
    release = Event()
    second_started = Event()

    def count(messages: list[BaseMessage]) -> int:
        counting.set()
        assert release.wait(timeout=10)
        return len(messages)

    first = PostgresChatHistory("s1", path, max_tokens=1, keep_recent=1, token_counter=count)
    second = PostgresChatHistory("s1", path, max_tokens=1, keep_recent=1)

    def append_second() -> None:
        second_started.set()
        second.add_messages([HumanMessage("Turn 2"), AIMessage("Answer 2")])

    with ThreadPoolExecutor(max_workers=2) as pool:
        writing = pool.submit(first.add_messages, [HumanMessage("Turn 1"), AIMessage("Answer 1")])
        try:
            assert counting.wait(timeout=10)
            queued = pool.submit(append_second)
            assert second_started.wait(timeout=10)
            with pytest.raises(TimeoutError):
                queued.result(timeout=0.25)
            unrelated = get_session_history("unrelated", db_path=path)
            unrelated.add_message(AIMessage("Independent."))
            assert unrelated.messages[0].content == "Independent."
        finally:
            release.set()
        writing.result(timeout=10)
        queued.result(timeout=10)

    rows = [msg["data"]["content"] for kind, msg in _rows(chat_store, path) if kind != "summary"]
    assert rows == ["Turn 1", "Answer 1", "Turn 2", "Answer 2"]
    assert [message.type for message in second.messages] == ["system", "ai"]
    assert second.messages[-1].content == "Answer 2"
