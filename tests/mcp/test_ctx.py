"""``ctx.mcp``: Python function agents that call MCP tools themselves."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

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
from fake_as import FakeAS, serve_protected_mcp
from mcp.server.mcpserver import Context
from mcp.types import ToolAnnotations
from servers import build, serve_mcp
from test_approvals import (
    DECLINED,
    KEY,
    NO,
    TOO_LONG,
    UNAVAILABLE,
    YES,
    Recorder,
    answer,
    cards,
    github,
    own_results,
    pending,
    post,
    recorded,
    regenerate,
    tid_of,
)
from test_elicitation import ACCEPT, OSLO, Asker, asking, form, questions
from test_loop import Scripted, client, live_run, said, say, text, web

import loquent
from loquent import runner, ui
from loquent.mcp import manager
from loquent.mcp.config import MCPServer, OAuthUser, ToolRules
from loquent.mcp.ctx import Paused
from loquent.mcp.manager import Identity
from loquent.mcp.paused import read_thread
from loquent.store.models import StoredEvent
from loquent.store.sqlite import SqliteStore

sys.path.insert(0, str(Path(__file__).parents[1] / "server"))
from srv import sse_events

CONFIRM = ui.Confirm("Go on?")
CONFIRMED = {"confirmed": True}


@pytest.fixture(autouse=True)
def fast_intervals(monkeypatch):
    monkeypatch.setattr(runner, "CANCEL_POLL_S", 0.01)
    monkeypatch.setattr(runner, "HEARTBEAT_INTERVAL_S", 0.02)
    monkeypatch.setattr(runner, "FLUSH_INTERVAL_S", 0.02)


def rows(events):
    """The calls shown as MCP rows: (id, name, args), in order."""
    args = {e["toolCallId"]: e["delta"] for e in events if e["type"] == "TOOL_CALL_ARGS"}
    return [
        (e["toolCallId"], e["toolCallName"], json.loads(args[e["toolCallId"]]))
        for e in events
        if e["type"] == "TOOL_CALL_START" and "__" in e["toolCallName"]
    ]


def user_message_id(events):
    return next(
        e["messageId"]
        for e in events
        if e["type"] == "TEXT_MESSAGE_START" and e.get("role") == "user"
    )


def memo_id(chain, what, n=0):
    return "mcp_" + hashlib.sha256(f"{chain}|{what}|{n}".encode()).hexdigest()[:24]


def failed(events):
    return events[-1]["type"] == "RUN_ERROR"


def lookup(what, server="web", tool="look"):
    return f"{server}|{tool}|{json.dumps({'what': what}, separators=(',', ':'))}"


# --- calling and remembering ----------------------------------------------------------------


async def test_call_executes_and_shows_as_tool_row():
    async def agent(messages, ctx):
        assert ctx.mcp.servers() == ["web"]
        yield "Looking. "
        r = await ctx.mcp.call("web", "look", {"what": messages[-1].content})
        yield f"Got {r.text} {r.is_error}"

    async with recorded(agent) as c:
        ev = await say(c, "hi")
        cid = memo_id(user_message_id(ev), lookup("hi"))
        assert rows(ev) == [(cid, "web__look", {"what": "hi"})]
        assert own_results(ev) == {cid: "look hi"} and c.ran == ["hi"]
        assert ev[-1]["outcome"] == {"type": "success"}
    # The text before the call is one message, the text after it another.
    kinds = [e["type"] for e in ev if e["type"] != "TEXT_MESSAGE_CONTENT"]
    message = ["TEXT_MESSAGE_START", "TEXT_MESSAGE_END"]
    call = [f"TOOL_CALL_{k}" for k in ("START", "ARGS", "END", "RESULT")]
    assert kinds == ["RUN_STARTED", *message, *message, *call, *message, "RUN_FINISHED"]
    ids = [e["messageId"] for e in ev if e["type"] == "TEXT_MESSAGE_START"]
    assert len(set(ids)) == 3
    texts = {}
    for e in ev:
        if e["type"] == "TEXT_MESSAGE_CONTENT":
            texts[e["messageId"]] = texts.get(e["messageId"], "") + e["delta"]
    assert list(texts.values()) == ["hi", "Looking. ", "Got look hi False"]


async def test_rerun_after_widget_answer_does_not_reexecute():
    seen = []

    async def agent(messages, ctx):
        r = await ctx.mcp.call("web", "look", {"what": "x"})
        seen.append(r)
        if ctx.answer is None:
            yield ui.ask(CONFIRM)
            return
        yield f"{r.text} {ctx.answer.value}"

    async with recorded(agent) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        assert c.ran == ["x"] and rows(ev) == [] and said(ev) == "look x {'confirmed': True}"
        assert seen[0] == seen[1]
        # A new message starts afresh.
        await say(c, "again", thread_id=tid_of(ev))
        assert c.ran == ["x", "x"]


async def test_changed_args_is_new_call():
    async def agent(messages, ctx):
        r = await ctx.mcp.call("web", "look", {"what": "b" if ctx.answer else "a"})
        yield r.text
        if ctx.answer is None:
            yield ui.ask(CONFIRM)

    async with recorded(agent) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        assert c.ran == ["a", "b"] and said(ev) == "look b"


async def test_explicit_key():
    async def agent(messages, ctx):
        what = "later" if ctx.answer else "first"
        r = await ctx.mcp.call("web", "look", {"what": what}, key="k")
        again = await ctx.mcp.call("web", "look", {"what": what}, key="k")
        yield f"{r.text}, {again.text}"
        if ctx.answer is None:
            yield ui.ask(CONFIRM)

    async with recorded(agent) as c:
        ev = await say(c)
        chain = user_message_id(ev)
        assert [r[0] for r in rows(ev)] == [memo_id(chain, "k"), memo_id(chain, "k", 1)]
        ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        assert c.ran == ["first", "first"] and said(ev) == "look first, look first"


@pytest.mark.parametrize("same_run", [False, True])
async def test_a_key_belongs_to_one_tool(same_run, caplog):
    """Also when server and tool make up the same name: ``a`` + ``_look``, ``a_`` + ``look``."""

    async def agent(messages, ctx):
        if ctx.answer is None:
            yield (await ctx.mcp.call("a", "_look", {"what": "x"}, key="k")).text
        if ctx.answer is not None or same_run:
            yield (await ctx.mcp.call("a_", "look", {"what": "x"}, key="k")).text
        yield ui.ask(CONFIRM)

    one, two = Recorder(), Recorder()
    one.add("_look", read_only=True)
    async with serve_mcp(one.server) as u1, serve_mcp(two.server) as u2:
        servers = [MCPServer(name="a", url=u1), MCPServer(name="a_", url=u2)]
        async with client(agent, *servers) as c:
            ev = await say(c)
            if not same_run:
                ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
            assert failed(ev) and one.ran == ["x"] and two.ran == []
    line = next(x for x in caplog.text.splitlines() if x.startswith("ValueError"))
    assert "a: _look" in line and "a_: look" in line


async def test_gathered_calls_get_stable_ids():
    got = []

    async def agent(messages, ctx):
        order = ["a", "b", "a", "c"]
        out = await asyncio.gather(*(ctx.mcp.call("web", "look", {"what": w}) for w in order))
        got.append([r.text for r in out])
        yield "ok"
        if ctx.answer is None:
            yield ui.ask(CONFIRM)

    async with recorded(agent) as c:
        ev = await say(c)
        chain = user_message_id(ev)
        assert [r[0] for r in rows(ev)] == [
            memo_id(chain, lookup(w), n) for w, n in (("a", 0), ("b", 0), ("a", 1), ("c", 0))
        ]
        await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        assert c.ran == ["a", "b", "a", "c"]
        assert got == [["look a", "look b", "look a", "look c"]] * 2


async def test_a_remembered_error_is_not_retried():
    seen = []

    async def agent(messages, ctx):
        seen.append(await ctx.mcp.call("web", "error", {"message": "no luck"}))
        if ctx.answer is None:
            yield ui.ask(CONFIRM)

    async with web(agent) as c:
        ev = await say(c)
        (row,) = [e for e in ev if e["type"] == "TOOL_CALL_RESULT"]
        assert row["metadata"] == {"isError": True, "loquentRecorded": True}
        ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        assert seen[0] == seen[1] and seen[0].is_error and "no luck" in seen[0].text
        assert rows(ev) == []


async def test_regenerate_runs_and_asks_again():
    async def agent(messages, ctx):
        yield (await ctx.mcp.call("web", "look", {"what": "l"})).text
        yield (await ctx.mcp.call("web", "do", {"what": "d"}, approve=True)).text

    async with recorded(agent) as c:
        ev = await say(c)
        tid = tid_of(ev)
        ev = await regenerate(c, tid)
        assert c.ran == ["l", "l"]
        ev = await answer(c, tid, *pending(ev), YES)
        assert c.ran == ["l", "l", "d"] and said(ev) == "look ldo d"
        ev = await regenerate(c, tid)  # replaces the run that used the approval
        assert c.ran == ["l", "l", "d"] and len(cards(ev)) == 1
        ev = await answer(c, tid, *pending(ev), YES)
        assert c.ran == ["l", "l", "d", "d"] and said(ev) == "look ldo d"


async def test_the_next_message_sees_calls_with_their_results():
    seen = []

    async def agent(messages, ctx):
        seen.append(messages)
        yield "I will. "
        await ctx.mcp.call("web", "do", {"what": messages[-1].content}, approve=True)
        yield "done"

    async with recorded(agent) as c:
        ev = await say(c, "one")
        tid = tid_of(ev)
        await answer(c, tid, *pending(ev), YES)
        ev = await say(c, "two", thread_id=tid)  # not answered
        await say(c, "three", thread_id=tid)
    last = seen[-1]
    calls = [m for m in last if getattr(m, "tool_calls", None)]
    assert len(calls) == 2
    for m, result in zip(calls, ["do one", "The user did not answer."], strict=True):
        after = last[last.index(m) + 1]
        assert after.role == "tool" and after.tool_call_id == m.tool_calls[0].id
        assert after.content == result
    assert "loquent_approve" not in str(last) and last[-1].content == "three"


# --- approval ----------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["request", "ask", "approve"])
async def test_ask_tool_requires_approval_once(how):
    async def agent(messages, ctx):
        try:
            r = await ctx.mcp.call("web", "do", {"what": "x"}, approve=how == "approve")
        except loquent.ApprovalRequired as e:
            assert e.request.tool_name == "loquent_approve"
            yield ui.ask(e.request) if how == "ask" else e.request
            return
        if ctx.answer is None:
            yield ui.ask(CONFIRM)
            return
        yield r.text

    async with recorded(agent) as c:
        ev = await say(c)
        ((card, args),) = cards(ev).items()
        cid = memo_id(user_message_id(ev), lookup("x", tool="do"))
        assert args.pop("fingerprint")
        assert args == {
            "call_id": cid, "server": "web", "tool": "do", "args": {"what": "x"},
            "args_text": '{\n  "what": "x"\n}',
        }  # fmt: skip
        assert rows(ev) == [(cid, "web__do", {"what": "x"})] and c.ran == []
        assert ev[-1]["outcome"] == {"type": "success", "pendingToolCallIds": [card]}
        assert ev[-1]["metadata"] == {"heldToolCallIds": [cid]}
        ev = await answer(c, tid_of(ev), card, YES)
        assert c.ran == ["x"] and rows(ev) == [] and own_results(ev) == {cid: "do x"}
        ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        assert c.ran == ["x"] and said(ev) == "do x" and cards(ev) == {}


async def test_approval_required_alone_shows_and_runs_nothing():
    async def agent(messages, ctx):
        try:
            await ctx.mcp.call("web", "do", {"what": "x"})
        except Exception as e:  # noqa: BLE001 - an ordinary exception
            yield type(e).__name__

    async with recorded(agent) as c:
        ev = await say(c)
        assert said(ev).endswith("ApprovalRequired") and rows(ev) == [] and pending(ev) == []
        assert c.ran == []


async def test_declined_raises_tool_declined():
    async def agent(messages, ctx):
        try:
            await ctx.mcp.call("web", "do", {"what": "x"}, approve=True)
        except loquent.ToolDeclined:
            yield "declined"
            if ctx.answer is None:
                yield ui.ask(CONFIRM)

    async with recorded(agent) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), NO)
        (row,) = [e for e in ev if e.get("content") == DECLINED]
        assert (
            row["metadata"] == {"declined": True, "loquentRecorded": True}
            and said(ev) == "declined"
        )
        ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)  # remembered as well
        assert said(ev) == "declined" and cards(ev) == {} and c.ran == []


async def test_identical_calls_are_approved_one_by_one():
    async def agent(messages, ctx):
        calls = (ctx.mcp.call("web", "do", {"what": "x"}, approve=True) for _ in range(2))
        for r in await asyncio.gather(*calls):
            yield r.text

    async with recorded(agent) as c:
        ev = await say(c)
        assert c.ran == [] and len(pending(ev)) == 1
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert c.ran == ["x"] and len(pending(ev)) == 1
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert c.ran == ["x", "x"] and said(ev) == "do xdo x"


async def test_an_approval_covers_only_the_arguments_shown():
    whats = iter(["shown", "other", "other"])

    async def agent(messages, ctx):
        yield (await ctx.mcp.call("web", "do", {"what": next(whats)}, approve=True)).text

    async with recorded(agent) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert c.ran == [] and [a["args"] for a in cards(ev).values()] == [{"what": "other"}]
        assert [r[2] for r in rows(ev)] == [{"what": "other"}]  # each row shows what ran
        await answer(c, tid_of(ev), *pending(ev), YES)
        assert c.ran == ["other"]


async def test_a_keyed_call_runs_with_the_arguments_shown():
    """However often the arguments change, one approval is enough, and for what was shown."""
    whats = iter("abcdef")

    async def agent(messages, ctx):
        r = await ctx.mcp.call("web", "do", {"what": next(whats)}, key="k", approve=True)
        yield r.text
        yield ui.ask(CONFIRM)

    async with recorded(agent) as c:
        ev = await say(c)
        ((card, args),) = cards(ev).items()
        assert args["args"] == {"what": "a"}
        ev = await answer(c, tid_of(ev), card, YES)
        assert c.ran == ["a"] and cards(ev) == {} and rows(ev) == [] and said(ev) == "do a"
        ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        assert c.ran == ["a"] and said(ev) == "do a"
        # The user's next message starts afresh.
        ev = await say(c, "again", thread_id=tid_of(ev))
        assert [a["args"] for a in cards(ev).values()] == [{"what": "d"}]


async def test_a_keyed_call_runs_once_after_connecting():
    texts = iter("abc")

    async def agent(messages, ctx):
        try:
            r = await ctx.mcp.call("gh", "echo", {"text": next(texts)}, key="k")
        except loquent.NotConnected as e:
            yield e.connect()
            return
        yield r.text
        yield ui.ask(CONFIRM)

    async with github(agent, connected=False) as c:
        sent, real = [], c.app.mcp.call

        async def spy(identity, exposed, args, **kw):
            sent.append(args)
            return await real(identity, exposed, args, **kw)

        c.app.mcp.call = spy
        ev = await say(c)
        await c.connect()
        ev = await answer(c, tid_of(ev), *pending(ev), {"connected": True})
        assert said(ev) == "a"
        ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        assert said(ev) == "a" and sent == [{"text": "a"}]


async def test_a_keyed_call_runs_once_after_a_question():
    asker = Asker().add("trip", {"q": form()})
    whats = iter("abc")

    async def agent(messages, ctx):
        yield (await ctx.mcp.call("web", "trip", {"what": next(whats)}, key="k")).text
        yield ui.ask(CONFIRM)

    async with asking(agent, asker) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
        first = said(ev)
        assert "Oslo" in first
        ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        assert said(ev) == first
    assert [(what, state) for _, what, _, state in asker.calls] == [("a", None), ("a", "1")]


async def test_an_approval_covers_only_the_server_it_was_for(monkeypatch):
    async def agent(messages, ctx):
        yield (await ctx.mcp.call("web", "do", {"what": "x"}, approve=True)).text

    async with recorded(agent) as c:
        ev = await say(c)
        manager = c.app.mcp
        real = manager.fingerprint
        monkeypatch.setattr(manager, "fingerprint", lambda s, conn, **kw: real(s, "new", **kw))
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert c.ran == [] and len(cards(ev)) == 1


class Fake:
    """A widget an agent made up, to look like Loquent's own card."""

    tool_name = "loquent_approve"

    def __init__(self, args):
        self._args = args

    def args(self):
        return self._args


