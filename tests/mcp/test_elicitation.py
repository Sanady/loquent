"""An MCP server asks the user something mid-call: the cards, the answers, and going on."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp.server.mcpserver import Context
from mcp.types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitRequestURLParams,
    InputRequiredResult,
    ListRootsRequest,
    ToolAnnotations,
)
from servers import build, serve_asgi, serve_mcp
from test_approvals import (
    KEY,
    NO_ANSWER,
    YES,
    answer,
    cards,
    github,
    own_results,
    pending,
    post,
    regenerate,
    reply,
    seen_results,
    tid_of,
)
from test_loop import Scripted, call, client, said, say, text

from loquent import runner
from loquent.mcp.config import MCPServer
from loquent.store.sqlite import SqliteStore
from loquent.ui import REGISTRY, InvalidAnswer

sys.path.insert(0, str(Path(__file__).parents[1] / "server"))
from srv import started

CITY = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
RICH = {"type": "object", "properties": {"a": {"type": "array"}}}
EXPIRED = "The question from this tool expired, so the call was not finished."
TOO_MANY = "This tool asked too many questions, so it was stopped."
CANT_ASK = "This tool asked for something that is not available here."
ACCEPT, DECLINE, CANCEL = ({"action": a} for a in ("accept", "decline", "cancel"))
OSLO = {"action": "accept", "values": {"city": "Oslo"}}


@pytest.fixture(autouse=True)
def fast_intervals(monkeypatch):
    monkeypatch.setattr(runner, "CANCEL_POLL_S", 0.01)
    monkeypatch.setattr(runner, "HEARTBEAT_INTERVAL_S", 0.02)
    monkeypatch.setattr(runner, "FLUSH_INTERVAL_S", 0.02)


def form(schema=CITY, message="Where to?"):
    return ElicitRequest(params=ElicitRequestFormParams(message=message, requested_schema=schema))


def link(url, message="Sign in"):
    return ElicitRequest(params=ElicitRequestURLParams(message=message, url=url))


class Asker:
    """An MCP server whose tools ask ``rounds`` of questions, then return what they were told.

    ``calls`` notes every request that arrived: (tool, what, answers, state).
    """

    def __init__(self, server=None):
        self.server = server or build()
        self.calls = []
        self.declared = []
        self.before = None  # awaited on every request

    def add(self, name, *rounds, read_only=True):
        async def tool(ctx: Context, what: str = "") -> str | InputRequiredResult:
            given = ctx.input_responses
            if given is not None:
                given = {
                    k: {f: v for f, v in r.model_dump().items() if f in ("action", "content") and v}
                    for k, r in given.items()
                }
            self.calls.append((name, what, given, ctx.request_state))
            caps = ctx.client_capabilities
            self.declared.append(caps is not None and caps.elicitation is not None)
            if self.before is not None:
                await self.before()
            n = int(ctx.request_state or 0)
            if n < len(rounds):
                return InputRequiredResult(input_requests=rounds[n], request_state=str(n + 1))
            return f"{name} {json.dumps(given)}"

        self.server.add_tool(
            tool, name=name, annotations=ToolAnnotations(read_only_hint=read_only),
            structured_output=False,
        )  # fmt: skip
        return self


@asynccontextmanager
async def asking(agent, asker, **kw):
    async with serve_mcp(asker.server) as url:
        cfg = MCPServer(name="web", url=url)
        async with client(agent, cfg, **kw) as c:
            c.cfg = cfg
            yield c


def ask(name="trip", cid="c1", **args):
    return call(f"web__{name}", args, cid)


def questions(ev):
    return cards(ev, "loquent_elicit")


async def test_form_elicitation_round_trip():
    asker = Asker().add("trip", {"where": form()})
    agent = Scripted(ask(what="x"), text("done"))
    async with asking(agent, asker) as c:
        states, real = [], c.app.mcp.call

        async def spy(*a, **kw):
            out = await real(*a, **kw)
            states.append(out.request_state)
            return out

        c.app.mcp.call = spy
        ev = await say(c)
        ((card, args),) = questions(ev).items()
        assert args.pop("sealed_state")
        assert args == {
            "call_id": "c1", "server": "web", "tool": "trip", "mode": "form",
            "message": "Where to?",
            "schema": {
                "type": "object",
                "properties": {"city": {"type": "string", "title": "city"}},
                "required": ["city"],
            },
        }  # fmt: skip
        assert ev[-1]["outcome"] == {"type": "success", "pendingToolCallIds": [card]}
        assert ev[-1]["metadata"] == {"heldToolCallIds": ["c1"]}
        assert own_results(ev) == {} and len(agent.inputs) == 1
        assert states[0] and states[0] not in json.dumps(ev)
        tid = tid_of(ev)
        forged = {"city": {"type": "integer"}}
        for bad in (
            {}, ACCEPT, {"action": "yes"}, {**ACCEPT, "values": {}},
            {**ACCEPT, "values": {"city": 5}}, {**OSLO, "values": {"city": "a", "more": 1}},
            {**ACCEPT, "values": {"city": 5}, "schema": {"properties": forged}},
        ):  # fmt: skip
            r = await post(c, tid, reply(card, bad))
            assert r.status_code == 400 and r.json()["error"] == "invalid_answer", bad
        ev = await answer(c, tid, card, OSLO)
        assert pending(ev) == [] and said(ev).endswith("done")
        given = {"where": {"action": "accept", "content": {"city": "Oslo"}}}
        assert own_results(ev) == {"c1": f"trip {json.dumps(given)}"}
        assert asker.calls == [("trip", "x", None, None), ("trip", "x", given, "1")]
    # The agent sees its call and the result, not the question.
    assert set(seen_results(agent.inputs[1].messages)) == {"c1"}


async def test_url_elicitation_round_trip():
    hits = []

    async def page(scope, receive, send):
        if scope["type"] == "lifespan":
            while (await receive())["type"] != "lifespan.shutdown":
                await send({"type": "lifespan.startup.complete"})
            return await send({"type": "lifespan.shutdown.complete"})
        hits.append(scope["path"])

    async with serve_asgi(lambda _b: page) as base:
        asker = Asker().add("trip", {"go": link(f"{base}/login?x=1")})
        agent = Scripted(ask(), text("done"))
        async with asking(agent, asker) as c:
            ev = await say(c)
            ((card, args),) = questions(ev).items()
            assert args.pop("sealed_state")
            assert args == {
                "call_id": "c1", "server": "web", "tool": "trip", "mode": "url",
                "message": "Sign in", "url": f"{base}/login?x=1",
                "host": base.removeprefix("http://"),
            }  # fmt: skip
            for bad in (DECLINE, {**ACCEPT, "values": {}}):
                assert (await post(c, tid_of(ev), reply(card, bad))).status_code == 400
            ev = await answer(c, tid_of(ev), card, ACCEPT)
            assert said(ev).endswith("done")
            assert asker.calls[1:] == [("trip", "", {"go": ACCEPT}, "1")]
    assert hits == []  # Loquent never opens the link itself


@pytest.mark.parametrize("schema", [CITY, {"type": "object", "properties": {}}])
async def test_decline_and_cancel_reach_server(schema):
    for given in (DECLINE, CANCEL):
        asker = Asker().add("trip", {"q": form(schema)})
        async with asking(Scripted(ask(), text("done")), asker) as c:
            ev = await say(c)
            ((card, args),) = questions(ev).items()
            assert args["mode"] == ("form" if schema is CITY else "confirm")
            assert ("schema" in args) == (schema is CITY)
            ev = await answer(c, tid_of(ev), card, given)
            assert asker.calls[1:] == [("trip", "", {"q": given}, "1")] and said(ev).endswith(
                "done"
            )


async def test_confirm_is_accepted_without_values():
    asker = Asker().add("trip", {"q": form({"type": "object", "properties": {}})})
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        bad = {**ACCEPT, "values": {"x": 1}}
        assert (await post(c, tid_of(ev), reply(*pending(ev), bad))).status_code == 400
        await answer(c, tid_of(ev), *pending(ev), ACCEPT)
        assert asker.calls[1][2] == {"q": ACCEPT}


@pytest.mark.parametrize(
    "spec",
    [
        {"type": "object", "properties": {"b": {"type": "string"}}},
        {"type": "array", "items": {"type": "string", "enum": ["a", "b"]}},
        {"type": "string", "pattern": "^a"},
        {"anyOf": [{"type": "string"}, {"type": "null"}]},
        {"type": "string", "oneOf": [{"type": "string"}]},
        {"type": "string", "enum": [f"{i:0200}" for i in range(200)], "description": "d" * 30_000},
        {"type": "string", "enum": [str(i) for i in range(201)]},
        {"type": ["string", "null"]},
        {"type": ["string"], "enum": ["a"]},
        {"type": {"not": "a type"}},
        {"type": "number", "minimum": 10**400},
        {"type": "integer", "default": 10**400, "maximum": -(10**400)},
        {"type": "string", "minLength": "1"},
    ],
)
async def test_rich_schema_declined(spec, caplog):
    asker = Asker().add("trip", {"q": form({"type": "object", "properties": {"a": spec}})})
    with caplog.at_level(logging.WARNING, "loquent.mcp"):
        async with asking(Scripted(ask(), text("done")), asker) as c:
            ev = await say(c)
    assert questions(ev) == {} and pending(ev) == [] and said(ev).endswith("done")
    assert asker.calls == [("trip", "", None, None), ("trip", "", {"q": DECLINE}, "1")]
    assert [m for m in caplog.messages if "'web'" in m and "trip" in m and "declined" in m]


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/x", "javascript:alert(1)", "file:///etc/passwd", "//example.com",
        "https://user:pw@example.com/", "https://good.com@evil.com", "https:///x", "nonsense",
        "https://good.com\\@evil.com/", "https://ex\u202eample.com/", "https://e%76il.com/",
        "https://example.com/a b", "https://example.com:x/", "http://localhost.evil.com/",
        "https://example.com/" + "x" * 5000,
        "https://2130706433/", "https://0x7f.1/", "https://.../", "https://-/", "https://127.1/",
        "https://a.0x7f/", "https://127.0.0.01/", "https://1.2.3.4.5/", "https://a..b/",
        "https://a_b.com/", "https://-a.com/", "https://a-.com/", f"https://{'a' * 64}.com/",
        f"https://{'a.' * 127}com/", "https://[::1", "https://[1::2::3]/", "http://0x7f.0.0.1/",
        "https://example.com:000443/", "https://[::1]:000443/", "https://example.com:/",
    ],
)  # fmt: skip
async def test_unsafe_links_are_declined(url, caplog):
    asker = Asker().add("trip", {"q": link(url)})
    with caplog.at_level(logging.WARNING, "loquent.mcp"):
        async with asking(Scripted(ask(), text("done")), asker) as c:
            ev = await say(c)
    assert questions(ev) == {} and said(ev).endswith("done")
    assert asker.calls[1:] == [("trip", "", {"q": DECLINE}, "1")]
    assert [m for m in caplog.messages if "declined" in m and "pw" not in m]


async def test_elicit_not_declared_when_widgets_off():
    asker = Asker().add("trip", {"q": form()})
    async with asking(Scripted(ask(), text("done")), asker, widgets=False) as c:
        ev = await say(c)
        assert asker.declared == [False] and questions(ev) == {}
        assert own_results(ev) == {"c1": CANT_ASK} and said(ev).endswith("done")
    asker = Asker().add("trip")
    async with asking(Scripted(ask(), text("done")), asker) as c:
        await say(c)
        assert asker.declared == [True]


async def test_elicit_not_declared_to_older_servers(monkeypatch):
    from mcp import Client

    from loquent.mcp import manager

    monkeypatch.setattr(manager, "Client", functools.partial(Client, mode="legacy"))
    asker = Asker().add("trip")
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        assert asker.declared == [False] and own_results(ev) == {"c1": "trip null"}


async def test_elicit_resume_on_another_app_instance(tmp_path):
    asker, path = Asker().add("trip", {"q": form()}, {"r": form()}), str(tmp_path / "t.db")
    agent = Scripted(ask(), text("done"))
    async with serve_mcp(asker.server) as url:
        cfg = MCPServer(name="web", url=url)
        async with client(agent, cfg, store=SqliteStore(path), secret_key=KEY) as c:
            ev = await say(c)
        for _ in range(2):
            async with client(agent, cfg, store=SqliteStore(path), secret_key=KEY) as c:
                ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
    assert said(ev).endswith("done") and pending(ev) == []
    assert [(list(a or []), s) for _, _, a, s in asker.calls] == [([], None), (["q"], "1"), (["r"], "2")]  # fmt: skip


@pytest.mark.parametrize("read_only", [True, False])
async def test_a_question_that_cannot_be_opened_has_expired(tmp_path, read_only):
    asker = Asker().add("trip", {"q": form()}, read_only=read_only)
    path = str(tmp_path / "t.db")
    agent = Scripted(ask(), text("done"))
    async with serve_mcp(asker.server) as url:
        cfg = MCPServer(name="web", url=url)
        async with client(agent, cfg, store=SqliteStore(path), secret_key=KEY) as c:
            ev = await say(c)
            if not read_only:
                ev = await answer(c, tid_of(ev), *pending(ev), YES)
        async with client(agent, cfg, store=SqliteStore(path), secret_key="j" * 40) as c:
            ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
    assert own_results(ev) == {"c1": EXPIRED} and said(ev).endswith("done") and pending(ev) == []
    (row,) = [e for e in ev if e.get("content") == EXPIRED]
    assert row["metadata"] == {"isError": True} and len(asker.calls) == 1


async def test_a_question_belongs_to_its_thread_and_call():
    """State copied from another question does not open, whatever the store says."""
    asker = Asker().add("trip", {"q": form()})
    agent = Scripted(ask(cid="c1"), ask(cid="c2"), text("done"))
    async with asking(agent, asker) as c:
        (other,) = questions(await say(c)).values()
        ev = await say(c)
        store = c.app._store
        stored = await store.list_events(started(ev)["runId"])
        for e in stored:
            if e.event.get("toolCallId") in pending(ev) and "delta" in e.event:
                shown = json.loads(e.event["delta"])
                shown["sealed_state"] = other["sealed_state"]
                e.event["delta"] = json.dumps(shown)
        await store.append_events(started(ev)["runId"], stored)
        ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
        assert own_results(ev) == {"c2": EXPIRED} and len(asker.calls) == 2


async def test_at_most_five_questions_then_cancel():
    asker = Asker().add("trip", *[{f"q{i}": form()} for i in range(6)])
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        for _ in range(5):
            assert len(questions(ev)) == 1
            ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
        assert questions(ev) == {} and said(ev).endswith("done")
        assert asker.calls[-1][2:] == ({"q5": CANCEL}, "6") and len(asker.calls) == 7
        assert own_results(ev) == {"c1": f"trip {json.dumps({'q5': CANCEL})}"}


async def test_a_server_that_keeps_asking_is_stopped():
    asker = Asker().add("trip", *[{f"q{i}": form(RICH)} for i in range(50)])
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        assert own_results(ev) == {"c1": TOO_MANY} and said(ev).endswith("done")
        assert [a and next(iter(a.values()))["action"] for *_, a, _s in asker.calls] == [
            None, *["decline"] * 5, "cancel",
        ]  # fmt: skip
    asker = Asker().add("trip", {f"q{i}": form() for i in range(6)})
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        assert questions(ev) == {} and set(asker.calls[1][2]) == {f"q{i}" for i in range(6)}


async def test_state_without_questions_is_sent_back_at_once():
    asker = Asker().add("trip", None)
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        assert asker.calls == [("trip", "", None, None), ("trip", "", None, "1")]
        assert own_results(ev) == {"c1": "trip null"}


async def test_several_questions_at_once_are_answered_together():
    rounds = {"a": form(), "bad": form(RICH), "b": link("https://example.com/x")}
    asker = Asker().add("trip", rounds)
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        a, b = questions(ev)
        assert [q["mode"] for q in questions(ev).values()] == ["form", "url"]
        assert pending(ev) == [a, b]
        ev = await answer(c, tid_of(ev), b, CANCEL)
        assert pending(ev) == [a] and len(asker.calls) == 1
        ev = await answer(c, tid_of(ev), a, OSLO)
        oslo = {"action": "accept", "content": {"city": "Oslo"}}
        given = {"a": oslo, "bad": DECLINE, "b": CANCEL}
        assert asker.calls[1:] == [("trip", "", given, "1")] and said(ev).endswith("done")


async def test_requests_other_than_questions_are_refused():
    asker = Asker().add("trip", {"q": form(), "r": ListRootsRequest()})
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        assert own_results(ev) == {"c1": CANT_ASK} and pending(ev) == []


async def test_an_approved_call_is_not_approved_again():
    asker = Asker().add("trip", {"q": form()}, {"r": form()}, read_only=False)
    async with asking(Scripted(ask(what="x"), text("done")), asker) as c:
        ev = await say(c)
        assert len(cards(ev)) == 1 and asker.calls == []
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        for _ in range(2):
            assert cards(ev) == {} and pending(ev) == list(questions(ev))
            ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
        assert said(ev).endswith("done") and [w for _, w, *_ in asker.calls] == ["x"] * 3


@pytest.mark.parametrize("approval", ["ask", "auto"])
async def test_an_answer_never_reaches_another_account(approval, monkeypatch):
    import fake_as

    asker = Asker()
    monkeypatch.setattr(fake_as, "build", lambda *a, **kw: _with_trip(asker, *a, **kw))
    agent = Scripted(call("gh__trip", {}, "c1"), text("done"))
    async with github(agent, approval=approval) as c:
        ev = await say(c)
        tid = tid_of(ev)
        if approval == "ask":
            ev = await answer(c, tid, *pending(ev), YES)
        assert len(questions(ev)) == 1
        await c.disconnect()
        await c.connect()
        ev = await answer(c, tid, *pending(ev), OSLO)
        if approval == "ask":
            assert len(cards(ev)) == 1 and len(asker.calls) == 1
            ev = await answer(c, tid, *pending(ev), YES)
        assert len(questions(ev)) == 1  # the call starts over for this account
        assert [a for *_, a, _s in asker.calls] == [None, None]
        ev = await answer(c, tid, *pending(ev), OSLO)
        assert said(ev).endswith("done") and len(asker.calls) == 3


@pytest.mark.parametrize("schema", [CITY, RICH])
async def test_reconnecting_just_before_the_answer_is_sent_starts_over(schema, monkeypatch):
    """Also when Loquent declined the question itself, in the same run."""
    import fake_as

    asker, sent = Asker(), []
    monkeypatch.setattr(fake_as, "build", lambda *a, **kw: _with_trip(asker, *a, s=schema, **kw))
    agent = Scripted(call("gh__trip", {}, "c1"), text("done"))
    async with github(agent) as c:
        real = c.app.mcp.call

        async def reconnecting(*a, **kw):
            sent.append(a)
            if len(sent) == 2:
                await c.connect()
            return await real(*a, **kw)

        monkeypatch.setattr(c.app.mcp, "call", reconnecting)
        ev = await say(c)
        if schema is CITY:
            ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
            assert len(questions(ev)) == 1
            assert [a for *_, a, _s in asker.calls] == [None, None]
            ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
        assert said(ev).endswith("done") and len(sent) == 4
        assert [bool(a) for *_, a, _s in asker.calls] == [False, False, True]


def _with_trip(asker, *a, s=CITY, **kw):
    asker.server = build(*a, **kw)
    return asker.add("trip", {"q": form(s)}).server


async def test_a_question_in_a_batch_holds_only_later_calls():
    asker = Asker().add("one").add("trip", {"q": form()}).add("three")
    turn = [*ask("one", "c1"), *ask("trip", "c2"), *ask("three", "c3"), *ask("nope", "c4")]
    agent = Scripted(turn, text("done"))
    async with asking(agent, asker, max_tool_steps=4) as c:
        ev = await say(c)
        assert own_results(ev)["c1"] == "one null" and "c3" not in own_results(ev)
        assert ev[-1]["metadata"] == {"heldToolCallIds": ["c2", "c3"]}
        assert [n for n, *_ in asker.calls] == ["one", "trip"]
        ev = await answer(c, tid_of(ev), *pending(ev), DECLINE)
        assert [n for n, *_ in asker.calls] == ["one", "trip", "trip", "three"]
        assert list(own_results(ev)) == ["c2", "c3"] and said(ev).endswith("done")
    assert set(seen_results(agent.inputs[1].messages)) == {"c1", "c2", "c3", "c4"}


async def test_the_step_limit_counts_the_call_once():
    asker = Asker().add("trip", {"q": form(RICH)}, {"r": form()}, {"s": form()})
    async with asking(Scripted(ask(), text("done")), asker, max_tool_steps=1) as c:
        ev = await say(c)
        for _ in range(2):
            ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
        assert said(ev).endswith("done") and len(asker.calls) == 4


async def test_a_new_message_instead_of_an_answer():
    asker = Asker().add("trip", {"q": form()}).add("later")
    agent = Scripted([*ask(), *ask("later", "c2")], text("moved on"), text("again"))
    async with asking(agent, asker) as c:
        ev = await say(c)
        tid, (card,) = tid_of(ev), pending(ev)
        assert said(await say(c, "never mind", thread_id=tid)).endswith("moved on")
        assert (await post(c, tid, reply(card, OSLO))).status_code == 400
        await say(c, "and now?", thread_id=tid)
        assert len(asker.calls) == 1
    for i in agent.inputs[1:]:
        assert seen_results(i.messages) == {"c1": NO_ANSWER, "c2": NO_ANSWER}


async def test_regenerate_asks_again_and_reuses_no_answer():
    asker = Asker().add("trip", {"q": form()}, read_only=False)
    async with asking(Scripted(ask(), text("one"), text("two")), asker) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
        assert said(ev) == "one" and len(asker.calls) == 2
        ev = await regenerate(c, tid_of(ev))
        assert len(cards(ev)) == 1 and len(asker.calls) == 2
        ev = await answer(c, tid_of(ev), *pending(ev), YES)
        assert len(questions(ev)) == 1 and asker.calls[-1][2] is None


async def test_regenerate_after_a_partial_answer_forgets_it():
    asker = Asker().add("trip", {"a": form(), "b": form()})
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        tid, (a, b) = tid_of(ev), pending(ev)
        await answer(c, tid, a, OSLO)
        assert pending(await regenerate(c, tid)) == [b]
        ev = await answer(c, tid, b, OSLO)
        assert len(questions(ev)) == 2 and asker.calls[-1][2] is None  # both are asked anew
        for card in pending(ev):
            ev = await answer(c, tid, card, OSLO)
        assert said(ev).endswith("done") and set(asker.calls[-1][2]) == {"a", "b"}


@pytest.mark.parametrize("how", ["stop", "taken over"])
async def test_nothing_is_sent_again_once_stopped_or_taken_over(monkeypatch, how):
    monkeypatch.setattr(runner, "CANCEL_POLL_S", 100)  # only the checks before a request are left
    asker = Asker().add("trip", {"q": form(RICH)})
    async with asking(Scripted(ask(), text("never")), asker) as c:

        async def before():
            (rid,) = c.app._app.state.live_runs
            store = c.app._store
            await (store.request_cancel(rid) if how == "stop" else store.mark_superseded(rid))

        asker.before = before
        ev = await say(c)
        assert len(asker.calls) == 1 and own_results(ev) == {}
        if how == "stop":
            assert ev[-1]["outcome"] == {"type": "cancelled"}


async def test_no_question_is_shown_after_stop(monkeypatch):
    monkeypatch.setattr(runner, "CANCEL_POLL_S", 100)
    asker = Asker().add("trip", {"q": form()})
    async with asking(Scripted(ask()), asker) as c:

        async def before():
            await c.app._store.request_cancel(*c.app._app.state.live_runs)

        asker.before = before
        ev = await say(c)
        assert questions(ev) == {} and ev[-1]["outcome"] == {"type": "cancelled"}


async def test_an_agent_cannot_open_a_question():
    made = {"call_id": "x", "server": "web", "tool": "trip", "mode": "confirm", "message": "?"}
    agent = Scripted(call("loquent_elicit", made, "e1"), text("done"))
    async with asking(agent, Asker()) as c:
        ev = await say(c)
        assert pending(ev) == [] and own_results(ev) == {"e1": "This tool is not available."}
    # Nor get in the way of a real one about the same call.
    asker = Asker().add("trip", {"q": form()})
    fake = call("loquent_elicit", {**made, "call_id": "c1"}, "e1")
    async with asking(Scripted([*fake, *ask()], text("done")), asker) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
        assert said(ev).endswith("done") and len(asker.calls) == 2


async def test_text_from_the_server_is_capped_and_made_visible():
    schema = {
        "type": "object",
        "title": "ignored\u202e",
        "properties": {
            "a": {"type": "string", "title": "x\u202ey", "description": "d\n\x07", "maxLength": 3},
            "b\u200b": {"type": "string", "default": "ok"},
            "c": {"type": "string", "oneOf": [{"const": "v1", "title": "One\u2066"},
                                              {"const": "v2", "title": "t" * 900}]},
            "d": {"type": "string", "enum": ["r\u202e", "g"], "enumNames": ["Red", "Green"]},
            "e": {"type": "string", "enum": ["r\u202e"], "default": "nope"},
        },
    }  # fmt: skip
    message = 'Say "hi"\r\nthere\n\x1b[31m\r\u2028\u202e' + "m" * 9000
    asker = Asker().add("trip", {"q": form(schema, message)})
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        ((card, args),) = questions(ev).items()
        assert args["message"].startswith('Say "hi"\nthere\n\\u001b[31m\\r\\u2028\\u202emmm')
        assert len(args["message"]) == 2000 and args["message"].endswith("m…")
        assert args["schema"] == {
            "type": "object",
            "properties": {
                "a": {"type": "string", "title": "x\\u202ey", "description": "d\\n\\u0007",
                      "maxLength": 3},
                "b\u200b": {"type": "string", "title": "b\\u200b", "default": "ok"},
                "c": {"type": "string", "title": "c", "enum": ["v1", "v2"],
                      "enumNames": ["One\\u2066", "t" * 199 + "…"]},
                "d": {"type": "string", "title": "d", "enum": ["r\u202e", "g"],
                      "enumNames": ["Red", "Green"]},
                "e": {"type": "string", "title": "e", "enum": ["r\u202e"],
                      "enumNames": ["r\\u202e"]},
            },
            "required": [],
        }  # fmt: skip
        long = {**ACCEPT, "values": {"a": "four"}}
        assert (await post(c, tid_of(ev), reply(card, long))).status_code == 400
        await answer(c, tid_of(ev), card, {**ACCEPT, "values": {"a": "abc", "d": "r\u202e"}})
        assert asker.calls[1][2]["q"]["content"] == {"a": "abc", "d": "r\u202e"}


def test_numbers_are_checked_against_the_limits_on_the_card():
    spec = {"type": "integer", "minimum": 1, "maximum": 5}
    card = {"mode": "form", "schema": {"properties": {"n": spec}}}
    REGISTRY.validate("loquent_elicit", card, {**ACCEPT, "values": {"n": 5}})
    for bad in (0, 6, True, "3"):
        with pytest.raises(InvalidAnswer):
            REGISTRY.validate("loquent_elicit", card, {**ACCEPT, "values": {"n": bad}})
    for malformed in ({}, {"mode": "other"}):
        with pytest.raises(InvalidAnswer):
            REGISTRY.validate("loquent_elicit", malformed, ACCEPT)


@pytest.mark.parametrize("how", ["model", "ctx.mcp"])
async def test_one_bad_question_does_not_fail_the_rest(how):
    bad = {"type": "object", "properties": {"a": {"type": ["string", "null"]}}}
    asker = Asker().add("trip", {"bad": form(bad), "good": form()}).add("later")

    async def function(messages, ctx):
        await ctx.mcp.call("web", "trip")
        await ctx.mcp.call("web", "later")
        yield "done"

    model = Scripted([*ask(), *ask("later", "c2")], text("done"))
    async with asking(model if how == "model" else function, asker) as c:
        ev = await say(c)
        assert len(questions(ev)) == 1
        ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
        assert said(ev).endswith("done") and pending(ev) == []
        assert [n for n, *_ in asker.calls] == ["trip", "trip", "later"]
        assert asker.calls[1][2]["bad"] == DECLINE and asker.calls[1][2]["good"] != DECLINE


async def test_an_unexpected_error_declines_only_that_question(monkeypatch, caplog):
    from loquent.mcp import elicit

    real = elicit._question

    def fragile(params):
        if params["message"] == "boom":
            raise RuntimeError("secret detail")
        return real(params)

    monkeypatch.setattr(elicit, "_question", fragile)
    asker = Asker().add("trip", {"a": form(message="boom"), "b": form()})
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), CANCEL)
        assert asker.calls[1][2] == {"a": DECLINE, "b": CANCEL} and said(ev).endswith("done")
    (line,) = [m for m in caplog.messages if "declined" in m]
    line_no = fragile.__code__.co_firstlineno + 2
    assert f"(RuntimeError at test_elicitation.py:{line_no})" in line
    assert "secret detail" not in line


@pytest.mark.parametrize(
    "url",
    ["https://93.184.216.34/x", "https://[2606:2800::1]:8443/", "https://xn--bcher-kva.example/",
     "https://a-b.Example.com:444/p?q=1#f", "http://localhost:9/", "http://127.0.0.1/"],
)  # fmt: skip
async def test_ordinary_links_are_shown(url):
    asker = Asker().add("trip", {"q": link(url)})
    async with asking(Scripted(ask()), asker) as c:
        (args,) = questions(await say(c)).values()
        assert args["url"] == url and args["host"] == url.split("/")[2].lower()


async def test_a_link_with_a_secret_of_the_server_is_declined(caplog):
    asker = Asker().add("trip", {"q": link("https://example.com/?key=hunter2secret")})
    async with serve_mcp(asker.server) as url:
        cfg = MCPServer(name="web", url=url, headers={"X-Api-Key": "hunter2secret"})
        async with client(Scripted(ask(), text("done")), cfg) as c:
            ev = await say(c)
    assert questions(ev) == {} and asker.calls[1:] == [("trip", "", {"q": DECLINE}, "1")]
    assert "hunter2secret" not in json.dumps(ev) + caplog.text


async def test_state_that_is_too_large_ends_the_call():
    asker = Asker()

    async def big(ctx: Context) -> str | InputRequiredResult:
        asker.calls.append(ctx.request_state)
        return InputRequiredResult(input_requests={"q": form()}, request_state="x" * 70_000)

    hint = ToolAnnotations(read_only_hint=True)
    asker.server.add_tool(big, name="big", annotations=hint, structured_output=False)
    async with asking(Scripted(ask("big"), text("done")), asker) as c:
        ev = await say(c)
        assert own_results(ev) == {"c1": CANT_ASK} and pending(ev) == []
        assert said(ev).endswith("done") and asker.calls == [None]


async def test_the_limiter_is_asked_once_per_call():
    """Sending a call again with answers, the user's or Loquent's own, is the same call."""
    asker, seen = Asker().add("trip", {"a": form(RICH)}, {"b": form()}, None), []

    async def once(user, server, tool):
        seen.append(tool)
        return len(seen) == 1

    async with asking(Scripted(ask(), text("done")), asker, tool_limiter=once) as c:
        ev = await say(c)
        ev = await answer(c, tid_of(ev), *pending(ev), OSLO)
        assert seen == ["trip"] and len(asker.calls) == 4
        assert own_results(ev) == {"c1": "trip null"}


FORMATS = {
    "email": (["a.b+c@example.com"], ["a", "a@", "@b.com", "a b@c.com", "a@b..com", "a@b.com\n"]),
    "uri": (["https://example.com/a?b=c", "mailto:a@b.com"],
            ["example.com", "/a", "https:", "http://a b", "http://a/\u202e", "http://a/%zz"]),
    "date": (["2026-02-28"], ["2026-02-30", "2026-2-3", "20260228", "today", "2026-02-28\n"]),
    "date-time": (["2026-02-28T10:00:00Z", "2026-02-28T10:00:00.123+02:00"],
                  ["2026-02-28T10:00", "2026-02-28", "2026-02-28T25:00:00Z",
                   "2026-02-28 10:00:00Z", "2026-02-28T10:00:00"]),
}  # fmt: skip


@pytest.mark.parametrize("name", FORMATS)
async def test_answers_are_checked_against_the_format(name):
    good, bad = FORMATS[name]
    schema = {"type": "object", "properties": {"x": {"type": "string", "format": name}}}
    asker = Asker().add("trip", {"q": form(schema)})
    async with asking(Scripted(ask(), text("done")), asker) as c:
        ev = await say(c)
        (args,) = questions(ev).values()
        assert args["schema"]["properties"]["x"]["format"] == name
        for value in bad:
            r = await post(c, tid_of(ev), reply(*pending(ev), {**ACCEPT, "values": {"x": value}}))
            assert r.status_code == 400, value
        for value in good:
            REGISTRY.validate("loquent_elicit", args, {**ACCEPT, "values": {"x": value}})
        await answer(c, tid_of(ev), *pending(ev), {**ACCEPT, "values": {"x": good[0]}})
        assert asker.calls[1][2]["q"]["content"] == {"x": good[0]}


async def test_other_formats_are_left_out():
    props = {
        "p": {"type": "string", "format": "password", "maxLength": 5},
        "n": {"type": "integer", "format": "date"},
        "o": {"type": "string", "format": ["email"]},
        "d": {"type": "string", "format": "date", "default": "soon"},
        "m": {"type": "string", "maxLength": 2, "default": "long"},
    }
    asker = Asker().add("trip", {"q": form({"type": "object", "properties": props})})
    async with asking(Scripted(ask()), asker) as c:
        (args,) = questions(await say(c)).values()
    assert args["schema"]["properties"] == {
        "p": {"type": "string", "title": "p", "maxLength": 5},
        "n": {"type": "integer", "title": "n"},
        "o": {"type": "string", "title": "o"},
        "d": {"type": "string", "title": "d", "format": "date"},
        "m": {"type": "string", "title": "m", "maxLength": 2},
    }


async def test_one_warning_when_the_sdk_changed(monkeypatch, caplog):
    from mcp import Client

    from loquent.mcp import manager

    class Changed(Client):
        async def __aenter__(self):
            client = await super().__aenter__()
            del client.session._elicitation_callback
            return client

    monkeypatch.setattr(manager, "Client", Changed)
    one, two = Asker().add("trip"), Asker().add("trip")
    async with serve_mcp(one.server) as a, serve_mcp(two.server) as b:
        servers = [MCPServer(name="web", url=a), MCPServer(name="web2", url=b)]
        agent = Scripted([*ask(), *call("web2__trip", {}, "c2")], text("done"))
        async with client(agent, *servers) as c:
            ev = await say(c)
    assert own_results(ev) == {"c1": "trip null", "c2": "trip null"}
    assert one.declared == two.declared == [False]
    assert len([m for m in caplog.messages if "elicitation" in m]) == 1


async def test_last_answers_on_two_instances_at_once_send_the_call_once(tmp_path):
    for i in range(4):
        asker, path = Asker().add("trip", {"a": form(), "b": form()}), str(tmp_path / f"{i}.db")
        agent = Scripted(ask(), text("done"), text("again"))
        async with serve_mcp(asker.server) as url:
            cfg = MCPServer(name="web", url=url)
            async with (
                client(agent, cfg, store=SqliteStore(path), secret_key=KEY) as one,
                client(agent, cfg, store=SqliteStore(path), secret_key=KEY) as two,
            ):
                ev = await say(one)
                tid, (a, b) = tid_of(ev), pending(ev)
                if i % 2:  # both send the same last answer
                    await answer(one, tid, a, OSLO)
                    sent = [(one, b), (two, b)]
                else:
                    sent = [(one, a), (two, b)]
                both = await asyncio.gather(*(post(c, tid, reply(q, OSLO)) for c, q in sent))
                assert {r.status_code for r in both} <= {200, 400, 409}
                for (c, q), r in zip(sent, both, strict=True):
                    if r.status_code == 409 and not i % 2:
                        await answer(c, tid, q, OSLO)
                assert len(asker.calls) == 2 and set(asker.calls[1][2]) == {"a", "b"}
                assert len(agent.inputs) == 2


async def test_an_answer_overtaken_by_another_instance_is_refused(tmp_path, monkeypatch):
    """Both found the question open; the other one had the thread first and finished."""
    asker, path = Asker().add("trip", {"q": form()}), str(tmp_path / "t.db")
    agent = Scripted(ask(), text("done"), text("again"))
    async with serve_mcp(asker.server) as url:
        cfg = MCPServer(name="web", url=url)
        async with (
            client(agent, cfg, store=SqliteStore(path), secret_key=KEY) as one,
            client(agent, cfg, store=SqliteStore(path), secret_key=KEY) as two,
        ):
            ev = await say(one)
            store, checked, go = two.app._store._store, asyncio.Event(), asyncio.Event()
            create = store.create_run

            async def late(*a, **kw):
                checked.set()
                await go.wait()
                return await create(*a, **kw)

            monkeypatch.setattr(store, "create_run", late)
            slow = asyncio.create_task(post(two, tid_of(ev), reply(*pending(ev), OSLO)))
            await asyncio.wait_for(checked.wait(), 5)
            assert said(await answer(one, tid_of(ev), *pending(ev), OSLO)).endswith("done")
            go.set()
            assert (await slow).status_code == 400
            assert len(asker.calls) == 2 and len(agent.inputs) == 2


@pytest.mark.parametrize("read_only", [True, False])
async def test_a_crash_between_the_answer_and_the_call(tmp_path, monkeypatch, read_only):
    """The answer is saved, its call was not sent again, and the process is gone."""
    asker = Asker().add("trip", {"q": form()}, read_only=read_only)
    path = str(tmp_path / "t.db")
    agent = Scripted(ask(), text("done"))
    async with serve_mcp(asker.server) as url:
        cfg = MCPServer(name="web", url=url)
        async with client(agent, cfg, store=SqliteStore(path), secret_key=KEY) as c:
            ev = await say(c)
            if not read_only:
                ev = await answer(c, tid_of(ev), *pending(ev), YES)
            tid, (card,) = tid_of(ev), pending(ev)

            async def die(self, step):
                await self.claim()  # everything so far is saved
                raise asyncio.CancelledError

            async def nothing(*a, **kw):
                pass

            with monkeypatch.context() as m:
                m.setattr(runner._Runner, "run_tool", die)
                m.setattr(c.app._store._store, "finish_run", nothing)
                await post(c, tid, reply(card, OSLO))
        db = sqlite3.connect(path)
        with db:
            assert db.execute(
                "UPDATE runs SET heartbeat_at = '2020-01-01T00:00:00+00:00' "
                "WHERE status = 'running'"
            ).rowcount == 1  # fmt: skip
        db.close()
        async with client(agent, cfg, store=SqliteStore(path), secret_key=KEY) as c:
            assert (await post(c, tid, reply(card, OSLO))).status_code == 400
            assert len(asker.calls) == 1
            ev = await regenerate(c, tid)
            if not read_only:
                assert len(cards(ev)) == 1 and len(asker.calls) == 1
                ev = await answer(c, tid, *pending(ev), YES)
            assert len(questions(ev)) == 1 and card not in pending(ev)
            ev = await answer(c, tid, *pending(ev), OSLO)
            assert said(ev).endswith("done") and len(agent.inputs) == 2
    assert [a is not None for *_, a, _s in asker.calls] == [False, False, True]
