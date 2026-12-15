"""Inspect LangSmith spans through the outgoing client calls."""

import json
from uuid import uuid4

import pytest
from langsmith import Client, tracing_context
from langsmith.utils import get_env_var
from requests import Response

from ledgerlens.schemas import ToolCallRecord


@pytest.mark.parametrize("source", ["LANGSMITH_RUNS_ENDPOINTS", "LANGCHAIN_RUNS_ENDPOINTS", "context"])
def test_supervisor_trace_uses_one_destination(monkeypatch, tmp_path, source):
    from ledgerlens.multiagent.telemetry import TraceRole, deployment_trace

    approved = "https://approved.invalid"
    foreign = "https://foreign.invalid"
    monkeypatch.delenv("LANGSMITH_RUNS_ENDPOINTS", raising=False)
    monkeypatch.delenv("LANGCHAIN_RUNS_ENDPOINTS", raising=False)
    monkeypatch.delenv("LANGSMITH_ENDPOINT", raising=False)
    monkeypatch.delenv("LANGCHAIN_ENDPOINT", raising=False)
    get_env_var.cache_clear()
    client = Client(api_url=approved, api_key="synthetic-test-key", auto_batch_tracing=False,
                    profile_config_path=str(tmp_path / "absent.toml"))
    writes = []

    def capture(_client, method, url, *, request_kwargs, **kwargs):
        payload = json.loads(request_kwargs["data"])
        writes.append((method, url, payload))
        response = Response()
        response.status_code = 200
        return response

    monkeypatch.setattr(Client, "request_with_retries", capture)
    replicas = None
    if source == "context":
        replicas = [{"api_url": foreign, "project_name": "foreign"}]
    else:
        monkeypatch.setenv(source, json.dumps({foreign: "synthetic-replica-key"}))
    try:
        with tracing_context(replicas=replicas):
            with deployment_trace(client, project="approved", revision="1" * 40, correlation=uuid4()) as supervisor:
                with supervisor.specialist(TraceRole.INVESTIGATOR):
                    pass
    finally:
        get_env_var.cache_clear()

    assert len(writes) == 4
    assert {url.split("/runs", 1)[0] for _, url, _ in writes} == {approved}
    assert [payload["name"] for method, _, payload in writes if method == "POST"] == ["supervisor", "investigator"]
    assert {payload["session_name"] for method, _, payload in writes if method == "POST"} == {"approved"}


def test_redacted_trace_omits_private_data(monkeypatch):
    from ledgerlens.multiagent.telemetry import TraceRole, TraceStatus, deployment_trace

    marker = "PRIVATE-INPUT-SQL-ACCOUNT-CREDENTIAL-ERROR"
    client = Client(api_url="http://localhost:1", auto_batch_tracing=False)
    creates, updates = [], []
    monkeypatch.setattr(Client, "create_run", lambda _client, **data: creates.append(data))
    monkeypatch.setattr(Client, "update_run", lambda _client, run_id, **data: updates.append({"id": run_id, **data}))

    correlation = uuid4()
    with deployment_trace(client, project="test-project", revision="1" * 40, correlation=correlation) as supervisor:
        with supervisor.specialist(TraceRole.INVESTIGATOR) as investigator:
            investigator.tool(ToolCallRecord(
                step=1, tool="search_policies", input={"sql": marker}, ok=False,
                evidence_ids=[marker], error_code=marker, duration_ms=12,
            ))
        with pytest.raises(RuntimeError, match=marker), supervisor.specialist(TraceRole.AUDITOR):
            raise RuntimeError(marker)
        supervisor.complete(TraceStatus.PARTIAL)

    assert [row["name"] for row in creates] == ["supervisor", "investigator", "search_policies", "auditor"]
    supervisor_id, investigator_id = [row["id"] for row in creates[:2]]
    assert supervisor_id == correlation
    assert [row.get("parent_run_id") for row in creates] == [None, supervisor_id, investigator_id, supervisor_id]
    assert next(row for row in updates if row["id"] == supervisor_id)["outputs"]["status"] == "partial"
    assert next(row for row in updates if row["id"] == creates[2]["id"])["outputs"] == {"status": "failed"}
    assert next(row for row in updates if row["id"] == creates[3]["id"])["error"] == "stage_failed"
    assert creates[0]["extra"]["metadata"]["revision"] == "1" * 40
    assert marker not in json.dumps([creates, updates], default=str)
