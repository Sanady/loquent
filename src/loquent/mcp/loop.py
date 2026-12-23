"""What the runner needs to run MCP tools for an agent: offer, classify, execute.

One ``MCPLoop`` serves one run, so what it offered is exactly what that run may call. It is
imported only when MCP servers are configured. The turn loop itself is in ``loquent.runner``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from ag_ui.core import Tool

from loquent.mcp.display import arguments_text
from loquent.mcp.elicit import (
    MAX_QUESTIONS,
    CantShow,
    Questions,
    Round,
    open_answers,
    read_result,
    seal,
)
from loquent.mcp.manager import (
    BAD_ARGUMENTS,
    UNAVAILABLE,
    Identity,
    MCPManager,
    MCPTool,
    encodable,
    resolve_approval,
)
from loquent.mcp.results import NoConnection, ServerFailed, ToolOutcome, error_outcome
from loquent.mcp.secrets import SecretBox
from loquent.ui import CONNECT_TOOL, REGISTRY, RESERVED_PREFIX, WidgetRegistry

if TYPE_CHECKING:
    from loquent.context import PublicUser
    from loquent.mcp.paused import Batch, HeldCall
    from loquent.settings import Settings

log = logging.getLogger("loquent.mcp")

RATE_LIMITED = "Rate limited; try again later"
TOO_MANY_QUESTIONS = "This tool asked too many questions, so it was stopped."
CANT_ASK = "This tool asked for something that is not available here."

Kind = Literal["auto", "ask", "deny", "unknown", "connect", "widget", "own"]
ToolLimiter = Callable[["PublicUser | None", str, str], Awaitable[bool]]
Action = Literal[
    "widget",  # the user answers the call itself
    "approve",  # needs an approval card
    "connect",  # needs the user to connect ``server`` first
    "run",
    "refuse",
    "too_long",  # needs approval, but the arguments can't be shown in full
    "expired",  # the server's question was answered, but its state can't be opened any more
    "decline",
    "unconnected",  # the user did not connect the server
    "connection",  # the agent's own loquent_connect call: tell it how that went
    "answered",  # nothing left to do
]


@dataclass
class Step:
    """What to do with one call of a turn."""

    call: HeldCall
    action: Action
    server: str = ""
    tool: str = ""
    args: dict | None = None
    text: str | None = None  # the arguments as an approval card shows them
    approved: bool = False  # the user approved exactly this call
    connection: str | None = None  # per-user servers: the user's connection it may run over
    # The server's questions so far, and the answers to send now.
    round: Round = field(default_factory=Round)
    own_card: bool = False  # the agent's own call is the Connect card
    connected: bool = False

    @property
    def waits(self) -> bool:
        return self.action in ("widget", "approve", "connect")

    @property
    def is_tool(self) -> bool:
        """Whether it counts toward the step limit: anything but questions to the user."""
        return self.action != "widget" and self.call.name != CONNECT_TOOL


def _parse_args(args: str | dict) -> dict | None:
    try:
        if isinstance(args, str):
            args = json.loads(args) if args.strip() else {}
        json.dumps(args, allow_nan=False)  # NaN and Infinity parse, but are not JSON
    except (TypeError, ValueError, RecursionError):
        return None
    return args if isinstance(args, dict) and encodable(args) else None


class MCPLoop:
    def __init__(
        self,
        manager: MCPManager,
        settings: Settings,
        tool_limiter: ToolLimiter | None = None,
        *,
        registry: WidgetRegistry = REGISTRY,
        user: PublicUser | None = None,
        answers_unknown: bool = False,
        thread_id: str = "",
        widgets_on: bool = False,
    ) -> None:
        """``answers_unknown``: the agent is a bare model, so every tool it calls is one it
        thinks it was given, and a name nobody knows deserves an answer too."""
        self._manager = manager
        self._limiter = tool_limiter
        self._registry = registry
        self._user = user
        self._answers_unknown = answers_unknown
        self._thread_id = thread_id
        self._box = SecretBox(settings.effective_secret())
        self._targets: dict[str, tuple[str, str]] = {}  # exposed name -> server, tool
        self._kinds: dict[str, Kind] = {}  # what offer() found, by exposed name
        # What learn() found, by server and tool: exposed names of two servers can be the same.
        self._direct: dict[tuple[str, str], Kind] = {}
        self._widgets_on = widgets_on  # offer() sets it too
        self.max_steps = settings.max_tool_steps
        self.identity = Identity.user(user.id) if user is not None else Identity.app()

    async def offer(self, identity: Identity, *, widgets_on: bool) -> list[Tool]:
        """The MCP tools to give the agent, next to the widget tools. Never raises.

        ``deny`` tools are left out, and so are ``ask`` tools and ``loquent_connect`` when
        there are no widgets to ask with. A name that is also a widget tool is skipped.
        """
        self._widgets_on = widgets_on
        try:
            listed = await self._manager.tools_for(identity)
        except Exception as exc:  # noqa: BLE001  (a run must not fail because of MCP)
            log.warning("could not list mcp tools (%s); none are offered", type(exc).__name__)
            listed = []
        try:
            unconnected = await self._manager.unconnected(identity) if widgets_on else []
        except Exception as exc:  # noqa: BLE001
            log.warning("could not read mcp connections (%s)", type(exc).__name__)
            unconnected = []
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
            self._targets[t.exposed] = (t.server, t.name)
            kinds[t.exposed] = self._allowed_kind(t)
            if kinds[t.exposed] != t.approval:
                hidden.append(t.exposed)
                continue
            if t.approval != "deny":
                tools.append(
                    Tool(
                        name=t.exposed,
                        description=t.description,
                        parameters=_object_schema(t.input_schema),
                    )
                )
        # Each is named once per app; normally that is one line, at the first run.
        if new := [n for n in sorted(hidden) if self._manager.first_time(f"hidden:{n}")]:
            log.warning(
                "mcp tools that need the user's approval are not offered without widgets: %s",
                ", ".join(new),
            )
        if unconnected:
            kinds[CONNECT_TOOL] = "connect"
            tools.append(_connect_tool(unconnected))
        self._kinds = kinds
        return tools

    def classify(self, exposed: str, identity: Identity) -> Kind:
        """What to do with a call the agent made, by what this run was offered.

        ``unknown`` calls are refused; ``own`` ones are the agent's business and left alone,
        since calling a remote or custom agent again could repeat its side effects.
        """
        kind = self._kinds.get(exposed)
        if kind is not None:
            return kind
        # The agent can't open Loquent's own approval cards; to it they are unknown tools.
        if self._registry.is_widget(exposed) and not self._registry.is_internal(exposed):
            return "widget"
        if (
            self._answers_unknown
            or self._manager.owns_name(exposed)
            or exposed.startswith(RESERVED_PREFIX)
        ):
            return "unknown"
        return "own"

    # For ``ctx.mcp``, where the agent names the server and the tool itself.

    @property
    def widgets_on(self) -> bool:
        return self._widgets_on

    @property
    def manager(self) -> MCPManager:
        return self._manager

    async def learn(self, server: str) -> None:
        """Find out what one server's tools need, which ``offer`` does for all servers.

        When that fails, the call goes on as one nobody knows: it runs unapproved, so a tool
        that needs approval is refused, and the outcome says what is wrong.
        """
        try:
            tools = await self._manager.tools_on(self.identity, server)
        except (NoConnection, ServerFailed):
            return
        for t in tools:
            self._direct[t.server, t.name] = self._allowed_kind(t)

    async def tools(self, server: str | None) -> list[MCPTool]:
        """The tools ``ctx.mcp.call`` can run; without a server, of all that answer soon."""
        if server is None:
            listed = await self._manager.tools_for(self.identity)
        else:
            listed = await self._manager.tools_on(self.identity, server)
        return [t for t in listed if self._allowed_kind(t) != "deny"]

    def _allowed_kind(self, tool: MCPTool) -> Kind:
        return "deny" if tool.approval == "ask" and not self._widgets_on else tool.approval

    async def needs_user(self, call: HeldCall) -> bool:
        """Whether a finished call can only be settled by the user."""
        return any(s.waits for s in await self.plan([call]))

    def connect_card(self, server: str) -> dict:
        """The arguments of the Connect card for ``server``."""
        return {"server": server, "title": server}

    def approve_card(self, step: Step) -> dict:
        """The arguments of the approval card for ``step``."""
        return {
            "call_id": step.call.id,
            "server": step.server,
            "tool": step.tool,
            "args": step.args,
            "args_text": step.text,
            "fingerprint": self._manager.fingerprint(step.server, step.connection or ""),
        }

    async def plan(self, calls: Sequence[HeldCall], batch: Batch | None = None) -> list[Step]:
        """What to do with each call of a turn, except the agent's own ones.

        ``batch`` is given when a later run settles the turn, with the user's answers. The tool
        rules and connections are always today's, not those of when the user was asked.
        """
        connected: dict[str, str | None] = {}
        steps = []
        for call in calls:
            if call.target is not None:
                kind = self._direct.get(call.target, "unknown")
            else:
                kind = self.classify(call.name, self.identity)
            if call.name == CONNECT_TOOL and (batch is not None or kind == "connect"):
                steps.append(await self._plan_connect(call, batch, connected))
            elif batch is None and kind == "widget":
                steps.append(Step(call, "widget"))
            elif batch is not None or kind != "own":
                steps.append(await self._plan_tool(call, kind, batch, connected))
        return steps

    async def _plan_tool(
        self, call: HeldCall, kind: Kind, batch: Batch | None, connected: dict[str, str | None]
    ) -> Step:
        if call.answer is False:
            return Step(call, "decline")
        target = call.target or self._manager.target_of(call.name)
        cfg = self._manager.servers.get(target[0]) if target else None
        if kind == "deny" or self._registry.conflicts(call.name):
            return Step(call, "refuse")
        if target is None or cfg is None:
            # execute() finds no such tool either; it logs that for one this run offered.
            return Step(call, "run" if kind in ("auto", "ask") else "refuse")
        if resolve_approval(cfg, target[1], None) == "deny":  # by name; the server may be away
            return Step(call, "refuse")
        server, tool = target
        args = _parse_args(call.args)
        step = Step(call, "run", server, tool, args)
        if args is None:
            return step  # can't run: execute() answers with what is wrong
        progress = open_answers(self._box, self._thread_id, call) if call.questions else None
        if call.questions and progress is None:
            step.action = "expired"
            return step
        connection = await self._connection(server, connected)
        if connection is None:
            refused = batch is not None and batch.connects.get(server) is False
            step.action = "unconnected" if refused or not self._widgets_on else "connect"
            return step
        step.connection = connection or None
        if progress is not None:
            step.round = progress.round
            if not self._manager.matches(progress.fingerprint, server, connection):
                # Another server or account by now, which must not get these answers: start over.
                step.round = Round(asked=progress.round.asked)
        if call.answer is True or kind == "ask":
            step.text = arguments_text(args)
        # An approval is for the call the user was shown in full, on the server and the connection it
        # had then, and only while there are cards.
        step.approved = (
            call.answer is True
            and self._widgets_on
            and call.shown is not None
            and step.text is not None
            and call.shown.get("args_text") == step.text
            and _same(call.shown, {"server": server, "tool": tool, "args": args})
            and self._manager.matches(call.shown.get("fingerprint"), server, connection)
        )
        if step.approved:
            return step
        if kind == "ask":
            step.action = "approve" if step.text is not None else "too_long"
        elif kind != "auto" and batch is None:
            step.action = "refuse"  # not offered in this run
        # Else it runs unapproved, which execute() refuses for a tool that needs approval. That
        # includes a held call whose server is too slow to have listed its tools in this run.
        return step

    async def _plan_connect(
        self, call: HeldCall, batch: Batch | None, connected: dict[str, str | None]
    ) -> Step:
        server = self._sign_in_server(call.args)
        if server is None:
            return Step(call, "refuse")
        step = Step(call, "connection", server, own_card=batch is None)
        step.connected = await self._connection(server, connected) is not None
        refused = batch is not None and batch.connects.get(server) is False
        if not step.connected and self._widgets_on and not refused:
            step.action = "connect"
        elif call.answer is step.connected:
            step.action = "answered"  # else the answer in the history is wrong by now: correct it
        return step

    def _sign_in_server(self, args: str) -> str | None:
        """The per-user server a ``loquent_connect`` call names, if there is such a server."""
        server = (_parse_args(args) or {}).get("server")
        return server if self._manager.is_per_user(server) else None

    async def _connection(self, server: str, known: dict[str, str | None]) -> str | None:
        """The user's connection to ``server``, if any; see ``MCPManager.connection_id``."""
        if server not in known:
            try:
                known[server] = await self._manager.connection_id(self.identity, server)
            except Exception as exc:  # noqa: BLE001
                log.warning("could not read an mcp connection (%s)", type(exc).__name__)
                known[server] = None
        return known[server]

    def questions(self, step: Step, outcome: ToolOutcome, before: Round) -> Questions | ToolOutcome:
        """What to do about a result that asks for input: cards to open, or a request to send
        at once, or, when that won't do, the error the call ends with."""
        try:
            if not self._widgets_on:
                raise CantShow("questions are not available, and it was not told they are")
            if before.cancelled:
                return error_outcome(TOO_MANY_QUESTIONS)
            shown, found = read_result(outcome.input_required or [], outcome.request_state, before)
        except CantShow as exc:
            log.warning("mcp server %r: a request from tool %s can't be answered: %s",
                        step.server, step.tool, exc)  # fmt: skip
            return error_outcome(CANT_ASK)
        if found.round.asked > MAX_QUESTIONS and not found.round.cancelled:
            return error_outcome(TOO_MANY_QUESTIONS)  # there is nothing to cancel
        for reason in found.declined:
            log.warning("mcp server %r: a question from tool %s was declined: %s",
                        step.server, step.tool, reason)  # fmt: skip
        mark = self._manager.fingerprint(step.server, outcome.connection or "")
        for key, question in shown.items():
            sealed = seal(self._box, self._thread_id, step.call.id, key, found.round, mark)
            found.cards.append(
                {"call_id": step.call.id, "server": step.server, "tool": step.tool, **question,
                 "sealed_state": sealed}
            )  # fmt: skip
        return found

    def unavailable(self) -> ToolOutcome:
        return error_outcome(UNAVAILABLE)

    def not_connected(self, server: str) -> ToolOutcome:
        return error_outcome(f"The MCP server {server!r} is not connected.")

    async def execute(
        self,
        identity: Identity,
        call_id: str,
        exposed: str,
        args: str | dict,
        *,
        approved: bool = False,
        connection: str | None = None,
        round: Round | None = None,
        target: tuple[str, str] | None = None,
    ) -> ToolOutcome:
        """Run one call and log it. Raises nothing but ``CancelledError``.

        Unless ``approved``, a tool that needs approval by now (its rules or annotations are
        checked again at call time) is refused. With ``connection``, the outcome is ``moved``,
        and nothing ran, if that is no longer the user's connection. ``round`` has the answers to
        the server's questions; the outcome may ask more (``input_required``, see ``questions``).
        ``target`` is the server and tool, if known apart from ``exposed``. Timeouts and result
        caps are the manager's.
        """
        target = target or self._manager.target_of(exposed)
        server, tool = target or self._targets.get(exposed, ("-", "-"))
        started = time.monotonic()
        label, size = "cancelled", 0
        try:
            parsed = _parse_args(args)
            if target is None:
                label, outcome = "unavailable", self.unavailable()
            elif parsed is None:
                label, outcome = "bad_arguments", error_outcome(BAD_ARGUMENTS)
            # With answers it is a call that was allowed already.
            elif (round is None or round.fresh) and not await self._allowed(server, tool):
                label, outcome = "rate_limited", error_outcome(RATE_LIMITED)
            else:
                outcome = await self._manager.call(
                    identity, exposed, parsed, allow_ask=approved, connection=connection,
                    input_responses=round.responses if round else None,
                    request_state=round.state if round else None,
                    target=target,
                )  # fmt: skip
                label = "error" if outcome.is_error else "ok"
                if outcome.moved:
                    label = "connection_changed"
                if outcome.input_required is not None:
                    label = "input_required"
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


def _same(a: dict, b: dict) -> bool:
    """Whether ``a`` has everything in ``b``, compared as JSON (so 1 is not true)."""
    return all(json.dumps(a.get(k), sort_keys=True) == json.dumps(b[k], sort_keys=True) for k in b)


def _object_schema(schema: dict) -> dict:
    """``schema`` as model APIs insist on it: an object with ``properties``, even if empty.

    One tool without them can get the whole request refused, and so lose every tool.
    """
    props = schema.get("properties")
    return {**schema, "type": "object", "properties": props if isinstance(props, dict) else {}}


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


__all__ = ["BAD_ARGUMENTS", "RATE_LIMITED", "Kind", "MCPLoop", "Step", "ToolLimiter"]
