"""Exercise the Space database startup checks without a hosted connection."""

from pathlib import Path
from urllib.parse import quote

import psycopg
import pytest

from scripts import check_space_database

PROJECT = "abcdefghijklmnopqrst"
ROLE = "ledgerlens_space"
HOST = "aws-1-us-east-2.pooler.supabase.com"
PASSWORD = "test:example@password"
SCHEME = "postgresql"
ADDRESS = f"{SCHEME}://{ROLE}.{PROJECT}:{quote(PASSWORD, safe='')}@{HOST}:5432/postgres"
CA = "/etc/ssl/certs/ledgerlens-supabase.crt"
OPTIONS = f"?sslmode=verify-full&sslrootcert={quote(CA, safe='')}"
DATABASE_ENV = "LEDGERLENS_DATABASE_URL"
PROJECT_ENV = "LEDGERLENS_SUPABASE_PROJECT_REF"


class Connection:
    """Return the rows the documented psycopg Connection and Cursor APIs expose."""

    read_only = False

    def __init__(self, rows):
        self.rows = iter(rows)
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def execute(self, query):
        assert self.read_only
        self.queries.append(" ".join(query.split()))
        return self

    def fetchone(self):
        return next(self.rows)


@pytest.fixture
def configuration(monkeypatch):
    monkeypatch.setenv(DATABASE_ENV, ADDRESS + OPTIONS)
    monkeypatch.setenv(PROJECT_ENV, PROJECT)


@pytest.fixture
def check(monkeypatch, configuration):
    def stub(*rows, connect_error=False, ledger_error=False):
        connection = Connection(rows)
        connections = []
        refs = []

        def connect(dsn, **options):
            connections.append((dsn, options))
            if connect_error:
                raise psycopg.OperationalError(PASSWORD)
            return connection

        def load_document(ref):
            refs.append(ref)
            if ledger_error:
                raise ValueError(PASSWORD)

        monkeypatch.setattr(check_space_database.psycopg, "connect", connect)
        monkeypatch.setattr(check_space_database, "load_document", load_document)
        return connection, connections, refs

    return stub


@pytest.mark.parametrize("extra", ("", "&application_name=ledgerlens-space&connect_timeout=6"))
def test_verifies_pooler_identity_permissions_and_ledger(check, monkeypatch, capsys, extra):
    dsn = ADDRESS + OPTIONS + extra
    monkeypatch.setenv(DATABASE_ENV, dsn)
    connection, connections, refs = check((ROLE, False), (True, False, False), (1,))

    assert check_space_database.main() == 0

    assert len(connections) == 1
    assert connections[0][0] == dsn
    assert connections[0][1]["gssencmode"] == "disable"
    assert refs == [Path(__file__).resolve().parents[1] / "data" / "ledger.ref.json"]
    role_query, grants_query, recording_query, sandbox_query = connection.queries
    assert "current_user" in role_query
    flags = ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls")
    assert all(flag in role_query for flag in flags)
    assert "pg_catalog.pg_roles" in role_query
    assert "has_table_privilege" in grants_query
    assert "has_any_column_privilege" in grants_query
    grants = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER", "SELECT WITH GRANT OPTION")
    assert all(grant in grants_query for grant in grants)
    assert "ledgerlens_recording.bundles" in grants_query
    assert recording_query == "SELECT 1 FROM ledgerlens_recording.bundles LIMIT 1"
    assert sandbox_query == "SELECT branch_id, generation FROM public.sandbox_branches LIMIT 0"
    assert capsys.readouterr().out == "Space database check passed.\n"


