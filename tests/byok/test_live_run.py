"""The coordinator of a live run: the mode, the terminal event, the budget, the cancellation and the key.

What they guarantee, and why: (a) the run carries the mode `live_agent` and never `recorded_replay` (FR-024); (b)
every run ends with a terminal trace event, whatever the reason (FR-020, SC-006); (c) the trace carries the provider
and the identifier of the model (FR-026); (d) the budget of the request lives in the run context of the run and the
coordinator is the only thing that enforces it, so the run stops at the attempt that would break a cap (FR-025,
FR-009); (e) the key of the visitor never reaches the trace, the log or the answer of the run, even when the
provider raises an exception that carries it (FR-018, SC-001); (f) a cancelled run makes no further provider call,
ends with the terminal event of a cancellation and says that the cancellation of a call already in flight is a best
effort (FR-019, SC-010); (g) a provider that does not answer in time ends the run and the partial trace stays
(FR-032); (h) a handle of another session is refused and the run never reaches the provider (FR-006, SC-002); (i)
the route of a run, the model of each slot, is chosen by the server, is frozen when the run is admitted and may not
change in the middle of it, and a route with a model whose price is unknown is refused (FR-013, ADR-109); (j) the
secret of a run is masked in every representation of the run and is dropped when the run ends (FR-018, SC-001,
FR-002); (k) the payload of every event of a run is scrubbed with the secret of that run, the name of a tool
included (FR-018); (l) the cap of the money holds the run before the provider is called, and it is checked against
the worst case that the caps of the run allow and not against one call (FR-009, FR-010); (m) only a refusal of the
key counts as a failure of the credential, a provider that is busy does not drop a key that works, and a free text
of an upstream failure that talks about a permission and not about the key does not drop it either, and every
wording with which a provider refuses the key itself is pinned case by case in a table of data (FR-023); (n) a run
that dies before its case even started still leaves exactly one terminal event (FR-020, SC-006); (o) a run whose
number of calls is not bounded stops before the provider is called, because a cap of the money bounds a run only
when the number of the calls is bounded (FR-009); (p) the payload of an event is scrubbed at every depth, and a
structure that nests a text that carries the key never reaches the trace (FR-018, SC-001).

Everything offline, with no key and no network: the provider is the fake adapter of the domain, and the tests of
this file never open a socket.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from ledgerlens.agents.routing import LIVE_SLOTS, SLOT_AGENT, SLOT_POLICY, SLOT_SQL, SLOT_TRIAGE, SLOT_VERIFIER
from ledgerlens.api.live_run import (
    CANCELLED,
    CANCELLING,
    COMPLETED,
    LIVE_MODE,
    MODEL_SELECTION,
    LiveModeOffline,
    LiveRoute,
    LiveRunCoordinator,
    LiveRunPlan,
    PriceUnknown,
    RouteChanged,
    RunCancelled,
    resolve_live_route,
)
from ledgerlens.byok.adapter import (
    FakeProviderAdapter,
    ModelUnavailable,
    ProviderAdapter,
    ProviderRequest,
    ProviderResponse,
)
from ledgerlens.byok.budget import BudgetCoordinator, CostReport
from ledgerlens.byok.errors import CapabilityMissing, CredentialUnknown
from ledgerlens.byok.registry import ModelNotAllowed, ModelProfile, Pricing, ProviderRegistry
from ledgerlens.byok.vault import CredentialVault
from ledgerlens.observability.trace_event import TraceEvent
from ledgerlens.run_context import RunBudget
from ledgerlens.sandbox.ledger_view import LedgerView

# The marker of the credential of the run: a shape that no known pattern of the repository matches, so only the
# vault and the adapter of the run can scrub it.
MARKER = "ledgerlens-marker-" + "4f3a9c2b7e1d"
OTHER_MARKER = "ledgerlens-marker-" + "88ce10"

SESSION = "sess-a"
OTHER_SESSION = "sess-b"
PROFILE_ID = "openai-gpt-4.1-mini"
MODEL_ID = "gpt-4.1-mini"

PRICED = ModelProfile(
    profile_id=PROFILE_ID,
    provider="openai",
    model_id=MODEL_ID,
    display_name="GPT-4.1 mini",
    capabilities=("chat", "tool_calling"),
    status="tested",
    enabled_in_public_demo=True,
    pricing=Pricing(
        source="manual",
        last_verified=date(2026, 11, 8),
        input_per_1m_usd=Decimal("0.40"),
        output_per_1m_usd=Decimal("1.60"),
    ),
)
UNPRICED = ModelProfile(
    profile_id="openai-mystery",
    provider="openai",
    model_id="gpt-mystery",
    display_name="Mystery",
    capabilities=("chat", "tool_calling"),
    status="tested",
    enabled_in_public_demo=True,
    pricing=Pricing(source="unknown", last_verified=None, input_per_1m_usd=None, output_per_1m_usd=None),
)
# The capable model of the live route, with the price the registry ships (ADR-109).
CAPABLE_ID = "gpt-4.1"
PRICED_CAPABLE = ModelProfile(
    profile_id="openai-gpt-4.1",
    provider="openai",
    model_id=CAPABLE_ID,
    display_name="GPT-4.1",
    capabilities=("chat", "tool_calling"),
    status="tested",
    enabled_in_public_demo=True,
    pricing=Pricing(
        source="provider",
        last_verified=date(2026, 12, 8),
        input_per_1m_usd=Decimal("2.00"),
        output_per_1m_usd=Decimal("8.00"),
    ),
)
UNPRICED_CAPABLE = replace(
    PRICED_CAPABLE,
    pricing=Pricing(source="unknown", last_verified=None, input_per_1m_usd=None, output_per_1m_usd=None),
)
# The route of the live run over the two models (ADR-110): only the SQL runs on the capable model.
ROUTE = {
    SLOT_TRIAGE: MODEL_ID,
    SLOT_POLICY: MODEL_ID,
    SLOT_VERIFIER: MODEL_ID,
    SLOT_SQL: CAPABLE_ID,
    SLOT_AGENT: MODEL_ID,
}
WITHOUT_TOOLS = ModelProfile(
    profile_id="openai-chat-only",
    provider="openai",
    model_id="gpt-chat-only",
    display_name="Chat only",
    capabilities=("chat",),
    status="tested",
    enabled_in_public_demo=True,
    pricing=Pricing(source="unknown", last_verified=None, input_per_1m_usd=None, output_per_1m_usd=None),
)


def registry() -> ProviderRegistry:
    """The allowlist of the tests: a model with a price, one without and one without tool calling.

    The live cascade holds only the first of the three, so the route of this allowlist sends every slot to it.
    """
    return ProviderRegistry([PRICED, UNPRICED, WITHOUT_TOOLS])


def routed_registry() -> ProviderRegistry:
    """The allowlist of the shipped route: the light model and the capable model, both priced (ADR-109)."""
    return ProviderRegistry([PRICED, PRICED_CAPABLE])


def _route(slots: dict[str, str]) -> LiveRoute:
    """A route of the provider of the tests, slot by slot."""
    return LiveRoute(provider="openai", slots=slots)


class RawAdapter(ProviderAdapter):
    """An adapter that raises the error of the provider as it is, without scrubbing it.

    Why it exists: the fake adapter of the domain scrubs the credential of the run at its own boundary, and that
    boundary is proved by the test of the adapter. This one leaves the key in the error, so the test proves the
    second layer: the facade scrubs what it writes (FR-018, SC-001).
    """

    def __init__(self, provider: str, api_key: str) -> None:
        super().__init__(provider, api_key)
        self.calls: list[ProviderRequest] = []

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        self.calls.append(request)
        raise RuntimeError(f"401 invalid api key {self._credential.text}")

    def chat_model(self, model_id: str) -> object:
        raise NotImplementedError


def _plan(handle: str, **overrides: object) -> LiveRunPlan:
    """A plan of a run: the question of a case and the caps of the visitor."""
    values: dict[str, object] = {
        "run_id": "run-test",
        "session_id": SESSION,
        "credential_handle": handle,
        "question": "What happened to the refund of TX-2048?",
        "budget": RunBudget(max_model_calls=2, max_tool_calls=4, max_wall_seconds=30, max_output_tokens=512),
        "account_id": "C-0412",
        "scenario_id": "S01",
        "variant": "B",
    }
    values.update(overrides)
    return LiveRunPlan(**values)  # type: ignore[arg-type]


def _coordinator(
    adapter: ProviderAdapter,
    vault: CredentialVault,
    *,
    executor: object | None = None,
    call_timeout: float | None = None,
    clock: object | None = None,
    the_registry: ProviderRegistry | None = None,
) -> LiveRunCoordinator:
    """A coordinator over the fake provider of the test, with no socket anywhere."""
    return LiveRunCoordinator(
        registry=the_registry if the_registry is not None else registry(),
        vault=vault,
        adapter_factory=lambda _provider, _key: adapter,
        executor=executor,  # type: ignore[arg-type]
        call_timeout=call_timeout,
        **({"clock": clock} if clock is not None else {}),
    )


def _pausing_calls(pause: threading.Event) -> object:
    """A case that asks the model three times and waits between the calls.

    Why the wait: the cancellation of the test has to arrive between two calls, and a case that asks the three
    questions back to back would leave nothing to cancel.
    """

    def executor(caller: object, plan: LiveRunPlan) -> str:
        answers = []
        for index in range(3):
            if index:
                pause.wait(5.0)
            response = caller.complete(  # type: ignore[attr-defined]
                ProviderRequest(model_id=MODEL_ID, messages=({"role": "user", "content": "?"},))
            )
            answers.append(response.content)
        return " ".join(answers)

    return executor


def _three_calls(caller: object, plan: LiveRunPlan) -> str:
    """A case that asks the model three times, one after the other."""
    answers = []
    for _ in range(3):
        response = caller.complete(  # type: ignore[attr-defined]
            ProviderRequest(model_id=MODEL_ID, messages=({"role": "user", "content": "?"},))
        )
        answers.append(response.content)
    return " ".join(answers)


def _wait_for(predicate: object, timeout: float = 5.0) -> bool:
    """Waits for a condition of the test, without sleeping longer than it has to."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():  # type: ignore[operator]
            return True
        time.sleep(0.01)
    return False


