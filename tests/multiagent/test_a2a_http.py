"""Exercise negotiation, isolation and recovery over the HTTP A2A transport."""

import hashlib
import json
import os
from urllib.parse import urlsplit

import httpx
import pytest

from ledgerlens.multiagent.a2a import AuditExchange, audit_card
from ledgerlens.multiagent.runtime_db import connect_runtime
from tests.multiagent.test_a2a import call, message, request
from tests.multiagent.test_deployment import (
    ACCOUNT,
    FOREIGN_TOKEN,
    GRAPH_NAME,
    LOCAL_TOKEN,
    OTHER_ACCOUNT,
    OTHER_PRINCIPAL,
    PRINCIPAL,
    SERVER_URL,
)

ORIGIN = "http://127.0.0.1:48204"
CARD = "/.well-known/agent-card.json"
RPC = "/a2a"
OWNER_HEADERS = {"Authorization": f"Bearer {LOCAL_TOKEN}"}
FOREIGN_HEADERS = {"Authorization": f"Bearer {FOREIGN_TOKEN}"}
SERVER_STORE = "LEDGERLENS_TEST_DATABASE_URL"


def a2a_test_token(server_token: str) -> str:
    return hashlib.sha256(f"a2a:{server_token}".encode()).hexdigest()


@pytest.fixture
def transport_env(pg_store, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LEDGERLENS_A2A_ORIGIN", ORIGIN)
    monkeypatch.setenv("LEDGERLENS_AUDIT_DATABASE_URL", pg_store)
    monkeypatch.setenv("LEDGERLENS_A2A_SERVER_TOKENS", json.dumps({
        name: {"account_id": account, "token_sha256": hashlib.sha256(token.encode()).hexdigest()}
        for name, account, token in ((PRINCIPAL, ACCOUNT, LOCAL_TOKEN), (OTHER_PRINCIPAL, OTHER_ACCOUNT, FOREIGN_TOKEN))
    }))
    return pg_store


def _real_dossier():
    from ledgerlens.multiagent.investigator import investigate_case
    from ledgerlens.multiagent.profile import load_profile
    from ledgerlens.multiagent.state import dossier
    from ledgerlens.multiagent.workbench import open_workbench

    with open_workbench(load_profile(), case_id="EC-01", account_id=ACCOUNT) as bench:
        return dossier(investigate_case(bench), case_id="EC-01", account_id=ACCOUNT, revision=1,
                       evidence_version=bench.evidence_version)


def test_a2a_http_discovery_submission_and_scoped_recovery(transport_env):
    from starlette.testclient import TestClient

    from ledgerlens.multiagent.a2a_http import app

    request_data = _real_dossier()
    wire = message(request_data)
    wire["params"]["configuration"]["blocking"] = False
    with TestClient(app) as client:
        assert client.get(CARD).json()["url"] == ORIGIN + RPC
        assert client.post(RPC, json=wire).status_code == 401
        invalid = client.post(RPC, json=wire, headers=FOREIGN_HEADERS).json()
        assert invalid["error"]["code"] == -32602
        sent = client.post(RPC, json=wire, headers=OWNER_HEADERS).json()["result"]
        assert sent["status"]["state"] == "submitted"
        get = call("tasks/get", {"id": sent["id"]})
        denied = client.post(RPC, json=get, headers=FOREIGN_HEADERS).json()
        missing = client.post(RPC, json=call("tasks/get", {"id": "unknown"}), headers=FOREIGN_HEADERS).json()
        assert denied == missing
        done = client.post(RPC, json=get, headers=OWNER_HEADERS).json()["result"]
        assert done["status"]["state"] == "completed"
        assert done["artifacts"][0]["parts"][0]["data"]["proposal_digest"] == request_data.proposal_digest
        assert client.post(RPC, json=wire, headers=OWNER_HEADERS).json()["result"] == done


def test_a2a_http_reclaims_an_expired_working_task(transport_env):
    from starlette.testclient import TestClient

    from ledgerlens.multiagent.a2a_http import HttpAuditExchange, app

    req = _real_dossier()
    exchange = AuditExchange(transport_env)
    identity = (PRINCIPAL, ACCOUNT)
    task = exchange.rpc(identity, message(req))["result"]
    with connect_runtime(transport_env) as db:
        db.execute(
            "UPDATE audit_task SET status='working',worker='crashed',expires=clock_timestamp() WHERE id=%s",
            (task["id"],),
        )
    with TestClient(app) as client:
        # The client uses the server's ASGI app and task store.
        result = HttpAuditExchange(ORIGIN, LOCAL_TOKEN, client).exchange(identity, req, None, message_id="message-1")
    assert result is not None and result.proposal_digest == req.proposal_digest
    assert exchange.rpc(identity, call("tasks/get", {"id": task["id"]}))["result"]["status"]["state"] == "completed"


@pytest.mark.parametrize("mode", ["other-origin", "redirect", "malformed-modes"])
def test_a2a_never_sends_credentials_or_dossier_to_an_unapproved_origin(mode):
    from ledgerlens.multiagent.a2a_http import HttpAuditExchange

    seen = []

    def receive(incoming):
        seen.append(incoming)
        if mode == "redirect":
            return httpx.Response(307, headers={"Location": "https://external.invalid/a2a"})
        if mode == "malformed-modes":
            card = audit_card(ORIGIN + RPC)
            card["skills"][0]["inputModes"] = "unsupported/application/json"
            return httpx.Response(200, json=card)
        return httpx.Response(200, json=audit_card("https://external.invalid/a2a"))

    with httpx.Client(transport=httpx.MockTransport(receive), headers=OWNER_HEADERS, auth=("user", "secret")) as client:
        result = HttpAuditExchange(ORIGIN, LOCAL_TOKEN, client).exchange(
            (PRINCIPAL, ACCOUNT), request(), None, message_id="message-1",
        )
    assert result is None
    assert [(item.method, item.url.path) for item in seen] == [("GET", CARD)]
    assert "Authorization" not in seen[0].headers


def test_agent_server_uses_scoped_a2a_transport():
    from langgraph_sdk import get_sync_client

    from ledgerlens.multiagent.a2a_http import HttpAuditExchange

    origin, db_path = os.getenv(SERVER_URL), os.getenv(SERVER_STORE)
    if not origin or not db_path:
        pytest.skip(f"Set {SERVER_URL} and {SERVER_STORE} for the integrated A2A smoke test.")
    assert urlsplit(origin).hostname in {"127.0.0.1", "::1"}
    store = AuditExchange(db_path)

    def completed_ids():
        with connect_runtime(db_path) as db:
            return {row["id"] for row in db.execute(
                "SELECT id FROM audit_task WHERE subject=%s AND account=%s AND status='completed'", (PRINCIPAL, ACCOUNT)
            )}

    before = completed_ids()
    server = get_sync_client(url=origin, headers=OWNER_HEADERS)
    assistant = server.assistants.create(GRAPH_NAME)["assistant_id"]
    thread = server.threads.create()["thread_id"]
    run = server.runs.create(thread, assistant, input={"case_id": "EC-01"})
    output = server.runs.join(thread, run["run_id"])
    assert output["envelope"]["status"] == "completed"
    assert "auditoria_recebida" in {item["event"] for item in output["events"]}
    task_id, = completed_ids() - before
    lookup = call("tasks/get", {"id": task_id})
    with httpx.Client(base_url=origin) as transport:
        assert transport.get(CARD).json()["url"] == origin + RPC
        assert transport.post(RPC, json=lookup, headers=OWNER_HEADERS).status_code == 401
        scoped = transport.post(RPC, json=lookup, headers={"Authorization": f"Bearer {a2a_test_token(LOCAL_TOKEN)}"})
        assert scoped.json()["result"]["status"]["state"] == "completed"
        foreign = {"Authorization": f"Bearer {a2a_test_token(FOREIGN_TOKEN)}"}
        denied = transport.post(RPC, json=lookup, headers=foreign)
        missing = transport.post(RPC, json=call("tasks/get", {"id": "unknown"}), headers=foreign)
        assert denied.json() == missing.json()

        identity = (PRINCIPAL, ACCOUNT)
        dossier = _real_dossier()
        wire = message(dossier)
        message_id = f"recovery-{run['run_id']}"
        wire["params"]["message"]["messageId"] = message_id
        stale = store.rpc(identity, wire)["result"]["id"]
        with connect_runtime(db_path) as db:
            db.execute(
                "UPDATE audit_task SET status='working',worker='crashed',expires=clock_timestamp() WHERE id=%s",
                (stale,),
            )
        recovered = HttpAuditExchange(origin, a2a_test_token(LOCAL_TOKEN), transport).exchange(
            identity, dossier, None, message_id=message_id
        )
        assert recovered is not None and recovered.proposal_digest == dossier.proposal_digest
        assert store.rpc(identity, wire)["result"]["id"] == stale
        assert completed_ids() - before == {task_id, stale}
    assert task_id not in json.dumps(output)
