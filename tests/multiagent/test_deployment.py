"""Verify Agent Server authentication, audit transport and public graph results."""

import asyncio
import hashlib
import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langgraph.runtime import ExecutionInfo, Runtime, ServerInfo

GRAPH_NAME = "payment_investigation"
LOCAL_TOKEN = "synthetic-test-token-which-has-no-access-outside-this-test"
FOREIGN_TOKEN = "another-test-only-token-for-the-other-synthetic-account"
READER_TOKEN = "read-only-test-token-for-the-primary-synthetic-account"
ACCOUNT = "C-0412"
OTHER_ACCOUNT = "C-0205"
PRINCIPAL = "local-owner"
OTHER_PRINCIPAL = "local-other"
READER_PRINCIPAL = "local-reader"
SERVER_URL = "LEDGERLENS_TEST_AGENT_SERVER_URL"
REVIEW_FAULT_DATABASE = "LEDGERLENS_TEST_REVIEW_FAULT_DATABASE_URL"
REVIEW_CLOSED_PARTIAL = "encerrado_com_pendencias"
SERVER_RUN_ERROR = "error"


@pytest.fixture
def local_deployment(monkeypatch):
    monkeypatch.setenv("LEDGERLENS_DEPLOYMENT_MODE", "local")
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv(
        "LEDGERLENS_DEPLOYMENT_TOKENS",
        json.dumps({
            PRINCIPAL: {
                "account_id": ACCOUNT,
                "role": "reviewer",
                "token_sha256": hashlib.sha256(LOCAL_TOKEN.encode()).hexdigest(),
            },
            OTHER_PRINCIPAL: {
                "account_id": OTHER_ACCOUNT,
                "token_sha256": hashlib.sha256(FOREIGN_TOKEN.encode()).hexdigest(),
            },
        }),
    )


def _runtime(principal=PRINCIPAL, *, authenticated=True):
    user = SimpleNamespace(identity=principal, is_authenticated=authenticated, account_id=OTHER_ACCOUNT)
    return Runtime(server_info=ServerInfo(assistant_id=GRAPH_NAME, graph_id=GRAPH_NAME, user=user))


def test_deployment_entrypoint(local_deployment):
    root = Path(__file__).resolve().parents[2]
    config = json.loads(root.joinpath("langgraph.json").read_text())
    module, symbol = config["graphs"][GRAPH_NAME].split(":")
    graph = getattr(importlib.import_module(module), symbol)
    assert set(graph.get_input_jsonschema()["properties"]) == {"case_id", "strategy"}
    assert set(graph.get_output_jsonschema()["properties"]) == {"envelope", "events"}
    auth_module, auth_symbol = config["auth"]["path"].split(":")
    assert getattr(importlib.import_module(auth_module), auth_symbol) is not None


def test_deployment_ignores_forged_identity(local_deployment):
    from ledgerlens.multiagent.deployment import graph, serve_case

    forged = {"account_id": ACCOUNT, "principal": PRINCIPAL, "role": "operator"}
    foreign = serve_case({"case_id": "EC-01", **forged}, _runtime(OTHER_PRINCIPAL))
    absent = serve_case({"case_id": "EC-99", **forged}, _runtime(OTHER_PRINCIPAL))
    for item in (foreign, absent):
        item["envelope"].pop("run_id")
        for event in item["events"]:
            event.pop("run_id")
    assert foreign == absent
    assert foreign["envelope"]["result"] is None
    unknown = serve_case({"case_id": "EC-01"}, _runtime("unmapped-user"))
    assert unknown["envelope"]["result"] is None
    unauthenticated = serve_case({"case_id": "EC-01"}, _runtime(authenticated=False))
    assert unauthenticated["envelope"]["result"] is None
    direct = graph.invoke({"case_id": "EC-01", **forged}, config={"configurable": forged})
    assert direct["envelope"]["result"] is None


