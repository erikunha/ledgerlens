"""Exercise the approved ledger through PostgreSQL and the investigation tools."""

import os
import socket
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest
from psycopg import OperationalError

from ledgerlens.multiagent import ledger_backend
from ledgerlens.multiagent.locale_data import text
from ledgerlens.multiagent.policy_backend import POLICY_DSN_ENV, PgvectorPolicyIndex, PolicyBackendError
from ledgerlens.multiagent.profile import load_profile
from ledgerlens.multiagent.workbench import WorkbenchError, open_workbench

DATABASE_ENV = "LEDGERLENS_DATABASE_URL"
TEST_DATABASE_ENV = "LEDGERLENS_TEST_PGVECTOR_DSN"
MIGRATION = Path(__file__).parents[2] / "supabase/migrations/20261213000200_ledgerlens_ledger.sql"
APPROVED_ACCOUNT = "C-0412"
OTHER_ACCOUNT = "C-0205"
VARIANT = "f" * 64
READER_ROLE = "ledgerlens_ledger_reader"
IPV4_LOOPBACK = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 0))
IPV6_LOOPBACK = (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("::1", 0, 0, 0))
EXTERNAL_IPV4 = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("192.0.2.45", 0))


@pytest.fixture
def postgres(monkeypatch):
    dsn = os.getenv(TEST_DATABASE_ENV)
    if not dsn:
        pytest.skip(f"Set {TEST_DATABASE_ENV} to a disposable loopback Supabase database.")
    from psycopg import connect
    from psycopg.conninfo import conninfo_to_dict

    assert conninfo_to_dict(dsn).get("host") in {"127.0.0.1", "localhost", "::1"}
    monkeypatch.setenv(DATABASE_ENV, dsn)
    with connect(dsn, autocommit=True) as connection:
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        yield connection


@pytest.mark.parametrize("dsn", [None, "postgresql://[invalid"])
def test_unavailable_database_does_not_fall_back_to_profile(monkeypatch, dsn):
    if dsn is None:
        monkeypatch.delenv(DATABASE_ENV, raising=False)
    else:
        monkeypatch.setenv(DATABASE_ENV, dsn)
    profile = load_profile()
    with pytest.raises(WorkbenchError, match=text("ledger_unavailable", profile.language)):
        with open_workbench(profile, case_id="EC-01"):
            pytest.fail("The investigation opened without PostgreSQL.")


@pytest.mark.parametrize(
    ("address", "pg_hostaddr", "expected"),
    [
        ("127.0.0.1/postgres?connect_timeout=30", None, 30),
        ("[::1]/postgres?connect_timeout=1", None, 1),
        ("127.0.0.1/postgres", None, 5),
        ("example.invalid/postgres?connect_timeout=30", None, 5),
        ("localhost,example.invalid/postgres?connect_timeout=30", None, 5),
        ("localhost/postgres?connect_timeout=30&hostaddr=192.0.2.1", None, 5),
        ("localhost/postgres?connect_timeout=30", "192.0.2.1", 5),
        ("localhost/postgres?connect_timeout=30&hostaddr=127.0.0.1", "192.0.2.1", 30),
    ],
)
def test_ledger_connection_timeout(monkeypatch, address, pg_hostaddr, expected):
    dsn = f"postgresql://{address}"
    monkeypatch.setenv(DATABASE_ENV, dsn)
    if pg_hostaddr is None:
        monkeypatch.delenv("PGHOSTADDR", raising=False)
    else:
        monkeypatch.setenv("PGHOSTADDR", pg_hostaddr)
    connect = Mock(side_effect=OperationalError)
    monkeypatch.setattr(ledger_backend, "connect", connect)

    with pytest.raises(ledger_backend.LedgerBackendError):
        ledger_backend.read_postgres_ledger(load_profile(), APPROVED_ACCOUNT)

    connect.assert_called_once_with(dsn, connect_timeout=expected)


