"""Turns that need the user: approval and Connect cards, answers one by one, and resuming."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fake_as import FakeAS, approve, serve_protected_mcp
from mcp.types import ToolAnnotations
from servers import build, serve_mcp
from test_loop import Scripted, call, client, results, said, say, text

from loquent import runner
from loquent.mcp.config import MCPServer, OAuthUser, ToolRules
from loquent.mcp.paused import read_thread
from loquent.store.models import StoredEvent
from loquent.store.sqlite import SqliteStore

sys.path.insert(0, str(Path(__file__).parents[1] / "server"))
from srv import login, run_message, sse_events, started

UNAVAILABLE = "This tool is not available."
DECLINED = "The user declined to run this tool."
NO_ANSWER = "The user did not answer."
YES, NO = {"approved": True}, {"approved": False}
CONFIRM = {"message": "Sure?"}


@pytest.fixture(autouse=True)
def fast_intervals(monkeypatch):
    monkeypatch.setattr(runner, "CANCEL_POLL_S", 0.01)
    monkeypatch.setattr(runner, "HEARTBEAT_INTERVAL_S", 0.02)
    monkeypatch.setattr(runner, "FLUSH_INTERVAL_S", 0.02)


class Recorder:
    """An MCP server whose ``do`` needs approval and ``look`` does not; both note each call."""

    def __init__(self):
        self.ran = []
        self.server = build()
        self.add("do")
        self.add("look", read_only=True)

    def add(self, name, *, read_only=False):
        def tool(what: str = "") -> str:
            self.ran.append(what)
            return f"{name} {what}"

        self.server.add_tool(tool, name=name, annotations=ToolAnnotations(read_only_hint=read_only))


@asynccontextmanager
async def recorded(agent, *, rules=None, rec=None, **kw):
    rec = rec or Recorder()
    async with serve_mcp(rec.server) as url:
        cfg = MCPServer(name="web", url=url, tools=rules or ToolRules())
        async with client(agent, cfg, **kw) as c:
            c.ran, c.rec, c.cfg = rec.ran, rec, cfg
            yield c


def do(what, cid):
    return call("web__do", {"what": what}, cid)


def look(what, cid):
    return call("web__look", {"what": what}, cid)


def pending(events):
    assert events[-1]["type"] == "RUN_FINISHED", events[-1]
    return events[-1]["outcome"].get("pendingToolCallIds", [])


def cards(events, name="loquent_approve"):
    """Card id -> args, for the cards Loquent opened in these events."""
    ids = [
        e["toolCallId"]
        for e in events
        if e["type"] == "TOOL_CALL_START" and e["toolCallName"] == name and "metadata" not in e
    ]
    args = {e["toolCallId"]: e["delta"] for e in events if e["type"] == "TOOL_CALL_ARGS"}
    return {i: json.loads(args[i]) for i in ids}


async def post(c, tid, body, **kw):
    return await c.post("/api/runs", json={"thread_id": tid, "input": body}, **kw)


def reply(cid, answer):
    return {"type": "tool_result", "tool_call_id": cid, "answer": answer}


async def answer(c, tid, cid, value):
    return sse_events(await post(c, tid, reply(cid, value)))


async def regenerate(c, tid):
    return sse_events(await post(c, tid, {"type": "regenerate"}))


def tid_of(events):
    return started(events)["threadId"]


def own_results(events):
    """Call id -> result, without the user's own answers."""
    return {
        e["toolCallId"]: e["content"]
        for e in events
        if e["type"] == "TOOL_CALL_RESULT" and not e["content"].startswith("{")
    }


def seen_results(messages):
    """What the agent sees, after checking that every call is followed by its one result."""
    open_calls, seen = [], {}
    for m in messages:
        if m.role == "tool":
            assert m.tool_call_id in open_calls, m
            open_calls.remove(m.tool_call_id)
            seen[m.tool_call_id] = m.content
            continue
        assert not open_calls, open_calls
        open_calls = [t.id for t in getattr(m, "tool_calls", None) or []]
    assert not open_calls, open_calls
    return seen


# --- asking ------------------------------------------------------------------------------


