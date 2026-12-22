"""Check real tool invocations under a role and one shared call budget."""

from types import SimpleNamespace

from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from ledgerlens.offline import ScriptedChatModel, tool_call_message
from ledgerlens.tools.envelope import error


def _workbench():
    calls = []

    def read(id: str) -> dict:
        calls.append(id)
        return error("NOT_FOUND", "No matching transaction.", False)

    read_tool = StructuredTool.from_function(read, name="get_ledger_record", description="Read a transaction by ID.")
    bench = SimpleNamespace(
        case_id="test-case",
        question="Look up the refund.",
        evidence_version="test-v1",
        tools={read_tool.name: read_tool},
        resolve=lambda _: None,
    )
    return bench, calls


def test_unassigned_tool_never_runs():
    from ledgerlens.multiagent.investigator import investigate_case

    bench, calls = _workbench()
    model = ScriptedChatModel(script=[tool_call_message("get_ledger_record", {"id": "TX-2048"}), "Stop."])
    result = investigate_case(bench, model=model, allowed_tools=[])
    assert result.requires_human_review
    assert "TOOL_OUTSIDE_SCOPE" in " ".join(result.missing_information)
    assert not calls
    assert not result.tool_trace


def test_batch_tool_calls_cannot_exceed_budget():
    from ledgerlens.multiagent.investigator import investigate_case

    bench, calls = _workbench()
    batch = AIMessage(
        content="",
        tool_calls=[
            call
            for record in ("TX-2048", "TX-2049", "TX-2050")
            for call in tool_call_message("get_ledger_record", {"id": record}).tool_calls
        ],
    )
    model = ScriptedChatModel(script=[batch, "Stop."])
    result = investigate_case(bench, model=model, max_calls=2)
    assert calls == ["TX-2048", "TX-2049"]
    assert len(result.tool_trace) == result.usage["tool_calls"] == 2
    assert "TOOL_BUDGET_EXHAUSTED" in " ".join(result.missing_information)
    assert result.requires_human_review


def test_tool_binding_failure_returns_partial():
    from ledgerlens.multiagent.investigator import investigate_case

    class NoToolBinding(ScriptedChatModel):
        def bind_tools(self, tools, **kwargs):
            raise NotImplementedError("This model cannot bind tools")

    bench, calls = _workbench()
    result = investigate_case(bench, model=NoToolBinding(script=[]))
    assert result.requires_human_review
    assert "MODEL_BIND_FAILED" in result.missing_information
    assert not calls
