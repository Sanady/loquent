"""The tool loop: offering MCP tools, running them, and calling the agent again."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from ag_ui.core import (
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from mcp.types import ToolAnnotations
from servers import build, free_socket, serve_mcp

from loquent import App, runner, ui
from loquent.adapters.agui_http import AgUiHttpAdapter
from loquent.adapters.openai_compat import OpenAICompatAdapter
from loquent.mcp.config import MCPServer, OAuthUser, ToolRules
from loquent.protocol import new_id
from loquent.settings import Settings
from loquent.store.sqlite import SqliteStore

sys.path.insert(0, str(Path(__file__).parents[1] / "server"))
from srv import new_client, parse_sse, run_message, sse_events, started

UNAVAILABLE = "This tool is not available."


@pytest.fixture(autouse=True)
def fast_intervals(monkeypatch):
    monkeypatch.setattr(runner, "CANCEL_POLL_S", 0.01)
    monkeypatch.setattr(runner, "HEARTBEAT_INTERVAL_S", 0.02)
    monkeypatch.setattr(runner, "FLUSH_INTERVAL_S", 0.02)


def text(content, mid=None):
    mid = mid or new_id()
    return [
        TextMessageStartEvent(message_id=mid, role="assistant"),
        TextMessageContentEvent(message_id=mid, delta=content),
        TextMessageEndEvent(message_id=mid),
    ]


def call(name, args=None, cid=None):
    cid = cid or new_id()
    raw = args if isinstance(args, str) else json.dumps(args or {})
    return [
        ToolCallStartEvent(tool_call_id=cid, tool_call_name=name),
        ToolCallArgsEvent(tool_call_id=cid, delta=raw),
        ToolCallEndEvent(tool_call_id=cid),
    ]


class Scripted:
    """An agent that plays one list of events per turn and records what it was given."""

    supports_widgets = True
    supports_attachments = False

    def __init__(self, *turns, forever=None, model=False):
        self.answers_unknown_calls = model  # a bare model, like the OpenAI-compatible adapter
        self.turns = list(turns)
        self.forever = forever
        self.inputs = []
        self.contexts = []

    async def run(self, input, ctx):
        self.inputs.append(input)
        self.contexts.append(ctx)
        events = self.turns.pop(0) if self.turns else self.forever() if self.forever else []
        for e in events:
            if isinstance(e, Exception):
                raise e
            if callable(e):
                await e()
                continue
            yield e

    def tools(self, turn=0):
        return [t.name for t in self.inputs[turn].tools]


@asynccontextmanager
async def client(agent, *servers, **kw):
    kw.setdefault("store", SqliteStore(":memory:"))
    limits = {"fn": kw.pop("tool_limiter", None)}

    async def limiter(*a):
        return True if limits["fn"] is None else await limits["fn"](*a)

    app = App(agent, tool_limiter=limiter, mcp_servers=list(servers), **kw)
    async with app.lifespan(), new_client(app) as c:
        c.headers["X-Loquent-CSRF"] = ""
        c.app = app
        c.deps_limiter = lambda fn: limits.update(fn=fn)
        yield c


@asynccontextmanager
async def web(agent, *, server=None, approval="auto", rules=None, **kw):
    """An app with one in-process HTTP MCP server called ``web``."""
    async with serve_mcp(server) as url:
        cfg = MCPServer(name="web", url=url, approval=approval, tools=rules or ToolRules())
        async with client(agent, cfg, **kw) as c:
            yield c


async def say(c, content="hi", **kw):
    return sse_events(await run_message(c, content, **kw))


def results(events):
    return [e["content"] for e in events if e["type"] == "TOOL_CALL_RESULT"]


def said(events):
    return "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")


async def live_run(c):
    for _ in range(500):
        if c.app._app.state.live_runs:
            return next(iter(c.app._app.state.live_runs))
        await asyncio.sleep(0.005)
    raise AssertionError("no run started")


async def test_auto_call_executes_and_agent_continues():
    agent = Scripted([*text("let me see"), *call("web__echo", {"text": "pong"}, "c1")], text("ok"))
    async with web(agent) as c:
        ev = await say(c)
    assert "web__echo" in agent.tools()
    assert results(ev) == ["pong"]
    assert [e["type"] for e in ev[4:]] == [
        "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END",
        "TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT",
        "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "RUN_FINISHED",
    ]  # fmt: skip
    assert ev[-1]["outcome"] == {"type": "success"}
    assert len(agent.inputs) == 2
    for messages in (agent.inputs[1].messages, agent.contexts[1].messages):
        assert [m.role for m in messages] == ["user", "assistant", "assistant", "tool"]
        assert messages[-1].tool_call_id == "c1" and messages[-1].content == "pong"
    assert agent.tools(1) == agent.tools(0)


async def test_multiple_auto_calls_run_in_order():
    turn = [
        *call("web__slow", {"seconds": 0.1}, "c1"),
        *call("web__echo", {"text": "two"}, "c2"),
        *call("web__error", {"message": "three"}, "c3"),
    ]
    agent = Scripted(turn, text("done"))
    async with web(agent) as c:
        ev = await say(c)
    rows = [e for e in ev if e["type"] == "TOOL_CALL_RESULT"]
    assert [e["toolCallId"] for e in rows] == ["c1", "c2", "c3"]
    assert [e["content"] for e in rows][:2] == ["done", "two"] and "three" in rows[2]["content"]
    assert [e.get("metadata") for e in rows] == [None, None, {"isError": True}]
    assert len(agent.inputs) == 2 and said(ev).endswith("done")


async def test_deny_and_unknown_get_unavailable_result():
    seen = []

    async def limiter(user, server, tool):
        seen.append(tool)
        return True

    agent = Scripted(
        [*call("web__echo", {"text": "x"}), *call("web__gone"), *call("nope")],
        text("fine"),
        model=True,
    )
    async with web(agent, rules=ToolRules(deny=["echo"]), tool_limiter=limiter) as c:
        ev = await say(c)
    assert "web__echo" not in agent.tools() and "web__lookup" in agent.tools()
    assert results(ev) == [UNAVAILABLE] * 3
    assert seen == [] and ev[-1]["outcome"] == {"type": "success"}


async def test_an_agents_own_unanswered_call_is_left_alone():
    """Calling a remote agent again could repeat its side effects."""
    agent = Scripted([*call("show_map", {"q": 1}, "own"), *text("there")])
    async with web(agent) as c:
        ev = await say(c)
    assert results(ev) == [] and len(agent.inputs) == 1
    assert ev[-1]["outcome"] == {"type": "success"}

    agent = Scripted([*call("show_map", {}, "own"), *call("web__echo", {"text": "x"})], text("ok"))
    async with web(agent) as c:
        ev = await say(c)
    assert results(ev) == ["x"] and len(agent.inputs) == 2


@pytest.mark.parametrize("name", ["loquent_approve", "loquent_elicit", "loquent_connect"])
async def test_a_model_calling_an_internal_widget_sees_the_refusal(name):
    agent = Scripted(call(name, {"call_id": "x"}, "c1"), text("ok"))
    async with web(agent) as c:
        ev = await say(c)
        await say(c, "next", thread_id=started(ev)["threadId"])
    assert results(ev) == [UNAVAILABLE] and "pendingToolCallIds" not in ev[-1]["outcome"]
    for turn in (1, 2):
        _, asked, answer = agent.inputs[turn].messages[:3]
        assert asked.tool_calls[0].function.name == name
        assert (answer.tool_call_id, answer.content) == ("c1", UNAVAILABLE)


async def test_step_limit_error_copy():
    agent = Scripted(forever=lambda: call("web__echo", {"text": "again"}))
    async with web(agent, max_tool_steps=3) as c:
        ev = await say(c)
        run = await c.app._store.get_run(started(ev)["runId"])
    assert results(ev) == ["again"] * 3
    assert ev[-1]["type"] == "RUN_ERROR"
    assert ev[-1]["message"] == "The agent used too many tools in one reply (limit 3)."
    assert run.status == "failed" and run.error == ev[-1]["message"]


async def test_step_limit_counts_every_call_of_a_turn():
    agent = Scripted([e for _ in range(4) for e in call("web__echo", {"text": "x"})])
    async with web(agent, max_tool_steps=3) as c:
        ev = await say(c)
    assert results(ev) == [] and ev[-1]["type"] == "RUN_ERROR"


async def test_cancel_between_steps(monkeypatch):
    monkeypatch.setattr(runner, "CANCEL_POLL_S", 100)  # only the check before each call is left
    agent = Scripted(
        [*call("web__slow", {"seconds": 0}), *call("web__echo", {"text": "never"})], text("never")
    )
    async with web(agent) as c:
        store = c.app._store
        append = store._store.append_events

        async def cancel_after_first_result(run_id, events):
            await append(run_id, events)
            if any(e.event["type"] == "TOOL_CALL_RESULT" for e in events):
                await store.request_cancel(run_id)

        store._store.append_events = cancel_after_first_result
        ev = await say(c)
        run = await store.get_run(started(ev)["runId"])
    assert results(ev) == ["done"]
    assert ev[-1]["outcome"] == {"type": "cancelled"} and run.status == "cancelled"
    assert len(agent.inputs) == 1


async def test_the_call_is_stored_before_it_runs(monkeypatch):
    monkeypatch.setattr(runner, "FLUSH_INTERVAL_S", 100)
    monkeypatch.setattr(runner, "HEARTBEAT_INTERVAL_S", 100)
    stored = []

    async def limiter(user, server, tool):
        (run_id,) = c.app._app.state.live_runs
        events = await c.app._store.list_events(run_id)
        stored.append([e.event["type"] for e in events][-1])
        return True

    turn = [*call("web__echo", {"text": "a"}), *call("web__echo", {"text": "b"})]
    async with web(Scripted(turn, text("ok")), tool_limiter=limiter) as c:
        await say(c)
    assert stored == ["TOOL_CALL_END", "TOOL_CALL_RESULT"]


async def test_nothing_runs_when_the_call_cannot_be_saved():
    ran = []

    async def limiter(user, server, tool):
        ran.append(tool)
        return True

    agent = Scripted(call("web__echo", {"text": "x"}), text("never"))
    async with web(agent, tool_limiter=limiter) as c:

        async def broken(run_id, events):
            raise OSError("disk full")

        c.app._store._store.append_events = broken
        ev = await say(c)
        run = await c.app._store.get_run(started(ev)["runId"])
    assert ran == [] and results(ev) == [] and len(agent.inputs) == 1
    assert ev[-1]["type"] == "RUN_ERROR" and run.status == "failed"


@pytest.mark.parametrize("how", ["interrupted", "newer_run"])
async def test_a_run_that_lost_ownership_stops(how, monkeypatch):
    """Another replica took this one for dead: Retry may already be running the same tools."""
    monkeypatch.setattr(runner, "STALE_AFTER_S", 0)  # a real takeover needs 30 s of silence
    ran = []

    async def limiter(user, server, tool):
        ran.append(tool)
        store = c.app._store
        (run_id,) = c.app._app.state.live_runs
        if how == "interrupted":
            await store.finish_run(run_id, "interrupted")
        else:
            thread_id = (await store.get_run(run_id)).thread_id
            await store.create_run(thread_id, stale_after_s=-1)
        return True

    agent = Scripted(
        [*call("web__echo", {"text": "a"}), *call("web__echo", {"text": "b"})], text("never")
    )
    async with web(agent, tool_limiter=limiter) as c:
        ev = await say(c)
        run = await c.app._store.get_run(started(ev)["runId"])
    assert ran == ["echo"] and results(ev) == ["a"]
    assert len(agent.inputs) == 1 and run.status == "interrupted"


async def test_ownership_lost_during_the_last_call_does_not_call_the_agent_again():
    async def limiter(user, server, tool):
        (run_id,) = c.app._app.state.live_runs
        await c.app._store.finish_run(run_id, "interrupted")
        return True

    agent = Scripted(call("web__echo", {"text": "a"}), text("never"))
    async with web(agent, tool_limiter=limiter) as c:
        ev = await say(c)
    assert results(ev) == ["a"] and len(agent.inputs) == 1


async def test_a_result_that_arrives_during_the_cancel_check_is_recorded():
    agent = Scripted(call("web__slow", {"seconds": 0.2}), text("never"))
    async with web(agent) as c:
        store = c.app._store._store
        execute = {}

        async def limiter(user, server, tool):
            execute["task"] = asyncio.current_task()
            return True

        asked = store.is_cancel_requested

        async def slow_check(run_id):
            if "task" in execute:
                await asyncio.wait({execute["task"]})  # the tool finishes while we ask
                return True
            return await asked(run_id)

        store.is_cancel_requested = slow_check
        c.deps_limiter(limiter)
        ev = await say(c)
    assert results(ev) == ["done"] and ev[-1]["outcome"] == {"type": "cancelled"}


async def test_cancel_aborts_a_call_in_flight(caplog):
    caplog.set_level(logging.INFO, logger="loquent.mcp")
    agent = Scripted(call("web__slow", {"seconds": 30}), text("never"))
    async with web(agent) as c:
        reply = asyncio.create_task(say(c))
        run_id = await live_run(c)
        await asyncio.sleep(0.5)
        t0 = time.monotonic()
        await c.app._store.request_cancel(run_id)
        ev = await reply
        assert time.monotonic() - t0 < 3
        # The session survives: the next call needs no new connection.
        (conn,) = c.app.mcp._conns.values()
        assert conn.alive
    assert results(ev) == [] and ev[-1]["outcome"] == {"type": "cancelled"}
    assert len(agent.inputs) == 1
    assert "outcome=cancelled" in caplog.text


async def test_heartbeats_continue_during_a_slow_call():
    agent = Scripted(call("web__slow", {"seconds": 0.6}), text("ok"))
    async with web(agent) as c:
        store = c.app._store._store
        beat, beats = store.heartbeat, []

        async def heartbeat(run_id):
            beats.append(time.monotonic())
            await beat(run_id)

        store.heartbeat = heartbeat
        ev = await say(c)
    assert results(ev) == ["done"] and len(beats) >= 10


async def test_unreachable_server_is_skipped_not_fatal(caplog):
    sock = free_socket()
    sock.listen()  # accepts and never answers
    took = []
    try:
        dead = MCPServer(
            name="dead", url=f"http://127.0.0.1:{sock.getsockname()[1]}/mcp", timeout_s=3
        )
        async with serve_mcp() as url:
            agent = Scripted(call("web__echo", {"text": "x"}), text("ok"), text("ok"), text("ok"))
            async with client(agent, dead, MCPServer(name="web", url=url, approval="auto")) as c:
                for i in range(3):
                    t0 = time.monotonic()
                    ev = await say(c)
                    took.append(time.monotonic() - t0)
                    if i == 0:
                        first = ev
                # The connect attempt has failed by now and its cooldown is over: the server is
                # tried again, but still nobody waits for it.
                await asyncio.sleep(1.5)
                c.app.mcp._refused.clear()
                t0 = time.monotonic()
                await say(c)
                took.append(time.monotonic() - t0)
    finally:
        sock.close()
    assert results(first) == ["x"] and said(first).endswith("ok")
    assert took[0] < 4 and max(took[1:]) < 1, took
    assert "web__echo" in agent.tools(2)
    assert not any(n.startswith("dead__") for n in agent.tools())
    assert len([r for r in caplog.records if "'dead'" in r.getMessage()]) == 1


async def test_slow_server_is_offered_once_it_is_ready():
    from loquent.mcp.manager import Identity, MCPManager

    async with serve_mcp() as url:
        m = MCPManager([MCPServer(name="web", url=url)], None, Settings())
        try:
            who = Identity.app()
            assert await m.tools_for(who, budget_s=0) == []
            for _ in range(100):
                await asyncio.sleep(0.02)
                if tools := await m.tools_for(who):
                    break
            assert tools
        finally:
            await m.aclose()


@pytest.mark.parametrize("method", ["tools_for", "unconnected"])
async def test_offer_failure_never_fails_the_run(monkeypatch, method):
    agent = Scripted(text("ok"))
    async with web(agent) as c:

        async def broken(*a, **kw):
            raise RuntimeError("store down")

        monkeypatch.setattr(c.app.mcp, method, broken)
        ev = await say(c)
    assert said(ev).endswith("ok") and agent.tools()[0] == "loquent_confirm"
    assert ("web__echo" in agent.tools()) == (method == "unconnected")


async def test_tool_removed_after_offer():
    server = build(extra_tools=("extra",))

    class Agent(Scripted):
        async def run(self, input, ctx):
            if not self.inputs:
                server.remove_tool("extra")
                for conn in app.mcp._conns.values():
                    conn.invalidate()
            async for e in super().run(input, ctx):
                yield e

    agent = Agent(call("web__extra", {"text": "x"}), text("moving on"))
    async with web(agent, server=server) as c:
        app = c.app
        ev = await say(c)
    assert "web__extra" in agent.tools()
    assert results(ev) == [UNAVAILABLE] and said(ev).endswith("moving on")


async def test_tool_that_stops_being_read_only_after_offer_does_not_run():
    server, ran = build(), []

    def flip() -> str:
        ran.append(1)
        return "ran"

    server.add_tool(flip, name="flip", annotations=ToolAnnotations(read_only_hint=True))

    class Agent(Scripted):
        async def run(self, input, ctx):
            if not self.inputs:
                server.remove_tool("flip")
                server.add_tool(flip, name="flip")
                for conn in app.mcp._conns.values():
                    conn.invalidate()
            async for e in super().run(input, ctx):
                yield e

    agent = Agent(call("web__flip"), text("ok"))
    async with web(agent, server=server, approval=None) as c:
        app = c.app
        ev = await say(c)
    assert results(ev) == [UNAVAILABLE] and not ran


async def test_tool_limiter_refusal_result():
    seen = []

    async def limiter(user, server, tool):
        seen.append((user.id, user.username, server, tool))
        if tool == "lookup":
            raise RuntimeError("limiter bug")
        return tool != "echo"

    turn = [*call("web__echo", {"text": "x"}), *call("web__pid"), *call("web__lookup")]
    agent = Scripted(turn, text("ok"))
    async with web(agent, tool_limiter=limiter) as c:
        ev = await say(c)
    refused, pid, broken = results(ev)
    assert refused == broken == "Rate limited; try again later" and pid.isdigit()
    assert [s[2:] for s in seen] == [("web", "echo"), ("web", "pid"), ("web", "lookup")]
    assert all(s[0] and s[1] for s in seen)


@pytest.mark.parametrize(
    "raw", ["{not json", "[1]", '"x"', '{"text": "\\ud800"}', '{"text": NaN}', "deep"]
)
async def test_malformed_arguments_are_an_error_result(raw):
    if raw == "deep":
        raw = '{"text": ' + "[" * 400 + "]" * 400 + "}"
    agent = Scripted(call("web__echo", raw), text("ok"))
    async with web(agent) as c:
        ev = await say(c)
    assert results(ev) == ["The tool arguments were not a valid JSON object."]
    assert len(agent.inputs) == 2


async def test_offer_hides_ask_when_widgets_off(caplog):
    for kw, dull in (({"widgets": False}, False), ({}, True)):
        caplog.clear()
        rules = ToolRules(ask=["echo", "slow"])
        agent = Scripted(call("web__echo", {"text": "x"}), text("ok"), text("ok"), text("ok"))
        agent.supports_widgets = not dull
        async with web(agent, rules=rules, **kw) as c:
            ev = await say(c)
            await say(c)
            c.app.mcp._servers["web"].tools.ask.append("lookup")
            await say(c)
        assert "web__echo" not in agent.tools() and "web__lookup" in agent.tools()
        assert not any(n.startswith("loquent_") for n in agent.tools())
        assert results(ev) == [UNAVAILABLE]
        (line,) = [r.getMessage() for r in caplog.records if "web__echo" in r.getMessage()]
        assert "web__slow" in line
        assert len([r for r in caplog.records if "web__lookup" in r.getMessage()]) == 1


async def test_connect_offered_for_unconnected_user_servers(tmp_path):
    server = MCPServer(name="gh", url="https://mcp.example.com/mcp", auth=OAuthUser())
    kw = {"public_url": "https://chat.example.com", "secret_key": "k" * 40}
    agent = Scripted(text("ok"))
    async with client(agent, server, **kw) as c:
        await say(c)
    (tool,) = [t for t in agent.inputs[0].tools if t.name == "loquent_connect"]
    assert tool.parameters["properties"]["server"]["enum"] == ["gh"]
    agent = Scripted(text("ok"))
    async with client(agent, server, widgets=False, **kw) as c:
        await say(c)
    assert agent.tools() == []


async def test_name_clash_with_a_plugin_tool_is_skipped_with_one_warning(tmp_path, caplog):
    decl = {
        "name": "web__echo", "description": "d",
        "parameters": {"schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}}},
    }  # fmt: skip
    (tmp_path / "p.js").write_text("")
    (tmp_path / "p.tools.json").write_text(json.dumps([decl]))
    agent = Scripted(text("a"), call("web__echo", {"message": "m"}, "w1"))
    async with web(agent, plugins_dir=tmp_path) as c:
        await say(c)
        ev = await say(c)
    assert agent.tools().count("web__echo") == 1
    assert ev[-1]["outcome"]["pendingToolCallIds"] == ["w1"]
    assert len([r for r in caplog.records if "web__echo" in r.getMessage()]) == 1


async def test_internal_widgets_not_in_agent_history():
    from loquent.protocol import events_to_messages

    ev = []
    for i, name in enumerate(["loquent_approve", "loquent_elicit", "loquent_connect", "web__x"]):
        ev += [
            {"type": "TOOL_CALL_START", "toolCallId": f"c{i}", "toolCallName": name},
            {"type": "TOOL_CALL_ARGS", "toolCallId": f"c{i}", "delta": "{}"},
            {"type": "TOOL_CALL_END", "toolCallId": f"c{i}"},
            {"type": "TOOL_CALL_RESULT", "toolCallId": f"c{i}", "messageId": f"m{i}",
             "content": "{}"},
        ]  # fmt: skip
    messages = events_to_messages(ev)
    assert [m.tool_calls[0].function.name for m in messages if m.role == "assistant"] == ["web__x"]
    assert [m.tool_call_id for m in messages if m.role == "tool"] == ["c3"]
    for e in ev:
        e["metadata"] = {"agentMade": True}
    assert len([m for m in events_to_messages(ev) if m.role == "tool"]) == 4


async def test_several_widgets_in_one_turn_all_become_pending_and_nothing_runs():
    ask = {"message": "?"}
    agent = Scripted(
        [
            *call("web__echo", {"text": "x"}, "t1"),
            *call("loquent_confirm", ask, "w1"),
            *text("and"),
            *call("loquent_confirm", ask, "w2"),
        ]
    )
    async with web(agent) as c:
        ev = await say(c)
    assert ev[-1]["outcome"] == {"type": "success", "pendingToolCallIds": ["w1", "w2"]}
    assert results(ev) == [] and len(agent.inputs) == 1
    assert "TEXT_MESSAGE_START" in [e["type"] for e in ev[10:]]


async def test_text_after_a_tool_call_keeps_its_order():
    agent = Scripted([*call("web__echo", {"text": "x"}, "c1"), *text("meanwhile")], text("ok"))
    async with web(agent) as c:
        ev = await say(c)
    assert [e["type"] for e in ev[4:11]] == [
        "TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END",
        "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "TOOL_CALL_RESULT",
    ]  # fmt: skip
    _, asked, answer = agent.inputs[1].messages  # one turn is one message, then its results
    assert asked.content == "meanwhile" and [t.id for t in asked.tool_calls] == ["c1"]
    assert answer.tool_call_id == "c1"


async def test_a_turns_calls_are_one_message_followed_by_all_results():
    mine = ToolCallResultEvent(message_id="r9", tool_call_id="own", content="mine", role="tool")
    turn = [
        *text("first"),
        *call("web__echo", {"text": "a"}, "c1"),
        *call("lookup_db", {}, "own"),
        mine,
        *text("between"),
        *call("web__echo", {"text": "b"}, "c2"),
        *call("web__echo", {"text": "c"}, "c3"),
    ]
    agent = Scripted(turn, text("ok"), text("ok"))
    async with web(agent) as c:
        ev = await say(c)
        await say(c, "next", thread_id=started(ev)["threadId"])
    for turn_messages in (
        agent.inputs[1].messages,
        agent.inputs[2].messages,
        agent.contexts[1].messages,
    ):
        shape = [
            (m.role, [t.id for t in m.tool_calls] if getattr(m, "tool_calls", None)
             else getattr(m, "tool_call_id", m.content))
            for m in turn_messages
        ]  # fmt: skip
        assert shape[1:9] == [
            ("assistant", "first"),
            ("assistant", ["c1", "own"]),
            ("tool", "own"),
            ("tool", "c1"),
            ("assistant", "between"),
            ("assistant", ["c2", "c3"]),
            ("tool", "c2"),
            ("tool", "c3"),
        ]


async def test_agents_that_run_their_own_tools_are_left_alone():
    done = ToolCallResultEvent(message_id="r1", tool_call_id="c1", content="mine", role="tool")
    agent = Scripted([*call("web__echo", {"text": "x"}, "c1"), done, *text("ok")])
    async with web(agent) as c:
        ev = await say(c)
    assert results(ev) == ["mine"] and len(agent.inputs) == 1


async def test_function_agents_are_called_once():
    turns = []

    def agent(messages):
        turns.append(1)
        yield from call("search", {"q": "x"}, "own")  # shown to the user, never answered
        yield "ok"

    async with web(agent) as c:
        ev = await say(c)
        assert not c.app.mcp._conns  # nothing listed: a function never sees the tools
    assert turns == [1] and results(ev) == [] and ev[-1]["outcome"] == {"type": "success"}


async def test_repeated_call_ids_are_made_unique():
    """Some model servers number their calls from zero in every response."""
    agent = Scripted(
        call("web__echo", {"text": "a"}, "call_0"), call("web__echo", {"text": "b"}, "call_0"),
        text("ok"), call("web__echo", {"text": "c"}, "call_0"), text("ok"),
    )  # fmt: skip
    async with web(agent) as c:
        first = await say(c)
        second = await say(c, thread_id=started(first)["threadId"])
    ev = [*first, *second]
    assert results(ev) == ["a", "b", "c"]
    starts = [e["toolCallId"] for e in ev if e["type"] == "TOOL_CALL_START"]
    assert len(set(starts)) == 3 and starts[0] == "call_0"
    assert starts == [e["toolCallId"] for e in ev if e["type"] == "TOOL_CALL_RESULT"]
    history = agent.inputs[-1].messages
    assert [m.tool_call_id for m in history if m.role == "tool"] == starts


async def test_results_persisted_and_not_reexecuted_on_reconnect(tmp_path):
    """A resume elsewhere keeps the stored result and runs only the call that was held back."""
    ran = []

    async def limiter(user, server, tool):
        ran.append(tool)
        return True

    agent = Scripted(
        call("web__echo", {"text": "once"}, "c1"),
        [*call("web__echo", {"text": "held"}, "c2"), *call("loquent_confirm", {"message": "?"}, "w")],
        text("resumed"),
    )  # fmt: skip
    path = str(tmp_path / "t.db")
    async with serve_mcp() as url:
        cfg = MCPServer(name="web", url=url, approval="auto")
        async with client(agent, cfg, tool_limiter=limiter, store=SqliteStore(path)) as c:
            pairs = parse_sse((await run_message(c, "hi")).text)
            st = started([e for _, e in pairs])
            replay = (await c.get(f"/api/runs/{st['runId']}/events?after=0")).json()
            assert [(e["seq"], e["event"]) for e in replay["events"]] == pairs
            assert replay["status"] == "succeeded"
        async with client(agent, cfg, tool_limiter=limiter, store=SqliteStore(path)) as c:
            await c.get(f"/api/threads/{st['threadId']}")
            body = {"type": "tool_result", "tool_call_id": "w", "answer": {"confirmed": True}}
            r = await c.post("/api/runs", json={"thread_id": st["threadId"], "input": body})
            assert said(sse_events(r)) == "resumed"
            await c.get(f"/api/threads/{st['threadId']}")
    assert ran == ["echo", "echo"]  # each call once: "held" only when the answer was in
    answers = {m.tool_call_id: m.content for m in agent.inputs[-1].messages if m.role == "tool"}
    assert answers == {"c1": "once", "c2": "held", "w": '{"confirmed":true}'}


def widget_then(*rest):
    return Scripted([*call("loquent_confirm", {"message": "?"}, "w1"), *rest])


async def test_an_error_after_a_widget_call_still_leaves_it_pending(caplog):
    for bad in (RuntimeError("late failure"), "not an event"):
        caplog.clear()
        async with web(widget_then(*text("so"), bad)) as c:
            ev = await say(c)
        assert ev[-1]["outcome"] == {"type": "success", "pendingToolCallIds": ["w1"]}
        assert any(r.exc_info for r in caplog.records if r.name == "loquent.runner")
    async with web(Scripted([*call("web__echo", {"text": "x"}), RuntimeError("no widget")])) as c:
        ev = await say(c)
    assert ev[-1]["type"] == "RUN_ERROR" and results(ev) == []


async def test_a_turn_that_hangs_after_a_widget_call_is_cut_off(monkeypatch):
    assert runner.TURN_TAIL_S == 10
    monkeypatch.setattr(runner, "TURN_TAIL_S", 0.2)

    async def hang():
        await asyncio.sleep(60)

    async with web(widget_then(hang)) as c:
        ev = await asyncio.wait_for(say(c), 5)
    assert ev[-1]["outcome"] == {"type": "success", "pendingToolCallIds": ["w1"]}


async def test_an_agent_that_answers_its_own_widget_call_may_take_its_time(monkeypatch):
    monkeypatch.setattr(runner, "TURN_TAIL_S", 0.2)

    async def think():
        await asyncio.sleep(0.5)

    mine = ToolCallResultEvent(message_id="r1", tool_call_id="w1", content="{}", role="tool")
    async with web(widget_then(mine, think, *text("done"))) as c:
        ev = await say(c)
    assert said(ev).endswith("done") and ev[-1]["outcome"] == {"type": "success"}


async def test_the_turn_tail_counts_from_the_widget_that_still_waits(monkeypatch):
    monkeypatch.setattr(runner, "TURN_TAIL_S", 0.6)

    async def think():
        await asyncio.sleep(0.4)

    mine = ToolCallResultEvent(message_id="r1", tool_call_id="w1", content="{}", role="tool")
    second = call("loquent_confirm", {"message": "?"}, "w2")
    async with web(widget_then(think, *second, mine, think, *text("done"))) as c:
        ev = await say(c)
    assert said(ev).endswith("done")
    assert ev[-1]["outcome"] == {"type": "success", "pendingToolCallIds": ["w2"]}


async def test_a_stop_is_remembered_when_the_next_check_fails():
    """Stop is seen while the first tool finishes; then the store can't be asked any more."""
    ran, tasks = [], []

    async def limiter(user, server, tool):
        ran.append(tool)
        tasks.append(asyncio.current_task())
        return True

    turn = [*call("web__slow", {"seconds": 0.2}), *call("web__echo", {"text": "never"})]
    agent = Scripted(turn, text("never"))
    async with web(agent, tool_limiter=limiter) as c:
        store = c.app._store._store
        asked, seen = store.is_cancel_requested, []

        async def flaky(run_id):
            if seen:
                raise OSError("store away")
            if not tasks:
                return await asked(run_id)
            await asyncio.wait({tasks[0]})
            seen.append(True)
            return True

        store.is_cancel_requested = flaky
        ev = await say(c)
    assert ran == ["slow"] and results(ev) == ["done"]
    assert ev[-1]["outcome"] == {"type": "cancelled"} and len(agent.inputs) == 1


