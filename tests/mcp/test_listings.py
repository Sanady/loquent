"""When a session's list of tools may be used: never one that was outdated before the use began.

The servers here are fakes behind the SDK's client, so that each step of a listing happens when a
test says so.
"""

from __future__ import annotations

import asyncio
import itertools
import random
from contextlib import asynccontextmanager
from types import SimpleNamespace

import anyio
import mcp.types as mt
import pytest
from test_approvals import cards
from test_loop import client, say

from loquent.mcp import manager as manager_mod
from loquent.mcp.config import MCPServer
from loquent.mcp.manager import Identity, MCPManager
from loquent.mcp.paused import UNAVAILABLE
from loquent.settings import Settings

APP = Identity.app()


class Listing:
    def __init__(self, start):
        self.start = start
        self.reading, self.replying = asyncio.Event(), asyncio.Event()
        self.rule = None  # what the server read
        self.done = False


class Fake:
    """A server with one tool, ``look``, that is read-only (``auto``) or not (``ask``)."""

    def __init__(self, clock, ended):
        self.clock = clock  # numbers everything that happens
        self.ended = ended
        self.rule = "auto"
        self.listings = []
        self.ran = []  # the ``what`` of each call that got through
        self.stream = None
        self.reopen = asyncio.Event()
        self.last_event = 0  # when Loquent last heard of a change, or lost the stream
        self.held = True  # listings wait for ``read`` and ``reply``

    async def list_tools(self, cursor=None):
        listing = Listing(next(self.clock))
        self.listings.append(listing)
        if self.held:
            await listing.reading.wait()
        listing.rule = self.rule
        if self.held:
            await listing.replying.wait()
        listing.done = True
        hints = mt.ToolAnnotations(read_only_hint=listing.rule == "auto")
        tool = mt.Tool(name="look", input_schema={"type": "object"}, annotations=hints)
        return SimpleNamespace(tools=[tool], next_cursor=None)

    async def call_tool(self, tool, args, **kw):
        self.ran.append(args["what"])
        return mt.CallToolResult(content=[mt.TextContent(type="text", text="ok")])

    @asynccontextmanager
    async def listen(self, **kw):
        self.stream = asyncio.Queue()

        async def events(stream=self.stream):
            while (event := await stream.get()) is not None:
                yield event
            self.ended.append(self)

        yield events()

    @property
    def session(self):
        return self

    async def end_stream(self):
        if self.stream is not None:
            self.stream.put_nowait(None)
            self.stream = None
            await settle()
            self.last_event = next(self.clock)

    async def open_stream(self):
        self.reopen.set()
        await settle()
        self.reopen.clear()

    async def change(self, *, announce):
        self.rule = "ask" if self.rule == "auto" else "auto"
        if announce and self.stream is not None:
            self.stream.put_nowait("changed")
            await settle()
            self.last_event = next(self.clock)

    def release(self):
        self.held = False
        for listing in self.listings:
            listing.reading.set()
            listing.replying.set()


async def settle():
    for _ in range(40):
        await asyncio.sleep(0)


@pytest.fixture
def fakes(monkeypatch):
    clock = itertools.count(1)
    ended: list[Fake] = []  # whose stream just ended, for the pause before the next one
    found = {name: Fake(clock, ended) for name in ("web", "other")}

    class Client:
        def __init__(self, transport, **kw):
            self.fake = found[transport]

        async def __aenter__(self):
            return self.fake

        async def __aexit__(self, *exc):
            pass

        def __getattr__(self, name):
            return getattr(self.fake, name)

    async def sleep(seconds):
        if seconds >= manager_mod.IDLE_CHECK_S:
            await asyncio.Event().wait()  # sessions are never idle here
        await ended.pop(0).reopen.wait()

    monkeypatch.setattr(manager_mod, "Client", Client)
    monkeypatch.setattr(manager_mod, "_declare_elicitation", lambda client: True)
    monkeypatch.setattr(
        manager_mod, "streamable_http_client", lambda url, **kw: url.split("/")[2].split(".")[0]
    )
    fast = SimpleNamespace(create_task_group=anyio.create_task_group, sleep=sleep)
    monkeypatch.setattr(manager_mod, "anyio", fast)
    return found


def servers(*names):
    return [MCPServer(name=n, url=f"https://{n}.example/mcp") for n in names]


@asynccontextmanager
async def manager(*names):
    m = MCPManager(servers(*names), None, Settings())
    try:
        yield m
    finally:
        await m.aclose()


async def outdated_listing(web, begin):
    """``begin`` starts a listing. The server reads its old list for it; the stream ends; then
    ``look`` needs approval, which nobody hears about."""
    task = asyncio.create_task(begin())
    async with asyncio.timeout(5):
        while not web.listings:
            await asyncio.sleep(0.001)
    await settle()
    web.listings[0].reading.set()
    await settle()
    assert web.listings[0].rule == "auto"
    await web.end_stream()
    await web.change(announce=False)
    return task


