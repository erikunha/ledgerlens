"""Stores the conversation in PostgreSQL and limits the history sent to the model on each turn."""

from __future__ import annotations

import os
import re
from asyncio import to_thread
from collections.abc import Callable, Sequence
from hashlib import sha256
from pathlib import Path

import psycopg
from langchain_core.chat_history import BaseChatMessageHistory
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    BaseMessage,
    SystemMessage,
    ToolMessage,
    get_buffer_string,
    message_to_dict,
    messages_from_dict,
)
from langchain_core.output_parsers import StrOutputParser
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from ledgerlens.prompts import SUMMARY_PROMPT

DEFAULT_MAX_TOKENS = 2000
KEEP_RECENT = 4
CHARS_PER_TOKEN = 4
DATABASE_ENV = "LEDGERLENS_DATABASE_URL"
DEFAULT_SCOPE = "default"
LEGACY_SCOPE_PREFIX = "path:"
POSTGRES_URI_PREFIXES = ("postgres:", "postgresql:")

MESSAGE_KIND = "message"
SUMMARY_KIND = "summary"
CONDENSED_KIND = "condensed"

# Entities the summary cannot lose: identifiers, amounts with currency and dates.
_ID = re.compile(r"\b(?:TX|R|CB|ST|M|C)-\d+\b")
_AMOUNT = re.compile(r"\b\d+(?:,\d{3})*(?:\.\d+)?\s+[A-Z]{3}\b|\b[A-Z]{3}\s+\d+(?:,\d{3})*(?:\.\d+)?\b")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")

HistoryRow = tuple[int, str, BaseMessage]


def history_scope(db_path: Path | str | None = None) -> str:
    """Returns the default scope or hashes a legacy path into an opaque identifier."""
    if db_path is None:
        return DEFAULT_SCOPE
    path = os.fspath(db_path)
    if path.lstrip().lower().startswith(POSTGRES_URI_PREFIXES):
        raise ValueError("db_path accepts a path. Use LEDGERLENS_DATABASE_URL for the connection.")
    if "=" in path:
        try:
            parameters = conninfo_to_dict(path)
        except psycopg.ProgrammingError:
            parameters = {}
        if parameters:
            raise ValueError("db_path accepts a path. Use LEDGERLENS_DATABASE_URL for the connection.")
    return LEGACY_SCOPE_PREFIX + sha256(os.fsencode(Path(path).resolve())).hexdigest()