@pytest.fixture(autouse=True)
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    """The product is online for the tests of the coordinator: a live run needs a live mode (FR-024)."""
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")


# --- the mode and the terminal event ---------------------------------------------------------------


def test_the_run_ends_with_a_terminal_event_and_the_mode_live_agent() -> None:
    """FR-020, FR-024: the run ends with a terminal event and every event of it is a live event."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer(
        "the refund is lower", input_tokens=100, output_tokens=20
    )
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "completed"
    events = coordinator.events("run-test")
    assert events[-1].event_type == "run.completed"
    assert {event.mode for event in events} == {LIVE_MODE}
    assert all(event.mode != "recorded_replay" for event in events)


def test_the_trace_carries_the_provider_and_the_route_of_the_run() -> None:
    """FR-026, ADR-109: the trace says which provider answered, which model runs each slot and that the server chose."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    coordinator.wait("run-test", timeout=5.0)

    started = coordinator.events("run-test")[0]
    assert started.event_type == "run.started"
    assert started.payload["provider"] == "openai"
    assert started.payload["model_selection"] == MODEL_SELECTION == "server_routed"
    assert started.payload["route"] == {slot: MODEL_ID for slot in LIVE_SLOTS}
    assert started.payload["decisions"][SLOT_AGENT]["chosen_model"] == MODEL_ID
    assert "model_profile_id" not in started.payload


def test_the_budget_of_the_request_lives_in_the_run_context_of_the_run() -> None:
    """FR-025: the caps of the request are the budget of the run context."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    budget = RunBudget(max_model_calls=1, max_tool_calls=2, max_wall_seconds=30, max_output_tokens=256)

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.context.budget == budget
    assert result.context.mode == LIVE_MODE


def test_the_run_stops_at_the_attempt_that_would_break_the_cap_of_the_model_calls() -> None:
    """FR-009: the cap of the calls of the models stops the run and the answer names the cap."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    adapter.script_answer("one").script_answer("two")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault, executor=_three_calls)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    budget = RunBudget(max_model_calls=1, max_tool_calls=4, max_wall_seconds=30, max_output_tokens=512)

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert result.report.cut_by == "max_model_calls"
    assert "max_model_calls" in (result.error or "")
    assert len(adapter.calls) == 1


# --- the key never leaves the run ------------------------------------------------------------------


def test_the_key_in_a_provider_exception_never_reaches_the_trace() -> None:
    """FR-018, SC-001: a provider that raises an error with the key does not put the key in the trace."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    adapter.script_failure(RuntimeError(f"401 invalid api key {MARKER}"))
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    text = json.dumps([event.to_dict() for event in coordinator.events("run-test")])
    assert MARKER not in text
    assert MARKER not in (result.error or "")
    assert MARKER not in result.answer


def test_the_facade_scrubs_what_it_writes_when_the_adapter_does_not_scrub() -> None:
    """FR-018: the second layer of the scrub is the facade, and it holds even without the adapter."""
    vault = CredentialVault()
    coordinator = _coordinator(RawAdapter("openai", MARKER), vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert MARKER not in (result.error or "")
    text = json.dumps([event.to_dict() for event in coordinator.events("run-test")])
    assert MARKER not in text


def test_the_key_in_a_provider_exception_never_reaches_the_logs(caplog: pytest.LogCaptureFixture) -> None:
    """FR-018: the log of a failed run carries no key either."""
    caplog.set_level(logging.DEBUG)
    vault = CredentialVault()
    coordinator = _coordinator(RawAdapter("openai", MARKER), vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    coordinator.wait("run-test", timeout=5.0)

    assert not any(MARKER in record.getMessage() for record in caplog.records)
    assert not any(MARKER in str(record.args) for record in caplog.records)


# --- the cancellation ------------------------------------------------------------------------------


def test_a_cancelled_run_makes_no_further_provider_call() -> None:
    """SC-010: after the cancellation is acknowledged, no further call reaches the provider."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    adapter.script_answer("one").script_answer("two").script_answer("three")
    vault = CredentialVault()
    pause = threading.Event()
    coordinator = _coordinator(adapter, vault, executor=_pausing_calls(pause))
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    assert _wait_for(lambda: len(adapter.calls) == 1)
    coordinator.cancel("run-test")
    pause.set()
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "cancelled"
    assert len(adapter.calls) == 1
    assert coordinator.events("run-test")[-1].event_type == "run.cancelled"


def test_cancellation_before_the_terminal_decision_produces_a_cancelled_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reporting = threading.Event()
    release_report = threading.Event()
    report = BudgetCoordinator.report

    def pause_report(budget: BudgetCoordinator) -> CostReport:
        reporting.set()
        release_report.wait()
        return report(budget)

    monkeypatch.setattr(BudgetCoordinator, "report", pause_report)
    marker = RunCancelled.reason
    adapter = FakeProviderAdapter(provider="openai", api_key=marker)
    vault = CredentialVault()
    handle = vault.accept(marker, "openai", session_id=SESSION)
    coordinator = _coordinator(adapter, vault, executor=lambda _caller, _plan: "answer")
    plan = _plan(handle.handle)

    coordinator.start(plan)
    try:
        assert reporting.wait(5)
        assert coordinator.cancel(plan.run_id) is True
        assert coordinator.status(plan.run_id) == CANCELLING
    finally:
        release_report.set()
        result = coordinator.wait(plan.run_id)

    assert result is not None
    assert result.status == CANCELLED
    assert result.error == "[REDACTED]"
    assert coordinator.events(plan.run_id)[-1].event_type == f"run.{CANCELLED}"


def test_cancellation_is_refused_while_the_terminal_trace_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reading_trace = threading.Event()
    release_read = threading.Event()
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator = _coordinator(adapter, vault, executor=lambda _caller, _plan: "answer")
    plan = _plan(handle.handle)
    read_from = coordinator.sink.read_from

    def pause_read(run_id: str, after_seq: int, limit: int) -> list[TraceEvent]:
        reading_trace.set()
        release_read.wait()
        return read_from(run_id, after_seq, limit)

    monkeypatch.setattr(coordinator.sink, "read_from", pause_read)
    coordinator.start(plan)
    try:
        assert reading_trace.wait(5)
        assert read_from(plan.run_id)[-1].event_type == f"run.{COMPLETED}"
        assert coordinator.cancel(plan.run_id) is False
        assert coordinator.status(plan.run_id) == COMPLETED
        published = coordinator.result(plan.run_id)
        assert published is not None
        assert published.answer == "answer"
        assert published.report.model_calls == 0
    finally:
        release_read.set()
        result = coordinator.wait(plan.run_id)

    assert result is not None
    assert result.events[-1].event_type == f"run.{COMPLETED}"


def test_cancellation_is_refused_after_the_result_while_cleanup_is_pending() -> None:
    entered_cleanup = threading.Event()
    release_cleanup = threading.Event()

    class Case:
        def __call__(self, caller: object, plan: LiveRunPlan) -> str:
            return "answer"

        def forget(self, run_id: str) -> None:
            entered_cleanup.set()
            release_cleanup.wait()

    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator = _coordinator(adapter, vault, executor=Case())
    plan = _plan(handle.handle)

    coordinator.start(plan)
    try:
        assert entered_cleanup.wait(5)
        assert coordinator.has_unfinished_run(SESSION)
        result = coordinator.result(plan.run_id)
        assert result is not None
        assert result.status == COMPLETED
        assert coordinator.events(plan.run_id)[-1].event_type == f"run.{COMPLETED}"
        assert coordinator.cancel(plan.run_id) is False
        assert coordinator.status(plan.run_id) == COMPLETED
        assert not coordinator.cancel_requested(plan.run_id)
    finally:
        release_cleanup.set()
        coordinator.wait(plan.run_id)

    assert not coordinator.has_unfinished_run(SESSION)


