"""Preserve and recover standalone legacy ledger files in one local PostgreSQL archive."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
from contextlib import closing
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import psycopg
from psycopg import IsolationLevel
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

ARCHIVE_DSN = "LEDGERLENS_ARCHIVE_DSN"
LOOPBACK_HOSTS = {"127.0.0.1", "::1"}
REQUIRED_DSN_FIELDS = {"host", "port", "dbname", "user"}
OPTIONAL_DSN_FIELDS = {"password"}
CONNECTION_TIMEOUT_SECONDS = 5
MIN_TCP_PORT = 1
MAX_TCP_PORT = 65535
LEDGER_SCHEMA = Path(__file__).with_name("legacy_ledger_schema.sql")
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
SQLITE_OBJECTS = """
    SELECT name, type FROM pragma_table_list WHERE schema = 'main' AND substr(name, 1, 7) <> 'sqlite_'
"""
SQLITE_COLUMNS = 'SELECT name, type, "notnull", pk, hidden FROM pragma_table_xinfo(?) ORDER BY cid'
SETTLEMENTS_TABLE = "settlements"
SETTLEMENT_CARRY_COLUMN = "carried_minor"
SQLITE_VALID = [("ok",)]
SQLITE_TABLE = "table"
SQLITE_UNSUPPORTED_TYPES = {"virtual", "shadow"}
LABEL_PATTERN = re.compile(r"ledger-[0-9]{1,6}")
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


class Command(StrEnum):
    IMPORT = "import"
    VERIFY = "verify"
    RESTORE = "restore"


class ArchiveError(ValueError):
    """Report an operator error without echoing paths, payloads or credentials."""


@dataclass(frozen=True)
class Archive:
    sha256: str
    payload: bytes
    byte_length: int
    table_counts: dict[str, int]
    label: str | None

    def report(self, status: str) -> dict[str, object]:
        return {
            "status": status,
            "sha256": self.sha256,
            "byte_length": self.byte_length,
            "table_counts": self.table_counts,
            "label": self.label,
        }


def check_sidecars(path: Path) -> None:
    if any(os.path.lexists(path.with_name(path.name + suffix)) for suffix in SQLITE_SIDECARS):
        raise ArchiveError("source has a SQLite journal or WAL sidecar; close the writer and checkpoint it first")


def file_signature(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def read_source(path: Path) -> bytes:
    path = path.resolve(strict=True)
    check_sidecars(path)
    # O_NONBLOCK lets the regular-file check reject a pipe without waiting for a writer.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as file:
        before = os.fstat(file.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ArchiveError("source must be an existing regular file")
        payload = file.read()
        if len(payload) != before.st_size or file_signature(before) != file_signature(path.stat()):
            raise ArchiveError("source changed while it was being read")
    check_sidecars(path)
    return payload


def table_counts(payload: bytes) -> dict[str, int]:
    with (
        tempfile.TemporaryDirectory(prefix="ledgerlens-archive-") as folder,
        closing(sqlite3.connect(":memory:")) as reference,
    ):
        reference.executescript(LEDGER_SCHEMA.read_text(encoding="utf-8"))
        supported_columns = {
            name: {tuple(reference.execute(SQLITE_COLUMNS, (name,)))} for name, _ in reference.execute(SQLITE_OBJECTS)
        }
        (settlement_columns,) = supported_columns[SETTLEMENTS_TABLE]
        # Older ledgers record settlements before the simulator carried deficits to the next payout.
        supported_columns[SETTLEMENTS_TABLE].add(
            tuple(column for column in settlement_columns if column[0] != SETTLEMENT_CARRY_COLUMN)
        )
        copy_path = Path(folder) / "ledger.sqlite3"
        copy_path.write_bytes(payload)
        uri = copy_path.as_uri() + "?mode=ro&immutable=1"
        try:
            # Validate the exact snapshot bytes, outside the live SQLite file and its journals.
            with closing(sqlite3.connect(uri, uri=True)) as db:
                db.execute("PRAGMA trusted_schema = OFF")
                objects = dict(db.execute(SQLITE_OBJECTS))
                if any(kind in SQLITE_UNSUPPORTED_TYPES for kind in objects.values()):
                    raise ArchiveError("source contains virtual SQLite tables")
                if db.execute("PRAGMA integrity_check").fetchall() != SQLITE_VALID:
                    raise ArchiveError("SQLite integrity check failed")
                tables = {name for name, kind in objects.items() if kind == SQLITE_TABLE}
                if not supported_columns.keys() <= tables or any(
                    tuple(db.execute(SQLITE_COLUMNS, (name,))) not in variants
                    for name, variants in supported_columns.items()
                ):
                    raise ArchiveError("source does not match the published ledger schema")
                if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ArchiveError("SQLite foreign key check failed")
                counts = {}
                for name in sorted(tables):
                    quoted = '"' + name.replace('"', '""') + '"'
                    counts[name] = db.execute(f"SELECT count(*) FROM main.{quoted}").fetchone()[0]
                return counts
        except sqlite3.DatabaseError:
            raise ArchiveError("SQLite integrity check failed") from None


def local_connection() -> psycopg.Connection:
    invalid = "set LEDGERLENS_ARCHIVE_DSN to an explicit loopback PostgreSQL DSN with host, port, dbname and user"
    try:
        options = conninfo_to_dict(os.environ.get(ARCHIVE_DSN, ""))
    except psycopg.ProgrammingError:
        raise ArchiveError(invalid) from None
    if (
        not REQUIRED_DSN_FIELDS <= options.keys() <= REQUIRED_DSN_FIELDS | OPTIONAL_DSN_FIELDS
        or options["host"] not in LOOPBACK_HOSTS
        or not options["port"].isascii()
        or not options["port"].isdecimal()
        or len(options["port"]) > len(str(MAX_TCP_PORT))
        or not MIN_TCP_PORT <= int(options["port"]) <= MAX_TCP_PORT
        or not options["dbname"]
        or not options["user"]
    ):
        raise ArchiveError(invalid)
    return psycopg.connect(
        **options,
        hostaddr=options["host"],
        connect_timeout=CONNECTION_TIMEOUT_SECONDS,
        sslmode="disable",
        options="-c search_path=pg_catalog",
    )


def load_archive(conn: psycopg.Connection, digest: str) -> Archive:
    with conn.cursor(row_factory=class_row(Archive)) as cursor:
        row = cursor.execute(
            """
            SELECT sha256, payload, byte_length, table_counts, label
            FROM ledgerlens_archive.legacy_ledgers WHERE sha256 = %s
            """,
            (digest,),
        ).fetchone()
    if row is None:
        raise ArchiveError("archive does not exist in the selected database")
    if hashlib.sha256(row.payload).hexdigest() != digest or len(row.payload) != row.byte_length:
        raise ArchiveError("archive payload failed its readback hash or length check")
    if any(type(count) is not int for count in row.table_counts.values()):
        raise ArchiveError("archive metadata does not match integer row counts")
    return row


def store_or_verify(command: Command, original: Archive) -> dict[str, object]:
    inserted = False
    with local_connection() as conn:
        conn.isolation_level = IsolationLevel.READ_COMMITTED
        conn.read_only = command == Command.VERIFY
        if command == Command.IMPORT:
            inserted = (
                conn.execute(
                    """
                INSERT INTO ledgerlens_archive.legacy_ledgers (sha256, payload, byte_length, table_counts, label)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT (sha256) DO NOTHING
                """,
                    (
                        original.sha256,
                        original.payload,
                        original.byte_length,
                        Jsonb(original.table_counts),
                        original.label,
                    ),
                ).rowcount
                > 0
            )
        # The separate statement can see the winning row from a concurrent insert at read committed.
        stored = load_archive(conn, original.sha256)
        if stored != original:
            raise ArchiveError("archive metadata does not match the source or supplied label")
    if command == Command.VERIFY:
        return stored.report("verified")
    return stored.report("stored" if inserted else "already_stored")


def restore(digest: str, output: Path) -> dict[str, object]:
    with local_connection() as conn:
        conn.read_only = True
        archive = load_archive(conn, digest)
    if archive.table_counts != table_counts(archive.payload):
        raise ArchiveError("archive metadata does not match the stored ledger")
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".ledgerlens-restore-") as temporary:
        temporary.write(archive.payload)
        temporary.flush()
        os.fsync(temporary.fileno())
        try:
            # Publish the complete file atomically, including when two restores race for the same path.
            os.link(temporary.name, output)
        except FileExistsError:
            raise ArchiveError("output already exists") from None
    return archive.report("restored")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in (Command.IMPORT, Command.VERIFY):
        source = commands.add_parser(command)
        source.add_argument("source", type=Path)
        source.add_argument("--label", help="optional identifier of the form ledger-N")
    recovery = commands.add_parser(Command.RESTORE)
    recovery.add_argument("sha256")
    recovery.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == Command.RESTORE:
            if not SHA256_PATTERN.fullmatch(args.sha256):
                raise ArchiveError("SHA-256 must be 64 lowercase hexadecimal characters")
            report = restore(args.sha256, args.output)
        else:
            if args.label is not None and not LABEL_PATTERN.fullmatch(args.label):
                raise ArchiveError("label must be ledger- followed by one to six ASCII digits")
            payload = read_source(args.source)
            original = Archive(
                hashlib.sha256(payload).hexdigest(), payload, len(payload), table_counts(payload), args.label
            )
            report = store_or_verify(Command(args.command), original)
    except ArchiveError as error:
        print(error, file=sys.stderr)
        return 1
    except psycopg.Error as error:
        print(f"PostgreSQL archive operation failed ({error.sqlstate or 'connection failed'})", file=sys.stderr)
        return 1
    except OSError:
        print("could not read the source or publish the restored file", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
