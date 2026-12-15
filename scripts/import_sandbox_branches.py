"""Copia simulações de um diretório desativado e verifica o histórico no PostgreSQL."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator, Sequence
from decimal import Decimal, DecimalException
from pathlib import Path
from typing import NamedTuple

import psycopg
from psycopg import sql

from ledgerlens.config import ConfigError, get_settings
from ledgerlens.sandbox.postgres_store import BRANCH_COLUMNS, COMMAND_COLUMNS, EVENT_COLUMNS
from ledgerlens.sandbox.store import (
    FileBranchStore,
    _branch_from_dict,
    _branch_to_dict,
    _command_from_dict,
    _event_from_dict,
    _safe_name,
)


class ImportResult(NamedTuple):
    added: int
    identical: int
    events: int
    commands: int


class SourceRecord(NamedTuple):
    document: str
    overrides: str = "{}"


class History(NamedTuple):
    branch_id: str
    branch: SourceRecord
    events: list[SourceRecord]
    commands: list[SourceRecord]


def _event_overrides(data):
    event = _event_from_dict(data)
    return event.branch_id, {"origin": event.origin}


def _command_overrides(data):
    command = _command_from_dict(data)
    overrides = {"revision": command.revision, "generation": command.generation}
    # Os recibos históricos podem omitir os campos opcionais ou gravá-los como nulos.
    for field in ("response_diff", "response_verdict", "response_invariants"):
        normalized = getattr(command, field)
        if not normalized:
            overrides[field] = normalized
        elif type(data[field]) is not type(normalized):
            raise ValueError("A response field does not have the expected JSON type.")
    return command.branch_id, overrides


def _read_history(path, branch_id, read_overrides):
    if not path.exists():
        return []
    records = []
    for document in path.read_text(encoding="utf-8").splitlines():
        if not document.strip():
            continue
        row_branch_id, overrides = read_overrides(json.loads(document, parse_float=Decimal))
        if row_branch_id != branch_id:
            raise ValueError("A history entry belongs to another branch.")
        records.append(SourceRecord(document, json.dumps(overrides)))
    return records


def _read_source(source: Path) -> Iterator[History]:
    if source.is_symlink() or not source.is_dir():
        raise ValueError("Expected a local directory containing a stopped file store.")
    if any(path.is_symlink() for path in source.rglob("*")):
        raise ValueError("The source directory must contain only local branch files.")
    known: set[str] = set()
    for owner in sorted(path for path in source.iterdir() if path.is_dir()):
        _safe_name(owner.name)
        for folder in sorted(path for path in owner.iterdir() if path.is_dir()):
            metadata = folder / FileBranchStore.BRANCH_FILE
            events_path = folder / FileBranchStore.EVENTS_FILE
            commands_path = folder / FileBranchStore.COMMANDS_FILE
            if not metadata.exists():
                if events_path.exists() or commands_path.exists():
                    raise ValueError("A branch history has no metadata.")
                continue
            branch = _branch_from_dict(json.loads(metadata.read_text(encoding="utf-8"), parse_float=Decimal))
            if branch.owner_session != owner.name:
                raise ValueError("The branch owner does not match its source directory.")
            if branch.branch_id in known:
                raise ValueError("A branch identifier occurs more than once in the source.")
            known.add(branch.branch_id)
            events = _read_history(events_path, branch.branch_id, _event_overrides)
            commands = _read_history(commands_path, branch.branch_id, _command_overrides)
            yield History(branch.branch_id, SourceRecord(json.dumps(_branch_to_dict(branch))), events, commands)


def _write_and_verify(cur, table, columns, records, branch_id, order, insert):
    names = sql.SQL(", ").join(map(sql.Identifier, columns))
    relation = sql.Identifier(table)
    documents = [record.document for record in records]
    overrides = [record.overrides for record in records]
    # O PostgreSQL interpreta os números dos documentos originais sem convertê-los para float.
    expected = sql.SQL("""
        FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY AS input(document, overrides, position)
        CROSS JOIN LATERAL jsonb_populate_record(NULL::{}, input.document::jsonb || input.overrides::jsonb)
    """).format(relation)
    if insert and records:
        cur.execute(
            sql.SQL("INSERT INTO {} ({}) SELECT {} {} ORDER BY input.position").format(
                relation, names, names, expected
            ),
            (documents, overrides),
        )
    cur.execute(
        sql.SQL("""
            WITH stored AS (
                SELECT row_number() OVER (ORDER BY {}) AS position, jsonb_build_array({}) AS row_data
                FROM {} WHERE branch_id = %s
            ), expected AS (
                SELECT input.position, jsonb_build_array({}) AS row_data {}
            )
            SELECT NOT EXISTS (
                SELECT 1 FROM stored FULL JOIN expected USING (position)
                WHERE stored.row_data IS DISTINCT FROM expected.row_data
            )
        """).format(sql.Identifier(order), names, relation, names, expected),
        (branch_id, documents, overrides),
    )
    if not cur.fetchone()[0]:
        raise ValueError("The destination conflicts with the source history.")


def import_branches(source: Path, database_url: str) -> ImportResult:
    added = identical = event_count = command_count = 0
    with psycopg.connect(database_url) as connection, connection.cursor() as cur:
        # Keep another writer from moving a branch between the comparison and the commit.
        cur.execute("LOCK TABLE sandbox_branches, sandbox_events, sandbox_commands IN SHARE ROW EXCLUSIVE MODE")
        for key, branch, events, commands in _read_source(source):
            cur.execute("SELECT 1 FROM sandbox_branches WHERE branch_id = %s", (key,))
            insert = cur.fetchone() is None
            _write_and_verify(cur, "sandbox_branches", BRANCH_COLUMNS, [branch], key, "branch_id", insert)
            _write_and_verify(cur, "sandbox_events", EVENT_COLUMNS, events, key, "event_seq", insert)
            _write_and_verify(cur, "sandbox_commands", COMMAND_COLUMNS, commands, key, "command_seq", insert)
            added += int(insert)
            identical += int(not insert)
            event_count += len(events)
            command_count += len(commands)
    return ImportResult(added, identical, event_count, command_count)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = import_branches(args.source, get_settings().require_sandbox_database_url())
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, KeyError, TypeError, ValueError, DecimalException, psycopg.Error):
        print("Sandbox import failed. Check the source, destination, and any conflicting history.", file=sys.stderr)
        return 1
    print(f"Imported {result.added} branches, found {result.identical} identical. "
          f"Verified {result.events} events and {result.commands} command receipts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