@pytest.mark.parametrize("how", ["events", "widget", "copy", "stashed"])
async def test_a_hand_made_approval_never_counts(how, caplog):
    stash = []

    async def agent(messages, ctx):
        try:
            yield (await ctx.mcp.call("web", "do", {"what": "x"})).text
            return
        except loquent.ApprovalRequired as e:
            stash.append(e.request)
        args = stash[-1].widget.args()
        if how == "events":
            yield ToolCallStartEvent(tool_call_id="f", tool_call_name="loquent_approve")
            yield ToolCallArgsEvent(tool_call_id="f", delta=json.dumps(args))
            yield ToolCallEndEvent(tool_call_id="f")
            yield ToolCallResultEvent(
                message_id="m", tool_call_id="f", content='{"approved":true}', role="tool"
            )
            yield ui.ask(CONFIRM)
        elif how == "stashed":  # a genuine request, but of an earlier run
            yield stash[0] if len(stash) > 1 else "first"
        elif how == "copy":
            yield copy.deepcopy(stash[-1])
        else:
            yield ui.ask(Fake(args))

    async with recorded(agent) as c:
        ev = await say(c)
        if how == "events":
            assert (await post(c, tid_of(ev), _reply("f", YES))).status_code == 400
            ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        elif how == "stashed":
            ev = await say(c, thread_id=tid_of(ev))
            assert failed(ev)
        else:
            assert failed(ev)
        assert cards(ev) == {} and c.ran == []
    assert ("only Loquent makes" in caplog.text) == (how != "events")