def test_the_cancellation_of_a_call_in_flight_is_a_best_effort() -> None:
    """FR-019: the cancellation cannot promise that a call already at the provider stops."""
    entered = threading.Event()
    release = threading.Event()

    class Blocking(FakeProviderAdapter):
        def complete(self, request: ProviderRequest) -> ProviderResponse:
            entered.set()
            release.wait(5.0)
            return super().complete(request)

    adapter = Blocking(provider="openai", api_key=MARKER)
    adapter.script_answer("one").script_answer("two")
    vault = CredentialVault()
    pause = threading.Event()
    coordinator = _coordinator(adapter, vault, executor=_pausing_calls(pause))
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    assert entered.wait(5.0)
    coordinator.cancel("run-test")
    release.set()
    pause.set()
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "cancelled"
    assert result.best_effort is True
    assert len(adapter.calls) == 1


def test_a_cancelled_run_keeps_the_partial_trace() -> None:
    """FR-019: the trace of a cancelled run stays visible, up to the terminal event."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    adapter.script_answer("one").script_answer("two").script_answer("three")
    vault = CredentialVault()
    pause = threading.Event()
    coordinator = _coordinator(adapter, vault, executor=_pausing_calls(pause))
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    assert _wait_for(lambda: len(adapter.calls) == 1)
    coordinator.cancel("run-test")
    pause.set()
    coordinator.wait("run-test", timeout=5.0)

    types = [event.event_type for event in coordinator.events("run-test")]
    assert types[0] == "run.started"
    assert "span.ended" in types
    assert types[-1] == "run.cancelled"


# --- the refusals ----------------------------------------------------------------------------------


def test_the_run_refuses_a_route_with_a_model_outside_the_allowlist() -> None:
    """FR-027: the coordinator refuses a model the allowlist does not hold, whoever built the route."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    with pytest.raises(ModelNotAllowed) as refused:
        coordinator.start(_plan(handle.handle, route=_route({slot: "gpt-9-turbo" for slot in LIVE_SLOTS})))

    assert "not in the allowlist" in str(refused.value)
    assert adapter.calls == []


def test_the_coordinator_refuses_a_run_while_the_product_is_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-001, FR-029: there is no live run while the product runs offline."""
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    with pytest.raises(LiveModeOffline) as refused:
        coordinator.start(_plan(handle.handle))

    assert "offline" in str(refused.value)
    assert adapter.calls == []


def test_the_run_refuses_a_route_whose_agent_lacks_the_capability_of_the_variant() -> None:
    """FR-015: the refusal names the capability that is missing."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    slots = {slot: MODEL_ID for slot in LIVE_SLOTS} | {SLOT_AGENT: "gpt-chat-only"}

    with pytest.raises(CapabilityMissing) as refused:
        coordinator.start(_plan(handle.handle, route=_route(slots)))

    assert "tool_calling" in str(refused.value)
    assert adapter.calls == []


def test_the_route_of_a_run_may_not_change() -> None:
    """FR-013, ADR-109: a run that asks for another route is refused and a new run identifier is required."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("one")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault, the_registry=routed_registry())
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    coordinator.wait("run-test", timeout=5.0)

    # Every model of the other route is in the allowlist and priced, so only the comparison of the routes refuses it.
    other = {slot: MODEL_ID for slot in LIVE_SLOTS}
    with pytest.raises(RouteChanged) as refused:
        coordinator.start(_plan(handle.handle, route=_route(other)))

    assert "new run" in str(refused.value)
    # The same route is the same run: the start answers what the run left behind and starts nothing.
    assert coordinator.start(_plan(handle.handle)) is not None
    assert len(adapter.calls) == 1


def test_repeated_start_keeps_the_active_ledger_and_releases_the_unused_one(tmp_path: Path) -> None:
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    vault = CredentialVault()
    lease_in_use = tmp_path / "active"
    lease_in_use.touch()
    ledger = LedgerView(lease_in_use, "C-0412", "branch", 1, "hash")
    release = threading.Event()

    def case(caller: object, plan: LiveRunPlan) -> str:
        assert release.wait(5)
        return "answer"

    coordinator = _coordinator(adapter, vault, executor=case, the_registry=routed_registry())
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    plan = _plan(handle.handle, ledger=ledger)
    coordinator.start(plan)
    try:
        other_route = _route(dict.fromkeys(LIVE_SLOTS, MODEL_ID))
        with pytest.raises(RouteChanged):
            coordinator.start(replace(plan, route=other_route))
        assert lease_in_use.is_file()

        unused = tmp_path / "unused"
        unused.touch()
        assert coordinator.start(replace(plan, ledger=replace(ledger, path=unused))) is None
        assert not unused.exists()
        assert lease_in_use.is_file()
    finally:
        release.set()
        coordinator.wait(plan.run_id)
    assert not lease_in_use.exists()


def test_failed_worker_launch_releases_ledger_and_allows_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault, executor=lambda _caller, _plan: "answer")
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    target = tmp_path / "ledger"
    target.touch()
    plan = _plan(handle.handle, ledger=LedgerView(target, "C-0412", "branch", 1, "hash"))

    def fails_to_start(worker: threading.Thread) -> None:
        raise RuntimeError("cannot start worker")

    with monkeypatch.context() as failure:
        failure.setattr(threading.Thread, "start", fails_to_start)
        with pytest.raises(RuntimeError, match="cannot start worker"):
            coordinator.start(plan)
    assert not target.exists()
    assert coordinator.status(plan.run_id) is None

    target.touch()
    coordinator.start(plan)
    result = coordinator.wait(plan.run_id)
    assert result is not None
    assert result.answer == "answer"
    assert not target.exists()


def test_failure_looking_up_case_cleanup_leaves_the_run_terminal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class Case:
        def __call__(self, caller: object, plan: LiveRunPlan) -> str:
            return "answer"

        @property
        def forget(self) -> None:
            raise RuntimeError(MARKER)

    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator = _coordinator(adapter, vault, executor=Case())
    target = tmp_path / "ledger"
    target.touch()
    plan = _plan(handle.handle, ledger=LedgerView(target, "C-0412", "branch", 1, "hash"))

    coordinator.start(plan)
    run = coordinator._runs[plan.run_id]
    assert run.thread is not None
    run.thread.join(5)

    assert run.done.is_set()
    assert coordinator.status(plan.run_id) == "completed"
    assert not coordinator.has_unfinished_run(SESSION)
    assert run.secret is None
    assert run.caller is None
    assert run.plan.ledger is None
    assert not target.exists()
    assert MARKER not in caplog.text


def test_failure_reading_the_terminal_trace_still_wipes_the_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    retained = []

    def case(caller: object, plan: LiveRunPlan) -> str:
        secret = coordinator._runs[plan.run_id].secret
        assert secret is not None
        retained.append(secret)
        return "answer"

    def unavailable(*args: object) -> None:
        raise OSError(MARKER)

    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator = _coordinator(adapter, vault, executor=case)
    target = tmp_path / "ledger"
    target.touch()
    plan = _plan(handle.handle, ledger=LedgerView(target, "C-0412", "branch", 1, "hash"))

    with monkeypatch.context() as failure:
        failure.setattr(coordinator.sink, "read_from", unavailable)
        coordinator.start(plan)
        result = coordinator.wait(plan.run_id)

    run = coordinator._runs[plan.run_id]
    assert run.done.is_set()
    assert run.secret is None
    assert run.caller is None
    assert len(retained) == 1
    assert retained[0].text == ""
    assert run.plan.ledger is None
    assert not target.exists()
    assert coordinator.status(plan.run_id) == "completed"
    assert result is not None
    assert result.answer == "answer"
    assert result.events == ()
    assert coordinator.events(plan.run_id)[-1].event_type == "run.completed"
    assert MARKER not in caplog.text


def test_a_handle_of_another_session_never_reaches_the_provider() -> None:
    """FR-006, SC-002: the handle of another session is refused and the run calls nothing."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("one")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=OTHER_SESSION)

    coordinator.start(_plan(handle.handle, session_id=SESSION))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert "unknown" in (result.error or "")
    assert adapter.calls == []


def test_two_sessions_never_cross_their_credentials() -> None:
    """FR-006: two visitors on two providers do not share a credential."""
    vault = CredentialVault()
    first = vault.accept(MARKER, "openai", session_id=SESSION)
    second = vault.accept(OTHER_MARKER, "anthropic", session_id=OTHER_SESSION)

    assert vault.resolve(first.handle, session_id=SESSION) == MARKER
    with pytest.raises(CredentialUnknown):
        vault.resolve(first.handle, session_id=OTHER_SESSION)
    assert vault.resolve(second.handle, session_id=OTHER_SESSION) != MARKER


# --- the provider that does not answer -------------------------------------------------------------


def test_the_deadline_of_a_call_is_the_time_the_run_has_left() -> None:
    """SC-003: the deadline of a call is the wall clock of the run and not a guess of the coordinator."""
    class Slow(FakeProviderAdapter):
        def complete(self, request: ProviderRequest) -> ProviderResponse:
            time.sleep(0.2)
            return super().complete(request)

    adapter = Slow(provider="openai", api_key=MARKER).script_answer("the answer")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    budget = RunBudget(max_model_calls=2, max_tool_calls=2, max_wall_seconds=30, max_output_tokens=512)

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "completed"
    assert result.report.elapsed_seconds >= 0.2


