"""Project complete conversation turns into the investigator's prompt window."""

from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage, messages_to_dict

DEFAULT_HISTORY_CHARS = 24_000


def private_exchange(messages: Sequence[BaseMessage]) -> list[dict]:
    """Keep the customer request and tool exchanges, excluding provider metadata and model deliberation."""
    records = []
    for message in messages:
        if isinstance(message, HumanMessage):
            records.append(HumanMessage(content=message.content))
        elif isinstance(message, AIMessage) and message.tool_calls:
            records.append(AIMessage(content="", tool_calls=message.tool_calls))
        elif isinstance(message, ToolMessage):
            records.append(ToolMessage(content=message.content, name=message.name, tool_call_id=message.tool_call_id))
    return messages_to_dict(records)


def _size(message: BaseMessage) -> int:
    return len(message.model_dump_json(exclude_none=True))


def _complete_groups(messages: Sequence[BaseMessage]) -> list[list[BaseMessage]]:
    groups: list[list[BaseMessage]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        index += 1
        if isinstance(message, AIMessage):
            if not message.tool_calls:
                groups.append([message])
                continue
            pending = {call["id"] for call in message.tool_calls}
            pair: list[BaseMessage] = [message]
            while index < len(messages) and isinstance(result := messages[index], ToolMessage):
                if result.tool_call_id in pending:
                    pending.remove(result.tool_call_id)
                    pair.append(result)
                index += 1
            if not pending:
                groups.append(pair)
    return groups


def project_history(messages: Sequence[BaseMessage], *, max_chars: int = DEFAULT_HISTORY_CHARS) -> list[BaseMessage]:
    """Keep the latest question first and retain tool calls only with all their replies.

    The question is the minimum window when it alone exceeds the limit. Older
    turns enter as a contiguous suffix, with their own questions and replies.
    """
    turns: list[list[BaseMessage]] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            turns.append([message])
        elif turns and isinstance(message, (AIMessage, ToolMessage)):
            turns[-1].append(message)
    if not turns:
        return []

    question, *active = turns[-1]
    remaining = max_chars - _size(question)
    active_groups: list[list[BaseMessage]] = []
    for group in reversed(_complete_groups(active)):
        cost = sum(map(_size, group))
        if cost > remaining:
            break
        active_groups.append(group)
        remaining -= cost

    previous_turns: list[list[BaseMessage]] = []
    for first, *rest in reversed(turns[:-1]):
        turn = [first, *(m for group in _complete_groups(rest) for m in group)]
        cost = sum(map(_size, turn))
        if cost > remaining:
            break
        previous_turns.append(turn)
        remaining -= cost

    return [
        *(m for turn in reversed(previous_turns) for m in turn),
        question,
        *(m for group in reversed(active_groups) for m in group),
    ]