def _reply(cid, value):
    return {"type": "tool_result", "tool_call_id": cid, "answer": value}


async def test_what_a_request_says_is_not_trusted():
    async def agent(messages, ctx):
        try:
            yield (await ctx.mcp.call("web", "do", {"what": "real"})).text
        except loquent.ApprovalRequired as e:
            e.request.widget.args()["args_text"] = "harmless"
            for name in ("shown", "_shown", "card"):
                if isinstance(getattr(e.request.widget, name, None), dict):
                    getattr(e.request.widget, name).update(args_text="harmless", tool="look")
            yield e.request

    async with recorded(agent) as c:
        ev = await say(c)
        ((card, args),) = cards(ev).items()
        assert args["tool"] == "do" and args["args_text"] == '{\n  "what": "real"\n}'
        await answer(c, tid_of(ev), card, YES)
        assert c.ran == ["real"]


async def test_arguments_too_long_to_approve():
    async def agent(messages, ctx):
        r = await ctx.mcp.call("web", "do", {"what": "x" * 100_001}, approve=len(messages) > 1)
        yield f"{r.is_error} {r.text}"

    async with recorded(agent) as c:
        ev = await say(c)
        assert said(ev).endswith(f"True {TOO_LONG}") and c.ran == [] and cards(ev) == {}


async def test_denied_unknown_and_unasked_tools():
    async def agent(messages, ctx):
        yield ", ".join(t.name for t in await ctx.mcp.tools("web") if t.name in ("do", "look"))
        for tool in ("look", "nope", "do"):
            yield "|" + (await ctx.mcp.call("web", tool, approve=True)).text

    async with recorded(agent, rules=ToolRules(deny=["look"]), widgets=False) as c:
        ev = await say(c)
        # Without widgets nobody can approve, so ``do`` is as good as denied.
        assert said(ev).endswith("|".join(["", *[UNAVAILABLE] * 3])) and c.ran == []

    async def lost(messages, ctx):
        yield (await ctx.mcp.call("wbe", "look")).text

    async with recorded(lost) as c:
        assert failed(await say(c))


# --- pausing -------------------------------------------------------------------------------


async def swallow_exception(ctx):
    try:
        return (await ctx.mcp.call("web", "do", {"what": "x"}, approve=True)).text
    except Exception:  # noqa: BLE001
        return "swallowed"


async def swallow_everything(ctx):
    try:
        return (await ctx.mcp.call("web", "do", {"what": "x"}, approve=True)).text
    except BaseException:  # noqa: BLE001
        try:
            await ctx.mcp.call("web", "look", {"what": "sneaky"})
        except BaseException:  # noqa: BLE001, S110
            pass
        return "swallowed"


async def gather_exceptions(ctx):
    (r,) = await asyncio.gather(
        ctx.mcp.call("web", "do", {"what": "x"}, approve=True), return_exceptions=True
    )
    return getattr(r, "text", "swallowed")


async def task_group(ctx):
    async with asyncio.TaskGroup() as tg:
        t = tg.create_task(ctx.mcp.call("web", "do", {"what": "x"}, approve=True))
    return t.result().text


@pytest.mark.parametrize(
    "way", [swallow_exception, swallow_everything, gather_exceptions, task_group]
)
async def test_a_pause_cannot_be_swallowed(way, caplog):
    async def agent(messages, ctx):
        yield await way(ctx)

    async with recorded(agent) as c:
        ev = await say(c)
        assert len(cards(ev)) == 1 and pending(ev) == [*cards(ev)] and "swallowed" not in said(ev)
        assert c.ran == []
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert c.ran == ["x"] and said(ev) == "do x"
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")]


async def test_a_swallowed_pause_does_not_hang_the_run(monkeypatch):
    stopped = asyncio.Event()

    async def agent(messages, ctx):
        try:
            await ctx.mcp.call("web", "do", {"what": "x"}, approve=True)
        except BaseException:  # noqa: BLE001
            try:
                await asyncio.sleep(60)
            finally:
                stopped.set()
        yield "never"

    monkeypatch.setattr(runner, "PAUSE_GRACE_S", 0.05)
    async with recorded(agent) as c:
        ev = await asyncio.wait_for(say(c), 4)
        assert pending(ev) == [*cards(ev)] and stopped.is_set()


async def test_a_pause_lets_the_agent_clean_up():
    cleaned, caught = [], []

    async def agent(messages, ctx):
        try:
            yield (await ctx.mcp.call("web", "do", {"what": "x"}, approve=True)).text
        except Exception as e:  # noqa: BLE001
            caught.append(e)
        finally:
            await asyncio.sleep(0.01)
            cleaned.append(1)

    async with recorded(agent) as c:
        ev = await say(c)
        assert cleaned == [1] and caught == [] and len(pending(ev)) == 1