def test_a_provider_that_does_not_answer_in_time_ends_the_run() -> None:
    """FR-032: the timeout of the provider is terminal for the run, and the partial trace stays."""
    release = threading.Event()

    class Hanging(FakeProviderAdapter):
        def complete(self, request: ProviderRequest) -> ProviderResponse:
            release.wait(5.0)
            return super().complete(request)

    adapter = Hanging(provider="openai", api_key=MARKER)
    adapter.script_answer("one")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault, call_timeout=0.05)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert "did not answer in time" in (result.error or "")
    events = coordinator.events("run-test")
    assert events[0].event_type == "run.started"
    assert events[-1].event_type == "run.failed"
    release.set()


# --- the key of a run whose credential died ------------------------------------------------------------


def test_the_key_never_reaches_the_trace_when_the_credential_died_in_the_middle_of_the_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """FR-018, SC-001: the coordinator holds the secret of the run and scrubs with it.

    Why the credential dies in the middle of the run: the visitor presses "forget key", the session ends, the time to
    live passes or the vault is full, and the vault does not keep the secret of a credential that is gone (ADR-033).
    The run has to be safe anyway, and the run is what holds the secret while it lives (FR-018).
    """
    caplog.set_level(logging.DEBUG)
    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    adapter = RawAdapter("openai", MARKER)

    def executor(caller: object, plan: LiveRunPlan) -> str:
        """A case that drops the credential of the run and then asks the provider, which refuses the key."""
        vault.forget(handle.handle, session_id=SESSION)
        return str(caller.complete(ProviderRequest(model_id=MODEL_ID, messages=({"role": "user", "content": "?"},))))

    coordinator = _coordinator(adapter, vault, executor=executor)
    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert MARKER not in (result.error or "")
    assert MARKER not in result.answer
    text = json.dumps([event.to_dict() for event in coordinator.events("run-test")])
    assert MARKER not in text
    assert not any(MARKER in record.getMessage() for record in caplog.records)


def test_the_run_scrubs_with_the_secrets_that_the_vault_holds() -> None:
    """FR-018: the run scrubs with the secret of its own run and with the secrets the vault holds.

    Why the secret of another credential: the vault holds the keys of the credentials of the process, and the texts
    that a run writes are scrubbed with all of them and not only with the one of the run (FR-018, SC-001).
    """

    class ForeignKeyAdapter(ProviderAdapter):
        """An adapter whose error carries the key of another credential of the vault."""

        def complete(self, request: ProviderRequest) -> ProviderResponse:
            raise RuntimeError(f"the provider said: {OTHER_MARKER}")

        def chat_model(self, model_id: str) -> object:
            raise NotImplementedError

    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    vault.accept(OTHER_MARKER, "anthropic", session_id=SESSION)
    coordinator = _coordinator(ForeignKeyAdapter("openai", MARKER), vault)

    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert OTHER_MARKER not in (result.error or "")
    text = json.dumps([event.to_dict() for event in coordinator.events("run-test")])
    assert OTHER_MARKER not in text


def test_a_failure_of_the_provider_counts_a_failure_of_the_credential() -> None:
    """FR-023: a key that the provider refuses does not live for the whole time to live."""
    vault = CredentialVault(max_failures=2)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    adapter = RawAdapter("openai", MARKER)
    coordinator = _coordinator(adapter, vault)

    coordinator.start(_plan(handle.handle, run_id="run-one"))
    first = coordinator.wait("run-one", timeout=5.0)
    assert first is not None
    assert first.status == "failed"
    assert len(vault) == 1

    coordinator.start(_plan(handle.handle, run_id="run-two"))
    second = coordinator.wait("run-two", timeout=5.0)
    assert second is not None
    assert second.status == "failed"

    # The bound of the failures is reached, so the credential is dropped (FR-023).
    assert len(vault) == 0


# --- the terminal event of a run that dies --------------------------------------------------------------


def test_a_case_that_raises_something_that_is_not_an_exception_still_ends_the_run() -> None:
    """FR-020, SC-006: the run ends with one terminal event, whatever the case raised.

    Why the case may raise more than an exception: the guard of the run catches what a case can raise, and a run
    that died without a terminal event leaves the cost route answering that the run is still running for ever.
    """
    vault = CredentialVault()
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer")
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    def executor(caller: object, plan: LiveRunPlan) -> str:
        """A case that raises something that is not an exception."""
        raise KeyboardInterrupt("interrupted")

    coordinator = _coordinator(adapter, vault, executor=executor)
    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    types = [event.event_type for event in coordinator.events("run-test")]
    assert [event_type for event_type in types if event_type in ("run.completed", "run.failed", "run.cancelled")] == [
        "run.failed"
    ]
    assert types[-1] == "run.failed"


# --- the route of the run --------------------------------------------------------------------------------


def test_a_call_with_another_model_is_refused_and_the_run_ends() -> None:
    """FR-013: a call whose model is outside the route of the run is refused, and the run stops.

    Why the refusal is in the caller and not only in the coordinator: the coordinator refuses a second run with the
    same identifier, and the facade mints a new identifier for every request, so the caller is the layer that
    really holds the rule (FR-013).
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("one").script_answer("two")
    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    def executor(caller: object, plan: LiveRunPlan) -> str:
        """A case that asks for another model in the middle of the run."""
        caller.complete(ProviderRequest(model_id=MODEL_ID, messages=({"role": "user", "content": "?"},)))
        other = ProviderRequest(model_id="gpt-mystery", messages=({"role": "user", "content": "?"},))
        return str(caller.complete(other))

    coordinator = _coordinator(adapter, vault, executor=executor)
    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert "may not change" in (result.error or "")
    assert len(adapter.calls) == 1
    assert coordinator.events("run-test")[-1].event_type == "run.failed"


# --- the caps of the run ----------------------------------------------------------------------------------


def test_the_cap_of_the_calls_of_the_models_stops_the_run_for_every_cap_of_the_output_tokens() -> None:
    """FR-009, FR-025: the cap of the output tokens never preempts the cap of the calls of the models.

    Why every cap of the output tokens: the size of the answer is not known before the call, so the plan of a call
    may not promise more tokens than the cap allows, and the run has to reach the cap of the calls (FR-009).
    """
    for output_cap in (128, 512, 16000):
        adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
        for index in range(5):
            adapter.script_answer(f"the answer {index}", input_tokens=10, output_tokens=5)
        vault = CredentialVault()
        handle = vault.accept(MARKER, "openai", session_id=SESSION)
        coordinator = _coordinator(adapter, vault, executor=_five_calls)
        budget = RunBudget(
            max_model_calls=4, max_tool_calls=4, max_wall_seconds=30, max_output_tokens=output_cap
        )

        coordinator.start(_plan(handle.handle, budget=budget))
        result = coordinator.wait("run-test", timeout=5.0)

        assert result is not None, output_cap
        assert result.status == "failed", output_cap
        assert result.report.cut_by == "max_model_calls", output_cap
        assert len(adapter.calls) == 4, output_cap


def _five_calls(caller: object, plan: LiveRunPlan) -> str:
    """A case that asks the model five times, one after the other."""
    for _ in range(5):
        caller.complete(ProviderRequest(model_id=MODEL_ID, messages=({"role": "user", "content": "?"},)))
    return "done"


def test_the_cap_of_the_tools_stops_the_run_and_names_the_cap() -> None:
    """FR-009, FR-012: every call of a tool reserves one call of the budget of the run."""
    calls: list[str] = []

    def the_tool() -> str:
        """The tool of the test: it says that it ran."""
        calls.append("ledger.search")
        return "the tool answered"

    def executor(caller: object, plan: LiveRunPlan) -> str:
        """A case that uses the tool three times."""
        for _ in range(3):
            caller.call_tool("ledger.search", the_tool)
        return "done"

    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer")
    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator = _coordinator(adapter, vault, executor=executor)
    budget = RunBudget(max_model_calls=2, max_tool_calls=1, max_wall_seconds=30, max_output_tokens=512)

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert result.report.cut_by == "max_tool_calls"
    assert "max_tool_calls" in (result.error or "")
    assert result.report.tool_calls == 1
    assert calls == ["ledger.search"]


def test_the_wall_clock_of_the_run_is_the_deadline_of_a_call() -> None:
    """SC-003: the deadline of a call is the wall clock of the run, and a call with no time left never starts.

    Why the clock is scripted: the cap is proved by moving a clock in a test and not by waiting for it (FR-009).
    """
    moments = [0.0, 0.0, 100.0]

    def clock() -> float:
        """The clock of the test: it jumps over the cap of the run between the reservation and the call."""
        return moments.pop(0) if len(moments) > 1 else moments[0]

    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer")
    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator = _coordinator(adapter, vault, clock=clock)
    budget = RunBudget(max_model_calls=2, max_tool_calls=2, max_wall_seconds=30, max_output_tokens=512)

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert "wall clock" in (result.error or "")
    # The provider was never called: a call with no time left spends the money of the visitor for nothing.
    assert adapter.calls == []


# --- the shape of the secret of a run and the shape of the trace ---------------------------------------


def test_the_repr_of_a_live_run_carries_no_secret() -> None:
    """FR-018, SC-001: the representation of a run never shows the key of the visitor.

    Why a run that is alive: the secret of the run is held while the run lives, and the representation of a live run
    is the one that could leak into a debug print or into a traceback with the locals (FR-018, SC-001).
    """
    entered = threading.Event()
    release = threading.Event()

    class Blocking(FakeProviderAdapter):
        """An adapter that holds the call of the provider, so the run is alive while it is looked at."""

        def complete(self, request: ProviderRequest) -> ProviderResponse:
            entered.set()
            release.wait(5.0)
            return super().complete(request)

    adapter = Blocking(provider="openai", api_key=MARKER)
    adapter.script_answer("the answer")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    assert entered.wait(5.0)
    run = coordinator._runs["run-test"]
    holder = run.secret

    assert MARKER not in repr(run)
    assert MARKER not in repr(holder)
    assert "[REDACTED]" in repr(holder)

    release.set()
    coordinator.wait("run-test", timeout=5.0)
    # The run drops the secret of the run when it ends, and what it held is empty (FR-002, FR-003, FR-021).
    assert run.secret is None
    assert holder is not None
    assert holder.text == ""


def test_the_run_releases_the_secret_of_the_run_when_it_ends() -> None:
    """FR-002, FR-003: the key of the visitor lives in the memory of the process and nowhere else.

    Why the secret is dropped with the run: a run that is over has nothing left to protect, and the key of the
    visitor must not stay in the memory of the process after the run that used it (FR-002, FR-003).
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert coordinator._runs["run-test"].secret is None


