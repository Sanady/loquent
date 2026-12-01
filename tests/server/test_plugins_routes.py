"""Plugin files over HTTP, plugin widget tools in runs, and /api/config.plugins."""

import asyncio
import json
import os

import httpx
import pytest
from ag_ui.core import ToolCallArgsEvent, ToolCallEndEvent, ToolCallStartEvent
from srv import make_client, run_message, sse_events, started
from starlette.applications import Starlette
from starlette.routing import Mount

from loquent import App, ui
from loquent.plugins import PluginError
from loquent.settings import Settings
from loquent.store.sqlite import SqliteStore

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; form-action 'self'; base-uri 'self'; "
    "frame-ancestors 'none'"
)
JS = "export default function setup(lq) {}\n"
ORDER_TOOL = {
    "name": "order_card",
    "description": "Ask the user to approve an order.",
    "parameters": {
        "message": "A one-line summary of the order.",
        "schema": {
            "type": "object",
            "properties": {"approved": {"type": "boolean"}, "qty": {"type": "integer"}},
            "required": ["approved"],
        },
    },
}


@pytest.fixture
def plugins_dir(tmp_path):
    d = tmp_path / "plugins"
    d.mkdir()
    (d / "order-card.js").write_text(JS, newline="\n")
    (d / "order-card.css").write_text("order-card { color: var(--lq-accent) }", newline="\n")
    (d / "order-card.tools.json").write_text(json.dumps([ORDER_TOOL]), newline="\n")
    (d / "badge.mjs").write_text(JS, newline="\n")
    (d / "notes.txt").write_text("not a plugin", newline="\n")
    (d / ".secret.js").write_text("hidden", newline="\n")
    (tmp_path / "outside.js").write_text("outside the plugins dir", newline="\n")
    return d


def order_agent(messages, ctx):
    """Asks for an order_card the first time; then reports the answer it got."""
    if ctx.answer is not None:
        return f"got {json.dumps(ctx.answer.value)} for {ctx.answer.key}"
    call = "order-1"
    args = {"message": "2 x widget", "key": "ord"}
    return [
        ToolCallStartEvent(tool_call_id=call, tool_call_name="order_card"),
        ToolCallArgsEvent(tool_call_id=call, delta=json.dumps(args)),
        ToolCallEndEvent(tool_call_id=call),
        "never sent: the run stops at the widget call",
    ]


async def tool_result(c, tid, call_id, answer):
    body = {
        "thread_id": tid,
        "input": {"type": "tool_result", "tool_call_id": call_id, "answer": answer},
    }
    return await c.post("/api/runs", json=body)


async def raw_get(app, path: str) -> tuple[int, bytes]:
    """GET ``path`` exactly as given, bypassing the client's URL normalisation."""
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": path, "raw_path": path.encode(), "root_path": "",
        "query_string": b"", "headers": [(b"host", b"test")], "server": ("test", 80),
        "client": ("127.0.0.1", 1),
    }  # fmt: skip
    await app(scope, receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, body


async def test_plugins_route_serves_only_listed_files(plugins_dir):
    async with make_client(settings=Settings(plugins_dir=plugins_dir)) as c:
        r = await c.get("/plugins/order-card.js")
        assert r.status_code == 200
        assert r.text == JS
        assert r.headers["content-type"].startswith("text/javascript")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["cache-control"] == "no-cache"
        r = await c.get("/plugins/badge.mjs")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
        r = await c.get("/plugins/order-card.css")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/css")
        assert r.headers["cache-control"] == "no-cache"
        assert (await c.head("/plugins/order-card.js")).status_code == 200

        for path in (
            "/plugins/order-card.tools.json",
            "/plugins/notes.txt",
            "/plugins/.secret.js",
            "/plugins/missing.js",
            "/plugins/",
            "/plugins/%2e%2e/outside.js",
            "/plugins/..%2foutside.js",
            "/plugins/..%5coutside.js",
            "/plugins/sub/order-card.js",
            "/plugins/order-card.js%00",
            "/plugins/ORDER-CARD.JS",
        ):
            r = await c.get(path)
            assert r.status_code == 404, path
            assert r.json() == {"error": "not_found"}, path
            assert "outside the plugins dir" not in r.text

        # A raw, unnormalised "../" (clients normalise it; a raw socket need not): a 404.
        for raw in ("/plugins/../outside.js", "/plugins/../plugins/order-card.tools.json"):
            status, body = await raw_get(c.app, raw)
            assert status == 404, raw
            assert b"outside the plugins dir" not in body
        assert (await c.post("/plugins/order-card.js")).status_code == 405


async def test_plugins_route_without_plugins_dir_is_404():
    async with make_client() as c:
        r = await c.get("/plugins/anything.js")
        assert r.status_code == 404 and r.json() == {"error": "not_found"}


async def test_file_removed_after_startup_is_404(plugins_dir):
    async with make_client(settings=Settings(plugins_dir=plugins_dir)) as c:
        (plugins_dir / "badge.mjs").unlink()
        assert (await c.get("/plugins/badge.mjs")).status_code == 404


async def test_file_replaced_by_a_fifo_is_404_without_hanging(plugins_dir):
    if not hasattr(os, "mkfifo"):
        pytest.skip("no FIFOs here")
    async with make_client(settings=Settings(plugins_dir=plugins_dir)) as c:
        (plugins_dir / "badge.mjs").unlink()
        os.mkfifo(plugins_dir / "badge.mjs")
        r = await asyncio.wait_for(c.get("/plugins/badge.mjs"), timeout=5)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}
        r = await asyncio.wait_for(c.head("/plugins/badge.mjs"), timeout=5)
        assert r.status_code == 404


