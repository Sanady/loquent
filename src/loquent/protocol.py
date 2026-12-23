"""AG-UI protocol helpers. Events travel as camelCase dicts (the wire form)."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable, Iterable
from typing import Any

from ag_ui.core import (
    AssistantMessage,
    BaseEvent,
    DeveloperMessage,
    Event,
    FunctionCall,
    Message,
    SystemMessage,
    ToolCall,
    ToolCallStartEvent,
    ToolMessage,
    UserMessage,
)
from pydantic import TypeAdapter

from loquent.ui import APPROVE_TOOL, CONNECT_TOOL, ELICIT_TOOL

_EVENT_ADAPTER: TypeAdapter[Any] = TypeAdapter(Event)

_TEXT_ROLES = {
    "user": UserMessage,
    "assistant": AssistantMessage,
    "system": SystemMessage,
    "developer": DeveloperMessage,
}


# Cards Loquent itself opens around an MCP call. The agent never made these calls, so its
# history leaves them and their answers out. When the agent does call one (``loquent_connect``,
# or a name a model made up), the runner marks that call, and it stays visible to the agent.
_HIDDEN_CALLS = frozenset({APPROVE_TOOL, CONNECT_TOOL, ELICIT_TOOL})
_AGENT_MADE = "agentMade"


def mark_agent_call(event: ToolCallStartEvent) -> ToolCallStartEvent:
    """Note on the start of a call with a hidden name that the agent made it."""
    if event.tool_call_name not in _HIDDEN_CALLS:
        return event
    return event.model_copy(update={"metadata": {**(event.metadata or {}), _AGENT_MADE: True}})


def is_agent_made(start: dict) -> bool:
    """Whether a call was made by the agent, not opened by Loquent as a card."""
    made = (start.get("metadata") or {}).get(_AGENT_MADE) is True
    return made or start["toolCallName"] not in _HIDDEN_CALLS


# ``ctx.mcp`` calls have ids an agent could guess (``loquent.mcp.ctx``), and what the log says about
# them is trusted. So the runner marks the events it makes for them, and takes the mark, and ids of
# this form, off everything an agent yields.
CALL_PREFIX = "mcp_"
_CALL_ID = re.compile(rf"{CALL_PREFIX}[0-9a-f]{{24}}")
_RECORDED = "loquentRecorded"


def is_reserved_id(call_id: Any) -> bool:
    return isinstance(call_id, str) and _CALL_ID.fullmatch(call_id) is not None


def mark_recorded(event: dict, recorded: bool) -> None:
    """Put the runner's mark on a wire event, or make sure that there is none."""
    metadata = event.get("metadata")
    if recorded:
        event["metadata"] = {**(metadata or {}), _RECORDED: True}
    elif isinstance(metadata, dict) and _RECORDED in metadata:
        event["metadata"] = {k: v for k, v in metadata.items() if k != _RECORDED}
        if not event["metadata"]:
            del event["metadata"]


def is_recorded(event: dict) -> bool:
    """Whether the runner made this event of a ``ctx.mcp`` call itself."""
    metadata = event.get("metadata")
    return isinstance(metadata, dict) and metadata.get(_RECORDED) is True


def unreserved_id(thread_id: str, call_id: str) -> str:
    """The id an agent's call gets instead of a reserved one: the same in every run."""
    return hashlib.sha256(f"{thread_id}|{call_id}".encode()).hexdigest()[:32]


def new_id() -> str:
    return uuid.uuid4().hex


def parse_event(data: dict) -> BaseEvent:
    return _EVENT_ADAPTER.validate_python(data)


def event_to_dict(e: BaseEvent) -> dict:
    return e.model_dump(by_alias=True, exclude_none=True, mode="json")


