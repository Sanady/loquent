"""Agent for the plugin e2e tests (plugins.spec.ts), served with --plugins-dir e2e/fixtures/plugins.

- text containing "order": asks the order_card plugin widget (order-card.js)
- an order_card answer: replies "Order approved." or "Order rejected."
- any other text: replies "Hello from Loquent"
"""

import json
import uuid

from ag_ui.core import ToolCallArgsEvent, ToolCallEndEvent, ToolCallStartEvent


def _last_user_text(messages) -> str:
    for m in reversed(messages):
        if m.role != "user":
            continue
        if isinstance(m.content, str):
            return m.content
        return " ".join(getattr(p, "text", "") for p in m.content or [])
    return ""


def _order_card(message: str, key: str):
    # A plugin widget tool is called like any tool: the run stops at its TOOL_CALL_END.
    call_id = uuid.uuid4().hex
    yield ToolCallStartEvent(tool_call_id=call_id, tool_call_name="order_card")
    yield ToolCallArgsEvent(
        tool_call_id=call_id, delta=json.dumps({"message": message, "key": key})
    )
    yield ToolCallEndEvent(tool_call_id=call_id)


async def agent(messages, ctx):
    answer = ctx.answer
    if answer is not None and answer.tool == "order_card":
        decision = (answer.value or {}).get("values", {}).get("decision")
        yield "Order approved." if decision == "approve" else "Order rejected."
        return
    if "order" in _last_user_text(messages).lower():
        yield "Here is the order."
        for event in _order_card("2 x Widget, $18.00", "ord-1"):
            yield event
        return
    yield "Hello from Loquent"