async def test_file_swapped_for_a_symlink_after_startup_is_404(plugins_dir, tmp_path):
    async with make_client(settings=Settings(plugins_dir=plugins_dir)) as c:
        (plugins_dir / "badge.mjs").unlink()
        try:
            os.symlink(tmp_path / "outside.js", plugins_dir / "badge.mjs")
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are not available here")
        r = await c.get("/plugins/badge.mjs")
        assert r.status_code == 404
        assert "outside the plugins dir" not in r.text


async def test_open_failure_is_404_not_500(plugins_dir, monkeypatch):
    """The file vanishing between any check and the open: a 404."""
    from loquent.server import static

    def gone(*a, **kw):
        raise FileNotFoundError("raced away")

    async with make_client(settings=Settings(plugins_dir=plugins_dir)) as c:
        monkeypatch.setattr(static.os, "open", gone)
        r = await c.get("/plugins/order-card.js")
        assert r.status_code == 404 and r.json() == {"error": "not_found"}


async def test_head_and_etag_revalidation(plugins_dir):
    async with make_client(settings=Settings(plugins_dir=plugins_dir)) as c:
        r = await c.head("/plugins/order-card.js")
        assert r.status_code == 200 and r.content == b""
        assert r.headers["content-length"] == str(len(JS.encode()))
        etag = r.headers["etag"]
        r = await c.get("/plugins/order-card.js", headers={"If-None-Match": etag})
        assert r.status_code == 304 and r.content == b""
        assert r.headers["cache-control"] == "no-cache"
        (plugins_dir / "order-card.js").write_text(JS + "// v2\n", newline="\n")
        r = await c.get("/plugins/order-card.js", headers={"If-None-Match": etag})
        assert r.status_code == 200 and r.text.endswith("// v2\n")


async def test_file_added_after_startup_is_not_served(plugins_dir):
    async with make_client(settings=Settings(plugins_dir=plugins_dir)) as c:
        (plugins_dir / "late.js").write_text(JS, newline="\n")
        assert (await c.get("/plugins/late.js")).status_code == 404
        assert "late.js" not in (await c.get("/api/config")).json()["plugins"]


async def test_config_lists_plugins_sorted(plugins_dir):
    (plugins_dir / "aardvark.js").write_text(JS, newline="\n")
    async with make_client(settings=Settings(plugins_dir=plugins_dir)) as c:
        body = (await c.get("/api/config")).json()
        assert body["plugins"] == ["aardvark.js", "badge.mjs", "order-card.js"]
        assert body["plugin_css"] == ["order-card.css"]
        # Only the plugins' widget tools, never the built-ins.
        assert body["plugin_widgets"] == ["order_card"]


async def test_config_plugins_empty_without_plugins_dir():
    async with make_client() as c:
        body = (await c.get("/api/config")).json()
        assert body["plugins"] == []
        assert body["plugin_css"] == []
        assert body["plugin_widgets"] == []


async def test_csp_header_unchanged(plugins_dir):
    async with make_client(settings=Settings(plugins_dir=plugins_dir)) as c:
        for path in ("/plugins/order-card.js", "/plugins/order-card.css", "/api/config",
                     "/plugins/nope.js"):  # fmt: skip
            r = await c.get(path)
            assert r.headers["content-security-policy"] == CSP, path


