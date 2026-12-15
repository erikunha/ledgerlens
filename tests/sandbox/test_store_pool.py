"""Check the sandbox session budget and transaction recovery against PostgreSQL."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from time import monotonic, sleep
from traceback import format_exception
from urllib.parse import urlunsplit

import psycopg_pool
import pytest
from psycopg import ProgrammingError

from ledgerlens.replay.bundle import MANIFEST_FILE, bundle_digest
from ledgerlens.replay.postgres import StoredRecording, import_recording, recording_files
from ledgerlens.sandbox.postgres_store import PostgresBranchStore, apply_schema

from .postgres_tools import scratch_schema
from .test_store_contract import OWNER, _row

WORKERS = 12
MAX_SANDBOX_SESSIONS = 4
WAIT_SECONDS = 10
POLL_SECONDS = 0.01
RECORDINGS_TEST_DSN = "LEDGERLENS_RECORDINGS_TEST_DSN"
RECORDING = Path(__file__).resolve().parents[2] / "data" / "eval" / "replay" / "s01"
LIVE_SESSIONS = "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s"
WAITING_SESSIONS = f"{LIVE_SESSIONS} AND wait_event_type = 'Lock'"


def test_malformed_database_url_never_reaches_the_pool(monkeypatch, caplog):
    marker = "synthetic-password-marker"
    synthetic_dsn = urlunsplit(("postgresql", f"fixture:%{marker}@127.0.0.1", "/sandbox", "", ""))
    store = PostgresBranchStore(synthetic_dsn)

    def refuse_pool_start(*args, **kwargs):
        pytest.fail("the malformed connection string reached pool startup")

    monkeypatch.setattr(psycopg_pool, "ConnectionPool", refuse_pool_start)
    with pytest.raises(ProgrammingError, match="Invalid sandbox database connection string") as failure:
        store.list_branches(OWNER)

    assert marker not in "".join(format_exception(failure.value))
    assert marker not in caplog.text


def test_sandbox_session_budget_during_concurrent_requests(sandbox_test_dsn):
    import psycopg
    from psycopg.conninfo import make_conninfo

    recording_dsn = os.environ.get(RECORDINGS_TEST_DSN)
    database_url = recording_dsn or sandbox_test_dsn
    recording = None
    if recording_dsn:
        digest = import_recording(RECORDING, recording_dsn)
        assert digest == bundle_digest(RECORDING)
        recording = StoredRecording(digest, recording_dsn)

    with scratch_schema(database_url) as (schema, dsn):
        apply_schema(dsn)
        store = PostgresBranchStore(make_conninfo(dsn, application_name=schema))
        start = Barrier(WORKERS + 1, timeout=WAIT_SECONDS)
        row = _row()

        def list_owner_branches():
            start.wait()
            return store.list_branches(OWNER)

        try:
            with psycopg.connect(dsn, autocommit=True) as monitor:
                assert monitor.execute(LIVE_SESSIONS, (schema,)).fetchone() == (0,)
                store.create_branch(row)
                with ThreadPoolExecutor(max_workers=WORKERS) as executor:
                    # Keep all four sessions busy so the remaining workers have to wait.
                    with psycopg.connect(dsn) as blocker:
                        blocker.execute("LOCK TABLE sandbox_branches IN ACCESS EXCLUSIVE MODE")
                        requests = [executor.submit(list_owner_branches) for _ in range(WORKERS)]
                        start.wait()
                        deadline = monotonic() + WAIT_SECONDS
                        while monitor.execute(WAITING_SESSIONS, (schema,)).fetchone()[0] < MAX_SANDBOX_SESSIONS:
                            assert monotonic() < deadline, "four separate sandbox sessions never reached the lock"
                            sleep(POLL_SECONDS)
                        if recording is not None:
                            assert recording_files(recording)[MANIFEST_FILE] == (RECORDING / MANIFEST_FILE).read_bytes()
                    assert [request.result(timeout=WAIT_SECONDS) for request in requests] == [[row]] * WORKERS
                assert monitor.execute(LIVE_SESSIONS, (schema,)).fetchone()[0] <= MAX_SANDBOX_SESSIONS
        finally:
            store.close()


def test_sandbox_rolls_back_sql_failure_and_reopens_after_close(database_store):
    row = _row()
    database_store.create_branch(row)
    with pytest.raises(ValueError, match="already exists"):
        database_store.create_branch(row)

    assert database_store.get_branch(row.branch_id, OWNER) == row
    database_store.close()
    touched = database_store.touch_branch(row.branch_id, OWNER, row.created_at, row.expires_at + timedelta(hours=1))
    assert touched.expires_at == row.expires_at + timedelta(hours=1)
    assert touched.created_at.utcoffset() == timedelta(0)