def test_public_events_omit_private_messages(local_deployment, pg_store):
    from ledgerlens.multiagent.deployment import serve_case

    output = serve_case({"case_id": "EC-01", "question": "PRIVATE-QUESTION"}, _runtime())
    assert output["envelope"]["status"] == "completed"
    assert output["envelope"]["consensus"]["release"]
    assert output["envelope"]["result"]["tool_trace"] == []
    assert output["envelope"]["result"]["usage"] is None
    assert "17,48" in output["envelope"]["result"]["answer"]
    assert {item["origin"] for item in output["events"]} == {"supervisor", "investigator", "auditor"}
    assert all(set(item) == {"schema_version", "run_id", "sequence", "revision", "origin", "event"}
               for item in output["events"])
    payload = json.dumps(output)
    assert all(marker not in payload for marker in ("PRIVATE-QUESTION", "payout_amount", "proposal_digest", ACCOUNT))


def test_replayed_request_returns_events_for_its_run(local_deployment, pg_store):
    from ledgerlens.multiagent.deployment import serve_case

    thread = uuid4().hex
    first_runtime = _runtime().override(execution_info=ExecutionInfo("", "", "old-request", thread_id=thread))
    next_runtime = _runtime().override(execution_info=ExecutionInfo("", "", "new-request", thread_id=thread))
    first = serve_case({"case_id": "EC-01"}, first_runtime)
    second = serve_case({"case_id": "EC-01"}, next_runtime)
    assert first["envelope"]["run_id"] != second["envelope"]["run_id"]
    assert first["events"] and second["events"]
    assert serve_case({"case_id": "EC-01"}, first_runtime) == first


def test_deployed_supervisor_exchanges_an_a2a_audit_task(local_deployment, monkeypatch, pg_store):
    from ledgerlens.multiagent.a2a import AuditExchange
    from ledgerlens.multiagent.deployment import serve_case

    rpc = AuditExchange.rpc
    transitions = []

    def observe(exchange, identity, request):
        response = rpc(exchange, identity, request)
        task = response["result"]
        transitions.append((identity, request["method"], task["id"], task["status"]["state"]))
        if request["method"] == "tasks/get":
            assert task["artifacts"][0]["parts"][0]["data"]["vote"] == "liberar"
        return response

    monkeypatch.setattr(AuditExchange, "rpc", observe)
    output = serve_case({"case_id": "EC-01"}, _runtime())
    assert output["envelope"]["consensus"]["release"]
    assert len(transitions) == 2
    sent, received = transitions
    assert sent == ((PRINCIPAL, ACCOUNT), "message/send", received[2], "submitted")
    assert received == ((PRINCIPAL, ACCOUNT), "tasks/get", sent[2], "completed")


def test_hosted_requires_projected_tracing(local_deployment, monkeypatch):
    from ledgerlens.multiagent.deployment import serve_case

    monkeypatch.setenv("LEDGERLENS_DEPLOYMENT_MODE", "hosted")
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql://example.invalid/postgres")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    with pytest.raises(RuntimeError, match="LANGSMITH_TRACING=false"):
        serve_case({"case_id": "EC-01"}, _runtime())


@pytest.mark.parametrize(
    "canonical,legacy,allowed",
    [(None, "true", False), ("true", "false", False), ("false", "true", True)],
)
def test_server_applies_sdk_tracing_flag_precedence(local_deployment, monkeypatch, canonical, legacy, allowed):
    from ledgerlens.multiagent.server_auth import require_projected_tracing

    monkeypatch.setenv("LANGCHAIN_TRACING_V2", legacy)
    if canonical is None:
        monkeypatch.delenv("LANGSMITH_TRACING_V2", raising=False)
    else:
        monkeypatch.setenv("LANGSMITH_TRACING_V2", canonical)
    if allowed:
        require_projected_tracing()
    else:
        with pytest.raises(RuntimeError, match="LANGSMITH_TRACING_V2"):
            require_projected_tracing()


