"""Exercise the public investigation and check the exact data sent to LangSmith."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier, current_thread
from uuid import UUID

import httpx
import pytest
from langsmith.utils import tracing_is_enabled

from app import streamlit_app
from ledgerlens.observability.trace import Span
from ledgerlens.schemas import Coherence, InvestigationResult, ToolCallRecord

_RUNS = "https://api.smith.langchain.com/api/v1/runs"
_PROJECT = "public-demo-test"
_KEY = "fake-key-sentinel"


@pytest.fixture
def trace_config(monkeypatch):
    monkeypatch.setenv("LEDGERLENS_TRACE_PROJECT", _PROJECT)
    monkeypatch.setenv("LEDGERLENS_TRACE_KEY", _KEY)


@pytest.fixture
def provider(monkeypatch):
    requests = []
    options = []
    client = httpx.Client

    def connect(handler):
        def capture(request):
            requests.append(request)
            return handler(request)

        def client_with_local_transport(*args, **kwargs):
            options.append(kwargs)
            return client(*args, **{**kwargs, "transport": httpx.MockTransport(capture)})

        monkeypatch.setattr(httpx, "Client", client_with_local_transport)
        return requests, options

    return connect


@pytest.fixture
def investigate(monkeypatch, public_trace):
    # Drive the transport synchronously for exact payload checks. Dispatch has its own concurrency test.
    monkeypatch.setattr(streamlit_app, "queue_investigation", public_trace.record_investigation)
    monkeypatch.setattr(streamlit_app.st, "spinner", lambda _: nullcontext())

    def from_public_demo(worker):
        monkeypatch.setattr(streamlit_app, "investigate", worker)
        return streamlit_app.investigate_live(
            None, "visitor-question", thread_id="visitor-thread", context="visitor-context", show=False
        )

    return from_public_demo


@pytest.mark.usefixtures("trace_config")
def test_trace_follows_the_completed_scripted_turn(investigate, provider, monkeypatch):
    workers = []
    alive_when_sent = []
    ticks = iter((2_000_000, 32_000_000))
    monkeypatch.setattr(streamlit_app, "monotonic_ns", lambda: next(ticks))

    def with_sentinels(agent, question, *, on_event, **kwargs):
        workers.append(current_thread())
        span = Span("private-span-id", None, "tool-secret", "tool", "", inputs="tool-input")
        on_event(span)
        on_event(replace(span, outputs="tool-output", status="ok"))
        on_event(Span("private-chain-id", None, "chain-secret", "chain", "", status="ok"))
        return InvestigationResult(
            session_id="visitor-session",
            question=question,
            answer="result-secret",
            claims=[],
            evidence=[],
            verdicts=[],
            coherence=Coherence(passed=True),
            recommended_action="none",
            requires_human_review=False,
            tool_trace=[
                ToolCallRecord(step=1, tool="calculate", input={"tool-secret": "input"}, ok=True, duration_ms=1),
            ],
        )

    def accept(_):
        alive_when_sent.append(workers[0].is_alive())
        return httpx.Response(202, json={})

    requests, options = provider(accept)
    result, spans = investigate(with_sentinels)

    assert result.answer == "result-secret"
    assert len(spans) == 2
    assert len(requests) == 1
    assert alive_when_sent == [False]
    request = requests[0]
    assert request.method == "POST" and str(request.url) == _RUNS
    assert request.headers["x-api-key"] == _KEY
    assert options[0]["trust_env"] is False and options[0]["follow_redirects"] is False
    assert request.extensions["timeout"] == {part: 1.0 for part in ("connect", "read", "write", "pool")}
    payload = json.loads(request.content)
    assert UUID(payload["id"]).version == 4
    end, start = (datetime.fromisoformat(payload[field]) for field in ("end_time", "start_time"))
    assert start.utcoffset() == end.utcoffset() == timedelta(0)
    assert end - start == timedelta(milliseconds=30)
    assert payload == {
        "id": payload["id"],
        "name": "ledgerlens-public-demo",
        "session_name": _PROJECT,
        "run_type": "chain",
        "inputs": {},
        "start_time": payload["start_time"],
        "end_time": payload["end_time"],
        "extra": {
            "metadata": {
                "succeeded": True,
                "duration_ms": 30,
                "span_count": 2,
                "tool_count": 1,
            },
        },
    }
    for value in ("visitor-", "result-secret", "private-span-id", "tool-secret", "tool-input", "tool-output", _KEY):
        assert value.encode() not in request.content


@pytest.mark.usefixtures("trace_config")
def test_failed_investigation_preserves_its_result_when_tracing_times_out(investigate, monkeypatch, provider, caplog):
    outputs = []
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setattr(streamlit_app.st, "error", outputs.append)
    sdk_enabled = []

    def fail(*args, **kwargs):
        sdk_enabled.append(tracing_is_enabled())
        raise RuntimeError("worker-secret")

    def provider_unavailable(request):
        raise httpx.ReadTimeout("provider-secret", request=request)

    requests, _ = provider(provider_unavailable)
    assert investigate(fail) == (None, [])

    assert len(requests) == 1
    assert sdk_enabled == [False]
    assert json.loads(requests[0].content)["extra"]["metadata"]["succeeded"] is False
    assert b"worker-secret" not in requests[0].content
    assert "provider-secret" not in caplog.text
    assert "worker-secret" not in caplog.text
    assert outputs == ["The investigation failed. Review your question and try again."]


def test_trace_summary_and_failed_step_hide_exception_details(monkeypatch):
    errors = []
    monkeypatch.setattr(streamlit_app.st, "error", lambda message, **kwargs: errors.append(message))
    monkeypatch.setattr(streamlit_app.st, "markdown", lambda text: None)
    monkeypatch.setattr(streamlit_app.st, "json", lambda *args, **kwargs: None)
    failed = Span("run", None, "investigate", "chain", "", error="worker-secret", status="error")
    streamlit_app.draw_span(failed, 0)
    assert errors == ["This step failed."]
    assert streamlit_app.trace_summary([failed]) == ("Investigation failed", "error")


@pytest.fixture
def public_trace(monkeypatch):
    from ledgerlens.observability import public_trace

    monkeypatch.setattr(public_trace, "_limit", type(public_trace._limit)())
    return public_trace


@pytest.fixture
def clock(public_trace, monkeypatch):
    start = datetime(2026, 7, 17, 12, tzinfo=UTC)
    seconds = [0, 0]

    class WallClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (start + timedelta(seconds=sum(seconds))).astimezone(tz)

    monkeypatch.setattr(public_trace, "datetime", WallClock)
    monkeypatch.setattr(public_trace, "monotonic", lambda: seconds[0])
    return seconds


def record(public_trace, **metrics):
    defaults = {"succeeded": True, "duration_ms": 12, "span_count": 2, "tool_count": 1}
    public_trace.record_investigation(**(defaults | metrics))


@pytest.mark.parametrize("project, key", [("", ""), ("", _KEY), (_PROJECT, " "), ("invalid project", _KEY)])
def test_generic_langsmith_config_cannot_enable_public_tracing(public_trace, monkeypatch, provider, project, key):
    monkeypatch.setenv("LEDGERLENS_TRACE_PROJECT", project)
    monkeypatch.setenv("LEDGERLENS_TRACE_KEY", key)
    monkeypatch.setenv("LANGSMITH_API_KEY", "generic-key")
    monkeypatch.setenv("LANGSMITH_PROJECT", "generic-project")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    requests, options = provider(lambda _: httpx.Response(202, json={}))

    record(public_trace)

    assert requests == options == []


@pytest.mark.usefixtures("trace_config")
@pytest.mark.parametrize(
    "metric, value", [("succeeded", "visitor-flag"), ("tool_count", "visitor-id"), ("span_count", -1)]
)
def test_non_metric_values_are_never_serialized(public_trace, provider, metric, value):
    requests, _ = provider(lambda _: httpx.Response(202, json={}))
    record(public_trace, **{metric: value})
    record(public_trace)
    assert len(requests) == 1
    assert json.loads(requests[0].content)["extra"]["metadata"] == {
        "succeeded": True, "duration_ms": 12, "span_count": 2, "tool_count": 1,
    }


@pytest.mark.usefixtures("trace_config")
def test_attempts_stop_for_the_minute_and_for_the_utc_day(public_trace, clock, provider):
    requests, _ = provider(lambda _: httpx.Response(403, json={"error": "provider-secret"}))
    record(public_trace)
    clock[0] = 59
    record(public_trace)
    assert len(requests) == 1

    for minute in range(1, 51):
        clock[0] = minute * 60
        record(public_trace)
    assert len(requests) == 50

    clock[0] = 12 * 60 * 60
    record(public_trace)
    assert len(requests) == 51
    assert len({json.loads(request.content)["id"] for request in requests}) == 51


@pytest.mark.usefixtures("trace_config")
def test_utc_day_changes_cannot_reopen_the_attempt_window(public_trace, clock, provider):
    requests, _ = provider(lambda _: httpx.Response(202, json={}))
    clock[0] = 12 * 60 * 60 - 1
    record(public_trace)
    clock[0] += 1
    record(public_trace)
    assert len(requests) == 1

    clock[0] += 59
    record(public_trace)
    assert len(requests) == 2

    clock[0] += 60
    clock[1] = -24 * 60 * 60
    record(public_trace)
    assert len(requests) == 2


@pytest.mark.usefixtures("trace_config", "clock")
def test_concurrent_investigations_share_one_attempt(public_trace, provider):
    requests, _ = provider(lambda _: httpx.Response(202, json={}))
    visitors = Barrier(8)

    def complete(_):
        visitors.wait(timeout=5)
        record(public_trace)

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(complete, range(8)))

    assert len(requests) == 1


@pytest.mark.usefixtures("trace_config")
@pytest.mark.parametrize("lookup", ["matching-id", "different-id", "provider-error", "timeout", "create-rejected"])
def test_probe_checks_the_exact_run_id_and_sanitizes_errors(public_trace, monkeypatch, provider, capsys, lookup):
    runs = []
    monkeypatch.setattr(public_trace, "sleep", lambda _: None)
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "https://operator-override.invalid")
    monkeypatch.setenv("HTTPS_PROXY", "https://proxy-override.invalid")

    def respond(request):
        if request.method == "POST":
            runs.append(json.loads(request.content))
            if lookup == "create-rejected":
                return httpx.Response(403, json={"error": "provider-secret"})
            return httpx.Response(202, json={})
        if lookup == "provider-error":
            return httpx.Response(422, json={"detail": [{"msg": "provider-secret"}]})
        if lookup == "timeout":
            raise httpx.ReadTimeout("provider-secret", request=request)
        run_id = runs[0]["id"] if lookup == "matching-id" else str(UUID(int=1))
        return httpx.Response(200, json={"id": run_id, "outputs": {"secret": "provider-secret"}})

    requests, _ = provider(respond)
    assert public_trace.main(["--check"]) == (0 if lookup == "matching-id" else 1)

    expected_requests = [("POST", _RUNS)]
    if lookup != "create-rejected":
        expected_requests.append(("GET", f"{_RUNS}/{runs[0]['id']}"))
    assert [(r.method, str(r.url)) for r in requests] == expected_requests
    assert all(r.headers["x-api-key"] == _KEY for r in requests)
    assert runs[0]["name"] == "ledgerlens-public-demo-check"
    assert runs[0]["extra"]["metadata"] == {"succeeded": True, "duration_ms": 0, "span_count": 0, "tool_count": 0}
    captured = capsys.readouterr()
    assert _KEY not in captured.out + captured.err and "provider-secret" not in captured.out + captured.err
    if lookup != "create-rejected":
        assert runs[0]["id"] in captured.out + captured.err


@pytest.mark.usefixtures("trace_config")
def test_ingest_check_uses_only_write_permission(public_trace, provider, capsys):
    requests, _ = provider(lambda _: httpx.Response(202))
    assert public_trace.main(["--check-ingest"]) == 0
    assert [request.method for request in requests] == ["POST"]
    assert json.loads(requests[0].content)["id"] in capsys.readouterr().out


@pytest.mark.usefixtures("trace_config")
def test_blocked_trace_does_not_hold_the_response_or_start_more_workers(public_trace, monkeypatch):
    from threading import Event

    started, finish, done = Event(), Event(), Event()
    attempts = []

    def block(**metrics):
        attempts.append(metrics)
        started.set()
        finish.wait(3)
        done.set()

    monkeypatch.setattr(public_trace, "record_investigation", block)
    args = dict(succeeded=True, duration_ms=12, tool_count=2, span_count=4)
    try:
        public_trace.queue_investigation(**args)
        assert started.wait(1) and not done.is_set()
        public_trace.queue_investigation(**args)
        assert not done.is_set()
    finally:
        finish.set()
    assert done.wait(1)
    assert attempts == [args]


@pytest.mark.usefixtures("trace_config")
def test_public_review_trace_payload(public_trace, provider, clock, monkeypatch, capsys):
    monkeypatch.setattr(public_trace.Thread, "start", public_trace.Thread.run)
    responses = iter((202, 403))
    requests, _ = provider(lambda _: httpx.Response(next(responses), json={"error": "provider-secret"}))
    metrics = dict(succeeded=True, duration_ms=30, event_count=4, waiting_for_review=True)
    public_trace.queue_review(**metrics)
    record(public_trace)
    assert len(requests) == 1
    payload = json.loads(requests[0].content)
    assert UUID(payload["id"]).version == 4
    assert payload == {
        "id": payload["id"],
        "name": "ledgerlens-public-review",
        "session_name": _PROJECT,
        "run_type": "chain",
        "inputs": {},
        "start_time": payload["start_time"],
        "end_time": payload["end_time"],
        "extra": {"metadata": metrics},
    }
    assert capsys.readouterr().out.strip() == payload["id"]
    clock[0] += 60
    public_trace.queue_review(**(metrics | {"event_count": "visitor-id"}))
    public_trace.queue_review(**(metrics | {"succeeded": False, "waiting_for_review": False}))
    assert len(requests) == 2
    assert json.loads(requests[1].content)["extra"]["metadata"]["succeeded"] is False
    assert capsys.readouterr().out == ""