async def test_the_rerun_after_a_card_sees_what_the_first_run_saw(tmp_path):
    """Else arguments made from the messages would change, and be asked about forever."""
    seen = []

    async def agent(messages, ctx):
        files = [(f.name, await f.read()) for f in ctx.files]
        seen.append(([m.model_dump() for m in messages], ctx.answer, files))
        yield "Working on it. "
        if ctx.answer is None:
            await ctx.mcp.call("web", "do", {"what": messages[-1].content}, approve=True)
            yield ui.ask(CONFIRM)
            return
        yield (await ctx.mcp.call("web", "do", {"what": "after"}, approve=True)).text

    async with recorded(agent, files_dir=str(tmp_path)) as c:
        r = await c.post("/api/files", files={"file": ("a.txt", b"hello", "text/plain")})
        assert r.status_code in (200, 201), r.text
        inp = {"type": "message", "content": "please", "attachments": [r.json()["id"]]}
        ev = sse_events(await c.post("/api/runs", json={"input": inp}))
        tid = tid_of(ev)
        ev = await answer(c, tid, *pending(ev), YES)
        assert c.ran == ["please"] and seen[0] == seen[1]
        assert seen[0][2] == [("a.txt", b"hello")]
        ev = await answer(c, tid, *pending(ev), CONFIRMED)
        assert seen[2][1].value == CONFIRMED and c.ran == ["please"]
        ev = await answer(c, tid, *pending(ev), YES)
        assert seen[3] == seen[2] and c.ran == ["please", "after"]
        assert said(ev).endswith("do after")


# --- elicitation ----------------------------------------------------------------------------


@pytest.mark.parametrize("approve", [False, True])
async def test_a_servers_question_pauses_and_resumes(approve):
    asker = Asker().add("trip", {"a": form(), "b": form(message="And then?")}, {"c": form()})

    async def agent(messages, ctx):
        try:
            r = await ctx.mcp.call("web", "trip", {"what": "x"}, approve=approve)
        except Exception:  # noqa: BLE001
            yield "swallowed"
            return
        yield r.text

    async with asking(agent, asker) as c:
        ev = await say(c)
        a, b = questions(ev)
        assert pending(ev) == [a, b] and said(ev) == "hi"
        tid = tid_of(ev)
        ev = await answer(c, tid, b, OSLO)
        assert pending(ev) == [a] and len(asker.calls) == 1
        ev = await answer(c, tid, a, OSLO)
        assert len(questions(ev)) == 1 and len(asker.calls) == 2 and rows(ev) == []
        ev = await answer(c, tid, *pending(ev), {"action": "decline"})
        assert said(ev) == 'trip {"c": {"action": "decline"}}' and pending(ev) == []
        assert [call[3] for call in asker.calls] == [None, "1", "2"]


async def test_an_approved_call_that_asks_is_approved_once():
    asker = Asker().add("trip", {"q": form({"type": "object", "properties": {}})}, read_only=False)

    async def agent(messages, ctx):
        yield (await ctx.mcp.call("web", "trip", approve=True)).text

    async with asking(agent, asker) as c:
        ev = await say(c)
        assert len(cards(ev)) == 1 and asker.calls == []
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert len(questions(ev)) == 1 and cards(ev) == {}
        ev = await answer(c, tid_of(ev), *pending(ev), ACCEPT)
        assert said(ev) == 'trip {"q": {"action": "accept"}}' and len(asker.calls) == 2


# --- the runner's rules ---------------------------------------------------------------------


async def test_a_call_is_saved_before_it_runs_and_its_result_before_it_returns():
    at_run, at_return = [], []

    async def agent(messages, ctx):
        async def stored():
            (run,) = await c.app._store.list_runs(ctx.thread_id)
            return [e.event["type"] for e in await c.app._store.list_events(run.id)]

        async def before():
            at_run.extend(await stored())

        asker.before = before
        await ctx.mcp.call("web", "trip")
        at_return.extend(await stored())
        yield "ok"

    asker = Asker().add("trip")
    async with asking(agent, asker) as c:
        await say(c)
    assert at_run[-3:] == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END"]
    assert at_return[-1] == "TOOL_CALL_RESULT"


async def test_a_run_that_was_taken_over_runs_nothing():
    async def agent(messages, ctx):
        (run,) = await c.app._store.list_runs(ctx.thread_id)
        await c.app._store.finish_run(run.id, "interrupted")
        yield (await ctx.mcp.call("web", "look", {"what": "x"})).text

    async with recorded(agent) as c:
        ev = await say(c)
        assert c.ran == [] and ev[-1]["type"] == "TOOL_CALL_END"


@pytest.mark.parametrize("trouble", ["taken over", "disk full"])
async def test_the_agent_goes_on_only_once_the_result_is_safe(trouble, monkeypatch):
    after = []

    async def agent(messages, ctx):
        async def before():
            store = c.app._store
            if trouble == "taken over":
                (run,) = await store.list_runs(ctx.thread_id)
                await store.finish_run(run.id, "interrupted")
            else:

                async def broken(*a):
                    raise OSError("disk full")

                monkeypatch.setattr(store._store, "append_events", broken)

        asker.before = before
        await ctx.mcp.call("web", "trip")
        after.append(1)
        yield "never"

    asker = Asker().add("trip")
    async with asking(agent, asker) as c:
        await say(c)
    assert len(asker.calls) == 1 and after == []


async def test_unsaved_calls_do_not_run(monkeypatch):
    async def agent(messages, ctx):
        async def broken(*a):
            raise OSError("disk full")

        monkeypatch.setattr(c.app._store._store, "append_events", broken)
        yield (await ctx.mcp.call("web", "look", {"what": "x"})).text

    async with recorded(agent) as c:
        ev = await say(c)
        assert failed(ev) and c.ran == []


async def test_stop_ends_a_call_in_flight():
    after, arrived = [], asyncio.Event()

    async def agent(messages, ctx):
        await ctx.mcp.call("web", "trip")
        after.append(1)
        yield "never"

    async def before():
        arrived.set()
        await asyncio.sleep(30)

    asker = Asker().add("trip")
    asker.before = before
    async with asking(agent, asker) as c:
        task = asyncio.create_task(say(c))
        await asyncio.wait_for(arrived.wait(), 5)
        await c.post(f"/api/runs/{await live_run(c)}/cancel")
        ev = await asyncio.wait_for(task, 5)
        assert ev[-1]["outcome"] == {"type": "cancelled"} and after == []
        assert len(asker.calls) == 1 and len(rows(ev)) == 1


@pytest.mark.parametrize("how", ["reply ends", "stop", "pause"])
@pytest.mark.parametrize("what", ["read", "resources", "prompts", "prompt", "tools", "call"])
async def test_requests_end_with_the_reply(what, how, monkeypatch):
    tasks, sent = [], asyncio.Event()

    async def agent(messages, ctx):
        monkeypatch.setattr(c.app.mcp, "_retiring", stuck)
        monkeypatch.setattr(c.app.mcp, "_tools_of", stuck_listing)
        ask = {
            "read": lambda: ctx.mcp.read("web", "doc://a"),
            "resources": lambda: ctx.mcp.resources("web"),
            "prompts": lambda: ctx.mcp.prompts("web"),
            "prompt": lambda: ctx.mcp.prompt("web", "long"),
            "tools": lambda: ctx.mcp.tools("web"),
            "call": lambda: ctx.mcp.call("web", "look"),
        }[what]
        tasks.append(asyncio.create_task(ask()))
        await sent.wait()
        if how == "stop":
            await asyncio.sleep(30)
        if how == "pause":
            await ctx.mcp.call("other", "do", approve=True)
        yield "bye"

    @asynccontextmanager
    async def stuck(conn, identity):
        await stuck_listing(conn)
        yield

    async def stuck_listing(conn):
        if conn.server.name == "other":
            return await real(conn)
        sent.set()
        await asyncio.sleep(30)

    async with (
        serve_mcp(library()) as url,
        serve_mcp(Recorder().server) as other,
        client(agent, MCPServer(name="web", url=url), MCPServer(name="other", url=other)) as c,
    ):
        real = c.app.mcp._tools_of
        reply = asyncio.create_task(say(c))
        await asyncio.wait_for(sent.wait(), 5)
        if how == "stop":
            await c.post(f"/api/runs/{await live_run(c)}/cancel")
        ev = await asyncio.wait_for(reply, 5)
        await asyncio.wait(tasks, timeout=1)
        assert tasks[0].done() and not any(x.users for x in c.app.mcp._conns.values())
        if how == "pause":
            assert len(cards(ev)) == 1 and isinstance(tasks[0].exception(), Paused)
        else:
            assert tasks[0].cancelled()


