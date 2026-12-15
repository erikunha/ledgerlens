"""Exercise the archive operator commands against synthetic ledger files and local PostgreSQL."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/archive_legacy_ledger.py"
LEDGER_SCHEMA = ROOT / "scripts/legacy_ledger_schema.sql"
MIGRATION = ROOT / "supabase/migrations/20261213000400_ledgerlens_legacy_archives.sql"
ARCHIVE_DSN = "LEDGERLENS_ARCHIVE_DSN"
TEST_DSN = "LEDGERLENS_TEST_ARCHIVE_ADMIN_DSN"
TABLE_COUNTS = {
    "chargebacks": 0,
    "customers": 0,
    "events": 0,
    "fx_applied": 0,
    "merchants": 0,
    "projector_state": 1,
    "refunds": 0,
    "settlements": 0,
    "transactions": 0,
}


def run_cli(*args: str | Path, dsn: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        env={**os.environ, ARCHIVE_DSN: dsn},
        text=True,
        capture_output=True,
        check=False,
    )


@pytest.fixture()
def ledger(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    folder = tmp_path / "archives"
    folder.mkdir()
    path = folder / "fixture #1.sqlite3"
    schema = LEDGER_SCHEMA.read_text()
    legacy = getattr(request, "param", "current") == "legacy"
    if legacy:
        schema = schema.replace("  carried_minor INTEGER NOT NULL DEFAULT 0,\n", "").replace(" + carried_minor", "")
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(schema)
        columns = db.execute("SELECT name FROM pragma_table_info('settlements')").fetchall()
        assert (("carried_minor",) in columns) == (not legacy)
        db.execute("INSERT INTO projector_state VALUES (?, ?)", ("fixture", 1))
    return path


@pytest.fixture(scope="module")
def archive_database():
    admin_dsn = os.environ.get(TEST_DSN)
    if not admin_dsn:
        pytest.skip(f"set {TEST_DSN} to a disposable local Supabase instance")
    options = conninfo_to_dict(admin_dsn)
    if options.get("host") != "127.0.0.1" or set(options) - {"host", "port", "dbname", "user", "password"}:
        pytest.fail("archive integration requires a direct loopback DSN")
    name = f"ledgerlens_archive_test_{uuid4().hex}"
    database = sql.Identifier(name)
    dsn = make_conninfo(admin_dsn, dbname=name)
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        try:
            with psycopg.connect(dsn, autocommit=True) as conn:
                conn.execute(MIGRATION.read_text())
            yield dsn
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(database))


@pytest.mark.parametrize("ledger", ["current", "legacy"], indirect=True)
def test_import_verify_and_restore_exact_bytes_once(ledger: Path, archive_database: str) -> None:
    original = ledger.read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    changed_at = ledger.stat().st_mtime_ns
    commands = [("import", "stored"), ("import", "already_stored"), ("verify", "verified")]
    for command, status in commands:
        result = run_cli(command, ledger, dsn=archive_database)
        assert result.returncode == 0, result.stderr
        assert ledger.name not in result.stdout
        assert json.loads(result.stdout) == {
            "status": status,
            "sha256": digest,
            "byte_length": len(original),
            "table_counts": TABLE_COUNTS,
            "label": None,
        }
    restored = ledger.with_name("restored.sqlite3")
    result = run_cli("restore", digest, "--output", restored, dsn=archive_database)
    assert result.returncode == 0, result.stderr
    assert restored.read_bytes() == ledger.read_bytes() == original
    assert ledger.stat().st_mtime_ns == changed_at
    assert restored.stat().st_mode & 0o777 == 0o600
    with psycopg.connect(archive_database) as conn:
        stored = conn.execute(
            "SELECT payload, label, table_counts FROM ledgerlens_archive.legacy_ledgers WHERE sha256 = %s",
            (digest,),
        ).fetchall()
    assert stored == [(original, None, TABLE_COUNTS)]
    restored.write_bytes(b"existing output")
    refused = run_cli("restore", digest, "--output", restored, dsn=archive_database)
    assert refused.returncode == 1
    assert "output already exists" in refused.stderr
    assert restored.read_bytes() == b"existing output"
    assert set(ledger.parent.iterdir()) == {ledger, restored}


def test_concurrent_import_counts_all_base_tables(ledger: Path, archive_database: str) -> None:
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute('CREATE TABLE "ledger history" (marker TEXT)')
        db.execute('INSERT INTO "ledger history" VALUES (?)', ("fixture",))
        db.execute('CREATE VIEW "history view" AS SELECT * FROM "ledger history"')
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: run_cli("import", ledger, "--label", "ledger-3", dsn=archive_database), range(2))
        )
    assert all(result.returncode == 0 for result in results), [result.stderr for result in results]
    reports = [json.loads(result.stdout) for result in results]
    assert {report["status"] for report in reports} == {"stored", "already_stored"}
    assert all(report["table_counts"] == {**TABLE_COUNTS, "ledger history": 1} for report in reports)
    assert all(report["label"] == "ledger-3" for report in reports)


@pytest.mark.parametrize(
    "source_kind",
    ["invalid_bytes", "unrelated_database", "missing_settlement_column", "wal", "corrupt_page", "broken_reference"],
)
def test_rejects_unsuitable_sources_without_opening_postgres(ledger: Path, source_kind: str) -> None:
    match source_kind:
        case "invalid_bytes":
            ledger.write_bytes(b"not a database")
            message = "SQLite integrity check failed"
        case "unrelated_database":
            ledger.unlink()
            with closing(sqlite3.connect(ledger)) as db, db:
                db.execute("CREATE TABLE events (unrelated TEXT)")
            message = "source does not match the published ledger schema"
        case "missing_settlement_column":
            with closing(sqlite3.connect(ledger)) as db, db:
                db.execute("ALTER TABLE settlements DROP COLUMN paid_at")
            message = "source does not match the published ledger schema"
        case "wal":
            ledger.with_name(ledger.name + "-wal").write_bytes(b"uncheckpointed")
            message = "source has a SQLite journal or WAL sidecar"
        case "corrupt_page":
            with closing(sqlite3.connect(ledger)) as db:
                page_size = db.execute("PRAGMA page_size").fetchone()[0]
                root_page = db.execute("SELECT rootpage FROM sqlite_schema WHERE name = 'idx_events_time'").fetchone()[
                    0
                ]
            with ledger.open("r+b") as handle:
                handle.seek((root_page - 1) * page_size)
                handle.write(b"\x00")
            message = "SQLite integrity check failed"
        case "broken_reference":
            with closing(sqlite3.connect(ledger)) as db, db:
                db.execute(
                    "INSERT INTO fx_applied VALUES ('FX-0001', 'TX-0001', NULL, 'charge', 'USD', 'BRL', '5.10', 'now')"
                )
            message = "SQLite foreign key check failed"
    original = ledger.read_bytes()
    refused = run_cli("import", ledger)
    assert refused.returncode == 1 and message in refused.stderr
    assert ledger.name not in refused.stderr
    assert ledger.read_bytes() == original


def test_refuses_remote_or_indirect_destinations(ledger: Path) -> None:
    for dsn in (
        "postgresql://example.invalid:55522/postgres",
        "host=127.0.0.1 hostaddr=192.0.2.1 port=55522 dbname=postgres user=postgres",
        "service=production",
    ):
        result = run_cli("import", ledger, dsn=dsn)
        assert result.returncode == 1 and "explicit loopback PostgreSQL DSN" in result.stderr
        assert dsn not in result.stderr


def test_conflicting_metadata_leaves_archive_and_output_unchanged(ledger: Path, archive_database: str) -> None:
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("CREATE TABLE another_fixture (marker TEXT)")
    digest = hashlib.sha256(ledger.read_bytes()).hexdigest()
    result = run_cli("import", ledger, "--label", "ledger-4", dsn=archive_database)
    assert result.returncode == 0, result.stderr
    for command in ("import", "verify"):
        result = run_cli(command, ledger, "--label", "ledger-5", dsn=archive_database)
        assert result.returncode == 1 and "archive metadata does not match" in result.stderr
    wrong_counts = {**TABLE_COUNTS, "another_fixture": False}
    with psycopg.connect(archive_database) as conn:
        conn.execute(
            "UPDATE ledgerlens_archive.legacy_ledgers SET table_counts = %s WHERE sha256 = %s",
            (Jsonb(wrong_counts), digest),
        )
    restored = ledger.with_name("invalid.sqlite3")
    for args in (
        ("import", ledger, "--label", "ledger-4"),
        ("verify", ledger, "--label", "ledger-4"),
        ("restore", digest, "--output", restored),
    ):
        result = run_cli(*args, dsn=archive_database)
        assert result.returncode == 1 and "archive metadata does not match" in result.stderr
    assert not restored.exists()
    with psycopg.connect(archive_database) as conn:
        assert conn.execute(
            "SELECT table_counts, label FROM ledgerlens_archive.legacy_ledgers WHERE sha256 = %s",
            (digest,),
        ).fetchone() == (wrong_counts, "ledger-4")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE ledgerlens_archive.legacy_ledgers SET payload = %s WHERE sha256 = %s",
                (b"\x00" * ledger.stat().st_size, digest),
            )


@pytest.mark.parametrize("role", ["anon", "authenticated", "service_role", "authenticator"])
def test_postgrest_roles_cannot_read_or_write_archive(archive_database: str, role: str) -> None:
    with psycopg.connect(archive_database, autocommit=True) as conn:
        conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
        assert conn.execute("SELECT has_schema_privilege(current_user, 'ledgerlens_archive', 'USAGE')").fetchone() == (
            False,
        )
        for statement in (
            "SELECT payload FROM ledgerlens_archive.legacy_ledgers",
            "INSERT INTO ledgerlens_archive.legacy_ledgers DEFAULT VALUES",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)


@pytest.mark.parametrize("role", ["ledgerlens_policy_reader", "ledgerlens_ledger_reader", "ledgerlens_supervisor"])
def test_application_roles_have_no_archive_grants(archive_database: str, role: str) -> None:
    with psycopg.connect(archive_database) as conn:
        assert conn.execute(
            """
            SELECT has_schema_privilege(%(role)s, 'ledgerlens_archive', 'USAGE'),
                   has_table_privilege(%(role)s, 'ledgerlens_archive.legacy_ledgers', 'SELECT, INSERT, UPDATE, DELETE')
            """,
            {"role": role},
        ).fetchone() == (False, False)