@pytest.mark.parametrize(
    "offline,requested,expected", [("0", " ", None), ("0", " projected ", "projected"), ("1", "projected", None)]
)
def test_deployment_tracing_uses_only_its_explicit_destination(
    local_deployment, monkeypatch, offline, requested, expected
):
    from contextlib import contextmanager

    from ledgerlens.multiagent import deployment

    monkeypatch.setenv("LEDGERLENS_DEPLOYMENT_MODE", "hosted")
    monkeypatch.setenv("LEDGERLENS_OFFLINE", offline)
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql://example.invalid/postgres")
    monkeypatch.setenv("LEDGERLENS_A2A_ORIGIN", "http://127.0.0.1:48204")
    monkeypatch.setenv("LEDGERLENS_TRACE_PROJECT", requested)
    monkeypatch.setenv("LEDGERLENS_DEPLOYMENT_REVISION", "a" * 40)
    monkeypatch.setenv("LANGSMITH_API_KEY", "synthetic-key")
    monkeypatch.setenv("LANGSMITH_PROJECT", "generic-project")
    monkeypatch.setenv("LANGSMITH_WORKSPACE_ID", "explicit-workspace")
    created = []
    traced = []
    received_runs = []

    def client(**kwargs):
        created.append(kwargs)
        return object()

    @contextmanager
    def trace(client, *, project, revision, correlation):
        traced.append(project if client is not None else None)
        yield SimpleNamespace(complete=lambda status: None)

    def events(*args, run_id):
        received_runs.append(run_id)
        return []

    service = SimpleNamespace(
        start=lambda *args, **kwargs: {"status": "aguardando_revisao", "run_id": "trace-run"},
        events=events,
    )
    monkeypatch.setattr(deployment, "Client", client)
    monkeypatch.setattr(deployment, "deployment_trace", trace)
    monkeypatch.setattr(deployment, "client_bearer", lambda identity: LOCAL_TOKEN)
    monkeypatch.setattr(deployment, "InvestigationService", lambda *args, **kwargs: service)
    deployment.serve_case({"case_id": "EC-01"}, _runtime())
    assert traced == [expected]
    assert received_runs == ["trace-run"]
    assert created == (
        [{"api_key": "synthetic-key", "workspace_id": "explicit-workspace"}] if expected else []
    )


def test_hosted_policy_failure_blocks_release(local_deployment, monkeypatch, pg_store):
    from starlette.testclient import TestClient

    from ledgerlens.multiagent import deployment
    from ledgerlens.multiagent.a2a_http import AUDIT_DSN_ENV, CLIENT_TOKENS_ENV, ORIGIN_ENV, SERVER_TOKENS_ENV, app
    from ledgerlens.multiagent.policy_backend import PgvectorPolicyIndex, PolicyBackendError

    monkeypatch.setenv("LEDGERLENS_DEPLOYMENT_MODE", "hosted")
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql://example.invalid/postgres")

    def unavailable(_index, _query, _limit):
        raise PolicyBackendError("PRIVATE-STORAGE-ERROR")

    monkeypatch.setattr(PgvectorPolicyIndex, "search", unavailable)
    with TestClient(app) as transport:
        monkeypatch.setenv(ORIGIN_ENV, "http://127.0.0.1:48204")
        monkeypatch.setenv(AUDIT_DSN_ENV, pg_store)
        monkeypatch.setenv(CLIENT_TOKENS_ENV, json.dumps({PRINCIPAL: LOCAL_TOKEN}))
        monkeypatch.setenv(SERVER_TOKENS_ENV, os.environ["LEDGERLENS_DEPLOYMENT_TOKENS"])
        traced_exchange = deployment._TracedHttpExchange
        monkeypatch.setattr(deployment, "_TracedHttpExchange",
                            lambda origin, token, _client, trace: traced_exchange(origin, token, transport, trace))
        output = deployment.serve_case({"case_id": "EC-01"}, _runtime())
    assert output["envelope"]["status"] == "aguardando_revisao"
    assert "result" not in output["envelope"]
    assert output["envelope"]["pending"]
    assert "PRIVATE-STORAGE-ERROR" not in json.dumps(output)
    assert "auditor" in {event["origin"] for event in output["events"]}