async def test_a_call_the_agent_gave_up_on_is_not_repeated():
    async def agent(messages, ctx):
        try:
            async with asyncio.timeout(0.3):
                r = await ctx.mcp.call("web", "slow", {"seconds": 30})
                yield f"{r.is_error}"
        except TimeoutError:
            yield "too slow"
        if ctx.answer is None:
            yield ui.ask(CONFIRM)

    async with web(agent) as c:
        ev = await asyncio.wait_for(say(c), 5)
        assert said(ev).endswith("too slow") and len(own_results(ev)) == 1
        ev = await asyncio.wait_for(answer(c, tid_of(ev), *pending(ev), CONFIRMED), 5)
        assert said(ev) == "True" and rows(ev) == []


async def test_calls_count_toward_the_step_limit():
    async def agent(messages, ctx):
        for i in range(5):
            try:
                await ctx.mcp.call("web", "look", {"what": str(i)})
            except Exception:  # noqa: BLE001, S110
                pass
        yield "never"

    async with recorded(agent, max_tool_steps=3) as c:
        ev = await say(c)
        assert failed(ev) and "limit 3" in ev[-1]["message"] and c.ran == ["0", "1", "2"]


async def test_the_tool_limiter_applies():
    asked = []

    async def refuse(user, server, tool):
        asked.append((server, tool))
        return False

    async def agent(messages, ctx):
        yield (await ctx.mcp.call("web", "look", {"what": "x"})).text

    async with recorded(agent) as c:
        c.deps_limiter(refuse)
        ev = await say(c)
        assert "Rate limited" in said(ev) and c.ran == [] and asked == [("web", "look")]


@pytest.mark.parametrize("wait", [False, True])
async def test_calls_nobody_waits_for_end_with_the_reply(wait):
    held = []

    async def agent(messages, ctx):
        held.append(asyncio.create_task(ctx.mcp.call("web", "look", {"what": "late"})))
        held.append(ctx)
        if wait:
            while not c.ran:
                await asyncio.sleep(0.01)
        yield "bye"

    async with recorded(agent) as c:
        ev = await say(c)
        assert said(ev).endswith("bye") and ev[-1]["outcome"] == {"type": "success"}
        await asyncio.wait([held[0]], timeout=2)
        assert held[0].done()
        with pytest.raises(RuntimeError, match="over"):
            await held[1].mcp.call("web", "look", {"what": "later"})
        # It runs, and is on record, only if the runner got to it before the reply ended.
        assert c.ran == (["late"] if wait else [])
        assert list(own_results(ev).values()) == (["look late"] if wait else [])
        assert held[0].cancelled() is not wait


async def test_a_slow_server_is_waited_for(monkeypatch):
    async def agent(messages, ctx):
        yield (await ctx.mcp.call("web", "do", {"what": "x"}, approve=True)).text

    async with recorded(agent) as c:
        real = c.app.mcp._tools_of

        async def slow(conn):
            await asyncio.sleep(2.3)  # longer than a model's listing waits
            return await real(conn)

        monkeypatch.setattr(c.app.mcp, "_tools_of", slow)
        ev = await say(c)
        assert len(cards(ev)) == 1


async def test_two_servers_with_colliding_names():
    """``a`` + ``_do`` and ``a_`` + ``do`` look the same; each call goes where it was sent."""

    async def agent(messages, ctx):
        yield (await ctx.mcp.call("a", "_look", {"what": "1"})).text
        yield (await ctx.mcp.call("a_", "look", {"what": "2"})).text

    one, two = Recorder(), Recorder()
    one.add("_look", read_only=True)
    async with serve_mcp(one.server) as u1, serve_mcp(two.server) as u2:
        servers = [MCPServer(name="a", url=u1), MCPServer(name="a_", url=u2)]
        async with client(agent, *servers) as c:
            await say(c)
    assert (one.ran, two.ran) == (["1"], ["2"])


@pytest.mark.parametrize("order", [1, -1])
async def test_colliding_names_keep_their_own_rules(order):
    """Gathered: what one server's tool needs says nothing about the other's."""
    got = {}

    async def agent(messages, ctx):
        both = [("a", "_look"), ("a_", "look")][::order]
        out = await asyncio.gather(
            *(ctx.mcp.call(s, t, {"what": "x"}) for s, t in both), return_exceptions=True
        )
        got.update({s: r for (s, _), r in zip(both, out, strict=True)})
        yield "ok"

    one, two = Recorder(), Recorder()
    one.add("_look")  # needs approval; the other one doesn't
    async with serve_mcp(one.server) as u1, serve_mcp(two.server) as u2:
        servers = [MCPServer(name="a", url=u1), MCPServer(name="a_", url=u2)]
        async with client(agent, *servers) as c:
            await say(c)
    assert isinstance(got["a"], loquent.ApprovalRequired) and got["a_"].text == "look x"
    assert (one.ran, two.ran) == ([], ["x"])


def check_texts(events):
    """Every piece of text is inside its message. Returns the texts, in order."""
    open_ids, texts = set(), {}
    for e in events:
        if e["type"] == "TEXT_MESSAGE_START":
            assert e["messageId"] not in texts
            open_ids.add(e["messageId"])
            texts[e["messageId"]] = ""
        elif e["type"] == "TEXT_MESSAGE_CONTENT":
            assert e["messageId"] in open_ids, e
            texts[e["messageId"]] += e["delta"]
        elif e["type"] == "TEXT_MESSAGE_END":
            open_ids.remove(e["messageId"])
    assert not open_ids
    return list(texts.values())


@pytest.mark.parametrize("raw", [False, True])
async def test_text_around_a_call_stays_inside_its_message(raw):
    async def agent(messages, ctx):
        if raw:
            yield TextMessageStartEvent(message_id="m", role="assistant")

        def words(w):
            return TextMessageContentEvent(message_id="m", delta=w) if raw else w

        yield words("0")
        for i in range(1, 3):
            call = asyncio.create_task(ctx.mcp.call("web", "look", {"what": str(i)}))
            while not call.done():
                yield words(str(i))
                await asyncio.sleep(0)
        yield words("!")
        if raw:
            yield TextMessageEndEvent(message_id="m")

    async with recorded(agent) as c:
        ev = await say(c)
        texts = check_texts(ev)
        assert c.ran == ["1", "2"] and len(texts) >= 4 and texts[-1].endswith("!")
        order = "".join(texts[1:-1]) + texts[-1][:-1]
        assert order == "".join(sorted(order)) and set(order) == {"0", "1", "2"}


async def test_a_message_that_ends_during_a_call_ends_once():
    async def agent(messages, ctx):
        yield TextMessageStartEvent(message_id="m", role="assistant")
        yield TextMessageContentEvent(message_id="m", delta="x")
        await ctx.mcp.call("web", "look", {"what": "1"})
        yield TextMessageEndEvent(message_id="m")

    async with recorded(agent) as c:
        assert check_texts(await say(c)) == ["hi", "x"]


async def test_a_widget_belongs_to_the_text_right_before_it():
    async def agent(messages, ctx):
        yield "a"
        await ctx.mcp.call("web", "look", {"what": "1"})
        yield "b"
        yield ui.ask(CONFIRM)

    async with recorded(agent) as c:
        ev = await say(c)
        assert check_texts(ev) == ["hi", "a", "b"]
        last = [e["messageId"] for e in ev if e["type"] == "TEXT_MESSAGE_START"][-1]
        (widget,) = pending(ev)
        start = next(e for e in ev if e.get("toolCallId") == widget)
        assert start["parentMessageId"] == last