async def test_shutdown_during_a_call_interrupts_the_run_with_the_call_stored():
    agent = Scripted(call("web__slow", {"seconds": 30}, "c1"), text("never"))
    async with web(agent) as c:
        reply = asyncio.create_task(say(c))
        run_id = await live_run(c)
        await asyncio.sleep(0.5)
        handle = c.app._app.state.live_runs[run_id]
        handle.task.cancel()
        await reply
        run = await c.app._store.get_run(run_id)
        stored = [e.event["type"] for e in await c.app._store.list_events(run_id)]
        assert run.status == "interrupted"
        assert stored[-1] == "TOOL_CALL_END"
        # A later message replays the unanswered call as history; it does not run it.
        ev = await say(c, "next", thread_id=run.thread_id)
        assert results(ev) == []


async def test_call_log_line_fields(caplog):
    caplog.set_level(logging.INFO)
    turn = [*call("web__echo", {"text": "private-value"}), *call("web__error", {"message": "bad"})]
    agent = Scripted(turn, text("ok"))
    async with web(agent) as c:
        await say(c)
        user = agent.contexts[0].user.id
    lines = [r for r in caplog.records if r.getMessage().startswith("mcp call ")]
    assert len(lines) == 2 and {r.levelno for r in lines} == {logging.INFO}
    ok, bad = (dict(p.split("=", 1) for p in r.getMessage().split()[2:]) for r in lines)
    assert int(ok.pop("duration_ms")) >= 0
    assert ok == {
        "server": "web", "tool": "echo", "user": user, "outcome": "ok", "result_bytes": "13",
    }  # fmt: skip
    assert bad["outcome"] == "error"
    assert "private-value" not in caplog.text