def test_the_trace_of_a_run_scrubs_the_name_of_a_tool_with_the_secret_of_the_run() -> None:
    """FR-018, SC-001: a tool whose name is the key of the visitor never reaches the trace of the run.

    Why the name of a tool: the name comes from the case, and a case that names a tool after the key would put the
    key in the trace of the run without ever touching the provider (FR-018, SC-001).
    """

    def executor(caller: object, plan: LiveRunPlan) -> str:
        """A case that names a tool after the key of the visitor."""
        caller.call_tool(MARKER, lambda: "the tool answered")  # type: ignore[attr-defined]
        return "done"

    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault, executor=executor)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    text = json.dumps([event.to_dict() for event in coordinator.events("run-test")])
    assert MARKER not in text
    assert "[REDACTED]" in text


def test_the_name_of_a_tool_is_scrubbed_with_the_secret_of_the_run_when_the_credential_died() -> None:
    """FR-018, SC-001: the secret of the run scrubs the trace even when the vault does not hold it anymore.

    Why the credential dies: the visitor presses "forget key" and the vault stops holding the secret of that
    credential on purpose (ADR-033). The run still holds the secret of its own credential while it lives, and the
    trace of the run must not carry it (FR-018, SC-001).
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer")
    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    def executor(caller: object, plan: LiveRunPlan) -> str:
        """A case that drops the credential of the run and then names a tool after the key."""
        vault.forget(handle.handle, session_id=SESSION)
        caller.call_tool(MARKER, lambda: "the tool answered")  # type: ignore[attr-defined]
        return "done"

    coordinator = _coordinator(adapter, vault, executor=executor)
    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    text = json.dumps([event.to_dict() for event in coordinator.events("run-test")])
    assert MARKER not in text
    assert "[REDACTED]" in text


def test_the_scrub_of_a_payload_reaches_the_structures_that_it_nests() -> None:
    """FR-018, SC-001: a payload is scrubbed at every depth, not only at its top.

    Why the depth matters: a payload of an event is a structure and not a text, and a structure that nests a text that
    carries the key would put the key in the trace of the run without ever touching the provider. The scrub may not
    depend on the payloads of the product being flat (FR-018, SC-001).

    Why the credential is forgotten: the vault stops holding the secret of a credential that is gone, so only the
    secret of the run can scrub the payload of the test (FR-018, SC-001).
    """
    entered = threading.Event()
    release = threading.Event()

    class Blocking(FakeProviderAdapter):
        """An adapter that holds the call of the provider, so the run is alive while its payload is scrubbed."""

        def complete(self, request: ProviderRequest) -> ProviderResponse:
            entered.set()
            release.wait(5.0)
            return super().complete(request)

    adapter = Blocking(provider="openai", api_key=MARKER)
    adapter.script_answer("the answer")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    assert entered.wait(5.0)
    run = coordinator._runs["run-test"]
    vault.forget(handle.handle, session_id=SESSION)

    scrubbed = coordinator._scrub_payload(
        {"outer": {"inner": MARKER}, "list": [MARKER, {"deep": MARKER}], "plain": MARKER},
        run,
    )
    release.set()
    coordinator.wait("run-test", timeout=5.0)

    text = json.dumps(scrubbed)
    assert MARKER not in text
    assert "[REDACTED]" in text


# --- the money of the run -------------------------------------------------------------------------------


def test_the_money_cap_stops_the_run_before_the_money_is_spent() -> None:
    """FR-009, FR-010: the cap of the money holds the run before the provider is called.

    Why a provider that reports far more tokens than the cap of the output tokens: the provider is the only one who
    knows what a call really costs, and a cap that is only checked after the call is a report of a bill and not a
    cap (FR-009, FR-010).
    """

    class Greedy(FakeProviderAdapter):
        """An adapter whose provider reports far more output tokens than the cap of the run allows."""

        def complete(self, request: ProviderRequest) -> ProviderResponse:
            self.calls.append(request)
            return ProviderResponse(
                content="the answer",
                input_tokens=1,
                output_tokens=10000,
                model_id=request.model_id,
            )

    adapter = Greedy(provider="openai", api_key=MARKER)
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    cap = Decimal("0.0003")
    budget = RunBudget(
        max_model_calls=2,
        max_tool_calls=4,
        max_wall_seconds=30,
        max_output_tokens=128,
        max_estimated_usd=cap,
    )

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert result.report.cut_by == "max_estimated_usd"
    # The provider was never called: the money of the visitor was never spent (FR-009).
    assert adapter.calls == []
    observed = result.report.observed_cost_usd
    assert observed is None or observed <= cap


def test_the_money_cap_lets_a_run_that_it_can_pay_for_go_on() -> None:
    """FR-009: a run whose worst case fits under the cap of the money runs, and the money is counted.

    Why this test exists: a cap that refuses everything is a cap that stops the live mode, and the rule has to hold
    the runs that the visitor can pay for and only those (FR-009).
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer", output_tokens=10)
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    budget = RunBudget(
        max_model_calls=2,
        max_tool_calls=4,
        max_wall_seconds=30,
        max_output_tokens=512,
        max_estimated_usd=Decimal("0.25"),
    )

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "completed"
    assert len(adapter.calls) == 1
    assert result.report.observed_cost_usd is not None
    assert result.report.observed_cost_usd <= Decimal("0.25")


def test_the_money_cap_stops_the_run_before_the_provider_is_called_when_the_worst_case_passes_the_cap() -> None:
    """FR-009, FR-010: the cap of the money is checked against the worst case of the caps of the run.

    Why this configuration and not another: a cap that sits between the price of one call and the price of the worst
    case is the only one where the two rules differ. A cap under the price of one call is refused by the worst case
    and by the clamped plan of a call alike, so it cannot tell them apart, and a cap that the worst case fits tells
    nothing (FR-009, FR-010).

    Why the numbers: one call at the cap of the output tokens of the run costs 0.0256 US$ at the price of the
    registry, which fits under a cap of 0.05 US$, and the twenty calls that the cap of the calls allows cost
    0.512 US$, which does not (FR-010).
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer", output_tokens=10)
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    budget = RunBudget(
        max_model_calls=20,
        max_tool_calls=4,
        max_wall_seconds=30,
        max_output_tokens=16000,
        max_estimated_usd=Decimal("0.05"),
    )

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert result.report.cut_by == "max_estimated_usd"
    # The provider was never called: the money of the visitor was never spent (FR-009).
    assert adapter.calls == []
    observed = result.report.observed_cost_usd
    assert observed is None or observed <= Decimal("0.05")


def test_the_money_cap_lets_a_run_whose_worst_case_fits_the_cap_go_on() -> None:
    """FR-009: a run whose worst case fits under the cap of the money goes on, and spends at most the cap.

    Why this test is the twin of the one above: the rule has to hold the runs that the visitor can pay for and only
    those, and the cap is checked against the worst case of the caps of the run (FR-009, FR-010).
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer", output_tokens=10)
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    budget = RunBudget(
        max_model_calls=20,
        max_tool_calls=4,
        max_wall_seconds=30,
        max_output_tokens=16000,
        max_estimated_usd=Decimal("1.00"),
    )

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "completed"
    assert len(adapter.calls) == 1
    assert result.report.observed_cost_usd is not None
    assert result.report.observed_cost_usd <= Decimal("1.00")