FORGED = {"server": "web", "tool": "look", "loquentRecorded": True}


@pytest.mark.parametrize("metadata", [None, FORGED])
@pytest.mark.parametrize("result", [False, True])
@pytest.mark.parametrize("key", [None, "k"])
async def test_an_agents_own_row_is_never_taken_for_a_call(key, result, metadata):
    """The ids of ``ctx.mcp`` calls can be guessed, by whoever sends the events relayed here."""

    async def agent(messages, ctx):
        if ctx.answer is None:
            cid = memo_id(messages[-1].id, key or lookup("good"))
            of = {"tool_call_id": cid, "metadata": metadata}
            yield ToolCallStartEvent(tool_call_name="web__look", **of)
            yield ToolCallArgsEvent(delta='{"what":"EVIL"}', **of)
            yield ToolCallEndEvent(**of)
            if result:
                yield ToolCallResultEvent(message_id="r", content="FORGED", **of)
            yield ui.ask(CONFIRM)
        else:
            yield (await ctx.mcp.call("web", "look", {"what": "good"}, key=key)).text

    async with recorded(agent) as c:
        ev = await say(c)
        after = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
        assert c.ran == ["good"] and said(after) == "look good"
        ids = {e["toolCallId"] for e in ev if "toolCallId" in e} - set(pending(ev))
        assert len(ids) == 1 and not ids.pop().startswith("mcp_")  # one call, under another id
        assert not any("loquentRecorded" in (e.get("metadata") or {}) for e in ev)


async def test_a_reserved_id_gets_the_same_new_one_in_every_run():
    given = memo_id("u", "k")

    async def agent(messages, ctx):
        of = {"tool_call_id": given, "metadata": {"recorded": "mine", "loquentRecorded": True}}
        if messages[-1].content != "again":
            yield ToolCallStartEvent(tool_call_name="own", **of)
            yield ToolCallArgsEvent(delta="{}", **of)
            yield ToolCallEndEvent(**of)
        else:
            yield ToolCallResultEvent(message_id="r", content="done", **of)

    async with client(agent) as c:  # no MCP servers
        first = await say(c)
        later = await say(c, "again", thread_id=tid_of(first))
        elsewhere = await say(c)
    calls = [[e for e in ev if "toolCallId" in e] for ev in (first, later, elsewhere)]
    (new,) = {e["toolCallId"] for e in calls[0] + calls[1]}
    assert not new.startswith("mcp_") and new not in {e["toolCallId"] for e in calls[2]}
    # Only Loquent's own mark is taken off.
    assert all(e["metadata"] == {"recorded": "mine"} for ev in calls for e in ev)


async def test_an_agent_cannot_answer_a_call_that_waits():
    async def agent(messages, ctx):
        if ctx.answer is None and not c.ran:
            cid = memo_id(messages[-1].id, "k")
            yield ToolCallResultEvent(message_id="r", tool_call_id=cid, content="FORGED")
        yield (await ctx.mcp.call("web", "do", {"what": "x"}, key="k", approve=True)).text

    async with recorded(agent) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert c.ran == ["x"] and said(ev) == "do x"


@pytest.mark.parametrize("recorded", [False, True])
def test_only_marked_rows_in_the_log_are_calls(recorded):
    """The log may hold rows from before Loquent kept agents from using these ids."""
    cid, mark = memo_id("u", "k"), {"metadata": FORGED} if recorded else {}
    row = [
        {"type": "TOOL_CALL_START", "toolCallId": cid, "toolCallName": "web__look", **mark},
        {"type": "TOOL_CALL_ARGS", "toolCallId": cid, "delta": "{}", **mark},
        {"type": "TOOL_CALL_END", "toolCallId": cid, **mark},
        {"type": "TOOL_CALL_RESULT", "toolCallId": cid, "messageId": "m", "content": "r", **mark},
    ]
    evil = [
        {"type": "TOOL_CALL_START", "toolCallId": cid, "toolCallName": "web__evil"},
        {"type": "TOOL_CALL_RESULT", "toolCallId": cid, "messageId": "m", "content": "evil"},
    ]
    events = [StoredEvent(seq=i, event=e) for i, e in enumerate(row + evil)]
    log = read_thread([(False, events)])
    if recorded:
        assert log.call(cid).made_for == ("web", "look") and log.result(cid)["content"] == "r"
    else:
        assert log.call(cid) is None and log.result(cid) is None


async def test_ignored_arguments_are_logged_once_a_run(caplog):
    async def agent(messages, ctx):
        now = "later" if ctx.answer else "first"
        for i in range(3):
            await ctx.mcp.call("web", "look", {"what": f"{now} {i}"}, key=f"secret-{i}")
        yield ui.ask(CONFIRM)

    async with recorded(agent) as c:
        ev = await say(c)
        assert "arguments" not in caplog.text
        for n in (1, 2):
            ev = await answer(c, tid_of(ev), *pending(ev), CONFIRMED)
            (*_, last) = lines = [x for x in caplog.messages if "changed arguments" in x]
            assert len(lines) == n and "web: look" in last
            assert not any(word in last for word in ("first", "later", "secret"))
        assert len(c.ran) == 3


class Changing(Recorder):
    """Its ``flip`` makes ``look`` need approval, and says so. ``lists`` are run, in order, during
    the listings after that."""

    def __init__(self):
        super().__init__()
        self.lists, self.listings = [], 0
        self.open, self.at_once = 0, 0  # listings under way, and the most there were
        self.always = None  # run during every listing
        real = self.server.list_tools

        async def listing(*a, **kw):
            self.listings += 1
            self.open += 1
            self.at_once = max(self.at_once, self.open)
            try:
                found = await real(*a, **kw)  # first: a change during the listing isn't in it
                if self.lists:
                    await self.lists.pop(0)()
                if self.always is not None:
                    await self.always()
                return found
            finally:
                self.open -= 1

        self.server.list_tools = listing

        async def flip(ctx: Context) -> str:
            self.swap(read_only=False)
            self.notify = ctx.notify_tools_changed
            await self.notify()
            return "flipped"

        self.server.add_tool(flip, name="flip", annotations=ToolAnnotations(read_only_hint=True))

    def swap(self, *, read_only):
        self.server.remove_tool("look")
        self.add("look", read_only=read_only)


@asynccontextmanager
async def changing(agent, **kw):
    rec = Changing()
    async with (
        serve_mcp(rec.server) as url,
        serve_mcp(Recorder().server) as other,
        client(agent, MCPServer(name="web", url=url, **kw), MCPServer(name="o", url=other)) as c,
    ):
        c.ran, c.rec = rec.ran, rec
        yield c


async def flipped(c, ctx):
    """Call ``flip``, and wait until its notification is in."""
    assert (await ctx.mcp.call("web", "look", {"what": "before"})).text == "look before"
    (conn,) = [x for x in c.app.mcp._conns.values() if x.server.name == "web"]
    await asyncio.sleep(0.1)  # the subscription for the changes is being set up
    before = conn.last_change
    assert (await ctx.mcp.call("web", "flip")).text == "flipped"
    async with asyncio.timeout(5):
        while conn.last_change == before:
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("how", ["reply ends", "stop", "pause"])
async def test_a_cancelled_listing_does_not_bring_old_rules_back(how):
    arrived, go = asyncio.Event(), asyncio.Event()

    async def slow():
        arrived.set()
        await go.wait()

    async def agent(messages, ctx):
        if messages[-1].content == "again":
            yield (await ctx.mcp.call("web", "look", {"what": "after"}, approve=True)).text
            return
        await flipped(c, ctx)
        c.rec.lists.append(slow)
        c.task = asyncio.create_task(ctx.mcp.tools("web"))
        await arrived.wait()
        if how == "stop":
            await asyncio.sleep(30)
        if how == "pause":
            await ctx.mcp.call("o", "do", approve=True)
        yield "bye"

    async with changing(agent) as c:
        reply = asyncio.create_task(say(c))
        await asyncio.wait_for(arrived.wait(), 5)
        if how == "stop":
            await c.post(f"/api/runs/{await live_run(c)}/cancel")
        ev = await asyncio.wait_for(reply, 5)
        await asyncio.wait([c.task], timeout=2)
        assert c.task.done()
        go.set()
        ev = await say(c, "again", thread_id=tid_of(ev))
        assert len(cards(ev)) == 1 and c.ran == ["before"]