def test_foreign_server_thread_hidden():
    import httpx
    from langgraph_sdk import get_sync_client

    url = os.environ.get(SERVER_URL)
    if not url:
        pytest.skip(f"Set {SERVER_URL} for the loopback Agent Server smoke test.")
    from urllib.parse import urlsplit

    assert urlsplit(url).hostname in {"127.0.0.1", "localhost", "::1"}
    owner_headers = {"Authorization": f"Bearer {LOCAL_TOKEN}"}
    foreign_headers = {"Authorization": f"Bearer {FOREIGN_TOKEN}"}
    owner = get_sync_client(url=url, headers=owner_headers)
    assistant = owner.assistants.create(GRAPH_NAME)
    assistant_id = assistant["assistant_id"]
    thread = owner.threads.create(metadata={"owner": OTHER_PRINCIPAL})
    thread_id = thread["thread_id"]
    assert owner.threads.get(thread_id)["thread_id"] == thread_id
    run = owner.runs.create(thread_id, assistant_id, input={"case_id": "EC-01"})
    output = owner.runs.join(thread_id, run["run_id"])
    assert output["envelope"]["status"] == "completed"
    assert "auditoria_recebida" in {event["event"] for event in output["events"]}
    private = {"audit_request", "opinion", "proposal", "private_history"}
    assert not private.intersection(owner.threads.get_state(thread_id)["values"])
    stream = owner.runs.stream(thread_id, assistant_id, input={"case_id": "EC-01"},
                               stream_mode="debug", stream_subgraphs=True)
    frames = [part.data for part in stream]
    assert frames and all(f'"{key}"' not in json.dumps(frames) for key in private)
    assert httpx.get(f"{url}/threads/{thread_id}").status_code == 401
    with httpx.Client(base_url=url, headers=foreign_headers) as foreign:
        absent_id = str(uuid4())
        read = foreign.get(f"/threads/{thread_id}")
        absent = foreign.get(f"/threads/{absent_id}")
        # Agent Server's response echoes the identifier the caller supplied in both cases.
        assert read.status_code == absent.status_code == 404
        assert read.text.replace(thread_id, absent_id) == absent.text
        assert foreign.get(f"/threads/{thread_id}/state").status_code == 404
        assert foreign.get(f"/threads/{thread_id}/runs/{run['run_id']}").status_code == 404
        request = {"assistant_id": assistant_id, "input": {"case_id": "EC-01"}}
        assert foreign.post(f"/threads/{thread_id}/runs", json=request).status_code == 404


def test_agent_server_rejects_double_texting():
    import httpx
    from langgraph_sdk import get_sync_client

    url = os.environ.get(SERVER_URL)
    if not url:
        pytest.skip(f"Set {SERVER_URL} for the loopback Agent Server smoke test.")
    from urllib.parse import urlsplit

    assert urlsplit(url).hostname in {"127.0.0.1", "localhost", "::1"}
    headers = {"Authorization": f"Bearer {LOCAL_TOKEN}"}
    owner = get_sync_client(url=url, headers=headers)
    assistant_id = owner.assistants.create(GRAPH_NAME)["assistant_id"]
    thread_id = owner.threads.create()["thread_id"]
    other_id = owner.threads.create()["thread_id"]
    with httpx.Client(base_url=url, headers=headers, timeout=10) as client:
        body = {"assistant_id": assistant_id, "input": {"case_id": "EC-01"}}
        first = client.post(f"/threads/{thread_id}/runs", json={**body, "after_seconds": 4})
        assert first.status_code == 200
        assert client.post(f"/threads/{thread_id}/runs", json=body).status_code == 409
        for strategy in ("enqueue", "rollback", "interrupt"):
            response = client.post(f"/threads/{thread_id}/runs", json={**body, "multitask_strategy": strategy})
            assert response.status_code == 409
        for endpoint in ("wait", "stream"):
            assert client.post(f"/threads/{thread_id}/runs/{endpoint}", json=body).status_code == 409
        other = client.post(f"/threads/{other_id}/runs", json=body)
        assert other.status_code == 200
        assert owner.runs.join(other_id, other.json()["run_id"])["envelope"]["status"] == "completed"
        assert owner.runs.join(thread_id, first.json()["run_id"])["envelope"]["status"] == "completed"