@pytest.mark.parametrize(
    ("host", "address_query", "inherited", "resolved", "expected_options", "require_tls"),
    [
        ("localhost", "", None, [IPV6_LOOPBACK, IPV4_LOOPBACK],
         {"host": "localhost,localhost", "hostaddr": "::1,127.0.0.1", "connect_timeout": 30}, False),
        ("localhost", "&hostaddr=", "192.0.2.45", [IPV4_LOOPBACK],
         {"host": "localhost", "hostaddr": "127.0.0.1", "connect_timeout": 30}, False),
        ("localhost", "", None, [IPV6_LOOPBACK, EXTERNAL_IPV4], {"connect_timeout": 5}, True),
        ("localhost", "", None, [EXTERNAL_IPV4], {"connect_timeout": 5}, True),
        ("localhost", "", None, [], {"connect_timeout": 5}, True),
        ("localhost", "", None, socket.gaierror(), {"connect_timeout": 5}, True),
        ("localhost", "&hostaddr=127.0.0.1", "192.0.2.45", None, {"connect_timeout": 30}, False),
        ("localhost", "", "::1", None, {"connect_timeout": 30}, False),
        ("127.0.0.1", "", None, None, {"connect_timeout": 30}, False),
        ("[::1]", "", None, None, {"connect_timeout": 30}, False),
    ],
)
def test_localhost_resolution_pins_only_loopback_addresses(
    monkeypatch, host, address_query, inherited, resolved, expected_options, require_tls
):
    dsn = f"postgresql://{host}/postgres?connect_timeout=30{address_query}"
    monkeypatch.setenv(DATABASE_ENV, dsn)
    monkeypatch.setenv(POLICY_DSN_ENV, dsn)
    if inherited is None:
        monkeypatch.delenv("PGHOSTADDR", raising=False)
    else:
        monkeypatch.setenv("PGHOSTADDR", inherited)
    resolve = Mock(side_effect=resolved) if isinstance(resolved, OSError) else Mock(return_value=resolved)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    ledger_connect = Mock(side_effect=OperationalError)
    policy_connect = Mock(side_effect=OperationalError)
    monkeypatch.setattr(ledger_backend, "connect", ledger_connect)
    monkeypatch.setattr(psycopg, "connect", policy_connect)
    profile = load_profile()

    with pytest.raises(ledger_backend.LedgerBackendError):
        ledger_backend.read_postgres_ledger(profile, APPROVED_ACCOUNT)
    ledger_connect.assert_called_once_with(dsn, **expected_options)
    if resolved is None:
        resolve.assert_not_called()
    else:
        resolve.assert_called_once()
        assert resolve.call_args.args[0] == "localhost"
    resolve.reset_mock()

    with pytest.raises(PolicyBackendError):
        PgvectorPolicyIndex.from_environment(profile).search("refund", 1)
    tls = {"sslmode": "verify-full"} if require_tls else {}
    policy_connect.assert_called_once_with(dsn, **expected_options, **tls)
    if resolved is None:
        resolve.assert_not_called()
    else:
        resolve.assert_called_once()
        assert resolve.call_args.args[0] == "localhost"


@pytest.mark.parametrize("timeout", ["0", "-1", "1.5", "not-an-integer", "", "1_000", "%D9%A1"])
def test_ledger_invalid_timeout_is_sanitized(monkeypatch, timeout):
    monkeypatch.setenv(
        DATABASE_ENV, f"postgresql://reader@127.0.0.1/private_ledger?connect_timeout={timeout}"
    )
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    connect = Mock(side_effect=OperationalError)
    monkeypatch.setattr(ledger_backend, "connect", connect)

    with pytest.raises(ledger_backend.LedgerBackendError) as error:
        ledger_backend.read_postgres_ledger(load_profile(), APPROVED_ACCOUNT)

    assert str(error.value) == "The account ledger is unavailable."
    assert error.value.__suppress_context__
    connect.assert_not_called()


def test_ledger_seed_matches_approved_profile():
    migration = MIGRATION.read_text(encoding="utf-8")
    from ledgerlens.multiagent.ledger_backend import render_ledger_seed

    stored = migration.split("-- BEGIN PROFILE SEED\n")[1].split("-- END PROFILE SEED\n")[0]
    assert stored == render_ledger_seed(load_profile())


