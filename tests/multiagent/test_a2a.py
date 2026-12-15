"""Exercise task admission, an independent worker, stable deduplication and account isolation."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from ledgerlens.multiagent.a2a import AuditExchange, audit_card
from ledgerlens.multiagent.auditor import audit
from ledgerlens.multiagent.state import AuditOpinion, dossier
from tests.multiagent.test_contracts import proposal, source


def call(method, params):
    return {"jsonrpc": "2.0", "id": "request-1", "method": method, "params": params}


def message(request):
    return call(
        "message/send",
        {
            "message": {
                "kind": "message",
                "messageId": "message-1",
                "role": "user",
                "parts": [{"kind": "data", "data": request.model_dump(mode="json")}],
            },
            "configuration": {"acceptedOutputModes": ["application/json"]},
        },
    )


def request():
    return dossier(proposal(source()), account_id="C-0412", case_id="EC-01", revision=1, evidence_version="v1")


def test_a2a_task_lifecycle(pg_store):
    exchange = AuditExchange(pg_store)
    identity = ("supervisor", "C-0412")
    assert audit_card("https://example.test/a2a")["protocolVersion"] == "0.3.0"
    wire = message(request())
    task = exchange.rpc(identity, wire)["result"]
    assert task["status"]["state"] == "submitted" and "history" not in task
    lookup = call("tasks/get", {"id": task["id"]})
    other = exchange.rpc(("supervisor", "C-0205"), lookup)["error"]
    assert other == exchange.rpc(identity, call("tasks/get", {"id": "unknown"}))["error"]
    exchange.work(identity, task["id"], lambda req: audit(req, lambda _: source(), locale="pt-BR"))
    done = exchange.rpc(identity, lookup)["result"]
    assert done["status"]["state"] == "completed"
    opinion = AuditOpinion.model_validate(done["artifacts"][0]["parts"][0]["data"])
    assert opinion.proposal_digest == request().proposal_digest
    assert "history" not in done


def test_a2a_lost_reply_recovers_same_task(pg_store):
    first = AuditExchange(pg_store)
    identity = ("supervisor", "C-0412")
    wire = message(request())
    task = first.rpc(identity, wire)["result"]
    second = AuditExchange(pg_store)
    assert second.rpc(identity, wire)["result"] == task
    second.work(identity, task["id"], lambda req: audit(req, lambda _: source(), locale="pt-BR"))
    second.work(identity, task["id"], lambda req: (_ for _ in ()).throw(AssertionError("terminal task reran")))
    assert second.rpc(identity, wire)["result"]["status"]["state"] == "completed"


def test_a2a_concurrent_send_has_one_task(pg_store):
    from ledgerlens.multiagent.runtime_db import connect_runtime

    identity = ("supervisor", "C-0412")
    wire = message(request())
    ready = Barrier(2)

    def send():
        exchange = AuditExchange(pg_store)
        ready.wait(timeout=5)
        return exchange.rpc(identity, wire)["result"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [pool.submit(send) for _ in range(2)]
        assert first.result(timeout=10) == second.result(timeout=10)
    with connect_runtime(pg_store) as db:
        assert db.execute("SELECT count(*) AS total FROM audit_task").fetchone()["total"] == 1


def test_a2a_recovers_after_worker_loses_lease(pg_store, monkeypatch):
    from ledgerlens.multiagent import a2a
    from ledgerlens.multiagent.runtime_db import connect_runtime

    class WorkerStopped(BaseException):
        pass

    def interrupted(_req):
        raise WorkerStopped()

    # A stale clock on the worker cannot keep an expired task reserved.
    monkeypatch.setattr(a2a, "time", lambda: 1, raising=False)
    monkeypatch.setattr(a2a, "AUDIT_TIMEOUT_SECONDS", 5)
    first = AuditExchange(pg_store)
    identity = ("supervisor", "C-0412")
    task = first.rpc(identity, message(request()))["result"]
    with pytest.raises(WorkerStopped):
        first.work(identity, task["id"], interrupted)
    with connect_runtime(pg_store) as db:
        assert db.execute("SELECT expires > clock_timestamp() AS active FROM audit_task").fetchone()["active"]
        db.execute("UPDATE audit_task SET expires=clock_timestamp() - interval '1 second'")
    second = AuditExchange(pg_store)
    result = second.exchange(identity, request(), lambda req: audit(req, lambda _: source(), locale="pt-BR"),
                             message_id="message-1")
    assert result is not None
    assert result.proposal_digest == request().proposal_digest
    assert second.rpc(identity, message(request()))["result"]["id"] == task["id"]


def test_a2a_reused_message_id_rejects_changed_payload(pg_store):
    exchange = AuditExchange(pg_store)
    identity = ("supervisor", "C-0412")
    wire = message(request())
    original = exchange.rpc(identity, wire)["result"]
    wire["params"]["message"]["parts"][0]["data"]["revision"] = 5
    assert exchange.rpc(identity, wire)["error"]["code"] == -32099
    assert exchange.rpc(identity, call("tasks/get", {"id": original["id"]}))["result"] == original


def test_late_audit_result_cannot_overwrite_revision(pg_store):
    from threading import Event

    from ledgerlens.multiagent.runtime_db import connect_runtime

    exchange = AuditExchange(pg_store)
    identity = ("supervisor", "C-0412")
    task = exchange.rpc(identity, message(request()))["result"]
    ready, finish = Event(), Event()

    def slow(req):
        ready.set()
        assert finish.wait(10)
        return audit(req, lambda _: None, locale="pt-BR")

    with ThreadPoolExecutor(max_workers=1) as pool:
        delayed = pool.submit(exchange.work, identity, task["id"], slow)
        assert ready.wait(10)
        try:
            with connect_runtime(pg_store) as db:
                db.execute("UPDATE audit_task SET expires=clock_timestamp() - interval '1 second' WHERE id=%s",
                           (task["id"],))
            assert exchange.work(identity, task["id"], lambda req: audit(req, lambda _: source(), locale="pt-BR"))
            completed = exchange.rpc(identity, call("tasks/get", {"id": task["id"]}))
        finally:
            finish.set()
        assert not delayed.result()
    assert exchange.rpc(identity, call("tasks/get", {"id": task["id"]})) == completed


def test_accepts_only_a_valid_dossier_for_the_authenticated_account(pg_store):
    exchange = AuditExchange(pg_store)
    wire = message(request())
    assert exchange.rpc(("supervisor", "C-0205"), wire)["error"]["code"] == -32602
    wire["params"]["message"]["contextId"] = {"unexpected": True}
    assert exchange.rpc(("supervisor", "C-0412"), wire)["error"]["code"] == -32602
    assert exchange.rpc(("supervisor", "C-0412"), call("tasks/get", {"id": {}}))["error"]["code"] == -32602


def test_auditor_uses_its_own_login_unless_an_explicit_dsn_is_given(monkeypatch):
    from ledgerlens.multiagent.a2a import AuditExchange

    monkeypatch.setenv("LEDGERLENS_DATABASE_URL", "dbname=supervisor_test")
    monkeypatch.setenv("LEDGERLENS_AUDIT_DATABASE_URL", "dbname=auditor_test")
    assert AuditExchange().dsn == "dbname=auditor_test"
    assert AuditExchange("dbname=dossier_test").dsn == "dbname=dossier_test"
