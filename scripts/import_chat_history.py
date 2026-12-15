"""Restore chat sessions from a legacy SQLite snapshot into the private PostgreSQL schema."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import psycopg
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage, message_to_dict
from psycopg.types.json import Jsonb

from ledgerlens.memory.history import CONDENSED_KIND, DATABASE_ENV, MESSAGE_KIND, SUMMARY_KIND, history_scope

LEGACY_TABLES = {"sessions", "messages"}
LEGACY_MESSAGES = {"human": HumanMessage, "system": SystemMessage}
LEGACY_AI_ROLE = "ai"
LEGACY_TOOL_ROLE = "tool"
SUMMARY_KEY = "summary"
CONDENSED_KEY = "condensed"
TOOL_CALLS_KEY = "tool_calls"
TOOL_CALL_ID_KEY = "tool_call_id"

ArchivedMessage = tuple[int, str, dict, datetime]


class ImportRejected(Exception):
    """A fixed error safe to report without including source or target data."""


class ImportParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "Invalid arguments. Run with --help for the supported options.\n")


@dataclass
class ArchivedSession:
    created_at: datetime
    messages: list[ArchivedMessage] = field(default_factory=list)


def _timestamp(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError
    return timestamp


def _message(row_id: int, role: str, content: str, raw_fields: str | None, created: str) -> ArchivedMessage:
    fields = json.loads(raw_fields) if raw_fields is not None else {}
    if not isinstance(fields, dict):
        raise ValueError
    kind = SUMMARY_KIND if fields.get(SUMMARY_KEY) else CONDENSED_KIND if fields.get(CONDENSED_KEY) else MESSAGE_KIND
    if role == LEGACY_AI_ROLE:
        message = AIMessage(content=content, tool_calls=fields.get(TOOL_CALLS_KEY) or [])
    elif role == LEGACY_TOOL_ROLE:
        message = ToolMessage(content=content, tool_call_id=str(fields.get(TOOL_CALL_ID_KEY, "")))
    else:
        message = LEGACY_MESSAGES[role](content=content)
    return row_id, kind, message_to_dict(message), _timestamp(created)


def _read_snapshot(source: Path) -> dict[str, ArchivedSession]:
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            # Both SELECTs must see the same snapshot, including when a legacy writer uses WAL.
            db.execute("BEGIN")
            tables = db.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table' AND name IN ('sessions', 'messages')"
            )
            if {name for (name,) in tables} != LEGACY_TABLES:
                raise ValueError
            sessions = {
                sid: ArchivedSession(_timestamp(created))
                for sid, created in db.execute("SELECT session_id, created_at FROM sessions ORDER BY session_id")
            }
            for row_id, sid, role, content, fields, created in db.execute(
                "SELECT id, session_id, role, content, tool_calls, created_at FROM messages ORDER BY id"
            ):
                sessions[sid].messages.append(_message(row_id, role, content, fields, created))
            return sessions
    except (sqlite3.Error, OSError, KeyError, ValueError, TypeError):
        raise ImportRejected("Could not read a valid legacy SQLite snapshot.") from None


def _matches(connection: psycopg.Connection, scope: str, session_id: str, archive: ArchivedSession) -> bool:
    session = connection.execute(
        "SELECT created_at FROM ledgerlens_chat.sessions WHERE scope = %s AND session_id = %s",
        (scope, session_id),
    ).fetchone()
    records = connection.execute(
        "SELECT legacy_id, kind, message, created_at FROM ledgerlens_chat.messages "
        "WHERE scope = %s AND session_id = %s ORDER BY id",
        (scope, session_id),
    ).fetchall()
    return session == (archive.created_at,) and records == archive.messages


def _restore(dsn: str, scope: str, sessions: dict[str, ArchivedSession]) -> None:
    try:
        with psycopg.connect(dsn, connect_timeout=10) as connection:
            connection.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            for session_id, archive in sessions.items():
                connection.execute("SELECT ledgerlens_chat.lock_session(%s, %s)", (scope, session_id))
                inserted = connection.execute(
                    "INSERT INTO ledgerlens_chat.sessions (scope, session_id, created_at) VALUES (%s, %s, %s) "
                    "ON CONFLICT (scope, session_id) DO NOTHING RETURNING created_at",
                    (scope, session_id, archive.created_at),
                ).fetchone()
                if inserted:
                    with connection.cursor() as cursor:
                        cursor.executemany(
                            "INSERT INTO ledgerlens_chat.messages "
                            "(scope, session_id, legacy_id, kind, message, created_at) VALUES (%s, %s, %s, %s, %s, %s)",
                            ((scope, session_id, row_id, kind, Jsonb(message), created)
                             for row_id, kind, message, created in archive.messages),
                        )
                if not _matches(connection, scope, session_id, archive):
                    raise ImportRejected(
                        "A target session differs from the SQLite snapshot. No changes were committed."
                    )
    except (psycopg.Error, ValueError):
        raise ImportRejected(f"Could not restore chat history. Check {DATABASE_ENV} and the target schema.") from None


def main() -> int:
    parser = ImportParser(description=__doc__)
    parser.add_argument("source", type=Path, help="consistent copy of the legacy SQLite chat database")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--default-scope", action="store_true", help="import sessions used without a history path")
    target.add_argument("--legacy-path", help="original absolute path used by callers as the history selector")
    args = parser.parse_args()
    try:
        if args.legacy_path is not None and not Path(args.legacy_path).is_absolute():
            raise ImportRejected("--legacy-path must be the original absolute path.")
        try:
            scope = history_scope(args.legacy_path)
        except (ValueError, OSError):
            raise ImportRejected("Could not resolve the legacy path selector.") from None
        sessions = _read_snapshot(args.source)
        dsn = os.getenv(DATABASE_ENV)
        if not dsn or not dsn.strip():
            raise ImportRejected(f"{DATABASE_ENV} is required to restore chat history.")
        _restore(dsn, scope, sessions)
    except ImportRejected as error:
        parser.exit(1, f"{error}\n")
    message_count = sum(len(session.messages) for session in sessions.values())
    print(f"Verified {len(sessions)} session(s) and {message_count} message(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