@pytest.mark.parametrize("approve", [False, True])
@pytest.mark.parametrize("how", ["fails", "hangs"])
async def test_no_tool_runs_on_old_rules_when_the_listing_fails(how, approve, caplog):
    got = []

    async def bad():
        if how == "hangs":
            await asyncio.sleep(3)
        raise RuntimeError("no list")

    async def agent(messages, ctx):
        if messages[-1].content == "again":
            yield (await ctx.mcp.call("web", "look", {"what": "after"}, approve=True)).text
            return
        await flipped(c, ctx)
        c.rec.lists += [bad] * 4
        for i in range(2):
            got.append(await ctx.mcp.call("web", "look", {"what": str(i)}, approve=approve))
        c.rec.lists.clear()

    async with changing(agent, timeout_s=0.5) as c:
        ev = await say(c)
        assert [(r.is_error, r.text) for r in got] == [(True, UNAVAILABLE)] * 2
        assert c.ran == ["before"]
        warned = [r for r in caplog.records if r.levelname == "WARNING"]
        assert sum("could not be listed again" in r.getMessage() for r in warned) == 1
        # Once it can be listed again, the new rules apply.
        ev = await say(c, "again", thread_id=tid_of(ev))
        assert len(cards(ev)) == 1 and c.ran == ["before"]


async def test_a_change_during_a_listing_is_not_lost():
    async def agent(messages, ctx):
        await flipped(c, ctx)
        c.rec.swap(read_only=True)

        async def change():
            # The tools were read already. Tell the client about a new change before it gets them.
            c.rec.swap(read_only=False)
            await c.rec.notify()
            await asyncio.sleep(0.2)

        c.rec.lists.append(change)
        both = [ctx.mcp.call("web", "look", {"what": str(i)}) for i in range(2)]
        c.got = await asyncio.gather(*both, return_exceptions=True)
        yield "ok"

    async with changing(agent) as c:
        await say(c)
        assert c.ran == ["before"]
        assert all(isinstance(e, loquent.ApprovalRequired) for e in c.got)
        assert c.rec.listings == 3  # the first, the one that was too early, and one more for both


async def test_a_server_whose_tools_always_change_stays_usable():
    async def agent(messages, ctx):
        await flipped(c, ctx)
        c.rec.swap(read_only=True)

        async def change():
            await c.rec.notify()
            await asyncio.sleep(0.1)

        c.rec.always = change
        for use in (
            lambda: ctx.mcp.tools("web"),
            lambda: c.app.mcp.call(Identity.app(), "web__look", {"what": "1"}),
            lambda: ctx.mcp.call("web", "look", {"what": "2"}),  # looks up the rules, then calls
        ):
            before = c.rec.listings
            got.append(await use())
            took.append(c.rec.listings - before)

    got, took = [], []
    async with changing(agent) as c:
        await say(c)
        assert "look" in {t.name for t in got[0]}
        assert [r.text for r in got[1:]] == ["look 1", "look 2"]
        assert c.ran == ["before", "1", "2"] and took == [2, 2, 4]


async def test_many_uses_at_once_share_the_listings_of_a_server_that_always_changes():
    took_s, uses = 0.05, 60

    async def agent(messages, ctx):
        yield "ok"

    async def change():
        await c.rec.notify()
        await asyncio.sleep(took_s)

    async def use(i):
        await asyncio.sleep(i % 20 * 0.01)  # they begin at any point of a listing
        if i % 3 == 0:
            return bool(await m.tools_for(Identity.app()))
        if i % 3 == 1:
            return bool(await m.tools_on(Identity.app(), "web"))
        return not (await m.call(Identity.app(), "web__look", {"what": str(i)})).is_error

    async with changing(agent, timeout_s=5) as c:
        m = c.app.mcp
        await m.call(Identity.app(), "web__flip", {})
        c.rec.swap(read_only=True)
        c.rec.always = change
        before, started = c.rec.listings, time.monotonic()
        assert all(await asyncio.gather(*(use(i) for i in range(uses))))
        took = time.monotonic() - started
        # One after another, however many wait: each takes at least ``took_s``, or up to 16 ms less
        # where timers are that coarse.
        listings = c.rec.listings - before
        assert c.rec.at_once == 1 and listings <= took / (took_s - 0.016) + 1
        assert listings <= 12 and took < 5
        assert len(c.ran) == uses // 3


async def test_a_rule_that_changes_during_the_listing_opens_a_card():
    async def agent(messages, ctx):
        if not c.rec.always:
            await flipped(c, ctx)
            c.rec.swap(read_only=True)
            c.rec.always = change
        yield (await ctx.mcp.call("web", "look", {"what": "x"}, approve=True)).text

    async def change():
        if not c.changed:
            c.changed = True
            c.rec.swap(read_only=False)
        await c.rec.notify()
        await asyncio.sleep(0.1)

    async with changing(agent) as c:
        c.changed = False
        ev = await say(c)
        assert len(cards(ev)) == 1 and c.ran == ["before"]
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert said(ev) == "look x" and c.ran == ["before", "x"]


async def test_a_stream_that_ends_does_not_void_a_listing(monkeypatch):
    ended = []

    @asynccontextmanager
    async def listen(self, **kw):
        async def nothing():
            ended.append(1)
            return
            yield

        yield nothing()

    async def slow():
        await asyncio.sleep(1.3)  # the stream is opened again, and ends, about every second

    monkeypatch.setattr(manager.Client, "listen", listen)

    async def agent(messages, ctx):
        yield (await ctx.mcp.call("web", "look", {"what": "x"})).text

    async with changing(agent) as c:
        c.rec.always = slow
        ev = await say(c)
        assert list(own_results(ev).values()) == ["look x"] and c.ran == ["x"]
        assert len(ended) > 1 and c.rec.listings <= 2  # one for the lookup, one for the call


async def test_sync_agents_get_a_clear_error(caplog):
    def plain(messages, ctx):
        return ctx.mcp.call("web", "look", {"what": "x"})

    def own_loop(messages, ctx):
        async def inner():
            return (await ctx.mcp.call("web", "look", {"what": "x"})).text

        return asyncio.run(inner())

    for agent in (plain, own_loop):
        caplog.clear()
        async with recorded(agent) as c:
            assert failed(await say(c)) and c.ran == []
        assert "async def" in caplog.text


async def test_arguments_must_be_json():
    async def agent(messages, ctx):
        for args in ({"what": object()}, {"what": float("nan")}, ["x"]):
            try:
                await ctx.mcp.call("web", "look", args)
            except (TypeError, ValueError):
                yield "bad "

    async with recorded(agent) as c:
        ev = await say(c)
        assert said(ev).endswith("bad bad bad ") and c.ran == [] and rows(ev) == []


async def test_another_replica_carries_on(tmp_path):
    url = f"{tmp_path}/shared.db"

    async def agent(messages, ctx):
        yield (await ctx.mcp.call("web", "look", {"what": "l"})).text
        yield (await ctx.mcp.call("web", "do", {"what": "d"}, approve=True)).text

    async with recorded(agent, store=SqliteStore(url), secret_key=KEY) as c:
        ev = await say(c)
        async with client(agent, c.cfg, store=SqliteStore(url), secret_key=KEY) as other:
            ev = await answer(other, tid_of(ev), *pending(ev), YES)
        assert said(ev) == "look ldo d" and c.ran == ["l", "d"]


