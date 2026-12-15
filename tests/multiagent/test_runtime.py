"""Verify that a restarted supervisor resumes a reserved audit on its prior checkpoint."""

from functools import partial

import pytest

from ledgerlens.multiagent import a2a
from ledgerlens.multiagent.profile import load_profile
from ledgerlens.multiagent.runtime_db import connect_runtime
from ledgerlens.multiagent.service import InvestigationService, Principal
from ledgerlens.multiagent.state import Notice
from ledgerlens.multiagent.workbench import open_workbench


def test_supervisor_recovery_keeps_investigation_and_audit_identity(pg_store, monkeypatch):
    class WorkerStopped(BaseException):
        pass

    def interrupted(_request):
        raise WorkerStopped()

    store = pg_store
    bench = partial(open_workbench, load_profile())
    principal = Principal("operator", "C-0412", "reviewer")
    thread = "audit-recovery"
    first = InvestigationService(store, bench)
    original = first.exchange.work

    def crash(identity, task_id, _handler):
        return original(identity, task_id, interrupted)

    monkeypatch.setattr(a2a, "LEASE_SECONDS", 1.0)
    monkeypatch.setattr(first.exchange, "work", crash)
    with pytest.raises(WorkerStopped):
        first.start(principal, thread, case_id="EC-01")
    active = first.inspect(principal, thread)
    with connect_runtime(store) as connection:
        row = connection.execute("SELECT id, message, status FROM audit_task").fetchone()
        reserved_id, message_id, status = row["id"], row["message"], row["status"]
    assert status == a2a.WORKING

    second = InvestigationService(store, bench)
    result = second.start(principal, thread, case_id="EC-01")
    assert result["status"] == a2a.COMPLETED
    assert result["run_id"] == active["run_id"]
    with connect_runtime(store) as connection:
        recovered = [tuple(row.values()) for row in connection.execute("SELECT id, message, status FROM audit_task")]
    assert recovered == [(reserved_id, message_id, a2a.COMPLETED)]
    events = second.events(principal, thread)
    assert [row["event"] for row in events].count(Notice.INVESTIGATED) == 1
    assert [row["event"] for row in events].count(Notice.AUDITED) == 1
