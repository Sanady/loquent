"""Agent for the plugin e2e tests (plugins.spec.ts), served with --plugins-dir e2e/fixtures/plugins.

- text containing "order": asks the order_card plugin widget (order-card.js)
- an order_card answer: replies "Order approved." or "Order rejected."
- any other text: replies "Hello from Loquent"
"""

from loquent import ui
from loquent.ui import PluginWidget


def _last_user_text(messages) -> str:
    for m in reversed(messages):
        if m.role != "user":
            continue
        if isinstance(m.content, str):
            return m.content
        return " ".join(getattr(p, "text", "") for p in m.content or [])
    return ""


async def agent(messages, ctx):
    answer = ctx.answer
    if answer is not None and answer.tool == "order_card":
        decision = (answer.value or {}).get("values", {}).get("decision")
        yield "Order approved." if decision == "approve" else "Order rejected."
        return
    if "order" in _last_user_text(messages).lower():
        yield "Here is the order."
        # A plugin widget ends the run like a built-in one; the answer arrives in ctx.answer.
        yield ui.ask(PluginWidget("order_card", "2 x Widget, $18.00", key="ord-1"))
        return
    yield "Hello from Loquent"