class PostgresChatHistory(BaseChatMessageHistory):
    """Session history by scope, with a token window and a summary for earlier turns."""

    def __init__(
        self,
        session_id: str,
        db_path: Path | str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        *,
        model: BaseChatModel | None = None,
        keep_recent: int = KEEP_RECENT,
        token_counter: Callable[[list[BaseMessage]], int] | None = None,
    ) -> None:
        super().__init__()
        self._session_id = session_id
        self._scope = history_scope(db_path)
        self._max_tokens = max_tokens
        self._model = model
        self._keep_recent = keep_recent
        self._token_counter = token_counter
        dsn = os.getenv(DATABASE_ENV)
        if not dsn or not dsn.strip():
            raise ValueError(f"{DATABASE_ENV} is required for chat history.")
        self._dsn = dsn
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO ledgerlens_chat.sessions (scope, session_id) VALUES (%s, %s) "
                "ON CONFLICT (scope, session_id) DO NOTHING",
                (self._scope, self._session_id),
            )

    @property
    def session_id(self) -> str:
        """The session identifier."""
        return self._session_id

    @property
    def max_tokens(self) -> int:
        """The token budget of the context window."""
        return self._max_tokens

    @property
    def messages(self) -> list[BaseMessage]:
        """Returns the summary first, then recent messages in insertion order."""
        with self._connect() as connection:
            rows = self._read_rows(connection)
        summaries = [message for _, kind, message in rows if kind == SUMMARY_KIND]
        recent = [message for _, kind, message in rows if kind == MESSAGE_KIND]
        return [*summaries, *recent]

    def add_message(self, message: BaseMessage) -> None:
        """Saves a message and evaluates the window again."""
        self.add_messages([message])

    def add_messages(self, messages: Sequence[BaseMessage]) -> None:
        """Stores the batch and updates the summary in one transaction."""
        with self._connect() as connection:
            self._lock(connection)
            for message in messages:
                self._insert(connection, message, MESSAGE_KIND)
            self._condense_if_needed(connection)

    def clear(self) -> None:
        """Deletes the session's messages in this scope."""
        with self._connect() as connection:
            self._lock(connection)
            connection.execute(
                "DELETE FROM ledgerlens_chat.messages WHERE scope = %s AND session_id = %s",
                (self._scope, self._session_id),
            )

    async def aadd_message(self, message: BaseMessage) -> None:
        """Stores a message without blocking the event loop."""
        await to_thread(self.add_message, message)

    def _connect(self) -> psycopg.Connection:
        try:
            connection = psycopg.connect(self._dsn)
        except psycopg.Error:
            raise RuntimeError(f"Could not connect to chat history. Check {DATABASE_ENV}.") from None
        # The first read after taking the lock must see writes committed by the previous holder.
        connection.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
        return connection

    def _lock(self, connection: psycopg.Connection) -> None:
        connection.execute("SELECT ledgerlens_chat.lock_session(%s, %s)", (self._scope, self._session_id))

    def _read_rows(self, connection: psycopg.Connection) -> list[HistoryRow]:
        rows = connection.execute(
            "SELECT id, kind, message FROM ledgerlens_chat.messages "
            "WHERE scope = %s AND session_id = %s AND kind <> %s ORDER BY id",
            (self._scope, self._session_id, CONDENSED_KIND),
        ).fetchall()
        messages = messages_from_dict([payload for _, _, payload in rows])
        return [(row[0], row[1], message) for row, message in zip(rows, messages, strict=True)]

    def _insert(self, connection: psycopg.Connection, message: BaseMessage, kind: str) -> None:
        connection.execute(
            "INSERT INTO ledgerlens_chat.messages (scope, session_id, kind, message) VALUES (%s, %s, %s, %s)",
            (self._scope, self._session_id, kind, Jsonb(message_to_dict(message))),
        )

    def _count_tokens(self, messages: list[BaseMessage]) -> int:
        """Estimates four characters per token, as in `ledgerlens/chains/sequential.py`."""
        if self._token_counter is not None:
            return int(self._token_counter(messages))
        return sum(len(str(message.content)) for message in messages) // CHARS_PER_TOKEN + len(messages)

    def _condense_if_needed(self, connection: psycopg.Connection) -> None:
        """Summarizes the start of the window when the conversation exceeds the budget."""
        rows = self._read_rows(connection)
        summaries = [(row_id, message) for row_id, kind, message in rows if kind == SUMMARY_KIND]
        recent = [(row_id, message) for row_id, kind, message in rows if kind == MESSAGE_KIND]
        if len(recent) <= self._keep_recent:
            return

        budget = self._max_tokens - self._count_tokens([message for _, message in summaries])
        cutoff = len(recent) - self._messages_to_keep(recent, budget)
        # A tool result belongs in context with the call that produced it.
        while 0 < cutoff < len(recent) and isinstance(recent[cutoff][1], ToolMessage):
            cutoff -= 1
        if not cutoff:
            return

        condensed = recent[:cutoff]
        summary = self._summarize([message for _, message in condensed])
        connection.execute(
            "UPDATE ledgerlens_chat.messages SET kind = %s WHERE id = ANY(%s)",
            (CONDENSED_KIND, [row_id for row_id, _ in condensed]),
        )
        if not summaries:
            self._insert(connection, SystemMessage(summary), SUMMARY_KIND)
        else:
            row_id, previous = summaries[0]
            # Append the summary of the new turns to keep facts from earlier summaries intact.
            updated = previous.model_copy(update={"content": f"{previous.content}\n{summary}"})
            connection.execute(
                "UPDATE ledgerlens_chat.messages SET message = %s WHERE id = %s",
                (Jsonb(message_to_dict(updated)), row_id),
            )

    def _messages_to_keep(self, rows: list[tuple[int, BaseMessage]], budget: int) -> int:
        """Counts how many recent messages fit the budget, honoring the configured minimum."""
        total = 0
        keep = 0
        for _, message in reversed(rows):
            cost = self._count_tokens([message])
            if keep >= self._keep_recent and total + cost > budget:
                break
            total += cost
            keep += 1
        return keep

    def _summarize(self, old_messages: list[BaseMessage]) -> str:
        """Summarizes messages that left the window and preserves their entities."""
        if self._model is None:
            summary = _fallback_summary(old_messages)
        else:
            conversation = get_buffer_string(old_messages)
            summary = str((SUMMARY_PROMPT | self._model | StrOutputParser()).invoke({"conversation": conversation}))
        return _preserve_entities(summary, old_messages)


def get_session_history(
    session_id: str,
    *,
    db_path: Path | str | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    model: BaseChatModel | None = None,
) -> PostgresChatHistory:
    """Creates history for the integrator, with `db_path` as a legacy scope selector."""
    return PostgresChatHistory(session_id, db_path, max_tokens, model=model)


def _entities_in(messages: list[BaseMessage]) -> list[str]:
    """The identifiers, amounts and dates that appear in the messages, in order of appearance."""
    found: list[str] = []
    for message in messages:
        text = str(message.content)
        for pattern in (_ID, _AMOUNT, _DATE):
            for match in pattern.findall(text):
                token = match if isinstance(match, str) else match[0]
                if token not in found:
                    found.append(token)
    return found


def _preserve_entities(summary: str, old_messages: list[BaseMessage]) -> str:
    """Appends to the summary the entities the model left out."""
    missing = [token for token in _entities_in(old_messages) if token not in summary]
    if not missing:
        return summary
    return f"{summary}\nKept identifiers: {', '.join(missing)}"


def _fallback_summary(old_messages: list[BaseMessage]) -> str:
    """Summary with no model: the first sentence of each message, plus the kept entities."""
    pieces = []
    for message in old_messages:
        text = " ".join(str(message.content).split())
        first = text.split(". ")[0].strip()
        if first:
            pieces.append(first)
    return "Automatic summary: " + " | ".join(pieces)
