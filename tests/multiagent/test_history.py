"""Check that the prompt stays bounded without splitting a tool exchange."""

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ledgerlens.offline import tool_call_message


def test_prompt_window_preserves_tool_pairs():
    from ledgerlens.multiagent.history import project_history

    full_history = []
    for turn in range(100):
        full_history.append(HumanMessage(content="Old request " + "q" * 80))
        for call in range(9):
            call_id = f"{turn}-{call}"
            full_history.append(tool_call_message("get_ledger_record", {"id": "TX-2048"}, call_id=call_id))
            full_history.append(ToolMessage(content="x" * 80, tool_call_id=call_id))
        full_history.append(AIMessage(content="Old response"))
    original = full_history.copy()
    latest = HumanMessage(content="Current question")
    action = tool_call_message("get_ledger_record", {"id": "TX-2048"}, call_id="current")
    response = ToolMessage(content="Current evidence", tool_call_id="current")
    messages = [*full_history, latest, action, response]

    projected = project_history(messages, max_chars=1100)

    assert full_history == original
    assert projected[-3:] == [latest, action, response]
    assert len(projected) < len(messages)
    assert sum(len(json.dumps(m.content)) for m in projected) <= 1100
    calls = [call["id"] for m in projected if isinstance(m, AIMessage) for call in m.tool_calls]
    receipts = [m.tool_call_id for m in projected if isinstance(m, ToolMessage)]
    assert calls == receipts == ["current"]