def test_ledger_snapshot_is_scoped_to_account_and_profile(postgres):
    profile = load_profile()
    with open_workbench(profile, case_id="EC-01") as investigator:
        query = investigator.tools["query_ledger"].invoke({})
        record = investigator.tools["get_ledger_record"].invoke({"id": "TX-2048"})
        events = investigator.tools["get_ledger_record"].invoke({"id": "TX-2048", "kind": "events"})
        assert [(row["id"], row["amount"]) for row in query["data"]["rows"]] == [("TX-2048", "100.00")]
        assert record["data"]["refunds"][0]["payout_amount"] == "549.31"
        assert [row["applied_rate"] for row in record["data"]["fx_applied"]] == ["5.6679", "5.4931"]
        assert [(row["event_id"], row["type"]) for row in events["data"]["events"]] == [
            (8291, "payment.authorized"),
            (8292, "payment.captured"),
            (8293, "fx.applied"),
            (8294, "refund.requested"),
            (8295, "fx.applied"),
            (8296, "payment.refunded"),
        ]
        assert set(events["data"]["events"][0]) == {"event_id", "occurred_at", "type", "aggregate_type", "aggregate_id"}
        citation = record["evidence_ids"][0]
        original_ref = investigator.resolve(citation).ref

    with open_workbench(profile, case_id="EC-01") as auditor:
        assert auditor.resolve(citation).ref == original_ref
    with open_workbench(profile, case_id="EC-05") as other:
        assert [row["id"] for row in other.tools["query_ledger"].invoke({})["data"]["rows"]] == ["TX-2061", "TX-2060"]
        assert other.resolve(citation) is None
        foreign = other.tools["get_ledger_record"].invoke({"id": "TX-2048"})
        missing = other.tools["get_ledger_record"].invoke({"id": "TX-9999"})
        assert foreign == missing

    assert postgres.execute(
        "SELECT ledgerlens_ledger.read_snapshot(%s, %s)", (VARIANT, APPROVED_ACCOUNT)
    ).fetchone() == (None,)
    assert postgres.execute(
        "SELECT ledgerlens_ledger.read_snapshot(%s, %s)", (profile.identity, "C-9999")
    ).fetchone() == (None,)
    assert postgres.execute(
        "SELECT ledgerlens_ledger.read_snapshot(%s, %s) IS NOT NULL", (profile.identity, APPROVED_ACCOUNT)
    ).fetchone() == (True,)
    assert postgres.execute(
        """SELECT has_schema_privilege(%(role)s, 'ledgerlens_ledger', 'USAGE'),
                  has_function_privilege(%(role)s, 'ledgerlens_ledger.read_snapshot(text,text)', 'EXECUTE'),
                  has_table_privilege(%(role)s, 'ledgerlens_ledger.snapshots', 'SELECT,INSERT,UPDATE,DELETE'),
                  rolcanlogin
           FROM pg_roles WHERE rolname = %(role)s""",
        {"role": READER_ROLE},
    ).fetchone() == (True, True, False, False)
    assert postgres.execute(
        """SELECT count(*) FROM pg_roles
           WHERE rolname IN ('anon', 'authenticated', 'service_role')
             AND has_function_privilege(rolname, 'ledgerlens_ledger.read_snapshot(text,text)', 'EXECUTE')"""
    ).fetchone() == (0,)


def test_tampered_postgres_snapshot_is_rejected(postgres):
    profile = load_profile()
    with pytest.raises(WorkbenchError, match=text("ledger_unavailable", profile.language)):
        with open_workbench(replace(profile, identity=VARIANT), case_id="EC-01"):
            pytest.fail("The unseeded profile opened another profile's rows.")

    postgres.execute(
        """INSERT INTO ledgerlens_ledger.snapshots (profile_id, account_id, payload)
           SELECT %s, account_id, jsonb_set(payload, '{transactions,0,amount_minor}', '99900')
           FROM ledgerlens_ledger.snapshots WHERE profile_id = %s AND account_id = %s""",
        (VARIANT, profile.identity, APPROVED_ACCOUNT),
    )
    try:
        with pytest.raises(WorkbenchError, match=text("ledger_unavailable", profile.language)):
            with open_workbench(replace(profile, identity=VARIANT), case_id="EC-01"):
                pytest.fail("The investigation accepted the altered amount.")
    finally:
        postgres.execute("DELETE FROM ledgerlens_ledger.snapshots WHERE profile_id = %s", (VARIANT,))


def test_ledger_seed_is_idempotent(postgres):
    profile = load_profile()
    rows_sql = "SELECT account_id, payload FROM ledgerlens_ledger.snapshots WHERE profile_id = %s ORDER BY account_id"
    before = postgres.execute(rows_sql, (profile.identity,)).fetchall()
    assert len(before) == len(profile.accounts) == 4
    assert dict(before)[OTHER_ACCOUNT]["transactions"][0]["id"] == "TX-2061"
    postgres.execute(MIGRATION.read_text(encoding="utf-8"))
    assert postgres.execute(rows_sql, (profile.identity,)).fetchall() == before
