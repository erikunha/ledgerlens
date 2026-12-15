"""Send the authorized application trace fields to LangSmith."""

from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from uuid import UUID

from langsmith import Client, tracing_context
from langsmith.run_trees import RunTree

from ledgerlens.schemas import ToolCallRecord

_FAILED_STAGE = "stage_failed"
_MISSING_SOURCE_CODES = frozenset({"NOT_FOUND", "FX_UNAVAILABLE", "CALCULATION_UNAVAILABLE", "POLICY_UNAVAILABLE"})


class TraceRole(StrEnum):
    SUPERVISOR = "supervisor"
    INVESTIGATOR = "investigator"
    AUDITOR = "auditor"


class TraceStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    PARTIAL = "partial"


class ProjectedSpan:
    """Record typed outcomes and the permitted fields of completed calls."""

    def __init__(self, run: RunTree | None) -> None:
        self._run = run
        self._outputs: dict = {"status": TraceStatus.OK.value}

    def complete(self, status: TraceStatus) -> None:
        self._outputs = {"status": status.value}

    @contextmanager
    def specialist(self, role: TraceRole) -> Iterator["ProjectedSpan"]:
        child = self._run.create_child(role.value) if self._run else None
        with _emit(child) as span:
            yield span

    def tool(self, record: ToolCallRecord) -> None:
        if self._run is None:
            return
        child = self._run.create_child(
            record.tool,
            run_type="tool",
            inputs={"step": record.step, "duration_ms": record.duration_ms},
        )
        with _emit(child) as span:
            span.complete(TraceStatus.OK if record.ok else TraceStatus.FAILED)
            if record.error_code in _MISSING_SOURCE_CODES:
                span._outputs["error_code"] = record.error_code


@contextmanager
def _emit(run: RunTree | None) -> Iterator[ProjectedSpan]:
    span = ProjectedSpan(run)
    if run is not None:
        run.post()
    try:
        yield span
    except BaseException:
        if run is not None:
            run.end(error=_FAILED_STAGE, outputs={"status": TraceStatus.FAILED.value})
        raise
    else:
        if run is not None:
            run.end(outputs=span._outputs)
    finally:
        if run is not None:
            run.patch()


@contextmanager
def deployment_trace(
    client: Client | None, *, project: str, revision: str, correlation: UUID,
) -> Iterator[ProjectedSpan]:
    """Suppress automatic nested traces and export the supervisor trace."""
    root = None if client is None else RunTree(
        name=TraceRole.SUPERVISOR.value,
        id=correlation,
        inputs={},
        run_type="chain",
        project_name=project,
        ls_client=client,
        replicas=[],
        extra={"metadata": {"revision": revision}},
    )
    with tracing_context(enabled=False, parent=False), _emit(root) as span:
        yield span