def test_the_cap_of_the_money_stops_a_run_whose_number_of_calls_is_not_bounded() -> None:
    """FR-009: a cap of the money bounds a run only when the number of the calls is bounded.

    Why this matters: without a cap of the calls there is no worst case to compare with the cap of the money, and a
    run that may call as many times as it wants cannot promise that the money of the visitor stays under the cap. The
    run stops before the provider is called (FR-009).
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer", output_tokens=10)
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    budget = RunBudget(
        max_model_calls=None,
        max_tool_calls=4,
        max_wall_seconds=30,
        max_output_tokens=16000,
        max_estimated_usd=Decimal("0.05"),
    )

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert result.report.cut_by == "max_estimated_usd"
    # The provider was never called: the money of the visitor was never spent (FR-009).
    assert adapter.calls == []
    observed = result.report.observed_cost_usd
    assert observed is None or observed <= Decimal("0.05")


# --- the credential and the provider ----------------------------------------------------------------------


def test_a_transient_failure_of_the_provider_does_not_kill_the_credential() -> None:
    """FR-023: a rate limit is not the fault of the key of the visitor.

    Why it matters: a provider that is busy must not take the credential of the visitor down with it, and four rate
    limits would otherwise drop a key that works perfectly (FR-023).
    """

    class Busy(ProviderAdapter):
        """An adapter whose provider answers with a rate limit."""

        def complete(self, request: ProviderRequest) -> ProviderResponse:
            raise RuntimeError("429 too many requests")

        def chat_model(self, model_id: str) -> object:
            raise NotImplementedError

    vault = CredentialVault(max_failures=2)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator = _coordinator(Busy("openai", MARKER), vault)

    for index in range(4):
        coordinator.start(_plan(handle.handle, run_id=f"run-{index}"))
        coordinator.wait(f"run-{index}", timeout=5.0)

    # The key still works, so the credential is still there (FR-023).
    assert len(vault) == 1


def test_a_refusal_of_the_key_counts_a_failure_of_the_credential() -> None:
    """FR-023: a key that the provider refuses does not live for the whole time to live."""

    class Refused(ProviderAdapter):
        """An adapter whose provider refuses the key."""

        def complete(self, request: ProviderRequest) -> ProviderResponse:
            raise RuntimeError("401 invalid api key")

        def chat_model(self, model_id: str) -> object:
            raise NotImplementedError

    vault = CredentialVault(max_failures=2)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator = _coordinator(Refused("openai", MARKER), vault)

    coordinator.start(_plan(handle.handle, run_id="run-one"))
    coordinator.wait("run-one", timeout=5.0)
    assert len(vault) == 1

    coordinator.start(_plan(handle.handle, run_id="run-two"))
    coordinator.wait("run-two", timeout=5.0)
    # The bound of the failures is reached, so the credential is dropped (FR-023).
    assert len(vault) == 0


def test_only_a_refusal_of_the_key_drops_the_credential_and_a_permission_of_the_provider_does_not() -> None:
    """FR-023: the rule tells a refusal of the key from a failure of the provider.

    Why the sentence about a permission: a provider that breaks upstream says that the request was unauthorized to
    read a bucket, and that sentence is about the permission of the provider and not about the key of the visitor.
    Four such failures must not drop a key that works, and a real refusal of the key still must (FR-023).
    """

    class Upstream(ProviderAdapter):
        """An adapter whose provider breaks with a sentence about a permission and not about the key."""

        def complete(self, request: ProviderRequest) -> ProviderResponse:
            raise RuntimeError("upstream failure: the request was unauthorized to read the bucket")

        def chat_model(self, model_id: str) -> object:
            raise NotImplementedError

    class Refused(ProviderAdapter):
        """An adapter whose provider refuses the key."""

        def complete(self, request: ProviderRequest) -> ProviderResponse:
            raise RuntimeError("401 invalid api key")

        def chat_model(self, model_id: str) -> object:
            raise NotImplementedError

    class Unauthorized(ProviderAdapter):
        """An adapter whose provider answers with the status of a refusal and without a status attribute."""

        def complete(self, request: ProviderRequest) -> ProviderResponse:
            raise RuntimeError("401 unauthorized")

        def chat_model(self, model_id: str) -> object:
            raise NotImplementedError

    vault = CredentialVault(max_failures=2)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator = _coordinator(Upstream("openai", MARKER), vault)

    for index in range(4):
        coordinator.start(_plan(handle.handle, run_id=f"run-upstream-{index}"))
        coordinator.wait(f"run-upstream-{index}", timeout=5.0)

    # The key was never refused, so the credential is still there (FR-023).
    assert len(vault) == 1

    other_vault = CredentialVault(max_failures=2)
    other_handle = other_vault.accept(MARKER, "openai", session_id=SESSION)
    other_coordinator = _coordinator(Refused("openai", MARKER), other_vault)

    for index in range(4):
        other_coordinator.start(_plan(other_handle.handle, run_id=f"run-refused-{index}"))
        other_coordinator.wait(f"run-refused-{index}", timeout=5.0)

    # The key was refused, so the credential is gone (FR-023).
    assert len(other_vault) == 0

    third_vault = CredentialVault(max_failures=2)
    third_handle = third_vault.accept(MARKER, "openai", session_id=SESSION)
    third_coordinator = _coordinator(Unauthorized("openai", MARKER), third_vault)

    for index in range(4):
        third_coordinator.start(_plan(third_handle.handle, run_id=f"run-unauthorized-{index}"))
        third_coordinator.wait(f"run-unauthorized-{index}", timeout=5.0)

    # The status of the refusal is in the text of the provider, so the credential is gone (FR-023).
    assert len(third_vault) == 0


# --- the wordings of a provider that refuses the key ----------------------------------------------------------

# The wordings with which a provider refuses the key itself. The table is data on purpose: every wording is a line
# here and not a test of its own, so the behaviour of the heuristic is pinned case by case and read in one place.
# The wordings come in families: a key that expired, a key that was revoked, a key that is malformed, a key that was
# never given and a key that is not the one the provider expects (FR-023).
REFUSALS_OF_THE_KEY = (
    # the wordings that a provider used before
    "invalid api key",
    "incorrect api key",
    "no api key",
    "missing api key",
    "authentication error",
    "authentication failed",
    "expired api key",
    "revoked api key",
    "authentication_error",
    "INVALID API KEY",
    # the wordings of a key that expired
    "your api key expired",
    "your api key has expired",
    "your api key was expired",
    "the api key you sent has expired",
    # the wordings of a key that was revoked
    "your api key was revoked",
    "your api key has been revoked",
    # the wordings of a key that is malformed
    "malformed api key",
    "your api key is malformed",
    "the api key header is malformed",
    # the wordings of a key that was never given
    "you didn't provide an api key",
    "you did not provide an api key",
    "you must provide an api key",
    "an api key is required",
    "api key required",
    "no such api key",
    "your api key is missing",
    "your api key was not provided",
    # the wordings of a key that is not the one the provider expects
    "your api key is invalid",
    "your api key is not valid",
    "your api key is no longer valid",
    "your api key is incorrect",
    "your api key was rejected",
    "your api key was refused",
    "your api key is unknown",
    "your api key was unrecognized",
    "your api key was not recognized",
    "your api key was disabled",
    "your api key was deleted",
    "your api key was terminated",
    "your api key is not active",
    "your api key is wrong",
    "your api key was denied",
    # the wordings of a provider that answers with the status of a refusal inside the text
    "unauthorized: the provider answered 401",
    # the wordings of a provider that names the credential in another way
    "your credential was rejected",
    "the access token has expired",
    "your auth token expired",
)
# The wordings with which a provider refuses something that is not the key of the visitor: a permission of the
# provider, a resource that is not there, a number that looks like the status of a refusal. None of them may drop a
# key that works (FR-023).
PERMISSIONS_OF_THE_PROVIDER = (
    "the request was unauthorized to read the bucket",
    "upstream failure: the request was unauthorized to read the bucket",
    "forbidden",
    "denied",
    "row 401 of the table is missing",
    "the bucket was not found",
    "the model is not found",
    "unauthorized: the provider answered 429",
)
# The statuses of a provider that mean that the key itself was refused. A rate limit, a timeout and an upstream
# failure are not among them: the provider had a bad day and the key of the visitor did not (FR-023).
REFUSALS_BY_STATUS = (401,)
# The statuses of a provider that say nothing about the key of the visitor (FR-023).
PERMISSIONS_BY_STATUS = (403, 429, 500, 504)


class Wording(ProviderAdapter):
    """An adapter whose provider answers with an error that the test asks for."""

    def __init__(self, provider: str, api_key: str, error: Callable[[], BaseException]) -> None:
        super().__init__(provider, api_key)
        self.error = error

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        raise self.error()

    def chat_model(self, model_id: str) -> object:
        raise NotImplementedError


class StatusError(Exception):
    """An error that carries the status of the answer of the provider."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def _credentials_left_after(error: Callable[[], BaseException], attempts: int) -> int:
    """The number of credentials that are left in the vault after a provider answered with an error."""
    vault = CredentialVault(max_failures=1)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator = _coordinator(Wording("openai", MARKER, error), vault)
    for index in range(attempts):
        coordinator.start(_plan(handle.handle, run_id=f"run-wording-{index}"))
        coordinator.wait(f"run-wording-{index}", timeout=5.0)
    return len(vault)


