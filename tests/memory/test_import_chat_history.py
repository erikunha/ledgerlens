"""Exercise the SQLite chat import through the operator CLI and a real PostgreSQL history."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from langchain_core.messages import HumanMessage
from psycopg.types.json import Jsonb

from ledgerlens.memory.history import DATABASE_ENV, get_session_history, history_scope

CREATED = "2026-02-13T09:30:00-03:00"
SPOKEN = "2026-02-13T09:31:00-03:00"
TOOL_CALL = {"id": "read-1", "name": "read_case", "args": {"id": "CASE-1"}, "type": "tool_call"}
SECRET_CONTENT = "synthetic-message-to-keep-out-of-output"
ROOT = Path(__file__).resolve().parents[2]
COMMAND = [sys.executable, "-m", "scripts.import_chat_history"]


@pytest.fixture
def dsn() -> str:
    value = os.getenv(DATABASE_ENV)
    if not value:
        pytest.skip(f"{DATABASE_ENV} is required for PostgreSQL import tests")
    return value


def _legacy(path: Path, sessions: list[str], messages: list[tuple]) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(
            """
            CREATE TABLE sessions (session_id TEXT PRIMARY KEY, created_at TEXT NOT NULL);
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL REFERENCES sessions(session_id),
                role TEXT NOT NULL CHECK (role IN ('human', 'ai', 'system', 'tool')),
                content TEXT NOT NULL,
                tool_calls TEXT,
                created_at TEXT NOT NULL
            );
            """
        )
        db.executemany("INSERT INTO sessions VALUES (?, ?)", ((session, CREATED) for session in sessions))
        db.executemany(
            "INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?)",
            ((row_id, sid, role, content, json.dumps(fields) if fields else None, SPOKEN)
             for row_id, sid, role, content, fields in messages),
        )


def _run(*args: str | Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*COMMAND, *map(str, args)], cwd=ROOT, text=True, capture_output=True, env=env, timeout=15, check=False
    )


def _audit(dsn: str, scope: str, session: str) -> list[tuple]:
    with psycopg.connect(dsn) as connection:
        return connection.execute(
            "SELECT legacy_id, kind, message, created_at FROM ledgerlens_chat.messages "
            "WHERE scope = %s AND session_id = %s ORDER BY id",
            (scope, session),
        ).fetchall()


def test_import_chat_history_restores_order_metadata_and_scope_without_duplicates(tmp_path: Path, dsn: str) -> None:
    source = tmp_path / "copied #history?.sqlite"
    old_path = tmp_path / "original" / "history.db"
    session = f"{uuid4()}'; --"
    empty_session = str(uuid4())
    _legacy(source, [session, empty_session], [
        (15, session, "ai", "Final answer", None),
        (11, session, "human", SECRET_CONTENT, {"condensed": True}),
        (13, session, "ai", "", {"tool_calls": [TOOL_CALL]}),
        (12, session, "system", "Summary", {"summary": True}),
        (14, session, "tool", "Tool result", {"tool_call_id": "read-1"}),
        (10, session, "system", "Old instruction", {"condensed": True}),
    ])
    original_bytes = source.read_bytes()

    first = _run(source, "--legacy-path", old_path)
    assert first.returncode == 0, first.stderr
    assert first.stdout == "Verified 2 session(s) and 6 message(s).\n"
    assert SECRET_CONTENT not in first.stdout + first.stderr
    assert source.read_bytes() == original_bytes
    assert not old_path.exists()
    first_audit = _audit(dsn, history_scope(old_path), session)
    assert [(row[0], row[1]) for row in first_audit] == [
        (10, "condensed"), (11, "condensed"), (12, "summary"), (13, "message"), (14, "message"), (15, "message")
    ]
    assert [row[2]["data"]["content"] for row in first_audit] == [
        "Old instruction", SECRET_CONTENT, "Summary", "", "Tool result", "Final answer"
    ]
    assert all(row[3] == datetime.fromisoformat(SPOKEN) for row in first_audit)
    with psycopg.connect(dsn) as connection:
        empty_created = connection.execute(
            "SELECT created_at FROM ledgerlens_chat.sessions WHERE scope = %s AND session_id = %s",
            (history_scope(old_path), empty_session),
        ).fetchone()
    assert empty_created == (datetime.fromisoformat(CREATED),)

    second = _run(source, "--legacy-path", old_path.parent / ".." / old_path.parent.name / old_path.name)
    assert (second.returncode, second.stdout) == (0, first.stdout)
    assert _audit(dsn, history_scope(old_path), session) == first_audit
    reopened = get_session_history(session, db_path=old_path).messages
    assert [(m.type, m.content) for m in reopened] == [
        ("system", "Summary"), ("ai", ""), ("tool", "Tool result"), ("ai", "Final answer")
    ]
    assert reopened[1].tool_calls == [TOOL_CALL]
    assert reopened[2].tool_call_id == "read-1"
    assert get_session_history(session).messages == []


def test_import_chat_history_supports_default_scope(tmp_path: Path, dsn: str) -> None:
    source = tmp_path / "renamed.sqlite"
    session = str(uuid4())
    _legacy(source, [session], [(1, session, "human", "Recovered standard session", None)])

    imported = _run(source, "--default-scope")

    assert imported.returncode == 0, imported.stderr
    assert get_session_history(session).messages == [HumanMessage("Recovered standard session")]
    assert _audit(dsn, history_scope(source), session) == []


def test_import_chat_history_refuses_active_session_and_rolls_back_other_sessions(tmp_path: Path, dsn: str) -> None:
    source = tmp_path / "legacy.sqlite"
    first, active = "a", "z"
    _legacy(source, [first, active], [
        (1, first, "human", "Would be first", None), (2, active, "human", SECRET_CONTENT, None),
    ])
    get_session_history(active, db_path=source).add_message(HumanMessage("New conversation"))

    blocked = _run(source, "--legacy-path", source)

    assert blocked.returncode == 1
    assert "target session" in blocked.stderr
    assert SECRET_CONTENT not in blocked.stdout + blocked.stderr
    assert _audit(dsn, history_scope(source), first) == []
    assert get_session_history(active, db_path=source).messages == [HumanMessage("New conversation")]


def test_import_chat_history_refuses_changed_retry(tmp_path: Path, dsn: str) -> None:
    source = tmp_path / "legacy.sqlite"
    _legacy(source, ["session"], [(1, "session", "human", "Original", None)])
    assert _run(source, "--legacy-path", source).returncode == 0
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("UPDATE messages SET content = ?", (SECRET_CONTENT,))

    blocked = _run(source, "--legacy-path", source)

    assert blocked.returncode == 1
    assert "target session" in blocked.stderr
    assert SECRET_CONTENT not in blocked.stdout + blocked.stderr
    assert get_session_history("session", db_path=source).messages == [HumanMessage("Original")]


def test_import_chat_history_waits_for_writer_and_refuses_mixed_history(tmp_path: Path, dsn: str) -> None:
    source = tmp_path / "legacy.sqlite"
    session = "racing-session"
    scope = history_scope(source)
    _legacy(source, [session], [(1, session, "human", "Legacy", None)])
    get_session_history(session, db_path=source)
    with psycopg.connect(dsn) as connection:
        connection.execute("SELECT ledgerlens_chat.lock_session(%s, %s)", (scope, session))
        with subprocess.Popen(
            [*COMMAND, str(source), "--legacy-path", str(source)],
            cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as importer:
            try:
                deadline = time.monotonic() + 8
                while not connection.execute(
                    "SELECT 1 FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND NOT granted "
                    "AND %s = ANY(pg_catalog.pg_blocking_pids(pid))",
                    (connection.info.backend_pid,),
                ).fetchone():
                    assert importer.poll() is None and time.monotonic() < deadline
                    time.sleep(0.025)
                connection.execute(
                    "INSERT INTO ledgerlens_chat.messages (scope, session_id, kind, message) VALUES (%s, %s, %s, %s)",
                    (scope, session, "message", Jsonb({"type": "human", "data": {"content": "New"}})),
                )
                connection.commit()
                out, err = importer.communicate(timeout=8)
            finally:
                if importer.poll() is None:
                    importer.kill()
    assert importer.returncode == 1
    assert not out
    assert "target session" in err
    assert get_session_history(session, db_path=source).messages == [HumanMessage("New")]


def test_import_chat_history_rejects_missing_source_without_creating_file(tmp_path: Path) -> None:
    source = tmp_path / "absent.sqlite"
    failed = _run(source, "--default-scope", env={**os.environ, DATABASE_ENV: "invalid"})
    assert failed.returncode == 1
    assert "legacy SQLite snapshot" in failed.stderr
    assert not source.exists()


def test_import_chat_history_rejects_ledger_without_opening_target(tmp_path: Path) -> None:
    source = tmp_path / "ledger-only.sqlite"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("CREATE TABLE transactions (id TEXT PRIMARY KEY)")
    failed = _run(source, "--default-scope", env={**os.environ, DATABASE_ENV: f"invalid={SECRET_CONTENT}"})
    assert failed.returncode == 1
    assert "legacy SQLite snapshot" in failed.stderr
    assert SECRET_CONTENT not in failed.stdout + failed.stderr


def test_import_chat_history_redacts_database_error(tmp_path: Path) -> None:
    source = tmp_path / "legacy.sqlite"
    _legacy(source, ["session"], [(1, "session", "human", SECRET_CONTENT, None)])
    failed = _run(source, "--default-scope", env={**os.environ, DATABASE_ENV: f"{SECRET_CONTENT}=x"})
    assert failed.returncode == 1
    assert f"Check {DATABASE_ENV}" in failed.stderr
    assert SECRET_CONTENT not in failed.stdout + failed.stderr
    assert "Traceback" not in failed.stderr
