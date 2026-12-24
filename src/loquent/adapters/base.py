"""The Adapter protocol every backend implements."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol

from ag_ui.core import BaseEvent, RunAgentInput

from loquent.context import RunContext


class AgentError(Exception):
    """An error whose message is safe to show to end users."""


class Adapter(Protocol):
    """Adapters yield content events only; the runner emits RUN_STARTED/FINISHED/ERROR.

    With MCP servers configured, ``run`` may be called several times in one run: once more
    after each turn whose tool calls Loquent answered, with the results in the messages. An
    adapter that ignores ``input.tools`` opts out with ``receives_tools = False``, and has
    ``ctx.mcp`` to call them itself. One that
    talks to a bare model sets ``answers_unknown_calls = True``: calls to tools nobody has are
    then refused and the model continues, instead of being left as the agent's own.
    """

    supports_widgets: bool
    supports_attachments: bool

    def run(self, input: RunAgentInput, ctx: RunContext) -> AsyncIterator[BaseEvent]: ...