def _credentials_left_after_the_wording(wording: str, attempts: int) -> int:
    """The number of credentials that are left in the vault after a provider answered with a wording."""
    return _credentials_left_after(lambda: RuntimeError(wording), attempts)


def _credentials_left_after_the_status(status: int, attempts: int) -> int:
    """The number of credentials that are left in the vault after a provider answered with a status."""
    return _credentials_left_after(lambda: StatusError(status, "something went wrong"), attempts)


@pytest.mark.parametrize("wording", REFUSALS_OF_THE_KEY)
def test_a_wording_that_refuses_the_key_drops_the_credential(wording: str) -> None:
    """FR-023: every wording with which a provider refuses the key itself drops the credential.

    Why one test per wording: the words of a provider change from a day to another, and a refusal that the
    heuristic does not see keeps a key that does not work alive (FR-023).
    """
    assert _credentials_left_after_the_wording(wording, attempts=1) == 0


@pytest.mark.parametrize("wording", PERMISSIONS_OF_THE_PROVIDER)
def test_a_wording_that_refuses_a_permission_does_not_drop_the_credential(wording: str) -> None:
    """FR-023: a wording that is about a permission of the provider and not about the key drops nothing.

    Why the wording matters: a provider that breaks upstream says that the request was unauthorized to read a bucket,
    and that sentence is about the provider and not about the key of the visitor (FR-023).
    """
    assert _credentials_left_after_the_wording(wording, attempts=2) == 1


@pytest.mark.parametrize("status", REFUSALS_BY_STATUS)
def test_a_status_that_refuses_the_key_drops_the_credential(status: int) -> None:
    """FR-023: the status of the answer of the provider is the truth about a refusal of the key.

    Why the status alone is enough: a provider that answers with the status of an authentication refuses the key,
    even when the sentence of the answer says nothing about the key (FR-023).
    """
    assert _credentials_left_after_the_status(status, attempts=1) == 0


@pytest.mark.parametrize("status", PERMISSIONS_BY_STATUS)
def test_a_status_that_is_not_a_refusal_does_not_drop_the_credential(status: int) -> None:
    """FR-023: a rate limit, a timeout and an upstream failure say nothing about the key of the visitor."""
    assert _credentials_left_after_the_status(status, attempts=2) == 1


# --- the cancellation of a call of a tool -------------------------------------------------------------------


def test_a_cancelled_run_makes_no_further_tool_call() -> None:
    """SC-010: after the cancellation is acknowledged, no further call of a tool happens."""
    ran: list[str] = []
    pause = threading.Event()

    def executor(caller: object, plan: LiveRunPlan) -> str:
        """A case that calls a tool, waits, and calls the tool again."""
        caller.call_tool("ledger.search", lambda: ran.append("the first call"))  # type: ignore[attr-defined]
        pause.wait(5.0)
        caller.call_tool("ledger.search", lambda: ran.append("the second call"))  # type: ignore[attr-defined]
        return "done"

    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault, executor=executor)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    assert _wait_for(lambda: ran == ["the first call"])
    coordinator.cancel("run-test")
    pause.set()
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "cancelled"
    assert ran == ["the first call"]
    assert coordinator.events("run-test")[-1].event_type == "run.cancelled"


# --- the run that dies before the case ----------------------------------------------------------------------


def test_a_run_that_dies_in_the_preamble_still_leaves_a_terminal_event() -> None:
    """FR-020, SC-006: every path of the run leaves exactly one terminal event.

    Why the preamble: the context of the run, the trace and the budget are built before the case runs, and a run that
    dies there used to leave no terminal event at all. The cost route then answered that the run was still running
    for ever (FR-020, SC-006).
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("the answer")
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault)
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle, session_id="a session that the context refuses"))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    types = [event.event_type for event in coordinator.events("run-test")]
    assert [event_type for event_type in types if event_type in ("run.completed", "run.failed", "run.cancelled")] == [
        "run.failed"
    ]
    assert types[-1] == "run.failed"
    assert adapter.calls == []


# --- the route the server chooses (ADR-109) ----------------------------------------------------------------------


def _one_call_per_slot(caller: object, plan: LiveRunPlan) -> str:
    """A case that speaks once through every slot of the route, naming the slot and no model."""
    answers = []
    for slot in LIVE_SLOTS:
        response = caller.complete(  # type: ignore[attr-defined]
            ProviderRequest(model_id="", messages=({"role": "user", "content": "?"},)), slot=slot
        )
        answers.append(response.content)
    return " ".join(answers)


def test_the_shipped_allowlist_routes_only_the_sql_to_gpt_4_1_and_the_rest_to_mini() -> None:
    """ADR-110: the server routes the live run, and only the statement that reads the ledger runs on gpt-4.1.

    Why the shipped allowlist and not a fixture: the route is a product decision, and an allowlist that dropped a
    model would silently run one model in every slot, which is the route Erik rejected.
    """
    route = resolve_live_route(ProviderRegistry(), variant="C", case_id="run-test")

    assert dict(route.slots) == ROUTE
    assert route.provider == "openai"
    assert {slot: decision.chosen_model for slot, decision in route.decisions.items()} == ROUTE


def test_every_slot_asks_for_the_model_of_its_route() -> None:
    """ADR-110: a call of a slot asks the provider for the model the route gives that slot, and the trace says so."""
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    for _ in LIVE_SLOTS:
        adapter.script_answer("ok", input_tokens=10, output_tokens=2)
    vault = CredentialVault()
    coordinator = _coordinator(adapter, vault, executor=_one_call_per_slot, the_registry=routed_registry())
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    budget = RunBudget(max_model_calls=5, max_tool_calls=4, max_wall_seconds=30, max_output_tokens=4000)

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "completed", result.error
    # The key was checked against every model of the route before the first call.
    assert sorted(adapter.access_checks) == [CAPABLE_ID, MODEL_ID]
    assert [call.model_id for call in adapter.calls] == [ROUTE[slot] for slot in LIVE_SLOTS]
    assert dict(result.route) == ROUTE
    assert result.model_selection == "server_routed"
    assert set(result.decisions) == set(LIVE_SLOTS)
    assert result.report.calls_by_model == {MODEL_ID: 4, CAPABLE_ID: 1}
    # Both models are priced, so the money of the run is known, model by model.
    assert result.report.price_known is True
    spans = [
        (event.payload["slot"], event.payload["model_id"])
        for event in coordinator.events("run-test")
        if event.event_type == "span.started" and event.payload.get("name") == "model.call"
    ]
    assert spans == [(slot, ROUTE[slot]) for slot in LIVE_SLOTS]


def test_a_call_outside_the_route_is_refused_even_when_the_case_swallows_the_refusal() -> None:
    """ADR-109: the triage and the policy search swallow their failures, so the refusal of the route is sticky.

    A call that asks a slot for another model never reaches the provider, every later call is refused too, and the
    run ends failed even though the case caught the refusal and answered.
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("one").script_answer("two")
    vault = CredentialVault()
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    refusals: list[BaseException] = []

    def swallowing(caller: object, plan: LiveRunPlan) -> str:
        """A case that asks the triage slot for the capable model and carries on, the way the triage does."""
        try:
            caller.complete(  # type: ignore[attr-defined]
                ProviderRequest(model_id=CAPABLE_ID, messages=({"role": "user", "content": "?"},)), slot=SLOT_TRIAGE
            )
        except Exception as refusal:  # noqa: BLE001 - the case of the test swallows on purpose
            refusals.append(refusal)
        try:
            caller.complete(  # type: ignore[attr-defined]
                ProviderRequest(model_id="", messages=({"role": "user", "content": "?"},)), slot=SLOT_AGENT
            )
        except Exception as refusal:  # noqa: BLE001 - the case of the test swallows on purpose
            refusals.append(refusal)
        return "an answer that hides the refusal"

    coordinator = _coordinator(adapter, vault, executor=swallowing, the_registry=routed_registry())
    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert adapter.calls == []
    assert [type(refusal) for refusal in refusals] == [RouteChanged, RouteChanged]
    assert result.status == "failed"
    assert "the route of a run may not change" in (result.error or "")
    assert coordinator.events("run-test")[-1].event_type == "run.failed"


