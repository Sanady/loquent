"""Agent for the Playwright smoke tests (and the wheel check).

- any text: streams "Hello ", "from ", "Loquent"
- text containing "refund": asks a Confirm widget; an approved answer replies "Refunded."
- text containing "slow": streams 20 chunks 100 ms apart, then "Slow reply complete."
- text containing "regen": replies "Reply #N", N counting every such run (regenerate included)
- text containing "formula": a markdown reply with inline and display math and a code block
"""

import asyncio

from loquent import ui
from loquent.ui import Confirm

_regen_runs = 0

FORMULA = """Euler: $e^{i\\pi} + 1 = 0$, and the area of a circle is

$$
A = \\pi r^2
$$

```python
def area(r):
    return 3.14159 * r ** 2
```
"""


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
    if answer is not None and answer.key == "refund":
        yield "Refunded." if answer.value == {"confirmed": True} else "Refund cancelled."
        return
    text = _last_user_text(messages).lower()
    if "refund" in text:
        yield ui.ask(Confirm("Refund $42?", key="refund"))
        return
    if "regen" in text:
        global _regen_runs
        _regen_runs += 1
        yield f"Reply #{_regen_runs}"
        return
    if "formula" in text:
        yield FORMULA
        return
    if "slow" in text:
        for i in range(1, 21):
            await asyncio.sleep(0.1)
            yield f"part{i} "
        yield "Slow reply complete."
        return
    for chunk in ("Hello ", "from ", "Loquent"):
        yield chunk