def encode_sse(seq: int, event: BaseEvent | dict) -> str:
    data = event if isinstance(event, dict) else event_to_dict(event)
    return f"id: {seq}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def _group_turns(slots: list[dict], fill: Callable[[str], str] | None = None) -> list[dict]:
    """Put a turn's calls in one assistant message, directly followed by all their results.

    Calls without a parent message, text after a call, and results that arrive once the turn
    is over would otherwise be spread out in a way model APIs refuse. A later result for the
    same call replaces the earlier one, and ``fill`` gives the text for a call without any.
    """
    out: list[dict] = []
    results: dict[int, dict[str, dict]] = {}  # position in ``out`` -> its calls' results, by id
    owner: dict[str, int] = {}  # call id -> position in ``out``
    current: dict | None = None  # the message with calls that is still being added to
    for slot in slots:
        if slot["role"] == "tool":
            current = None
            at = owner.get(slot["tool_call_id"])
            if at is None:
                out.append(slot)
            else:
                results.setdefault(at, {})[slot["tool_call_id"]] = slot
            continue
        if slot["role"] != "assistant":
            current = None
            out.append(slot)
            continue
        if current is None:
            slot = dict(slot, tool_calls=list(slot["tool_calls"]))
            out.append(slot)
        else:
            current["tool_calls"] += slot["tool_calls"]
            texts = [t for t in (current["content"], slot["content"]) if t]
            current["content"] = "\n\n".join(texts) or None
        for call in slot["tool_calls"]:
            owner[call.id] = len(out) - 1
        if current is None and slot["tool_calls"]:
            current = slot
    if fill is not None:
        for call_id, at in owner.items():
            results.setdefault(at, {}).setdefault(
                call_id,
                {"role": "tool", "id": f"none-{call_id}", "content": fill(call_id),
                 "tool_call_id": call_id},
            )  # fmt: skip
    return [s for i, slot in enumerate(out) for s in (slot, *results.get(i, {}).values())]


def events_to_messages(
    events: Iterable[dict],
    *,
    group_turns: bool = False,
    fill: Callable[[str], str] | None = None,
) -> list[Message]:
    """Rebuild chat messages from a stored event log, in order of first appearance.

    ``group_turns`` (used with MCP servers) keeps each turn's tool calls and results together
    and, with ``fill``, gives every call a result; see ``_group_turns``.
    """
    slots: list[dict] = []  # ordered message builders
    texts: dict[str, dict] = {}  # message id -> slot (text or assistant-for-tool-calls)
    calls: dict[str, dict] = {}  # tool call id -> in-flight call
    hidden: set[str] = set()  # ids of calls the agent must not see

    def assistant_slot(message_id: str) -> dict:
        slot = texts.get(message_id)
        if slot is None:
            slot = {"role": "assistant", "id": message_id, "content": None, "tool_calls": []}
            texts[message_id] = slot
            slots.append(slot)
        return slot

    for ev in events:
        t = ev.get("type")
        if t == "TEXT_MESSAGE_START":
            slot = {
                "role": ev.get("role") or "assistant",
                "id": ev["messageId"],
                "content": "",
                "tool_calls": [],
            }
            texts[ev["messageId"]] = slot
            slots.append(slot)
        elif t == "TEXT_MESSAGE_CONTENT":
            slot = texts.get(ev["messageId"])
            if slot is not None:
                slot["content"] = (slot["content"] or "") + ev["delta"]
        elif t == "TOOL_CALL_START" and not is_agent_made(ev):
            hidden.add(ev["toolCallId"])
        elif ev.get("toolCallId") in hidden:
            continue
        elif t == "TOOL_CALL_START":
            calls[ev["toolCallId"]] = {
                "id": ev["toolCallId"],
                "name": ev["toolCallName"],
                "args": "",
                "ended": False,
                "parent": ev.get("parentMessageId"),
            }
        elif t == "TOOL_CALL_ARGS":
            call = calls.get(ev["toolCallId"])
            if call is not None:
                call["args"] += ev["delta"]
        elif t == "TOOL_CALL_END":
            call = calls.get(ev["toolCallId"])
            if call is not None and not call["ended"]:
                call["ended"] = True
                parent = call["parent"] or f"asst-{call['id']}"
                assistant_slot(parent)["tool_calls"].append(
                    ToolCall(
                        id=call["id"],
                        function=FunctionCall(name=call["name"], arguments=call["args"]),
                    )
                )
        elif t == "TOOL_CALL_RESULT":
            slots.append(
                {
                    "role": "tool",
                    "id": ev["messageId"],
                    "content": ev["content"],
                    "tool_call_id": ev["toolCallId"],
                }
            )

    out: list[Message] = []
    for s in _group_turns(slots, fill) if group_turns else slots:
        if s["role"] == "tool":
            out.append(
                ToolMessage(id=s["id"], content=s["content"], tool_call_id=s["tool_call_id"])
            )
        elif s["role"] == "assistant":
            out.append(
                AssistantMessage(
                    id=s["id"], content=s["content"], tool_calls=s["tool_calls"] or None
                )
            )
        else:
            out.append(_TEXT_ROLES[s["role"]](id=s["id"], content=s["content"]))
    return out