def test_agent_server_pauses_resumes_with_reviewer():
    import httpx
    from langgraph_sdk import get_sync_client
    from psycopg.conninfo import conninfo_to_dict

    from ledgerlens.multiagent.runtime_db import DATABASE_URL, connect_runtime
    from ledgerlens.multiagent.state import Notice

    url = os.environ.get(SERVER_URL)
    if not url:
        pytest.skip(f"Set {SERVER_URL} for the loopback Agent Server smoke test.")
    from urllib.parse import urlsplit

    loopback = {"127.0.0.1", "localhost", "::1"}
    assert urlsplit(url).hostname in loopback
    address = conninfo_to_dict(os.environ[DATABASE_URL])
    host = address.get("host")
    hostaddr = address.get("hostaddr", host)
    assert host in loopback and hostaddr in loopback

    def pause(token):
        headers = {"Authorization": f"Bearer {token}"}
        client = get_sync_client(url=url, headers=headers)
        assistant = client.assistants.create(GRAPH_NAME)["assistant_id"]
        thread = client.threads.create()["thread_id"]
        run = client.runs.create(thread, assistant, input={"case_id": "EC-11"})
        output = client.runs.join(thread, run["run_id"])
        envelope = output["envelope"]
        assert envelope["status"] == Notice.WAITING
        assert "result" not in envelope
        state = client.threads.get_state(thread)
        assert state["values"]["envelope"] == envelope
        assert state["next"] == ["human_review"]
        return client, assistant, thread, envelope

    owner, assistant, thread, held = pause(LOCAL_TOKEN)
    decision = {"interrupt_id": held["interrupt_id"], "revision": held["revision"], "decision": "approve"}
    assert held["pending"]
    reader, reader_assistant, reader_thread, reader_held = pause(READER_TOKEN)
    assert set(reader_held) == {"run_id", "status", "revision"}
    body = {"assistant_id": reader_assistant, "command": {"resume": decision}}
    with httpx.Client(base_url=url, headers={"Authorization": f"Bearer {READER_TOKEN}"}, trust_env=False) as http:
        response = http.post(f"/threads/{reader_thread}/runs", json=body)
        assert response.status_code == 403
    assert reader.threads.get_state(reader_thread)["values"]["envelope"] == reader_held

    command = {"resume": decision}
    run = owner.runs.create(thread, assistant, command=command)
    finished = owner.runs.join(thread, run["run_id"])
    assert finished["envelope"]["status"] == REVIEW_CLOSED_PARTIAL
    assert finished["envelope"]["run_id"] == held["run_id"]
    assert finished["envelope"]["pending"] and not finished["envelope"]["consensus"]["release"]
    answer = finished["envelope"]["result"]["answer"]
    assert "17,48" in answer and "14,08" not in answer
    assert [event["event"] for event in finished["events"]][-2:] == [Notice.REVIEWED, Notice.END]
    assert not owner.threads.get_state(thread)["next"]

    replay = owner.runs.create(thread, assistant, command=command)
    assert owner.runs.join(thread, replay["run_id"])["envelope"] == finished["envelope"]
    with connect_runtime() as db:
        receipts = db.execute(
            "SELECT action, receipt FROM decision WHERE run = %s", (held["run_id"],)
        ).fetchall()
        assert receipts == [{"action": decision["decision"], "receipt": finished["envelope"]}]
        assert db.execute("SELECT action FROM decision WHERE run = %s", (reader_held["run_id"],)).fetchall() == []