async def test_plugin_tool_offered_in_run_input(plugins_dir):
    seen = {}

    class Spy:
        supports_widgets = True
        supports_attachments = False

        async def run(self, input, ctx):
            seen["tools"] = {t.name: t for t in input.tools}
            return
            yield

    async with make_client(adapter=Spy(), settings=Settings(plugins_dir=plugins_dir)) as c:
        sse_events(await run_message(c, "hi"))
    assert list(seen["tools"]) == [
        "loquent_confirm", "loquent_select", "loquent_form", "order_card",
    ]  # fmt: skip
    tool = seen["tools"]["order_card"]
    assert tool.description == "Ask the user to approve an order."
    assert tool.parameters["properties"]["message"] == {
        "type": "string",
        "description": "A one-line summary of the order.",
    }

    # widgets=False hides plugin tools too
    async with make_client(
        adapter=Spy(), settings=Settings(plugins_dir=plugins_dir, widgets=False)
    ) as c:
        sse_events(await run_message(c, "hi"))
    assert seen["tools"] == {}


async def test_plugin_tool_answer_validated_server_side(plugins_dir):
    async with make_client(order_agent, settings=Settings(plugins_dir=plugins_dir)) as c:
        ev = sse_events(await run_message(c, "order"))
        tid = started(ev)["threadId"]
        assert ev[-1]["outcome"]["pendingToolCallIds"] == ["order-1"]  # the run paused on it

        for forged in (
            {"values": {"approved": "yes"}},
            {"values": {}},
            {"values": {"approved": True, "qty": "2"}},
            {"values": {"approved": True, "admin": True}},
            {"confirmed": True},
            "approved",
        ):
            before = len(await c.store.list_runs(tid))
            r = await tool_result(c, tid, "order-1", forged)
            assert r.status_code == 400, forged
            assert r.json() == {"error": "invalid_answer"}
            assert len(await c.store.list_runs(tid)) == before  # no run started

        ev2 = sse_events(await tool_result(c, tid, "order-1", {"values": {"approved": True}}))
        result = next(e for e in ev2 if e["type"] == "TOOL_CALL_RESULT")
        assert json.loads(result["content"]) == {"values": {"approved": True}}
        texts = [e["delta"] for e in ev2 if e["type"] == "TEXT_MESSAGE_CONTENT"]
        assert texts == ['got {"values": {"approved": true}} for ord']


async def test_plugin_tool_unknown_without_its_plugin():
    """The same agent on an app without the plugin: order_card is an ordinary tool call."""
    async with make_client(order_agent) as c:
        ev = sse_events(await run_message(c, "order"))
        tid = started(ev)["threadId"]
        assert "pendingToolCallIds" not in ev[-1]["outcome"]
        r = await tool_result(c, tid, "order-1", {"values": {"approved": True}})
        assert r.status_code == 400 and r.json() == {"error": "invalid_answer"}


def plugin_widget_agent(messages, ctx):
    """order_agent written with the ui.ask helper instead of raw tool call events."""
    if ctx.answer is not None:
        return f"got {json.dumps(ctx.answer.value)} for {ctx.answer.key} ({ctx.answer.tool})"
    return [ui.ask(ui.PluginWidget("order_card", "2 x widget", key="ord"))]


async def test_ui_ask_plugin_widget_round_trip(plugins_dir):
    async with make_client(plugin_widget_agent, settings=Settings(plugins_dir=plugins_dir)) as c:
        ev = sse_events(await run_message(c, "order"))
        tid = started(ev)["threadId"]
        start = next(e for e in ev if e["type"] == "TOOL_CALL_START")
        assert start["toolCallName"] == "order_card"
        args = "".join(e["delta"] for e in ev if e["type"] == "TOOL_CALL_ARGS")
        assert json.loads(args) == {"message": "2 x widget", "key": "ord"}
        assert ev[-1]["outcome"]["pendingToolCallIds"] == [start["toolCallId"]]

        bad = await tool_result(c, tid, start["toolCallId"], {"values": {"approved": "yes"}})
        assert bad.status_code == 400
        ev2 = sse_events(
            await tool_result(c, tid, start["toolCallId"], {"values": {"approved": True}})
        )
        texts = [e["delta"] for e in ev2 if e["type"] == "TEXT_MESSAGE_CONTENT"]
        assert texts == ['got {"values": {"approved": true}} for ord (order_card)']


