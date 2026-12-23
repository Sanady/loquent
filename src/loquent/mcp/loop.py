"""What the runner needs to run MCP tools for an agent: offer, classify, execute.

One ``MCPLoop`` serves one run, so what it offered is exactly what that run may call. It is
imported only when MCP servers are configured. The turn loop itself is in ``loquent.runner``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal

from ag_ui.core import Tool

from loquent.mcp.manager import UNAVAILABLE, Identity, MCPManager
from loquent.mcp.results import ToolOutcome, error_outcome
from loquent.ui import CONNECT_TOOL, REGISTRY, WidgetRegistry

if TYPE_CHECKING:
    from loquent.context import PublicUser
    from loquent.settings import Settings

log = logging.getLogger("loquent.mcp")

RATE_LIMITED = "Rate limited; try again later"
BAD_ARGUMENTS = "The tool arguments were not a valid JSON object."

Kind = Literal["auto", "ask", "deny", "unknown", "connect", "widget"]
ToolLimiter = Callable[["PublicUser | None", str, str], Awaitable[bool]]


def _parse_args(args: str | dict) -> dict | None:
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except (ValueError, RecursionError):
            return None
    return args if isinstance(args, dict) else None


class MCPLoop:
    def __init__(
        self,
        manager: MCPManager,
        settings: Settings,
        tool_limiter: ToolLimiter | None = None,
        *,
        registry: WidgetRegistry = REGISTRY,
        user: PublicUser | None = None,
    ) -> None:
        self._manager = manager
        self._limiter = tool_limiter
        self._registry = registry
        self._user = user
        self._kinds: dict[str, Kind] = {}  # what offer() found, by exposed name
        self.max_steps = settings.max_tool_steps
        self.identity = Identity.user(user.id) if user is not None else Identity.app()

    async def offer(self, identity: Identity, *, widgets_on: bool) -> list[Tool]:
        """The MCP tools to give the agent, next to the widget tools. Never raises.

        ``deny`` tools are left out, and so are ``ask`` tools and ``loquent_connect`` when
        there are no widgets to ask with. A name that is also a widget tool is skipped.
        """
        try:
            listed = await self._manager.tools_for(identity)
            unconnected = await self._manager.unconnected(identity) if widgets_on else []
        except Exception as exc:  # noqa: BLE001  (a run must not fail because of MCP)
            log.warning("could not list mcp tools (%s); none are offered", type(exc).__name__)
            return []
        kinds: dict[str, Kind] = {}
        tools: list[Tool] = []
        hidden: list[str] = []
        for t in listed:
            if self._registry.conflicts(t.exposed):
                self._manager.warn_once(
                    f"widget:{t.exposed}",
                    f"mcp tool name {t.exposed!r} is also a widget tool's name; it is skipped",
                )
                continue
            if t.approval == "ask" and not widgets_on:
                hidden.append(t.exposed)
                kinds[t.exposed] = "deny"
                continue
            kinds[t.exposed] = t.approval
            if t.approval != "deny":
                tools.append(
                    Tool(
                        name=t.exposed,
                        description=t.description,
                        parameters=t.input_schema or {"type": "object", "properties": {}},
                    )
                )
        if hidden:
            names = ", ".join(sorted(hidden))
            self._manager.warn_once(
                f"hidden:{names}",
                f"mcp tools that need the user's approval are not offered without widgets: {names}",
            )
        if unconnected:
            kinds[CONNECT_TOOL] = "connect"
            tools.append(_connect_tool(unconnected))
        self._kinds = kinds
        return tools

    def classify(self, exposed: str, identity: Identity) -> Kind:
        """What to do with a call the agent made, by what this run was offered."""
        kind = self._kinds.get(exposed)
        if kind is not None:
            return kind
        # The agent can't open Loquent's own approval cards; to it they are unknown tools.
        if self._registry.is_widget(exposed) and not self._registry.is_internal(exposed):
            return "widget"
        return "unknown"

    def unavailable(self) -> ToolOutcome:
        return error_outcome(UNAVAILABLE)

    async def execute(
        self,
        identity: Identity,
        call_id: str,
        exposed: str,
        args: str | dict,
        *,
        approved: bool = False,
    ) -> ToolOutcome:
        """Run one call and log it. Raises nothing but ``CancelledError``.

        Unless ``approved``, a tool that needs approval by now (its rules or annotations are
        checked again at call time) is refused. Timeouts and result caps are the manager's.
        """
        target = self._manager.target_of(exposed)
        if target is None:
            return self.unavailable()
        server, tool = target
        started = time.monotonic()
        label, size = "cancelled", 0
        try:
            parsed = _parse_args(args)
            if parsed is None:
                label, outcome = "bad_arguments", error_outcome(BAD_ARGUMENTS)
            elif not await self._allowed(server, tool):
                label, outcome = "rate_limited", error_outcome(RATE_LIMITED)
            else:
                outcome = await self._manager.call(identity, exposed, parsed, allow_ask=approved)
                label = "error" if outcome.is_error else "ok"
                if outcome.input_required is not None:
                    # Task 7 (elicitation) turns this into a question to the user.
                    label, outcome = "input_required", self.unavailable()
            size = outcome.bytes
            return outcome
        finally:
            # The one line per call. Never the arguments or the result.
            log.info(
                "mcp call server=%s tool=%s user=%s duration_ms=%d outcome=%s result_bytes=%d",
                server,
                tool,
                identity.user_id or "-",
                (time.monotonic() - started) * 1000,
                label,
                size,
            )

    async def _allowed(self, server: str, tool: str) -> bool:
        if self._limiter is None:
            return True
        try:
            return bool(await self._limiter(self._user, server, tool))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("tool_limiter failed; the call is refused")
            return False


def _connect_tool(servers: list[str]) -> Tool:
    params: dict[str, Any] = {
        "type": "object",
        "properties": {"server": {"type": "string", "enum": list(servers)}},
        "required": ["server"],
    }
    return Tool(
        name=CONNECT_TOOL,
        description=(
            "Ask the user to connect their account for a service, which makes its tools "
            f"available. Not connected yet: {', '.join(servers)}."
        ),
        parameters=params,
    )


__all__ = ["BAD_ARGUMENTS", "RATE_LIMITED", "Kind", "MCPLoop", "ToolLimiter"]