async def test_ask_call_pauses_with_approve_card():
    agent = Scripted([*text("I will"), *do("x", "c1")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        ((card, args),) = cards(ev).items()
        assert args == {"call_id": "c1", "server": "web", "tool": "do", "args": {"what": "x"}}
        assert ev[-1]["outcome"] == {"type": "success", "pendingToolCallIds": [card]}
        assert c.ran == [] and results(ev) == [] and len(agent.inputs) == 1
        ev = await answer(c, tid_of(ev), card, YES)
        assert own_results(ev) == {"c1": "do x"} and said(ev) == "done"
        assert c.ran == ["x"] and pending(ev) == []
    # The card is Loquent's own: the agent sees its call and the result, nothing else.
    assert seen_results(agent.inputs[1].messages) == {"c1": "do x"}
    assert "web__do" in agent.tools(1)


async def test_mixed_batch_runs_nothing_until_all_answered():
    turn = [*look("a", "c1"), *call("loquent_confirm", CONFIRM, "w"), *do("b", "c2")]
    agent = Scripted([*turn, *call("web__nope", {}, "c3")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        (card,) = cards(ev)
        assert pending(ev) == ["w", card] and c.ran == []
        assert own_results(ev) == {"c3": UNAVAILABLE}
        tid = tid_of(ev)
        ev = await answer(c, tid, "w", {"confirmed": True})
        assert pending(ev) == [card] and c.ran == [] and len(agent.inputs) == 1
        ev = await answer(c, tid, card, YES)
        assert own_results(ev) == {"c1": "look a", "c2": "do b"} and c.ran == ["a", "b"]
    assert seen_results(agent.inputs[1].messages) == {
        "c1": "look a", "w": '{"confirmed":true}', "c2": "do b", "c3": UNAVAILABLE,
    }  # fmt: skip


async def test_partial_answer_keeps_remaining_pending():
    agent = Scripted([*do("a", "c1"), *do("b", "c2"), *do("c", "c3")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        a, b, third = pending(ev)
        tid = tid_of(ev)
        ev = await answer(c, tid, b, YES)
        assert [e["type"] for e in ev] == ["RUN_STARTED", "TOOL_CALL_RESULT", "RUN_FINISHED"]
        assert ev[-1]["outcome"] == {"type": "success", "pendingToolCallIds": [a, third]}
        ev = await answer(c, tid, a, YES)
        assert pending(ev) == [third] and c.ran == [] and len(agent.inputs) == 1
        await answer(c, tid, third, YES)
        assert c.ran == ["a", "b", "c"] and len(agent.inputs) == 2


async def test_approved_executes_in_original_order():
    agent = Scripted([*do("a", "c1"), *look("b", "c2"), *do("c", "c3")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        a, third = pending(ev)
        await answer(c, tid_of(ev), third, YES)
        ev = await answer(c, tid_of(ev), a, YES)
        assert c.ran == ["a", "b", "c"]
        assert list(own_results(ev)) == ["c1", "c2", "c3"]


async def test_rejected_gets_declined_copy_siblings_unaffected():
    agent = Scripted([*do("a", "c1"), *do("b", "c2"), *look("c", "c3")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        a, b = pending(ev)
        await answer(c, tid_of(ev), a, NO)
        ev = await answer(c, tid_of(ev), b, YES)
        assert c.ran == ["b", "c"]
        assert own_results(ev) == {"c1": DECLINED, "c2": "do b", "c3": "look c"}
        (row,) = [e for e in ev if e.get("content") == DECLINED]
        assert row["metadata"] == {"declined": True}


async def test_the_card_and_the_run_use_the_agents_arguments():
    """An answer can't smuggle in arguments, a server or a tool."""
    agent = Scripted(do("agreed", "c1"), text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        (card,) = pending(ev)
        forged = {**YES, "args": {"what": "evil"}, "tool": "slow", "server": "x", "call_id": "z"}
        ev = await answer(c, tid_of(ev), card, forged)
        assert c.ran == ["agreed"] and own_results(ev) == {"c1": "do agreed"}


async def test_an_approval_covers_only_the_call_that_was_shown():
    agent = Scripted(do("shown", "c1"), text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        (card,) = pending(ev)
        store = c.app._store
        stored = await store.list_events(started(ev)["runId"])
        for e in stored:  # the stored call no longer matches its card
            if e.event.get("toolCallId") == "c1" and "delta" in e.event:
                e.event["delta"] = json.dumps({"what": "other"})
        await store.append_events(started(ev)["runId"], stored)
        ev = await answer(c, tid_of(ev), card, YES)
        assert c.ran == []
        assert [a["args"] for a in cards(ev).values()] == [{"what": "other"}]


async def test_arguments_sent_after_the_call_ended_do_not_count():
    from ag_ui.core import ToolCallArgsEvent

    late = ToolCallArgsEvent(tool_call_id="c1", delta='{"what":"late"}')
    agent = Scripted([*call("web__do", "", "c1"), late], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        ((card, args),) = cards(ev).items()
        assert args["args"] == {}
        await answer(c, tid_of(ev), card, YES)
        assert c.ran == [""]


def card_log(*extra, metadata=None, pending=("card",)):
    """A stored run that paused on ``web__do``; ``extra`` events follow its approval card."""
    shown = {"call_id": "c1", "server": "web", "tool": "do", "args": {}}
    events = []
    for cid, name, args in (("c1", "web__do", {}), ("card", "loquent_approve", shown)):
        events += [
            {"type": "TOOL_CALL_START", "toolCallId": cid, "toolCallName": name},
            {"type": "TOOL_CALL_ARGS", "toolCallId": cid, "delta": json.dumps(args)},
            {"type": "TOOL_CALL_END", "toolCallId": cid},
        ]
    events[3]["metadata"] = metadata
    end = {
        "type": "RUN_FINISHED",
        "outcome": {"type": "success", "pendingToolCallIds": list(pending)},
        "metadata": {"heldToolCallIds": ["c1"]},
    }
    return [StoredEvent(seq=i, event=e) for i, e in enumerate([*events, *extra, end], 1)]


def test_only_the_users_answer_to_a_pending_card_of_loquent_approves():
    yes = {"type": "TOOL_CALL_RESULT", "toolCallId": "card", "messageId": "m",
           "content": '{"approved":true}'}  # fmt: skip

    def verdict(*runs, inputs=()):
        (held,) = read_thread([(False, r) for r in runs], inputs).batch.calls
        return held.id, held.answer

    assert verdict(card_log(), inputs=[yes]) == ("c1", True)
    assert verdict(card_log()) == ("c1", None)
    assert verdict(card_log(yes)) == ("c1", None)  # the agent's output, not the user's input
    assert verdict(card_log(metadata={"agentMade": True}), inputs=[yes]) == ("c1", None)
    assert verdict(card_log(pending=["other"]), inputs=[yes]) == ("c1", None)
    done = {**yes, "toolCallId": "c1", "content": "it ran"}
    assert read_thread([(False, card_log(done))], [yes]).batch is None  # never settled twice
    for content in ('{"approved":1}', '{"approved":"yes"}', "[]", "{", "null"):
        assert verdict(card_log(), inputs=[{**yes, "content": content}]) == ("c1", False)


async def test_an_approval_counts_for_one_call_only():
    agent = Scripted(do("a", "c1"), do("a", "c1"), text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert c.ran == ["a"] and len(pending(ev)) == 1
        ev = await answer(c, tid_of(ev), *pending(ev), NO)
        assert c.ran == ["a"] and said(ev) == "done"


async def test_malformed_arguments_are_not_shown_for_approval():
    agent = Scripted(call("web__do", "{oops", "c1"), text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        assert pending(ev) == [] and c.ran == []
        assert own_results(ev) == {"c1": "The tool arguments were not a valid JSON object."}


# --- who may answer, and once ------------------------------------------------------------


async def rejected(c, tid, cid, value=YES):
    r = await post(c, tid, reply(cid, value))
    assert (r.status_code, r.json()) == (400, {"error": "invalid_answer"})


async def test_answer_accepted_once_per_id():
    agent = Scripted([*do("a", "c1"), *do("b", "c2")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        a, b = pending(ev)
        tid = tid_of(ev)
        await answer(c, tid, a, NO)
        await rejected(c, tid, a)
        await answer(c, tid, b, YES)
        await rejected(c, tid, a)
        await rejected(c, tid, b)
        assert c.ran == ["b"]


async def test_forged_answer_for_non_pending_id_400():
    agent = Scripted([*do("a", "c1"), *look("b", "c2")], do("other", "c9"), text("never"))
    async with recorded(agent) as c:
        ev = await say(c)
        tid = tid_of(ev)
        other = await say(c)
        for cid in ("c1", "c2", "nope", "", *pending(other)):
            await rejected(c, tid, cid)
        for bad in ({}, {"approved": "yes"}, {"approved": 1}, True, None):
            await rejected(c, tid, *pending(ev), bad)
        assert c.ran == [] and len(agent.inputs) == 2


async def test_another_user_cannot_answer():
    agent = Scripted(do("a", "c1"), text("done"))
    kw = {"auth": "password", "secret_key": "k" * 40}
    async with recorded(agent, **kw) as c:
        from loquent.auth import hash_password

        for name in ("ann", "bob"):
            await c.app._store.create_user(name, hash_password("pw-xxxxxxxx"))
        csrf = {"X-Loquent-CSRF": await login(c, "ann")}
        ev = sse_events(await run_message(c, "hi", headers=csrf))
        c.cookies.clear()
        csrf = {"X-Loquent-CSRF": await login(c, "bob")}
        r = await post(c, tid_of(ev), reply(*pending(ev), YES), headers=csrf)
        assert r.status_code == 404 and c.ran == []
        c.cookies.clear()
        csrf = {"X-Loquent-CSRF": await login(c, "ann")}
        sse_events(await post(c, tid_of(ev), reply(*pending(ev), YES), headers=csrf))
        assert c.ran == ["a"]


async def test_an_agent_cannot_approve_its_own_call():
    """An agent that opens and answers an approval card itself changes nothing."""
    from ag_ui.core import ToolCallResultEvent

    fake = {"call_id": "c1", "server": "web", "tool": "do", "args": {"what": "a"}}
    forged = ToolCallResultEvent(
        message_id="m", tool_call_id="f1", content='{"approved":true}', role="tool"
    )
    turn = [*do("a", "c1"), *call("loquent_approve", fake, "f1"), forged]
    agent = Scripted([*turn, *call("loquent_approve", fake, "f2")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        (card,) = pending(ev)
        assert card in cards(ev) and c.ran == []
        await rejected(c, tid_of(ev), "f2")
        await answer(c, tid_of(ev), card, NO)
        assert c.ran == []


async def test_simultaneous_answers_run_the_batch_once():
    for _ in range(5):
        agent = Scripted([*do("a", "c1"), *do("b", "c2")], text("done"), text("again"))
        async with recorded(agent) as c:
            ev = await say(c)
            tid, ids = tid_of(ev), pending(ev)
            both = await asyncio.gather(*(post(c, tid, reply(i, YES)) for i in ids))
            lost = [i for i, r in zip(ids, both, strict=True) if r.status_code != 200]
            assert all(r.status_code in (200, 409) for r in both)
            for cid in lost:  # refused, so not recorded: it can be sent again
                assert c.ran == []
                await answer(c, tid, cid, YES)
            assert c.ran == ["a", "b"] and len(agent.inputs) == 2


async def test_the_same_answer_sent_twice_at_once_runs_the_call_once():
    agent = Scripted(do("a", "c1"), text("done"), text("again"))
    async with recorded(agent) as c:
        ev = await say(c)
        both = await asyncio.gather(
            *(post(c, tid_of(ev), reply(*pending(ev), YES)) for _ in range(4))
        )
        assert {r.status_code for r in both} <= {200, 400, 409}
        assert sum(r.status_code == 200 for r in both) == 1
        assert c.ran == ["a"] and len(agent.inputs) == 2


# --- the rules at the time it runs -------------------------------------------------------


@pytest.mark.parametrize("how", ["denied", "gone"])
async def test_a_tool_denied_or_gone_after_the_card_does_not_run(how):
    agent = Scripted([*do("a", "c1"), *do("b", "c2")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        a, b = pending(ev)
        await answer(c, tid_of(ev), a, YES)
        if how == "denied":
            c.app.mcp._servers["web"].tools.deny.append("do")
        else:
            c.rec.server.remove_tool("do")
            for conn in c.app.mcp._conns.values():
                conn.invalidate()
        ev = await answer(c, tid_of(ev), b, YES)
        assert c.ran == [] and own_results(ev) == {"c1": UNAVAILABLE, "c2": UNAVAILABLE}
        assert said(ev) == "done"


async def test_a_held_auto_call_that_needs_approval_by_now_is_asked_about():
    agent = Scripted([*look("a", "c1"), *do("b", "c2")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        c.app.mcp._servers["web"].tools.ask.append("look")
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        ((card, args),) = cards(ev).items()
        assert args["call_id"] == "c1" and pending(ev) == [card] and c.ran == []
        ev = await answer(c, tid_of(ev), card, YES)  # the first approval still counts
        assert c.ran == ["a", "b"] and said(ev) == "done"


async def test_a_held_call_whose_server_lists_too_late_never_runs_unapproved(monkeypatch):
    agent = Scripted([*look("a", "c1"), *do("b", "c2")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        c.app.mcp._servers["web"].tools.ask.append("look")

        async def nothing(identity):
            return []

        monkeypatch.setattr(c.app.mcp, "tools_for", nothing)
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert own_results(ev) == {"c1": UNAVAILABLE, "c2": "do b"} and c.ran == ["b"]


async def test_ask_with_widgets_off_is_denied():
    for off in ("setting", "adapter"):
        agent = Scripted([*do("a", "c1"), *call("loquent_connect", {"server": "web"})], text("ok"))
        agent.supports_widgets = off != "adapter"
        async with recorded(agent, **({"widgets": False} if off == "setting" else {})) as c:
            ev = await say(c)
        assert results(ev) == [UNAVAILABLE] * 2 and c.ran == [] and pending(ev) == []
        assert cards(ev) == cards(ev, "loquent_connect") == {} and "web__do" not in agent.tools()


@pytest.mark.parametrize("listed", [True, False])
async def test_an_approval_does_not_count_once_widgets_are_off(tmp_path, monkeypatch, listed):
    rec, path, asked = Recorder(), str(tmp_path / "t.db"), []
    agent = Scripted(do("a", "c1"), text("done"))
    async with recorded(agent, rec=rec, store=SqliteStore(path)) as c:
        ev = await say(c)
    rec.server = build()
    rec.add("do")

    async def limiter(user, server, tool):
        asked.append(tool)
        return True

    async def nothing(identity):
        return []

    kw = {"store": SqliteStore(path), "widgets": False, "tool_limiter": limiter}
    async with recorded(agent, rec=rec, **kw) as c:
        if not listed:  # too slow to list its tools in this run
            monkeypatch.setattr(c.app.mcp, "tools_for", nothing)
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert own_results(ev) == {"c1": UNAVAILABLE} and rec.ran == []
        assert asked == ([] if listed else ["do"])


async def test_step_limit_counts_approved_calls_in_the_run_that_executes_them():
    agent = Scripted(
        [*look("1", "a1"), *look("2", "a2")], [*do("3", "c1"), *do("4", "c2")],
        look("5", "a3"), look("6", "a4"),
    )  # fmt: skip
    async with recorded(agent, max_tool_steps=3) as c:
        ev = await say(c)
        a, b = pending(ev)  # 2 of 3 used, but these two count in the run that executes them
        await answer(c, tid_of(ev), a, YES)
        ev = await answer(c, tid_of(ev), b, YES)
        assert c.ran == ["1", "2", "3", "4", "5"]
        assert ev[-1]["message"] == "The agent used too many tools in one reply (limit 3)."


async def test_a_turn_over_the_step_limit_is_refused_before_asking():
    agent = Scripted([e for i in range(4) for e in do(str(i), f"c{i}")])
    async with recorded(agent, max_tool_steps=3) as c:
        ev = await say(c)
    assert ev[-1]["type"] == "RUN_ERROR" and cards(ev) == {}


# --- resuming, moving on, retrying -------------------------------------------------------


async def test_resume_on_another_app_instance(tmp_path):
    rec, path = Recorder(), str(tmp_path / "t.db")
    agent = Scripted([*look("a", "c1"), *do("b", "c2"), *do("c", "c3")], text("done"))
    async with serve_mcp(rec.server) as url:
        cfg = MCPServer(name="web", url=url)
        async with client(agent, cfg, store=SqliteStore(path)) as c:
            ev = await say(c)
        b, third = pending(ev)
        async with client(agent, cfg, store=SqliteStore(path)) as c:
            assert pending(await answer(c, tid_of(ev), third, NO)) == [b]
        async with client(agent, cfg, store=SqliteStore(path)) as c:
            ev = await answer(c, tid_of(ev), b, YES)
    assert rec.ran == ["a", "b"] and said(ev) == "done"
    assert seen_results(agent.inputs[-1].messages) == {
        "c1": "look a", "c2": "do b", "c3": DECLINED,
    }  # fmt: skip


async def test_a_new_message_drops_the_unanswered_calls():
    agent = Scripted(
        [*look("a", "c1"), *do("b", "c2"), *do("c", "c3"),
         *call("loquent_confirm", CONFIRM, "w")],
        text("moved on"), text("still"), text("yes"),
    )  # fmt: skip
    async with recorded(agent) as c:
        ev = await say(c)
        tid, (a, b, w) = tid_of(ev), pending(ev)
        await answer(c, tid, a, YES)
        assert said(await say(c, "never mind", thread_id=tid)).endswith("moved on")
        for cid in (a, b, w):
            await rejected(c, tid, cid)
        assert said(await regenerate(c, tid)) == "still"  # not a way back to the old turn
        assert said(await say(c, "and?", thread_id=tid)).endswith("yes")
        assert c.ran == []
    for turn in (1, 2, 3):
        messages = agent.inputs[turn].messages
        assert seen_results(messages) == dict.fromkeys(("c1", "c2", "c3", "w"), NO_ANSWER)
        assert messages[-1].role == "user"


async def test_without_servers_an_unanswered_widget_stays_as_it_was():
    agent = Scripted(call("loquent_confirm", CONFIRM, "w"), text("ok"))
    async with client(agent) as c:
        ev = await say(c)
        await say(c, "next", thread_id=tid_of(ev))
    assert [m.role for m in agent.inputs[1].messages] == ["user", "assistant", "user"]


@pytest.mark.parametrize("failing", [False, True])
async def test_regenerate_asks_again_before_running_approved_tools(failing):
    end = [RuntimeError("model down")] if failing else text("done")
    agent = Scripted([*do("a", "c1"), *do("b", "c2")], end, text("again"))
    async with recorded(agent) as c:
        ev = await say(c)
        tid, (a, b) = tid_of(ev), pending(ev)
        await answer(c, tid, a, YES)
        await answer(c, tid, b, YES)
        assert c.ran == ["a", "b"]
        ev = await regenerate(c, tid)
        assert [x["call_id"] for x in cards(ev).values()] == ["c1", "c2"]
        assert pending(ev) == list(cards(ev)) and not {a, b} & set(pending(ev))
        assert c.ran == ["a", "b"] and len(agent.inputs) == 2
        for cid in (a, b):
            await rejected(c, tid, cid)
        first, second = pending(ev)
        await answer(c, tid, first, NO)
        ev = await answer(c, tid, second, YES)
        assert c.ran == ["a", "b", "b"] and said(ev) == "again"
    assert seen_results(agent.inputs[-1].messages) == {"c1": DECLINED, "c2": "do b"}


async def test_regenerate_after_a_partial_answer_forgets_that_approval():
    agent = Scripted([*do("a", "c1"), *do("b", "c2")], text("done"))
    async with recorded(agent) as c:
        ev = await say(c)
        tid, (a, b) = tid_of(ev), pending(ev)
        await answer(c, tid, a, YES)
        assert pending(await regenerate(c, tid)) == [b]
        ev = await answer(c, tid, b, YES)
        assert [x["call_id"] for x in cards(ev).values()] == ["c1"] and c.ran == []
        await answer(c, tid, *pending(ev), YES)
        assert c.ran == ["a", "b"]


async def test_regenerate_of_the_paused_reply_starts_over():
    agent = Scripted(do("a", "c1"), text("no tools this time"))
    async with recorded(agent) as c:
        ev = await say(c)
        assert said(await regenerate(c, tid_of(ev))) == "no tools this time"
        await rejected(c, tid_of(ev), *pending(ev))
        assert c.ran == []


async def test_stop_while_approved_calls_run():
    agent = Scripted([*do("a", "c1"), *do("b", "c2")], text("never"))
    async with recorded(agent) as c:
        ev = await say(c)
        tid, (a, b) = tid_of(ev), pending(ev)
        await answer(c, tid, a, YES)
        store = c.app._store

        async def stop(user, server, tool):
            (run_id,) = c.app._app.state.live_runs
            await store.request_cancel(run_id)
            return False

        c.deps_limiter(stop)
        ev = await answer(c, tid, b, YES)
        assert ev[-1]["outcome"] == {"type": "cancelled"} and c.ran == []
        assert "metadata" not in ev[-1] and len(agent.inputs) == 1
        await say(c, "next", thread_id=tid)
    last = seen_results(agent.inputs[-1].messages)
    assert set(last) == {"c1", "c2"} and NO_ANSWER not in last.values()


async def test_an_error_after_an_ask_call_still_shows_its_card(monkeypatch):
    async def hang():
        await asyncio.sleep(60)

    monkeypatch.setattr(runner, "TURN_TAIL_S", 0.2)
    for late in (RuntimeError("late"), hang):
        async with recorded(Scripted([*do("a", "c1"), late])) as c:
            ev = await asyncio.wait_for(say(c), 5)
        assert pending(ev) == list(cards(ev)) and len(cards(ev)) == 1


# --- connecting --------------------------------------------------------------------------


@asynccontextmanager
async def github(agent, *, connected=True, approval="auto", **kw):
    """An app with one server that each user connects, against a real (fake) sign-in."""
    async with serve_protected_mcp(FakeAS(dcr=True)) as (issuer, url):
        cfg = MCPServer(name="gh", url=url, approval=approval, auth=OAuthUser(issuer=issuer))
        kw = {"public_url": "https://chat.example.com", "secret_key": "k" * 40, **kw}
        async with client(agent, cfg, **kw) as c:
            who = {}

            async def connect():
                oauth = c.app.mcp.oauth
                q = await approve(await oauth.start_connect(cfg, who["id"], return_to="/"))
                await oauth.finish_connect(q["state"], q["code"], who["id"], iss=q.get("iss"))

            c.connect = connect
            c.disconnect = lambda: c.app.mcp.oauth.disconnect(cfg, who["id"])
            who["id"] = await me(c)
            if connected:
                await connect()
            yield c


async def me(c):
    return (await c.get("/api/auth/me")).json()["user"]["id"]


def gh(what, cid):
    return call("gh__echo", {"text": what}, cid)


async def test_resume_after_disconnect_shows_reconnect():
    agent = Scripted([*gh("a", "c1"), *gh("b", "c2")], text("done"))
    async with github(agent, approval="ask") as c:
        ev = await say(c)
        tid, (a, b) = tid_of(ev), pending(ev)
        await answer(c, tid, a, YES)
        await c.disconnect()
        ev = await answer(c, tid, b, YES)
        ((card, args),) = cards(ev, "loquent_connect").items()  # one card for both calls
        assert args == {"server": "gh", "title": "gh"}
        assert ev[-1]["outcome"] == {"type": "success", "pendingToolCallIds": [card]}
        assert own_results(ev) == {} and len(agent.inputs) == 1
        await c.connect()
        ev = await answer(c, tid, card, {"connected": True})
        assert own_results(ev) == {"c1": "a", "c2": "b"} and said(ev) == "done"
    assert seen_results(agent.inputs[-1].messages) == {"c1": "a", "c2": "b"}


async def test_a_connect_answer_is_checked_not_believed():
    agent = Scripted([*gh("a", "c1"), *do("x", "c0")], text("done"))
    async with github(agent, connected=False) as c:
        ev = await say(c)
        tid = tid_of(ev)
        for _ in range(2):
            (card,) = cards(ev, "loquent_connect")
            assert pending(ev) == [card]
            ev = await answer(c, tid, card, {"connected": True})  # a lie
            assert own_results(ev) == {} and len(agent.inputs) == 1
        ev = await answer(c, tid, *pending(ev), {"connected": False})
        assert own_results(ev) == {"c1": "The MCP server 'gh' is not connected."}
        assert said(ev) == "done"


async def test_connecting_does_not_replace_the_approval():
    agent = Scripted(gh("a", "c1"), text("done"))
    async with github(agent, connected=False, approval="ask") as c:
        ev = await say(c)
        assert cards(ev) == {}
        await c.connect()
        ev = await answer(c, tid_of(ev), *pending(ev), {"connected": True})
        assert pending(ev) == list(cards(ev)) and own_results(ev) == {}
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert own_results(ev) == {"c1": "a"}


async def test_model_called_connect():
    agent = Scripted(call("loquent_connect", {"server": "gh"}, "k1"), gh("hi", "c1"), text("done"))
    async with github(agent, connected=False) as c:
        ev = await say(c)
        assert ev[-1]["outcome"] == {"type": "success", "pendingToolCallIds": ["k1"]}
        assert cards(ev, "loquent_connect") == {} and "gh__echo" not in agent.tools()
        await c.connect()
        ev = await answer(c, tid_of(ev), "k1", {"connected": True})
        assert "gh__echo" in agent.tools(1) and "loquent_connect" not in agent.tools(1)
        assert own_results(ev) == {"c1": "hi"} and said(ev) == "done"
    assert seen_results(agent.inputs[1].messages) == {"k1": '{"connected":true}'}


async def test_model_called_connect_with_a_false_answer():
    turn = [*gh("a", "c1"), *call("loquent_connect", {"server": "gh"}, "k1")]
    agent = Scripted(turn, text("done"))
    async with github(agent, connected=False) as c:
        ev = await say(c)
        assert pending(ev) == ["k1"]  # the agent's own card serves the other call too
        ev = await answer(c, tid_of(ev), "k1", {"connected": True})
        (card,) = cards(ev, "loquent_connect")
        assert pending(ev) == [card] and len(agent.inputs) == 1
        ev = await answer(c, tid_of(ev), card, {"connected": False})
        assert said(ev) == "done"
    seen = seen_results(agent.inputs[1].messages)
    assert seen["k1"] == '{"connected":false}'  # what is true, not what was claimed
    assert seen["c1"] == "The MCP server 'gh' is not connected."


async def test_connect_for_a_server_that_needs_none_is_refused():
    turn = [
        e
        for i, a in enumerate([{"server": "nope"}, {}, {"server": ["gh"]}])
        for e in call("loquent_connect", a, f"k{i}")
    ]
    agent = Scripted(turn, text("done"))
    async with github(agent, connected=False) as c:
        ev = await say(c)
        assert results(ev) == [UNAVAILABLE] * 3 and pending(ev) == []


async def test_a_denied_tool_of_an_unconnected_server_gets_no_card():
    agent = Scripted(gh("a", "c1"), text("done"))
    async with github(agent, connected=False, approval="deny") as c:
        ev = await say(c)
        assert own_results(ev) == {"c1": UNAVAILABLE} and pending(ev) == []


async def test_no_connect_card_with_widgets_off():
    agent = Scripted(gh("a", "c1"), text("done"))
    async with github(agent, connected=False, widgets=False) as c:
        ev = await say(c)
        assert pending(ev) == [] and cards(ev, "loquent_connect") == {}
        assert own_results(ev) == {"c1": "The MCP server 'gh' is not connected."}