async def test_ui_ask_plugin_widget_without_its_plugin_is_a_run_error():
    async with make_client(plugin_widget_agent) as c:
        r = await run_message(c, "order")
        ev = sse_events(r)
        assert ev[-1]["type"] == "RUN_ERROR"
        assert not any(e["type"] == "TOOL_CALL_START" for e in ev)


# Apps: load once, isolation, sub-paths


def app_settings(tmp_path, **kw):
    return Settings(store_url=f"sqlite:///{tmp_path}/t.db", files_dir=str(tmp_path / "f"), **kw)


def client_for(app, base_url="http://test"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url)


async def test_app_holds_its_plugin_set(plugins_dir, tmp_path):
    app = App(order_agent, settings=app_settings(tmp_path, plugins_dir=plugins_dir))
    assert app.plugins.files == ["badge.mjs", "order-card.js"]
    assert app.plugins.registry.is_widget("order_card")


async def test_broken_tools_json_fails_app_construction_naming_the_file(plugins_dir, tmp_path):
    (plugins_dir / "order-card.tools.json").write_text("[{]", newline="\n")
    with pytest.raises(PluginError, match="order-card.tools.json"):
        App(order_agent, settings=app_settings(tmp_path, plugins_dir=plugins_dir))


async def test_two_apps_do_not_share_plugin_tools(plugins_dir, tmp_path):
    seen = {}

    def spy_for(label):
        class Spy:
            supports_widgets = True
            supports_attachments = False

            async def run(self, input, ctx):
                seen[label] = [t.name for t in input.tools]
                seen[label + "_ctx"] = ctx.widget_registry.is_widget("order_card")
                return
                yield

        return Spy()

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    with_plugins = App(
        spy_for("with"), settings=app_settings(tmp_path / "a", plugins_dir=plugins_dir),
        store=SqliteStore(":memory:"),
    )  # fmt: skip
    without = App(
        spy_for("without"), settings=app_settings(tmp_path / "b"), store=SqliteStore(":memory:")
    )
    for app in (with_plugins, without):
        async with app.lifespan(), client_for(app) as c:
            c.headers["X-Loquent-CSRF"] = ""
            sse_events(await run_message(c, "hi"))
            r = await c.get("/plugins/order-card.js")
            assert r.status_code == (200 if app is with_plugins else 404)
    assert seen["with"][-1] == "order_card" and seen["with_ctx"] is True
    assert "order_card" not in seen["without"] and seen["without_ctx"] is False


async def test_plugins_under_settings_root_path(plugins_dir):
    settings = Settings(root_path="/chat", plugins_dir=plugins_dir)
    async with make_client(settings=settings) as c:
        r = await c.get("/chat/plugins/order-card.js")
        assert r.status_code == 200 and r.text == JS
        assert (await c.get("/chat/plugins/order-card.css")).status_code == 200
        assert (await c.get("/chat/plugins/order-card.tools.json")).status_code == 404
        assert (await c.get("/plugins/order-card.js")).status_code == 404
        body = (await c.get("/chat/api/config")).json()
        assert body["plugins"] == ["badge.mjs", "order-card.js"]


async def test_plugins_when_app_is_mounted_under_a_sub_path(plugins_dir, tmp_path):
    app = App(order_agent, settings=app_settings(tmp_path, plugins_dir=plugins_dir))
    host = Starlette(routes=[Mount("/sub", app=app)])
    async with app.lifespan(), client_for(host) as c:
        r = await c.get("/sub/plugins/order-card.js")
        assert r.status_code == 200 and r.text == JS
        assert r.headers["content-type"].startswith("text/javascript")
        assert (await c.get("/sub/plugins/order-card.tools.json")).status_code == 404
        assert (await c.get("/sub/plugins/%2e%2e/outside.js")).status_code == 404
        assert (await c.get("/sub/api/config")).json()["plugin_css"] == ["order-card.css"]


async def test_revalidation_does_not_read_the_file(plugins_dir, monkeypatch):
    from loquent.server import static

    async with make_client(settings=Settings(plugins_dir=plugins_dir)) as c:
        etag = (await c.head("/plugins/order-card.js")).headers["etag"]
        reads = []
        real_read = static.os.read
        monkeypatch.setattr(static.os, "read", lambda fd, n: reads.append(n) or real_read(fd, n))
        r = await c.get("/plugins/order-card.js", headers={"If-None-Match": etag})
        assert r.status_code == 304 and r.headers["etag"] == etag
        assert reads == []
        r = await c.get("/plugins/order-card.js")
        assert r.status_code == 200 and r.text == JS and reads
