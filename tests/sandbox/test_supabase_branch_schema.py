"""Verify sandbox provisioning and test isolation on temporary PostgreSQL schemas."""

from __future__ import annotations

from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from ledgerlens.sandbox.postgres_store import PostgresBranchStore, apply_schema

from .postgres_tools import TEST_DATABASE_URL_ENV, create_old_shape, scratch_schema

APPLICATION_DATABASE_URL_ENV = "LEDGERLENS_SANDBOX_DATABASE_URL"
MIGRATION = Path(__file__).resolve().parents[2] / "supabase/migrations/20261213000800_ledgerlens_sandbox.sql"
TABLES = ("sandbox_branches", "sandbox_commands", "sandbox_events")
IDENTITIES = (("sandbox_commands", "command_seq"), ("sandbox_events", "event_seq"))
DATA_API_ROLES = ("anon", "authenticated", "service_role", "authenticator")
STANDALONE = "standalone"
SUPABASE = "supabase"
ENTRYPOINTS = (STANDALONE, SUPABASE)
SEED_BRANCH = """
    INSERT INTO sandbox_branches (
        branch_id, owner_session, scenario_id, base_snapshot_id, base_canonical_hash,
        current_canonical_hash, created_at, last_activity_at, expires_at
    ) VALUES ('sb_aaaaaaaaaaaaaaaaaaaaaaaa', 'owner-test', 'S01', 'snapshot', 'hash', 'hash', now(), now(), now())
"""


def _apply(entrypoint: str, dsn: str) -> None:
    if entrypoint == STANDALONE:
        apply_schema(dsn)
    else:
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(MIGRATION.read_text(encoding="utf-8"))