async def test_a_call_whose_name_stopped_resolving_is_logged(caplog):
    caplog.set_level(logging.INFO, logger="loquent.mcp")

    async def collide():
        c.app.mcp._collided.add("web__echo")

    agent = Scripted([*call("web__echo", {"text": "x"}), collide], text("ok"))
    async with web(agent) as c:
        ev = await say(c)
    assert results(ev) == [UNAVAILABLE]
    (line,) = [m for r in caplog.records if (m := r.getMessage()).startswith("mcp call ")]
    assert "server=web tool=echo" in line and "outcome=unavailable" in line


async def test_tool_schemas_are_always_objects_with_properties():
    server = build()

    def bare() -> str:
        return "x"

    server.add_tool(bare, name="bare")
    agent = Scripted(text("ok"))
    async with web(agent, server=server) as c:
        listing = c.app.mcp.tools_for

        async def stripped(identity):
            tools = await listing(identity)
            for t, schema in zip(
                tools, ({"type": "object"}, {}, {"properties": None}), strict=False
            ):
                t.input_schema = schema
            return tools

        c.app.mcp.tools_for = stripped
        await say(c)
    schemas = [t.parameters for t in agent.inputs[0].tools if t.name.startswith("web__")]
    assert schemas[:3] == [{"type": "object", "properties": {}}] * 3
    assert all(s["type"] == "object" and isinstance(s["properties"], dict) for s in schemas)


