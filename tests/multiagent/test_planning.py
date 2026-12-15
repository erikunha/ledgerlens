"""Check that an invalid or failed plan cannot cause a dependent operation."""

from types import SimpleNamespace

from langchain_core.tools import StructuredTool

from ledgerlens.offline import ScriptedChatModel, tool_call_message
from ledgerlens.schemas import Entities, PlanStep, Triage
from ledgerlens.tools.envelope import error


def _triage(*steps):
    return Triage(
        intent="refund_discrepancy", urgency="normal", entities=Entities(), plan=list(steps)
    ).model_dump_json()


def _workbench():
    reads = []

    def lookup(id: str) -> dict:
        reads.append(id)
        return error("NOT_FOUND", "No matching transaction.", False)

    def calculate(operation: str, transaction_id: str) -> dict:
        reads.append(transaction_id)
        return {}

    tools = [
        StructuredTool.from_function(lookup, name="get_ledger_record", description="Read a transaction by ID."),
        StructuredTool.from_function(calculate, name="calculate", description="Compute a ledger amount."),
    ]
    bench = SimpleNamespace(
        case_id="test-case",
        question="What explains the refund on TX-2048?",
        evidence_version="test-v1",
        tools={tool.name: tool for tool in tools},
        resolve=lambda _: None,
    )
    return bench, reads


def test_plan_cycle_is_rejected():
    from ledgerlens.multiagent.investigator import investigate_case

    bench, reads = _workbench()
    model = ScriptedChatModel(
        script=[
            _triage(
                PlanStep(id="S1", goal="Read", tool="get_ledger_record", depends_on=["S2"]),
                PlanStep(id="S2", goal="Calculate", tool="calculate", depends_on=["S1"]),
            )
        ]
    )
    result = investigate_case(bench, strategy="plan_execute", model=model)
    assert result.requires_human_review
    assert "PLAN_CYCLE" in " ".join(result.missing_information)
    assert not reads


def test_unknown_dependency_is_rejected():
    from ledgerlens.multiagent.investigator import investigate_case

    bench, reads = _workbench()
    model = ScriptedChatModel(
        script=[
            _triage(
                PlanStep(id="S1", goal="Read", tool="get_ledger_record", depends_on=["S3"]),
            )
        ]
    )
    result = investigate_case(bench, strategy="plan_execute", model=model)
    assert result.requires_human_review
    assert "PLAN_UNKNOWN_DEPENDENCY" in " ".join(result.missing_information)
    assert not reads


def test_failed_dependency_skips_dependent_step():
    from ledgerlens.multiagent.investigator import investigate_case

    bench, reads = _workbench()
    model = ScriptedChatModel(
        script=[
            _triage(
                PlanStep(id="S2", goal="Calculate", tool="calculate", depends_on=["S1"]),
                PlanStep(id="S1", goal="Read", tool="get_ledger_record"),
            ),
            tool_call_message("get_ledger_record", {"id": "TX-2048"}),
        ]
    )
    result = investigate_case(bench, strategy="plan_execute", model=model)
    assert reads == ["TX-2048"]
    assert "S2" in " ".join(result.plan_deviations)
    assert result.tool_trace[0].error_code == "NOT_FOUND"
    assert not result.claims
    assert result.requires_human_review