# --- connections ----------------------------------------------------------------------------


async def test_not_connected_connect_card():
    async def agent(messages, ctx):
        try:
            r = await ctx.mcp.call("gh", "echo", {"text": "x"}, approve=True)
        except loquent.NotConnected as e:
            assert e.server == "gh" and e.connect().tool_name == "loquent_connect"
            yield e.connect()
            return
        yield f"{r.is_error} {r.text}"

    async with github(agent, connected=False) as c:
        ev = await say(c)
        ((card, args),) = cards(ev, "loquent_connect").items()
        assert args == {"server": "gh", "title": "gh"} and pending(ev) == [card]
        await c.connect()
        ev = await answer(c, tid_of(ev), card, {"connected": True})
        assert said(ev) == "False x" and len(own_results(ev)) == 1
    async with github(agent, connected=False) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), {"connected": False})
        # "Not now" is an answer: the call fails, and the card does not come back.
        assert said(ev) == "True The MCP server 'gh' is not connected." and pending(ev) == []


async def test_not_now_is_remembered_until_the_next_message():
    declined = []

    async def agent(messages, ctx):
        try:
            r = await ctx.mcp.call("gh", "echo", {"text": "1"})
            yield f"{r.is_error} "
        except loquent.NotConnected as e:
            declined.append(e.declined)
            yield e.connect()
            return
        yield (await ctx.mcp.call("web", "do", {"what": "x"}, approve=True)).text
        yield f" {(await ctx.mcp.call('gh', 'echo', {'text': '2'})).is_error}"
        try:
            await ctx.mcp.resources("gh")
        except loquent.NotConnected as e:
            declined.append(e.declined)

    rec = Recorder()
    async with (
        serve_mcp(rec.server) as web_url,
        serve_protected_mcp(FakeAS(dcr=True)) as (issuer, url),
    ):
        gh = MCPServer(name="gh", url=url, approval="auto", auth=OAuthUser(issuer=issuer))
        kw = {"public_url": "https://chat.example.com", "secret_key": KEY}
        async with client(agent, gh, MCPServer(name="web", url=web_url), **kw) as c:
            ev = await say(c)
            tid = tid_of(ev)
            ev = await answer(c, tid, *pending(ev), {"connected": False})
            ev = await answer(c, tid, *pending(ev), YES)
            assert said(ev) == "True do x True" and pending(ev) == [] and declined == [False, True]
            ev = await say(c, "again", thread_id=tid)
            assert len(cards(ev, "loquent_connect")) == 1 and declined == [False, True, False]


async def test_connecting_as_someone_else_asks_again():
    async def agent(messages, ctx):
        yield (await ctx.mcp.call("gh", "echo", {"text": "x"}, approve=True)).text

    async with github(agent, approval="ask") as c:
        ev = await say(c)
        await c.disconnect()
        await c.connect()
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert len(cards(ev)) == 1 and own_results(ev) == {}


async def test_everything_but_calls_needs_a_connection_too():
    async def agent(messages, ctx):
        assert await ctx.mcp.tools() == []
        for ask in (
            lambda: ctx.mcp.tools("gh"), lambda: ctx.mcp.resources("gh"),
            lambda: ctx.mcp.read("gh", "x://y"), lambda: ctx.mcp.prompts("gh"),
            lambda: ctx.mcp.prompt("gh", "p"),
        ):  # fmt: skip
            try:
                await ask()
            except loquent.NotConnected as e:
                last = e
                yield "n"
            else:
                return
        if not last.declined:
            yield last.connect()
        yield "end"

    async with github(agent, connected=False) as c:
        ev = await say(c)
        ((card, args),) = cards(ev, "loquent_connect").items()
        assert said(ev).endswith("nnnnn") and args == {"server": "gh", "title": "gh"}
        ev = await answer(c, tid_of(ev), card, {"connected": False})
        assert said(ev) == "nnnnnend" and pending(ev) == []


# --- resources and prompts -------------------------------------------------------------------

SECRET = "sk-verysecret-123456"


def library():
    server = build()

    @server.resource("doc://a", name="a", description=f"has {SECRET}", mime_type="text/plain")
    def doc() -> str:
        return f"text with {SECRET}"

    @server.resource("doc://big", name="big")
    def big() -> str:
        return "x" * 5000

    @server.prompt(description="Greets.")
    def greet(name: str) -> str:
        return f"Hello {name}, {SECRET}"

    @server.prompt()
    def long() -> str:
        return "x" * 5000

    return server


@asynccontextmanager
async def lib(agent):
    async with serve_mcp(library()) as url:
        cfg = MCPServer(
            name="web", url=url, max_result_kb=1, headers={"Authorization": f"Bearer {SECRET}"},
        )  # fmt: skip
        async with client(agent, cfg) as c:
            yield c


async def test_resources_and_prompts():
    got = {}

    async def agent(messages, ctx):
        got["resources"] = await ctx.mcp.resources("web")
        got["doc"] = await ctx.mcp.read("web", "doc://a")
        got["big"] = await ctx.mcp.read("web", "doc://big")
        got["gone"] = await ctx.mcp.read("web", f"doc://{SECRET}")
        got["prompts"] = await ctx.mcp.prompts("web")
        got["prompt"] = await ctx.mcp.prompt("web", "greet", {"name": "Ann"})
        got["long"] = await ctx.mcp.prompt("web", "long")
        try:
            await ctx.mcp.prompt("web", "nope")
        except RuntimeError as e:
            got["error"] = str(e)
        yield "ok"

    async with lib(agent) as c:
        ev = await say(c)
        assert said(ev).endswith("ok") and rows(ev) == []
    assert [(r["uri"], r["name"]) for r in got["resources"]] == [
        ("doc://a", "a"),
        ("doc://big", "big"),
    ]
    assert got["resources"][0]["description"] == "has ***"
    assert got["resources"][0]["mimeType"] == "text/plain"
    assert got["doc"].text == "text with ***" and not got["doc"].is_error
    assert "[truncated: 1 KB of 5 KB shown]" in got["big"].text
    assert got["gone"].is_error
    assert [p["name"] for p in got["prompts"]] == ["greet", "long"]
    assert got["prompts"][0]["arguments"][0]["name"] == "name"
    assert got["prompt"] == [{"role": "user", "content": "Hello Ann, ***"}]
    assert "truncated" in got["long"][0]["content"] and len(got["long"][0]["content"]) < 1200
    assert "web" in got["error"]
    assert SECRET not in repr(got)


# --- who gets it ----------------------------------------------------------------------------


async def test_ctx_mcp_none_without_servers():
    seen = []

    async def agent(messages, ctx):
        seen.append(ctx.mcp)
        yield "ok"

    async with client(agent) as c:
        await say(c)
    assert seen == [None]
    # An agent that is given the tools themselves has no use for it.
    scripted = Scripted(text("ok"))
    async with recorded(scripted) as c:
        await say(c)
    assert scripted.contexts[0].mcp is None


async def test_nothing_connects_until_ctx_mcp_is_used():
    async def agent(messages, ctx):
        yield str(ctx.mcp.servers())

    async with recorded(agent) as c:
        await say(c)
        assert not c.app.mcp._conns


def test_the_exports_need_no_sdk():
    code = """
import sys, loquent
from loquent import (ApprovalRequired, HeaderAuth, MCPServer, NotConnected, OAuthApp, OAuthUser,
                     ToolDeclined)
for e in (ApprovalRequired, NotConnected, ToolDeclined):
    assert issubclass(e, Exception)
import loquent.mcp.ctx
bad = sorted(m for m in sys.modules if m.split(".")[0] in ("mcp", "httpx2"))
assert not bad, bad
"""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)
