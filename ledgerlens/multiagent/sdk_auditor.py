"""Exercise the shared audit contract through the OpenAI Agents SDK tool boundary."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ledgerlens.multiagent.auditor import Resolve, audit
from ledgerlens.multiagent.state import AuditOpinion, AuditRequest
from ledgerlens.schemas import Strict

if TYPE_CHECKING:
    from agents import Model

AUDIT_TOOL = "audit_payment_evidence"
SOURCE_TOOL = "verify_sources"
SDK_TURN_LIMIT = 1


class SdkAuditError(RuntimeError):
    """The SDK run did not return the verified opinion for the frozen request."""


class _ToolInput(Strict):
    input: str


@dataclass(frozen=True)
class SdkAuditObservation:
    """The tool's actual request, opinion and observed execution order."""

    request: AuditRequest
    opinion: AuditOpinion
    tool_path: tuple[str, ...]


def audit_with_sdk(
    request: AuditRequest, resolve: Resolve, *, locale: str, model: Model | str | None = None
) -> SdkAuditObservation:
    """Run a scripted supervisor and a scripted or explicitly supplied specialist model."""
    from agents import Agent, RunConfig, Runner, StopAtTools, function_tool
    from agents.testing import ScriptedModel, function_call

    request_wire = request.model_dump_json()
    received: list[AuditRequest] = []
    verified: list[AuditOpinion] = []
    tool_path: list[str] = []

    def nested_input(options) -> str:
        arguments = _ToolInput.model_validate(options["params"])
        received_request = AuditRequest.model_validate_json(arguments.input)
        if received_request != request or received:
            raise SdkAuditError("sdk_request_changed")
        received.append(received_request)
        tool_path.append(AUDIT_TOOL)
        return request_wire

    @function_tool(name_override=SOURCE_TOOL, failure_error_function=None)
    def verify_sources() -> str:
        """Verify the frozen request against sources bound by the application."""
        if len(received) != 1 or verified:
            raise SdkAuditError("sdk_source_tool_outside_contract")
        opinion = audit(received[0], resolve, locale=locale)
        verified.append(opinion)
        tool_path.append(SOURCE_TOOL)
        return opinion.model_dump_json()

    specialist_model = model if model is not None else ScriptedModel([
        [function_call(SOURCE_TOOL, {}, call_id=SOURCE_TOOL)],
    ])
    run_config = RunConfig(tracing_disabled=True, trace_include_sensitive_data=False)
    specialist = Agent(
        name="LedgerLens Auditor",
        instructions="Execute verify_sources once for the request supplied by the application.",
        model=specialist_model,
        tools=[verify_sources],
        tool_use_behavior=StopAtTools(stop_at_tool_names=[SOURCE_TOOL]),
    )
    audit_tool = specialist.as_tool(
        tool_name=AUDIT_TOOL,
        tool_description="Run the read-only verifier against one frozen proposal.",
        parameters=_ToolInput,
        input_builder=nested_input,
        run_config=run_config,
        max_turns=SDK_TURN_LIMIT,
        failure_error_function=None,
    )
    supervisor = Agent(
        name="LedgerLens Comparison Supervisor",
        model=ScriptedModel([[function_call(AUDIT_TOOL, {"input": request_wire}, call_id=AUDIT_TOOL)]]),
        tools=[audit_tool],
        tool_use_behavior=StopAtTools(stop_at_tool_names=[AUDIT_TOOL]),
    )
    result = Runner.run_sync(supervisor, request_wire, run_config=run_config, max_turns=SDK_TURN_LIMIT)
    if len(verified) != 1 or result.final_output != verified[0].model_dump_json():
        raise SdkAuditError("sdk_verified_opinion_missing")
    return SdkAuditObservation(received[0], verified[0], tuple(tool_path))