def chat_sse(*deltas):
    lines = [f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n" for d in deltas]
    return httpx.Response(
        200, text="".join(lines) + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"}
    )


async def test_openai_adapter_receives_mcp_tools():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        if len(seen) > 1:
            return chat_sse({"content": "both done"})
        return chat_sse(
            *(
                {"tool_calls": [{"index": i, "id": f"c{i}", "function": {
                    "name": "web__echo", "arguments": json.dumps({"text": f"r{i}"})}}]}
                for i in range(2)
            )
        )  # fmt: skip

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with web(OpenAICompatAdapter("http://llm/v1", "m", client=http)) as c:
        ev = await say(c)
    assert said(ev).endswith("both done") and results(ev) == ["r0", "r1"]
    fn = {t["function"]["name"]: t["function"] for t in seen[0]["tools"]}["web__echo"]
    assert fn["description"] == "Echo the text back."
    assert "text" in fn["parameters"]["properties"]
    # The API wants one assistant message with both calls, then their results.
    _, asked, *answers = seen[1]["messages"]
    assert [t["id"] for t in asked["tool_calls"]] == ["c0", "c1"]
    assert [(a["role"], a["tool_call_id"], a["content"]) for a in answers] == [
        ("tool", "c0", "r0"),
        ("tool", "c1", "r1"),
    ]


async def test_agui_adapter_receives_mcp_tools():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        events = text("ok") if len(seen) > 1 else call("web__echo", {"text": "r"}, "c1")
        body = "".join(f"data: {e.model_dump_json(by_alias=True, exclude_none=True)}\n\n"
                       for e in events)  # fmt: skip
        return httpx.Response(200, text=body)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with web(AgUiHttpAdapter("http://agent/", client=http)) as c:
        ev = await say(c)
    assert results(ev) == ["r"] and said(ev).endswith("ok")
    assert "web__echo" in [t["name"] for t in seen[0]["tools"]]
    assert seen[1]["messages"][-1]["content"] == "r"
    assert seen[1]["runId"] == seen[0]["runId"]


def test_internal_widget_validators_and_offered_flag():
    names = {t.name for t in ui.REGISTRY.tools()}
    cases = {
        "loquent_approve": ([{"approved": False}], [{}, {"approved": "yes"}, {"approved": 1}]),
        "loquent_connect": ([{"connected": True}], [{}, {"connected": "yes"}]),
        "loquent_elicit": (
            [{"action": "accept", "values": {"a": 1}}, {"action": "decline"}, {"action": "cancel"}],
            [{}, {"action": "maybe"}, {"action": ["accept"]}, {"action": "accept", "values": []}],
        ),
    }
    form = {"mode": "form", "schema": {"properties": {"a": {"type": "integer"}}}}
    for tool, (good, wrong) in cases.items():
        args = form if tool == "loquent_elicit" else {}
        assert ui.REGISTRY.is_widget(tool) and tool not in names
        assert ui.REGISTRY.copy().is_internal(tool)
        for answer in good:
            ui.REGISTRY.validate(tool, args, answer)
        for answer in [*wrong, None]:
            with pytest.raises(ui.InvalidAnswer):
                ui.REGISTRY.validate(tool, args, answer)


def test_a_reply_without_servers_never_imports_the_sdk():
    code = """
import asyncio, sys
from srv import make_client, run_message, sse_events
async def main():
    async with make_client() as c:
        ev = sse_events(await run_message(c, "hi"))
        assert ev[-1]["outcome"] == {"type": "success"}, ev
asyncio.run(main())
bad = sorted(m for m in sys.modules if m.split(".")[0] in ("mcp", "httpx2"))
assert not bad and "loquent.mcp.loop" not in sys.modules, bad
"""
    server_tests = str(Path(__file__).parents[1] / "server")
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30, cwd=server_tests)


@pytest.mark.parametrize("servers", [True, False])
async def test_a_cut_off_model_stream_fails_the_run_only_with_servers(servers):
    tc = {"index": 0, "id": "c1", "function": {"name": "web__echo", "arguments": "{}"}}
    body = f"data: {json.dumps({'choices': [{'delta': {'tool_calls': [tc]}}]})}\n\n"
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text=body))
    )
    agent = OpenAICompatAdapter("http://llm/v1", "m", client=http)
    async with web(agent) if servers else client(agent) as c:
        ev = await say(c)
    assert ev[-1]["type"] == ("RUN_ERROR" if servers else "RUN_FINISHED")
    assert ("TOOL_CALL_END" in [e["type"] for e in ev]) == (not servers)
    assert results(ev) == []
