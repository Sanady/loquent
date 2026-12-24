"""``ctx.mcp``: MCP servers for agents written as Python functions.

A function runs again from the top after every answer the user gives. So each tool call has an id
made from what it is, and a completed one is remembered in the thread: calling it again returns
the stored result. The calls themselves are run by the runner, under the same rules as the calls
a model makes (``loquent.runner``, ``loquent.mcp.loop``); this module only hands them over.

It does not import the SDK, since the exceptions here are part of ``import loquent``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections import deque
from collections.abc import Awaitable, Coroutine
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from loquent.mcp.paused import HeldCall
from loquent.mcp.results import NoConnection, ToolOutcome, summarize
from loquent.protocol import CALL_PREFIX
from loquent.ui import APPROVE_TOOL, CONNECT_TOOL, WidgetRequest

if TYPE_CHECKING:
    from loquent.mcp.loop import MCPLoop, Step
    from loquent.mcp.manager import MCPTool
    from loquent.mcp.paused import ThreadLog

log = logging.getLogger("loquent.mcp")


class ApprovalRequired(Exception):
    """The user has to approve this call first.

    ``yield e.request`` shows the approval card and ends the reply; once the user has answered,
    the agent runs again and the same call goes through (or raises ``ToolDeclined``).
    """

    def __init__(self, server: str, tool: str, request: WidgetRequest) -> None:
        super().__init__(
            f"{server}: {tool} needs the user's approval; yield this exception's `request`, "
            "or call with approve=True"
        )
        self.server = server
        self.tool = tool
        self.request = request


class NotConnected(Exception):
    """The user has not connected their account for this server.

    ``yield e.connect()`` shows the Connect card. ``declined`` is true when the user has already
    answered one with "not now" since their last message.
    """

    def __init__(self, server: str, request: WidgetRequest, *, declined: bool = False) -> None:
        super().__init__(f"the user has not connected the MCP server {server!r}")
        self.server = server
        self.declined = declined
        self._request = request

    def connect(self) -> WidgetRequest:
        return self._request


class ToolDeclined(Exception):
    """The user declined to run this call."""

    def __init__(self, server: str, tool: str) -> None:
        super().__init__(f"the user declined to run {server}: {tool}")
        self.server = server
        self.tool = tool


class Paused(BaseException):
    """The run is ending with a card for the user; the agent runs again after the answer.

    Not an ``Exception``, so that ``except Exception`` in an agent does not catch it. The run ends
    whatever the agent does with it.
    """


@dataclass(eq=False)
class _Card:
    """The widget in a request of Loquent's own.

    Only its identity counts: ``MCPContext`` knows which call it made it for, and the card the
    user sees is made afresh from that call.
    """

    tool_name: str
    card: dict

    def args(self) -> dict[str, Any]:
        return self.card


@dataclass(eq=False)
class Ask:
    """Something an agent wants from the runner, which settles ``future``."""

    server: str
    call: HeldCall | None = None  # None: only the Connect card
    stored: bool = False  # an earlier run has put the call in the thread
    approve: bool = False  # open an approval card if one is needed
    show: bool = False  # the agent yielded the request for a card
    future: asyncio.Future[dict] = field(default_factory=asyncio.Future)


class MCPContext:
    """The MCP servers of the app, with the current user's accounts. Only for ``async`` agents.

    Calls run one at a time, in the order they are made, and never more than once per thread
    turn: see ``call``. Lists, resources and prompts are fetched again whenever the agent runs.
    """

    def __init__(self, loop: MCPLoop, thread: ThreadLog) -> None:
        self._loop = loop
        self._thread = thread
        self._running_in = asyncio.get_running_loop()
        self._counts: dict[str, int] = {}
        self._cards: list[tuple[_Card, Ask]] = []  # the requests given to the agent
        self._asks: deque[Ask] = deque()
        self._unsettled: set[asyncio.Future] = set()
        # Done when ``_take`` has something.
        self._wake: asyncio.Future[None] = self._running_in.create_future()
        self._over: type[BaseException] | None = None
        self._warned = False  # that arguments were ignored
        self._keys: dict[str, tuple[str, str]] = {}  # key -> the server and tool it names

    # -- for agents ---------------------------------------------------------------------

    def servers(self) -> list[str]:
        """The names of the configured servers."""
        return list(self._loop.manager.servers)

    def tools(self, server: str | None = None) -> Awaitable[list[MCPTool]]:
        """The tools the agent may call, each with its ``input_schema`` and ``approval``.

        For one server this waits for it, and raises ``NotConnected`` or ``RuntimeError`` when it
        can't be listed. For all of them, those that are not connected or slow are left out.
        """
        return self._fetch(server, lambda: self._loop.tools(server))

    def call(
        self,
        server: str,
        tool: str,
        args: dict | None = None,
        *,
        key: str | None = None,
        approve: bool = False,
    ) -> Awaitable[ToolOutcome]:
        """Run a tool and return its outcome: ``text`` and ``is_error``.

        The call shows as a tool row in the chat. When the agent runs again for the same user
        message, a call with the same server, tool and arguments returns the stored result.
        The same call made twice in one run is two calls.

        ``key`` names the call instead, for arguments that change between runs. A named call runs
        once, with the arguments it was first shown with: other arguments under the same key are
        ignored until the user's next message. A key belongs to one tool of one server; using it
        for another raises ``ValueError``. In a loop, give every item its own key, such as
        ``key=f"log-{id}"``: with one key for all, the calls are told apart by their order only,
        and if the list changes between runs, an item may be skipped.

        A tool that needs approval raises ``ApprovalRequired``; with ``approve=True`` the run
        pauses for the user's answer instead. Either way ``ToolDeclined`` follows a rejection. A
        question from the server always pauses the run. Failures don't raise: ``is_error`` is
        true. Raises ``NotConnected`` when the user has to connect the server first.
        """
        self._check_async()
        return self._call(server, tool, args, key, approve)

    def resources(self, server: str) -> Awaitable[list[dict]]:
        """The server's resources, as in the MCP spec: ``uri``, ``name``, ``mimeType``, ..."""
        return self._fetch(server, lambda: self._manager.resources(self._identity, server))

    def read(self, server: str, uri: str) -> Awaitable[ToolOutcome]:
        """Read a resource. Like a call's outcome, but not shown in the chat."""
        return self._fetch(server, lambda: self._manager.read(self._identity, server, uri))

    def prompts(self, server: str) -> Awaitable[list[dict]]:
        """The server's prompts, as in the MCP spec: ``name``, ``arguments``, ..."""
        return self._fetch(server, lambda: self._manager.prompts(self._identity, server))

    def prompt(self, server: str, name: str, args: dict | None = None) -> Awaitable[list[dict]]:
        """A prompt filled in, as messages: ``[{"role": "user", "content": "..."}]``."""
        args = dict(args or {})
        if not all(isinstance(v, str) for v in args.values()):
            raise TypeError("ctx.mcp.prompt: the arguments of a prompt must be strings")
        return self._fetch(server, lambda: self._manager.prompt(self._identity, server, name, args))

    # -- behind them --------------------------------------------------------------------

    @property
    def _manager(self) -> Any:
        return self._loop.manager

    @property
    def _identity(self) -> Any:
        return self._loop.identity

    def _check_async(self) -> None:
        """Raise at once in a sync agent, which would otherwise get a coroutine nobody runs."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not self._running_in:
            raise RuntimeError("ctx.mcp only works in async agents: declare yours with `async def`")

    def _check(self, server: str | None) -> None:
        if self._over is not None:
            raise self._over("ctx.mcp: this reply is over")
        if server is not None and server not in self._manager.servers:
            names = ", ".join(self.servers())
            raise ValueError(f"ctx.mcp: there is no server {server!r}; configured: {names}")

    def _fetch(self, server: str | None, get: Any) -> Awaitable[Any]:
        self._check_async()

        async def fetch() -> Any:
            self._check(server)
            try:
                return await self._while_live(get())
            except NoConnection:
                raise self._not_connected(Ask(str(server))) from None

        return fetch()

    async def _while_live(self, work: Coroutine[Any, Any, Any]) -> Any:
        """The result of ``work``, which is cancelled when the reply ends first."""
        over = self._promise()
        task = asyncio.create_task(work)
        try:
            await asyncio.wait({task, over}, return_when=asyncio.FIRST_COMPLETED)
            return over.result() if over.done() else task.result()
        finally:
            over.cancel()
            if not task.done():
                task.cancel()
                await asyncio.wait({task})
            if not task.cancelled():
                task.exception()  # seen: the reply may have ended first

    def _promise(self) -> asyncio.Future:
        """A future that ``_end`` settles if nothing else has by then."""
        future = self._running_in.create_future()
        self._unsettled.add(future)
        future.add_done_callback(self._unsettled.discard)
        return future

    async def _call(
        self, server: str, tool: str, args: dict | None, key: str | None, approve: bool
    ) -> ToolOutcome:
        self._check(server)
        if args is not None and not isinstance(args, dict):
            raise TypeError("ctx.mcp.call: args must be a dict")
        sent = json.dumps(args or {}, sort_keys=True, separators=(",", ":"), allow_nan=False)
        what = key if key is not None else f"{server}|{tool}|{sent}"
        # Counted before the first await, so that calls made together keep their order.
        n = self._counts.get(what, 0)
        self._counts[what] = n + 1
        name = f"{server}__{tool}"
        call = HeldCall(self._id(what, n), name, sent, ended=True, target=(server, tool))
        known = self._thread.call(call.id)
        if key is not None:
            first = self._keys.setdefault(key, (known and known.made_for) or (server, tool))
            if first != (server, tool):
                raise ValueError(
                    f"ctx.mcp.call: key {key!r} is for {first[0]}: {first[1]}, "
                    f"so it can't be used for {server}: {tool}"
                )
            if known is not None and known.args != sent and not self._warned:
                self._warned = True  # without the key or the arguments, which may be private
                log.warning(
                    "ctx.mcp.call: changed arguments for %s: %s were ignored, since the call with "
                    "that key is on record already; in a loop, use a key per item", server, tool,
                )  # fmt: skip
        done = self._thread.result(call.id)
        if done is None:
            if known is not None:
                call.args = known.args  # what the user saw, whatever the agent says by now
                call.answer, call.shown = known.answer, known.shown
                call.questions = known.questions
            await self._while_live(self._loop.learn(server))  # here, since it may take long
            done = await self._submit(Ask(server, call, known is not None, approve))
        meta = done.get("metadata") or {}
        if meta.get("declined") is True:
            raise ToolDeclined(server, tool)
        text = done["content"]
        # From the event also the first time, so that every run sees the same.
        return ToolOutcome(
            text=text, is_error=meta.get("isError") is True, summary=summarize(text),
            bytes=len(text.encode(errors="replace")),
        )  # fmt: skip

    def _id(self, what: str, n: int) -> str:
        digest = hashlib.sha256(f"{self._thread.chain}|{what}|{n}".encode(errors="replace"))
        return CALL_PREFIX + digest.hexdigest()[:24]

    async def _submit(self, ask: Ask) -> dict:
        self._check(ask.server)
        ask.future = self._promise()
        self._asks.append(ask)
        if not self._wake.done():
            self._wake.set_result(None)
        return await ask.future

    def _request(self, tool: str, card: dict, ask: Ask) -> WidgetRequest:
        widget = _Card(tool, card)
        self._cards.append((widget, replace(ask, show=True)))
        return WidgetRequest(widget)  # type: ignore[arg-type]

    def _not_connected(self, ask: Ask) -> NotConnected:
        declined = self._thread.connects.get(ask.server) is False
        request = self._request(CONNECT_TOOL, self._loop.connect_card(ask.server), ask)
        return NotConnected(ask.server, request, declined=declined)

    # -- for the function adapter ---------------------------------------------------------

    def _made(self, request: WidgetRequest) -> bool:
        """Whether ``request`` is one this run gave the agent, whatever it says by now."""
        return any(widget is request.widget for widget, _ in self._cards)

    async def _show(self, request: WidgetRequest) -> None:
        """Pause the run with the card for ``request``. Raises ``Paused``."""
        if not self._loop.widgets_on:
            raise ValueError("ui.ask: widgets are turned off, so nothing can be asked")
        ask = next(ask for widget, ask in self._cards if widget is request.widget)
        await self._submit(ask)

    # -- for the runner -------------------------------------------------------------------

    def _take(self) -> Ask | None:
        """The next thing to do for the agent, unless it has given up on it."""
        while self._asks:
            ask = self._asks.popleft()
            if not ask.future.done():
                return ask
        if self._wake.done():
            self._wake = self._running_in.create_future()
        return None

    def _objection(self, ask: Ask, step: Step) -> Exception | None:
        """What to raise in the agent instead of going on with ``step``, if anything."""
        assert ask.call is not None and ask.call.target is not None
        if ask.show:
            return None
        if step.action == "approve" and not ask.approve:
            card = self._loop.approve_card(step)
            return ApprovalRequired(*ask.call.target, self._request(APPROVE_TOOL, card, ask))
        refused = self._thread.connects.get(ask.server) is False
        if step.action == "connect" or (step.action == "unconnected" and not refused):
            return self._not_connected(ask)
        return None

    def _end(self, *, paused: bool = False) -> None:
        """Nothing runs any more. An agent still waiting for something gets ``Paused``, or is
        cancelled when the reply is over."""
        if self._over is None:
            self._over = Paused if paused else RuntimeError
        self._asks.clear()
        for future in list(self._unsettled):
            if future.done():
                continue
            if paused:
                future.set_exception(Paused())
                future.exception()  # seen: nobody may be waiting for it any more
            else:
                future.cancel()


__all__ = ["ApprovalRequired", "Ask", "MCPContext", "NotConnected", "Paused", "ToolDeclined"]