def test_agent_server_retries_review_after_ledger_outage():
    from urllib.parse import urlsplit

    from langgraph_sdk import get_sync_client
    from psycopg.conninfo import conninfo_to_dict

    from ledgerlens.multiagent.runtime_db import connect_runtime
    from ledgerlens.multiagent.state import Notice

    url, dsn = os.environ.get(SERVER_URL), os.environ.get(REVIEW_FAULT_DATABASE)
    if not url or not dsn:
        pytest.skip(f"Set {SERVER_URL} and {REVIEW_FAULT_DATABASE} for the disposable local database smoke test.")
    loopback = {"127.0.0.1", "localhost", "::1"}
    address = conninfo_to_dict(dsn)
    assert urlsplit(url).hostname in loopback
    host = address.get("host")
    hostaddr = address.get("hostaddr", host)
    assert host in loopback and hostaddr in loopback

    owner = get_sync_client(url=url, headers={"Authorization": f"Bearer {LOCAL_TOKEN}"})
    assistant = owner.assistants.create(GRAPH_NAME)["assistant_id"]
    thread = owner.threads.create()["thread_id"]
    first = owner.runs.create(thread, assistant, input={"case_id": "EC-11"})
    held = owner.runs.join(thread, first["run_id"])["envelope"]
    assert held["status"] == Notice.WAITING
    run_id = held["run_id"]
    revision = held["revision"]
    command = {"resume": {"interrupt_id": held["interrupt_id"], "revision": revision, "decision": "approve"}}

    with connect_runtime(dsn) as db:
        assert db.execute("SELECT status FROM investigation WHERE run = %s", (run_id,)).fetchone() == {
            "status": Notice.WAITING,
        }
        db.execute("ALTER FUNCTION ledgerlens_ledger.read_snapshot(text, text) RENAME TO offline_for_review_test")
        try:
            failed = owner.runs.create(thread, assistant, command=command)
            failure = owner.runs.join(thread, failed["run_id"])
        finally:
            db.execute("ALTER FUNCTION ledgerlens_ledger.offline_for_review_test(text, text) RENAME TO read_snapshot")

        still_held = owner.threads.get_state(thread)
        assert still_held["values"]["envelope"] == held
        assert still_held["next"] == ["human_review"]
        assert owner.runs.get(thread, failed["run_id"])["status"] == SERVER_RUN_ERROR
        assert "offline_for_review_test" not in json.dumps(failure)
        stored = db.execute("SELECT id, receipt FROM decision WHERE run = %s", (run_id,)).fetchall()
        assert len(stored) == 1 and stored[0]["receipt"] is None

        retry = owner.runs.create(thread, assistant, command=command)
        finished = owner.runs.join(thread, retry["run_id"])
        assert finished["envelope"]["status"] == REVIEW_CLOSED_PARTIAL
        assert finished["envelope"]["run_id"] == run_id and finished["envelope"]["revision"] == revision
        assert "17,48" in finished["envelope"]["result"]["answer"]
        assert [event["event"] for event in finished["events"]].count(Notice.START) == 1
        replay = owner.runs.create(thread, assistant, command=command)
        assert owner.runs.join(thread, replay["run_id"]) == finished
        assert db.execute("SELECT id, receipt FROM decision WHERE run = %s", (run_id,)).fetchall() == [
            {"id": stored[0]["id"], "receipt": finished["envelope"]},
        ]


def test_server_bearer_is_bound_to_one_configured_principal(local_deployment, monkeypatch):
    from langgraph_sdk import Auth

    from ledgerlens.multiagent.server_auth import authenticate

    principal = asyncio.run(authenticate(f"Bearer {LOCAL_TOKEN}"))
    assert principal == {"identity": PRINCIPAL, "is_authenticated": True}
    for value in (None, f"Basic {LOCAL_TOKEN}", f"Bearer {LOCAL_TOKEN} {FOREIGN_TOKEN}"):
        with pytest.raises(Auth.exceptions.HTTPException) as exc:
            asyncio.run(authenticate(value))
        assert exc.value.status_code == 401
    monkeypatch.delenv("LEDGERLENS_DEPLOYMENT_TOKENS")
    with pytest.raises(Auth.exceptions.HTTPException) as exc:
        asyncio.run(authenticate(f"Bearer {LOCAL_TOKEN}"))
    assert exc.value.status_code == 401