@pytest.mark.parametrize(
    "dsn",
    (
        "",
        ADDRESS.replace(ROLE, "postgres") + OPTIONS,
        ADDRESS.replace(PROJECT, PROJECT[::-1]) + OPTIONS,
        ADDRESS.replace(HOST, f"db.{PROJECT}.supabase.co") + OPTIONS,
        ADDRESS.replace(HOST, "unrecognized.pooler.supabase.com") + OPTIONS,
        ADDRESS.replace(HOST, HOST + ".example.org") + OPTIONS,
        ADDRESS.replace(HOST, f"{HOST}:5432,{HOST}") + OPTIONS,
        ADDRESS.replace(":5432", ":6543") + OPTIONS,
        ADDRESS.replace("/postgres", "/another") + OPTIONS,
        ADDRESS.replace(f":{quote(PASSWORD, safe='')}@", "@") + OPTIONS,
        ADDRESS + "?sslmode=verify-full",
        ADDRESS + OPTIONS.replace("verify-full", "require"),
        ADDRESS + OPTIONS.replace(quote(CA, safe=""), "system"),
        ADDRESS + OPTIONS + "&sslmode=disable",
        ADDRESS + OPTIONS + "&ssl%6dode=verify-full",
        ADDRESS + OPTIONS + "&hostaddr=192.0.2.1",
        ADDRESS + OPTIONS + "&user=postgres",
        ADDRESS + OPTIONS + "&application_name=other",
        ADDRESS + OPTIONS + "&connect_timeout=0",
        ADDRESS + OPTIONS + "&connect_timeout=1x",
        ADDRESS + OPTIONS + "#",
        ADDRESS + OPTIONS + "&",
        ADDRESS + OPTIONS + "\n",
    ),
)
def test_rejects_unsafe_or_ambiguous_urls_before_connecting(check, monkeypatch, capsys, dsn):
    monkeypatch.setenv(DATABASE_ENV, dsn)
    _, connections, refs = check()

    assert check_space_database.main() == 1

    assert (connections, refs) == ([], [])
    assert capsys.readouterr().err == "Space database configuration is invalid.\n"


@pytest.mark.parametrize("variable", (PROJECT_ENV, "PGHOSTADDR", "PGSERVICE", "PGOPTIONS"))
def test_rejects_missing_project_or_ambient_connection_overrides(check, monkeypatch, capsys, variable):
    monkeypatch.setenv(variable, "bad-value")
    _, connections, refs = check()

    assert check_space_database.main() == 1

    assert (connections, refs) == ([], [])
    assert capsys.readouterr().err == "Space database configuration is invalid.\n"


@pytest.mark.parametrize(
    ("role_row", "grants_row", "bundle_row"),
    (
        (("postgres", False), (True, False, False), (1,)),
        ((ROLE, True), (True, False, False), (1,)),
        (None, (True, False, False), (1,)),
        ((ROLE, False), (False, False, False), (1,)),
        ((ROLE, False), (True, True, False), (1,)),
        ((ROLE, False), (True, False, True), (1,)),
        ((ROLE, False), (True, False, False), None),
    ),
)
def test_rejects_unexpected_privilege_or_missing_data(check, capsys, role_row, grants_row, bundle_row):
    _, _, refs = check(role_row, grants_row, bundle_row)

    assert check_space_database.main() == 1

    assert refs == []
    assert capsys.readouterr().err == "Space database check failed.\n"


@pytest.mark.parametrize("failure", ("connect_error", "ledger_error"))
def test_runtime_failures_report_only_the_safe_summary(check, capsys, failure):
    check((ROLE, False), (True, False, False), (1,), **{failure: True})

    assert check_space_database.main() == 1

    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "Space database check failed.\n"


def test_hosted_read_never_rebuilds_from_disk(monkeypatch, tmp_path):
    from ledgerlens.eval import dataset

    def missing(*args):
        raise dataset.LedgerReferenceError("missing hosted generation")

    monkeypatch.setenv("LEDGERLENS_CATALOG_REQUIRED", "1")
    monkeypatch.setattr(dataset, "write_generation_reference", missing)
    with pytest.raises(dataset.LedgerReferenceError, match="missing hosted"):
        dataset.build_sample_ledger(tmp_path / "demo.json")