async def test_a_call_does_not_join_an_outdated_listing(fakes):
    web = fakes["web"]
    async with manager("web") as m:
        first = await outdated_listing(web, lambda: m.tools_on(APP, "web"))
        call = asyncio.create_task(m.call(APP, "web__look", {"what": "x"}, allow_ask=False))
        await settle()
        web.release()
        assert (await call).text == UNAVAILABLE and web.ran == []
        assert (await first)[0].approval == "auto"  # began before the stream ended


async def test_ctx_mcp_call_does_not_join_an_outdated_listing(fakes):
    web = fakes["web"]

    async def agent(messages, ctx):
        c.first = await outdated_listing(web, lambda: c.app.mcp.tools_on(APP, "web"))
        call = asyncio.create_task(ctx.mcp.call("web", "look", {"what": "x"}, approve=True))
        await settle()
        web.release()
        yield (await call).text

    async with client(agent, *servers("web")) as c:
        assert len(cards(await say(c))) == 1 and web.ran == []


async def test_offers_do_not_reuse_an_outdated_listing(fakes):
    web, other = fakes["web"], fakes["other"]
    async with manager("web", "other") as m:

        async def slow():
            await m.tools_for(APP, budget_s=0.01)  # gives up, and leaves the listing under way

        other.release()
        await (await outdated_listing(web, slow))
        await other.end_stream()
        other.held = True  # it is listed again, which takes until ``release``
        # This one doesn't wait for ``web``, but takes what is there once ``other`` has answered.
        offer = asyncio.create_task(m.tools_for(APP, budget_s=5))
        await settle()
        web.listings[0].replying.set()
        await settle()
        web.release()
        other.release()
        found = {t.exposed: t.approval for t in await offer}
        assert found.get("web__look") != "auto" and found["other__look"] == "auto"
        found = {t.exposed: t.approval for t in await m.tools_for(APP)}
        assert found["web__look"] == "ask"


@pytest.mark.parametrize("seed", range(60))
async def test_no_use_ever_runs_on_a_rule_from_before_it(fakes, seed):
    """Random interleavings. A tool runs, or is offered, without approval only if some listing
    that began after everything Loquent had heard by the start of the use found it ``auto``."""
    rng, clock = random.Random(seed), fakes["web"].clock
    uses = []

    async def call(use, m):
        await m.call(APP, f"{use.name}__look", {"what": use.id}, allow_ask=False)
        if use.id in fakes[use.name].ran:
            check(use, use.name)

    async def offer(use, m):
        for t in await m.tools_for(APP, budget_s=use.budget):
            if t.approval == "auto":
                check(use, t.server)

    def check(use, name):
        allowed = [x.rule for x in fakes[name].listings if x.done and x.start > use.since[name]]
        if "auto" not in allowed:
            wrong.append((use.id, name))

    wrong = []
    async with manager("web", "other") as m:

        async def begin(kind, budget=30.0):
            use = SimpleNamespace(
                id=str(next(clock)), name=rng.choice(["web", "web", "other"]), budget=budget,
                since={n: f.last_event for n, f in fakes.items()},
            )  # fmt: skip
            uses.append(asyncio.create_task(kind(use, m)))
            await settle()

        for _ in range(60):
            fake = fakes[rng.choice(["web", "web", "other"])]
            waiting = [x for x in fake.listings if not x.done]
            step = rng.choice(["call", "offer", "give up", "read", "read", "reply", "reply",
                               "end", "open", "announce", "silent"])  # fmt: skip
            if step == "call":
                await begin(call)
            elif step == "offer":
                await begin(offer)
            elif step == "give up":
                await begin(offer, 0.0)
            elif step == "read" and waiting:
                rng.choice(waiting).reading.set()
            elif step == "reply" and waiting:
                rng.choice(waiting).replying.set()
            elif step == "end":
                await fake.end_stream()
            elif step == "open" and fake.listings and fake.stream is None:
                await fake.open_stream()
            elif step in ("announce", "silent"):
                await fake.change(announce=step == "announce")
            await settle()
        for fake in fakes.values():
            fake.release()
        await asyncio.wait_for(asyncio.gather(*uses), 5)
        # And once the rule is ``auto`` again, it does run.
        if fakes["web"].stream is None and fakes["web"].listings:
            await fakes["web"].open_stream()
        fakes["web"].rule = "auto"
        await fakes["web"].end_stream()
        assert (await m.call(APP, "web__look", {"what": "last"}, allow_ask=False)).text == "ok"
    assert wrong == []