def _assert_no_data_api_grants(connection: psycopg.Connection, schema: str, roles: tuple[str, ...]) -> None:
    assert connection.execute(
        "SELECT relname, relrowsecurity FROM pg_class JOIN pg_namespace ON pg_namespace.oid = relnamespace"
        " WHERE nspname = %s AND relkind = 'r' ORDER BY relname",
        (schema,),
    ).fetchall() == [(table, True) for table in TABLES]
    assert connection.execute(
        "SELECT relname FROM pg_class JOIN pg_namespace ON pg_namespace.oid = relnamespace"
        " CROSS JOIN LATERAL aclexplode(relacl) LEFT JOIN pg_roles ON pg_roles.oid = grantee"
        " WHERE nspname = %s AND (grantee = 0 OR rolname = ANY(%s))",
        (schema, list(roles)),
    ).fetchall() == []
    assert connection.execute(
        "SELECT attname FROM pg_attribute JOIN pg_class ON pg_class.oid = attrelid"
        " JOIN pg_namespace ON pg_namespace.oid = relnamespace"
        " CROSS JOIN LATERAL aclexplode(attacl) LEFT JOIN pg_roles ON pg_roles.oid = grantee"
        " WHERE nspname = %s AND (grantee = 0 OR rolname = ANY(%s))",
        (schema, list(roles)),
    ).fetchall() == []
    for table, column in IDENTITIES:
        (sequence,) = connection.execute("SELECT pg_get_serial_sequence(%s, %s)", (table, column)).fetchone()
        assert sequence is not None
        for role in roles:
            assert connection.execute(
                "SELECT has_sequence_privilege(%s, %s, 'USAGE, SELECT, UPDATE')", (role, sequence)
            ).fetchone() == (False,), (role, sequence)
    for table in TABLES:
        for role in roles:
            assert connection.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER'),"
                " has_any_column_privilege(%s, %s, 'SELECT, INSERT, UPDATE, REFERENCES')",
                (role, table, role, table),
            ).fetchone() == (False, False), (role, table)


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS)
def test_supabase_branch_schema(sandbox_test_dsn: str, entrypoint: str) -> None:
    """Cover provider default grants on objects and existing grants on individual columns."""
    with scratch_schema(sandbox_test_dsn) as (schema, dsn):
        with psycopg.connect(dsn) as connection:
            roles = tuple(
                name for (name,) in connection.execute(
                    "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s) ORDER BY rolname", (list(DATA_API_ROLES),)
                )
            )
            grantees = sql.SQL(", ").join([sql.SQL("PUBLIC"), *(sql.Identifier(role) for role in roles)])
            for object_type in (sql.SQL("TABLES"), sql.SQL("SEQUENCES")):
                connection.execute(
                    sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT ALL ON {} TO {}").format(
                        sql.Identifier(schema), object_type, grantees
                    )
                )

        _apply(entrypoint, dsn)
        with psycopg.connect(dsn) as connection:
            _assert_no_data_api_grants(connection, schema, roles)
            for table in TABLES:
                connection.execute(
                    sql.SQL("GRANT SELECT (branch_id) ON {} TO {}").format(sql.Identifier(table), grantees)
                )
                assert connection.execute(
                    "SELECT coalesce(rolname, 'PUBLIC') FROM pg_attribute"
                    " CROSS JOIN LATERAL aclexplode(attacl) LEFT JOIN pg_roles ON pg_roles.oid = grantee"
                    " WHERE attrelid = %s::regclass AND privilege_type = 'SELECT' ORDER BY grantee = 0 DESC, rolname",
                    (table,),
                ).fetchall() == [("PUBLIC",), *((role,) for role in roles)], table
                for role in roles:
                    assert connection.execute(
                        "SELECT has_column_privilege(%s, %s, 'branch_id', 'SELECT')", (role, table)
                    ).fetchone() == (True,), (role, table)

        _apply(entrypoint, dsn)
        with psycopg.connect(dsn) as connection:
            _assert_no_data_api_grants(connection, schema, roles)


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS)
def test_sandbox_schema_is_atomic_and_repeatable(sandbox_test_dsn: str, entrypoint: str) -> None:
    """An obstructed migration rolls back early changes, then upgrade and retry preserve prior rows."""
    with scratch_schema(sandbox_test_dsn) as (schema, dsn):
        with psycopg.connect(dsn) as connection:
            connection.execute("CREATE VIEW sandbox_commands AS SELECT 42 AS marker")
        with pytest.raises(psycopg.errors.WrongObjectType):
            _apply(entrypoint, dsn)
        with psycopg.connect(dsn) as connection:
            assert connection.execute(
                "SELECT to_regclass('sandbox_branches'), to_regclass('sandbox_events')"
            ).fetchone() == (None, None)
            assert connection.execute("SELECT marker FROM sandbox_commands").fetchone() == (42,)
            connection.execute("DROP VIEW sandbox_commands")
        create_old_shape(sandbox_test_dsn, schema)
        with psycopg.connect(dsn) as connection:
            connection.execute(SEED_BRANCH)
            connection.execute(
                "INSERT INTO sandbox_events (branch_id, event_uid, event_type, aggregate_id, occurred_at, payload)"
                " SELECT branch_id, 'event-one', 'example', 'refund', 'now', '{}' FROM sandbox_branches"
            )
            connection.execute(
                "INSERT INTO sandbox_commands (branch_id, idempotency_key, payload_digest, revision,"
                " canonical_hash, response_diff) SELECT branch_id, 'key-one', 'digest', 1, 'hash', '[]'"
                " FROM sandbox_branches"
            )

        for _ in range(2):
            _apply(entrypoint, dsn)
        with psycopg.connect(dsn) as connection:
            assert connection.execute("SELECT owner_session, generation FROM sandbox_branches").fetchall() == [
                ("owner-test", 0)
            ]
            assert connection.execute("SELECT event_uid, event_seq FROM sandbox_events").fetchall() == [
                ("event-one", 1)
            ]
            assert connection.execute(
                "SELECT idempotency_key, generation, response_verdict, response_invariants, command_seq"
                " FROM sandbox_commands"
            ).fetchall() == [("key-one", 0, {}, [], 1)]


def test_postgres_fixture_preserves_application_schema(
    sandbox_test_dsn: str, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """The real fixture preserves application rows and removes its scratch schema on teardown."""
    fixture_schema = None

    def assert_fixture_schema_was_removed() -> None:
        if fixture_schema is not None:
            with psycopg.connect(sandbox_test_dsn) as connection:
                assert connection.execute("SELECT to_regnamespace(%s)", (fixture_schema,)).fetchone() == (None,)

    # The dynamic fixture finishes before this finalizer because pytest unwinds in reverse order.
    request.addfinalizer(assert_fixture_schema_was_removed)

    with scratch_schema(sandbox_test_dsn) as (application_schema, application_dsn):
        apply_schema(application_dsn)
        with psycopg.connect(application_dsn) as connection:
            connection.execute(SEED_BRANCH)

        monkeypatch.setenv(APPLICATION_DATABASE_URL_ENV, application_dsn)
        monkeypatch.setenv(TEST_DATABASE_URL_ENV, sandbox_test_dsn)
        store: PostgresBranchStore = request.getfixturevalue("database_store")

        with psycopg.connect(application_dsn) as connection:
            assert connection.execute("SELECT owner_session FROM sandbox_branches").fetchall() == [("owner-test",)]
        with psycopg.connect(store.database_url) as connection:
            (fixture_schema,) = connection.execute("SELECT current_schema()").fetchone()
            assert fixture_schema != application_schema
            assert connection.execute("SELECT owner_session FROM sandbox_branches").fetchall() == []