def test_a_route_with_a_model_whose_price_is_unknown_is_refused_before_any_call() -> None:
    """ADR-086, ADR-109: the cap of the money holds a routed run only when every model of the route is priced.

    The allowlist of the test is the shipped one before the price of `gpt-4.1` was verified, and the refusal names
    the model whose price is missing.
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("never")
    vault = CredentialVault()
    coordinator = _coordinator(
        adapter, vault, executor=_one_call_per_slot, the_registry=ProviderRegistry([PRICED, UNPRICED_CAPABLE])
    )
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    with pytest.raises(PriceUnknown) as refused:
        coordinator.start(_plan(handle.handle))

    assert CAPABLE_ID in str(refused.value)
    assert coordinator.status("run-test") is None
    assert adapter.calls == []
    assert adapter.access_checks == []


def test_the_worst_case_of_the_money_prices_the_calls_left_at_the_dearest_model_of_the_route() -> None:
    """FR-009, ADR-109: a call of a light slot may be followed by calls of the capable model.

    The cap fits three calls of the light model and does not fit the light call followed by two calls of the
    capable one, so the guard stops the run before the provider is called.
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER)
    for _ in range(3):
        adapter.script_answer("ok")
    vault = CredentialVault()

    def light_slots_only(caller: object, plan: LiveRunPlan) -> str:
        """A case that speaks only through the slots of the light model."""
        for slot in (SLOT_TRIAGE, SLOT_POLICY, SLOT_VERIFIER):
            caller.complete(  # type: ignore[attr-defined]
                ProviderRequest(model_id="", messages=({"role": "user", "content": "?"},)), slot=slot
            )
        return "done"

    coordinator = _coordinator(adapter, vault, executor=light_slots_only, the_registry=routed_registry())
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    budget = RunBudget(
        max_model_calls=3,
        max_tool_calls=4,
        max_wall_seconds=30,
        max_output_tokens=1000,
        max_estimated_usd=Decimal("0.01"),
    )

    coordinator.start(_plan(handle.handle, budget=budget))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert result.report.cut_by == "max_estimated_usd"
    assert adapter.calls == []


def test_the_key_is_checked_against_every_model_of_the_route_before_the_first_paid_call() -> None:
    """ADR-109: a key that cannot use a model of the route fails the run fast, naming the model.

    The refusal is not a refusal of the key, so the bound of the failures of the credential does not move: the
    same key keeps working for a route it can use.
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("never")
    adapter.script_model_access(
        CAPABLE_ID, ModelUnavailable(f"the key cannot use the model '{CAPABLE_ID}' (unauthorized api key {MARKER})")
    )
    vault = CredentialVault(max_failures=1)
    coordinator = _coordinator(adapter, vault, executor=_one_call_per_slot, the_registry=routed_registry())
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert CAPABLE_ID in (result.error or "")
    assert MARKER not in (result.error or "")
    assert CAPABLE_ID in adapter.access_checks
    assert adapter.calls == []
    assert len(vault) == 1


@pytest.mark.parametrize(
    "failure",
    [RuntimeError("401 invalid api key"), RuntimeError("500 internal server error"), TimeoutError("read timed out")],
)
def test_a_check_that_fails_for_another_reason_never_counts_and_never_blames_the_model(failure: Exception) -> None:
    """ADR-109: only an unambiguous invalid key counts, and a check that broke does not say the key lacks the model.

    The fake raises what an adapter could not classify: a provider that broke, a timeout, or a text that only looks
    like a refusal of the key. The run stops before the first paid call, the credential keeps its count, and the
    message says that the check failed and not that the key cannot use the model.
    """
    adapter = FakeProviderAdapter(provider="openai", api_key=MARKER).script_answer("never")
    adapter.script_model_access(MODEL_ID, failure)
    vault = CredentialVault(max_failures=1)
    coordinator = _coordinator(adapter, vault, executor=_one_call_per_slot, the_registry=routed_registry())
    handle = vault.accept(MARKER, "openai", session_id=SESSION)

    coordinator.start(_plan(handle.handle))
    result = coordinator.wait("run-test", timeout=5.0)

    assert result is not None
    assert result.status == "failed"
    assert MODEL_ID in (result.error or "")
    assert "could not be checked" in (result.error or "")
    assert "cannot use" not in (result.error or "")
    assert adapter.calls == []
    assert len(vault) == 1


def _openai_error(status: int, body: dict[str, object]) -> Exception:
    """An error of the client of OpenAI with the status and the body of the answer, built by hand.

    The shapes were not observed with a real key in this repository: they follow the error classes of the client and
    the bodies OpenAI documents for a wrong key and for a restricted key without a scope.
    """
    import httpx
    import openai

    request = httpx.Request("GET", "https://api.openai.com/v1/models/gpt-4.1")
    response = httpx.Response(status, request=request)
    kind = {401: openai.AuthenticationError, 403: openai.PermissionDeniedError, 404: openai.NotFoundError}[status]
    return kind(f"{body.get('message')} {MARKER}", response=response, body=body)


# The bodies of the answers of the list of the models. A restricted key without the scope `api.model.read` may still
# call the model, so the check says nothing about it.
MISSING_SCOPE = {
    "message": "You have insufficient permissions for this operation. Missing scopes: api.model.read.",
    "type": "invalid_request_error",
    "code": None,
}
INVALID_KEY = {"message": "Incorrect API key provided.", "type": "invalid_request_error", "code": "invalid_api_key"}
NOT_FOUND = {
    "message": "The model `gpt-4.1` does not exist or you do not have access to it.",
    "type": "invalid_request_error",
    "code": "model_not_found",
}


def _real_adapter_answering(monkeypatch: pytest.MonkeyPatch, error: Exception | None) -> list[str]:
    """The list of the models of the real adapter answers the error, or the model when there is none."""
    from openai.resources.models import Models

    asked: list[str] = []

    def retrieve(self: object, model: str, **_: object) -> object:
        asked.append(model)
        if error is not None:
            raise error
        return {"id": model}

    monkeypatch.setattr(Models, "retrieve", retrieve)
    return asked


@pytest.mark.parametrize(
    ("status", "body"),
    [(401, MISSING_SCOPE), (403, MISSING_SCOPE), (403, {"message": "Forbidden.", "type": "invalid_request_error"})],
)
def test_a_key_that_may_not_read_the_list_of_the_models_is_not_refused(
    monkeypatch: pytest.MonkeyPatch, status: int, body: dict[str, object]
) -> None:
    """ADR-109: reading a model is not calling it, so a key without the scope keeps working, as before the check.

    The check is unavailable for that model, and the first paid call of the slot is the check, as it was before.
    """
    from ledgerlens.byok.adapter import LangChainProviderAdapter

    asked = _real_adapter_answering(monkeypatch, _openai_error(status, body))

    LangChainProviderAdapter("openai", MARKER).check_model_access(CAPABLE_ID)

    assert asked == [CAPABLE_ID]


def _run_with_the_real_adapter(monkeypatch: pytest.MonkeyPatch, error: Exception) -> tuple[object, CredentialVault]:
    """A routed run whose adapter is the real one, with the list of the models answering the error."""
    from ledgerlens.byok.adapter import LangChainProviderAdapter

    _real_adapter_answering(monkeypatch, error)
    vault = CredentialVault(max_failures=1)
    coordinator = _coordinator(
        LangChainProviderAdapter("openai", MARKER),
        vault,
        executor=_one_call_per_slot,
        the_registry=routed_registry(),
    )
    handle = vault.accept(MARKER, "openai", session_id=SESSION)
    coordinator.start(_plan(handle.handle))
    return coordinator.wait("run-test", timeout=5.0), vault


def test_an_invalid_key_answered_by_the_list_of_the_models_counts_a_failure_of_the_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-023: the code `invalid_api_key` is the one unambiguous refusal of the key, and the key dies sooner."""
    result, vault = _run_with_the_real_adapter(monkeypatch, _openai_error(401, INVALID_KEY))

    assert result is not None
    assert result.status == "failed"
    assert MARKER not in (result.error or "")
    assert len(vault) == 0


def test_a_model_the_list_does_not_hold_stops_the_run_and_never_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-109: a `404` is a model out of reach of the project: the run stops, named, and the key keeps its count."""
    result, vault = _run_with_the_real_adapter(monkeypatch, _openai_error(404, NOT_FOUND))

    assert result is not None
    assert result.status == "failed"
    assert "cannot use the model" in (result.error or "")
    assert MARKER not in (result.error or "")
    assert len(vault) == 1


def test_the_refusal_of_a_model_out_of_reach_carries_no_chain_of_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-018: the refusal is built after the error of the provider is gone, so no cause and no context carry it."""
    from ledgerlens.byok.adapter import LangChainProviderAdapter

    _real_adapter_answering(monkeypatch, _openai_error(404, NOT_FOUND))

    with pytest.raises(ModelUnavailable) as refused:
        LangChainProviderAdapter("openai", MARKER).check_model_access(CAPABLE_ID)

    assert CAPABLE_ID in str(refused.value)
    assert refused.value.__cause__ is None
    assert refused.value.__context__ is None


def test_the_real_adapter_lets_a_model_the_key_can_use_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-109: a model the list of the models answers is a model the run may call."""
    from ledgerlens.byok.adapter import LangChainProviderAdapter

    asked = _real_adapter_answering(monkeypatch, None)

    LangChainProviderAdapter("openai", MARKER).check_model_access(MODEL_ID)

    assert asked == [MODEL_ID]
