"""Run the synthetic investigation on Agent Server with public checkpoints."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from contextlib import ExitStack
from contextvars import Context
from functools import partial
from typing import NotRequired, TypedDict
from uuid import uuid4

import httpx
import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from langsmith import Client

from ledgerlens.config import LANGSMITH_API_KEY_ENV, get_settings
from ledgerlens.multiagent.a2a import AuditExchange
from ledgerlens.multiagent.a2a_http import ORIGIN_ENV, HttpAuditExchange, approved_origin, client_bearer
from ledgerlens.multiagent.investigator import Strategy, investigate_case
from ledgerlens.multiagent.policy_backend import POLICY_DSN_ENV
from ledgerlens.multiagent.profile import load_profile
from ledgerlens.multiagent.server_auth import (
    MODE_ENV,
    REVIEWER,
    DeploymentMode,
    ReviewDecision,
    account_for,
    require_projected_tracing,
    role_for,
)
from ledgerlens.multiagent.service import Conflict, InvestigationService, Principal
from ledgerlens.multiagent.state import AuditOpinion, AuditRequest, Envelope, Event, Notice, Origin, Reason, Vote
from ledgerlens.multiagent.telemetry import ProjectedSpan, TraceRole, TraceStatus, deployment_trace
from ledgerlens.multiagent.workbench import WorkbenchError, open_workbench

GRAPH_NAME = "payment_investigation"
REVISION_ENV = "LEDGERLENS_DEPLOYMENT_REVISION"
_OFFLINE_ENV = "LEDGERLENS_OFFLINE"
_GIT_REVISION = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_REVISION = 1
_STRATEGIES = frozenset(Strategy)


class Request(TypedDict):
    case_id: str
    strategy: NotRequired[str]


class Output(TypedDict):
    envelope: dict
    events: list[dict]


class _State(Request, Output):
    pass


def _public(envelope: Envelope, notices: list[tuple[int, Notice, Origin]]) -> Output:
    return {
        "envelope": envelope.model_dump(mode="json"),
        "events": [
            Event(run_id=envelope.run_id, sequence=index, revision=revision, event=event, origin=origin)
            .model_dump(mode="json")
            for index, (revision, event, origin) in enumerate(notices, start=1)
        ],
    }


def _unavailable(run_id: str) -> Output:
    return _public(
        Envelope(run_id=run_id, revision=_REVISION, status="encerrado_com_pendencias", result=None,
                 pending=[Reason.UNAVAILABLE]),
        [(_REVISION, Notice.END, Origin.SUPERVISOR)],
    )


class _TracedExchange(AuditExchange):
    def __init__(self, trace: ProjectedSpan) -> None:
        super().__init__(os.getenv("LEDGERLENS_AUDIT_DATABASE_URL"))
        self._trace = trace

    def exchange(self, identity: tuple[str, str], request: AuditRequest,
                 handler: Callable[[AuditRequest], AuditOpinion], *, message_id: str) -> AuditOpinion | None:
        def traced_handler(item: AuditRequest) -> AuditOpinion:
            with self._trace.specialist(TraceRole.AUDITOR) as auditor:
                opinion = handler(item)
                if opinion.vote == Vote.ESCALATE:
                    auditor.complete(TraceStatus.PARTIAL)
                return opinion

        return super().exchange(identity, request, traced_handler, message_id=message_id)


class _TracedHttpExchange(HttpAuditExchange):
    def __init__(self, origin: str, bearer: str, client: httpx.Client, trace: ProjectedSpan):
        super().__init__(origin, bearer, client)
        self._trace = trace

    def exchange(self, identity: tuple[str, str], request: AuditRequest,
                 handler: Callable[[AuditRequest], AuditOpinion], *, message_id: str) -> AuditOpinion | None:
        opinion = super().exchange(identity, request, handler, message_id=message_id)
        # The remote opinion is the receipt that the auditor actually ran.
        if opinion is not None:
            with self._trace.specialist(TraceRole.AUDITOR) as auditor:
                auditor.complete(TraceStatus.PARTIAL if opinion.vote == Vote.ESCALATE else TraceStatus.OK)
        return opinion


def _serve(state: Request, runtime: Runtime, decision: ReviewDecision | None = None) -> Output:
    """Investigate and audit a case in the server-authenticated account."""
    correlation = uuid4()
    run_id = str(correlation)
    user = runtime.server_info.user if runtime.server_info is not None else None
    account = account_for(user.identity) if user is not None and user.is_authenticated else None
    case_id = state.get("case_id")
    strategy = state.get("strategy", Strategy.REACT)
    if account is None or not isinstance(case_id, str) or not isinstance(strategy, str) or strategy not in _STRATEGIES:
        return _unavailable(run_id)

    mode = DeploymentMode(os.getenv(MODE_ENV, DeploymentMode.HOSTED))
    require_projected_tracing()
    profile = load_profile()
    case = profile.cases.get(case_id)
    if case is None or case.account_id != account:
        return _unavailable(run_id)
    client = None
    project = revision = ""
    if mode == DeploymentMode.LOCAL:
        if os.getenv(_OFFLINE_ENV) != "1":
            raise RuntimeError(f"Set {_OFFLINE_ENV}=1 for local mode.")
    else:
        dsn = os.getenv(POLICY_DSN_ENV)
        if not dsn and not os.getenv("LEDGERLENS_DATABASE_URL"):
            raise RuntimeError(f"Set {POLICY_DSN_ENV} for hosted mode.")
        settings = get_settings()
        project = settings.deployment_trace_project or ""
        revision = os.getenv(REVISION_ENV, "")
        if project and not settings.offline:
            if not _GIT_REVISION.fullmatch(revision) or not settings.langsmith_api_key:
                raise RuntimeError(f"Set {REVISION_ENV} and {LANGSMITH_API_KEY_ENV} to export traces.")
            client = Client(
                api_key=settings.langsmith_api_key.get_secret_value(), workspace_id=settings.langsmith_workspace_id
            )

    origin = os.getenv(ORIGIN_ENV)
    bearer = client_bearer(user.identity) if origin else None
    if (origin and not bearer) or (mode == DeploymentMode.HOSTED and not origin):
        return _unavailable(run_id)
    if origin:
        try:
            origin = approved_origin(origin)
        except ValueError:
            return _unavailable(run_id)
    execution = runtime.execution_info
    thread = execution.thread_id if execution and execution.thread_id else run_id
    principal = Principal(user.identity, account, role_for(user.identity))

    def run_supervisor() -> Output:
        with (ExitStack() as resources,
              deployment_trace(client, project=project, revision=revision, correlation=correlation) as supervisor):
            def traced_investigator(*args, **kwargs):
                with supervisor.specialist(TraceRole.INVESTIGATOR) as investigator:
                    proposal = investigate_case(*args, **kwargs)
                    for record in proposal.tool_trace:
                        investigator.tool(record)
                    if proposal.requires_human_review:
                        investigator.complete(TraceStatus.PARTIAL)
                    return proposal

            if origin and bearer:
                http_client = resources.enter_context(httpx.Client(follow_redirects=False, trust_env=False))
                exchange = _TracedHttpExchange(origin, bearer, http_client, supervisor)
            else:
                exchange = _TracedExchange(supervisor)
            service = InvestigationService(None, partial(open_workbench, profile), investigator=traced_investigator,
                                           locale=profile.language, exchange=exchange)
            if decision is None:
                view = service.start(principal, thread, case_id=case_id, strategy=strategy,
                                     request_id=execution.task_id if execution else None)
            else:
                view = service.review(principal, thread, decision.interrupt_id, decision.revision,
                                      decision.decision, decision.text)
            if view["status"] == Notice.WAITING:
                fields = ("run_id", "status", "revision", "interrupt_id", "pending")
                envelope = {key: view[key] for key in fields if key in view}
                supervisor.complete(TraceStatus.PARTIAL)
            else:
                envelope = Envelope.model_validate(view).model_dump(mode="json")
                released = bool(envelope.get("consensus") and envelope["consensus"]["release"])
                supervisor.complete(TraceStatus.OK if released else TraceStatus.PARTIAL)
            return {"envelope": envelope, "events": service.events(principal, thread, run_id=envelope["run_id"])}

    # Run the private checkpointer outside the Agent Server stream.
    try:
        return Context().run(run_supervisor)
    except (WorkbenchError, psycopg.Error):
        if decision is not None:
            # Failing the node preserves the public interrupt so the decision can be retried.
            raise RuntimeError("revisao_temporariamente_indisponivel") from None
        return _unavailable(run_id)


def serve_case(state: Request, runtime: Runtime) -> Output:
    """Start an investigation on the authenticated Agent Server thread."""
    return _serve(state, runtime)


def human_review(state: _State, runtime: Runtime) -> Output:
    """Resume the private review with a decision from the authenticated thread."""
    envelope = state["envelope"]
    action = ReviewDecision.model_validate(interrupt(envelope))
    user = runtime.server_info.user if runtime.server_info else None
    if not user or not user.is_authenticated or role_for(user.identity) != REVIEWER:
        raise Conflict("recurso_indisponivel")
    if action.interrupt_id != envelope.get("interrupt_id") or action.revision != envelope["revision"]:
        raise Conflict("revisao_incompativel")
    return _serve(state, runtime, action)


_flow = StateGraph(_State, input_schema=Request, output_schema=Output)
_flow.add_node(Origin.SUPERVISOR.value, serve_case)
_flow.add_edge(START, Origin.SUPERVISOR.value)
_flow.add_node("human_review", human_review)
_flow.add_conditional_edges(Origin.SUPERVISOR.value,
                            lambda state: "human_review" if state["envelope"]["status"] == Notice.WAITING else END)
_flow.add_conditional_edges("human_review",
                            lambda state: "human_review" if state["envelope"]["status"] == Notice.WAITING else END)
graph = _flow.compile(name=GRAPH_NAME)
