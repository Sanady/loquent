"""MCPManager: stdio and HTTP sessions, auth, tool listing, approval and calls."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import signal
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest
from fake_as import FakeAS, serve_protected_mcp
from mcp.types import (
    AudioContent,
    CallToolResult,
    EmbeddedResource,
    ResourceLink,
    TextContent,
    TextResourceContents,
    ToolAnnotations,
)
from servers import build, free_socket, serve_mcp

from loquent import App
from loquent.mcp.config import MCPServer, OAuthApp, ToolRules
from loquent.mcp.manager import Identity, MCPManager, resolve_approval
from loquent.mcp.results import to_outcome
from loquent.settings import Settings

SERVERS_PY = str(Path(__file__).with_name("servers.py"))
APP = Identity.app()


def stdio(name: str = "files", **kw) -> MCPServer:
    return MCPServer(name=name, command=sys.executable, args=[SERVERS_PY], **kw)


def http(url: str, name: str = "web", **kw) -> MCPServer:
    return MCPServer(name=name, url=url, **kw)


@asynccontextmanager
async def manager(*servers: MCPServer):
    m = MCPManager(list(servers), None, Settings())
    try:
        yield m
    finally:
        await m.aclose()


def by_exposed(tools):
    return {t.exposed: t for t in tools}


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


async def wait_gone(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if gone(pid):
            return True
        await asyncio.sleep(0.05)
    return gone(pid)


async def test_stdio_list_and_call():
    async with manager(stdio()) as m:
        tools = by_exposed(await m.tools_for(APP))
        echo = tools["files__echo"]
        assert (echo.server, echo.name, echo.description) == (
            "files",
            "echo",
            "Echo the text back.",
        )
        assert "text" in echo.input_schema["properties"]
        assert echo.approval == "ask"
        assert tools["files__lookup"].approval == "auto"  # readOnlyHint
        out = await m.call(APP, "files__echo", {"text": "hi"})
        assert (out.text, out.is_error, out.bytes) == ("hi", False, 2)
        assert await m.is_connected(APP, "files")
        assert m.server_of("files__echo").name == "files"
        assert m.server_of("nope__echo") is None


async def test_http_list_and_call():
    async with serve_mcp() as url, manager(http(url)) as m:
        tools = by_exposed(await m.tools_for(APP))
        assert {"web__echo", "web__slow", "web__huge", "web__image"} <= set(tools)
        out = await m.call(APP, "web__echo", {"text": "över http"})
        assert out.text == "över http" and not out.is_error
        err = await m.call(APP, "web__error", {"message": "nope"})
        assert err.is_error and "nope" in err.text
        missing = await m.call(APP, "web__missing", {})
        assert missing.is_error and missing.text == "This tool is not available."


async def test_header_auth_sent():
    headers = {"Authorization": "Bearer tok-header-1", "X-Team": "blue"}
    async with serve_mcp() as url, manager(http(url, headers=headers)) as m:
        out = await m.call(APP, "web__secret_echo", {})
        seen = json.loads(out.text)
        assert seen["authorization"] == "Bearer tok-header-1"
        assert seen["x-team"] == "blue"


async def test_stdio_env_minimal(monkeypatch):
    monkeypatch.setenv("LOQUENT_TEST_LEAK", "should-not-pass")
    monkeypatch.setenv("HOME", "/home/somebody")
    async with manager(stdio(env={"FOO": "bar"})) as m:
        out = await m.call(APP, "files__env", {})
        assert json.loads(out.text) == ["FOO", "PATH"]


async def test_app_oauth_client_credentials(monkeypatch):
    fake = FakeAS(client_id="crm-client", client_secret="crm-secret")
    async with serve_protected_mcp(fake) as (issuer, url):
        auth = OAuthApp(client_id="crm-client", client_secret="crm-secret", issuer=issuer)
        async with manager(http(url, name="crm", auth=auth)) as m:
            assert (await m.call(APP, "crm__echo", {"text": "a"})).text == "a"
            assert len(fake.token_requests) == 1
            assert fake.token_requests[0]["method"] == "client_secret_basic"
            # Reused: more calls and a listing fetch no new token.
            assert (await m.call(APP, "crm__echo", {"text": "b"})).text == "b"
            assert "crm__lookup" in by_exposed(await m.tools_for(APP))
            assert len(fake.token_requests) == 1

            # Two hours later the cached token has expired: the next call fetches a new one.
            from mcp.client.auth import oauth2
            from mcp.shared import auth_utils

            class Later:
                def __getattr__(self, name):
                    return getattr(time, name)

                def time(self):
                    return time.time() + 7200

            monkeypatch.setattr(oauth2, "time", Later())
            monkeypatch.setattr(auth_utils, "time", Later())
            assert (await m.call(APP, "crm__echo", {"text": "c"})).text == "c"
            assert len(fake.token_requests) == 2
            assert (await m.call(APP, "crm__echo", {"text": "d"})).text == "d"
            assert len(fake.token_requests) == 2


async def test_custom_httpx_auth_used():
    class Stamp(httpx2.Auth):
        def __init__(self):
            self.requests = 0

        def auth_flow(self, request):
            self.requests += 1
            request.headers["X-Custom"] = "stamped"
            yield request

    stamp = Stamp()
    async with serve_mcp() as url, manager(http(url, auth=stamp)) as m:
        out = await m.call(APP, "web__secret_echo", {})
        assert json.loads(out.text)["x-custom"] == "stamped"
        assert stamp.requests > 0


async def test_namespacing_and_collision_skipped(caplog):
    # Server "a" has tool "b__echo" and server "a__b" has tool "echo": both expose
    # "a__b__echo", so neither is offered. "bad.name" is not a valid tool name for models.
    srv = build(extra_tools=("b__echo", "bad.name"))
    async with serve_mcp(srv) as url, manager(http(url, name="a"), http(url, name="a__b")) as m:
        with caplog.at_level(logging.WARNING, logger="loquent.mcp"):
            tools = by_exposed(await m.tools_for(APP))
        assert "a__b__echo" not in tools
        assert {"a__echo", "a__lookup", "a__b__lookup"} <= set(tools)
        assert tools["a__echo"].name == "echo" and tools["a__b__lookup"].server == "a__b"
        assert not any("bad.name" in t for t in tools)
        assert "a__b__echo" in caplog.text and "bad.name" in caplog.text
        out = await m.call(APP, "a__b__echo", {"text": "x"})
        assert out.is_error and out.text == "This tool is not available."


def rules(**kw) -> MCPServer:
    approval = kw.pop("approval", None)
    return MCPServer(
        name="s", url="https://x.example/mcp", approval=approval, tools=ToolRules(**kw)
    )


RO = ToolAnnotations(read_only_hint=True)


@pytest.mark.parametrize(
    ("server", "tool", "annotations", "expected"),
    [
        (rules(), "search", None, "ask"),
        (rules(), "search", RO, "auto"),
        (rules(), "search", {"readOnlyHint": True}, "auto"),
        (rules(), "search", ToolAnnotations(read_only_hint=False), "ask"),
        (rules(approval="auto"), "delete_all", None, "auto"),
        (rules(approval="deny"), "search", RO, "deny"),  # config wins over annotations
        (rules(approval="ask"), "search", RO, "ask"),
        (rules(approval="auto", deny=["delete_*"]), "delete_all", None, "deny"),
        (rules(approval="auto", ask=["create_*"]), "create_x", RO, "ask"),
        (rules(deny=["x*"], ask=["x*"], allow=["x*"]), "xy", RO, "deny"),  # deny first
        (rules(ask=["x*"], allow=["x*"]), "xy", RO, "ask"),  # then ask
        (rules(allow=["search*"]), "search_web", None, "auto"),  # then allow
        (rules(allow=["search*"], approval="ask"), "search_web", None, "auto"),
        (rules(allow=["search*"]), "lookup", RO, "deny"),  # allow-list: unlisted is denied
        (rules(allow=["search*"], approval="auto"), "lookup", None, "deny"),
        (rules(deny=["a?c"]), "abc", RO, "deny"),
        (rules(deny=["abc"]), "ABC", RO, "auto"),  # case-sensitive globs
    ],
)
def test_resolve_approval_order(server, tool, annotations, expected):
    assert resolve_approval(server, tool, annotations) == expected


async def test_timeout_gives_error_outcome():
    async with serve_mcp() as url, manager(http(url, timeout_s=0.5)) as m:
        t0 = time.monotonic()
        out = await m.call(APP, "web__slow", {"seconds": 5})
        assert time.monotonic() - t0 < 2
        assert out.is_error and "timed out after 0.5 s" in out.text
        assert (await m.call(APP, "web__echo", {"text": "still here"})).text == "still here"


async def test_result_capping_and_binary_summary():
    async with serve_mcp() as url, manager(http(url, max_result_kb=10)) as m:
        out = await m.call(APP, "web__huge", {"kb": 300})
        assert not out.is_error
        assert out.text.endswith("\n[truncated: 10 KB of 300 KB shown]")
        assert len(out.text.encode()) <= 10 * 1024 + 64
        assert out.bytes == 300 * 1024

        img = await m.call(APP, "web__image", {})
        assert img.text.splitlines() == [
            "caption",
            "[image/png, 12 KB]",
            "[application/octet-stream, 2 KB]",
            "caf� ok",
        ]


def test_to_outcome_edge_cases():
    snowman = "☃" * 600  # 3 bytes each: a cut must not split one
    res = CallToolResult(content=[TextContent(type="text", text=snowman)])
    out = to_outcome(res, max_bytes=1024)
    body, note = out.text.split("\n[truncated: ")
    assert set(body) == {"☃"} and len(body) == 341
    assert note == "1 KB of 2 KB shown]" and out.bytes == 1800

    odd = CallToolResult(
        content=[
            TextContent(type="text", text="lone \udcff surrogate"),
            AudioContent(
                type="audio", data=base64.b64encode(b"a" * 100).decode(), mime_type="audio/wav"
            ),
            ResourceLink(type="resource_link", name="doc", uri="file:///doc.txt"),
            EmbeddedResource(
                type="resource",
                resource=TextResourceContents(
                    uri="file:///x", mime_type="text/plain", text="inline"
                ),
            ),
        ],
        is_error=True,
    )
    out = to_outcome(odd, max_bytes=10_000)
    assert out.is_error
    assert out.text.splitlines() == [
        "lone ? surrogate",
        "[audio/wav, 100 B]",
        "[resource: file:///doc.txt]",
        "inline",
    ]
    assert out.summary.startswith("lone ? surrogate")

    structured = CallToolResult(content=[], structured_content={"n": 1})
    assert to_outcome(structured, max_bytes=100).text == '{"n": 1}'
    assert to_outcome(CallToolResult(content=[]), max_bytes=100).summary == "(empty result)"


async def test_secrets_redacted_from_errors_and_logs(caplog):
    token, client_secret = "hdr-SECRET-0001", "cs-SECRET-0002"
    fake = FakeAS(client_id="crm-client", client_secret="the-right-one")
    caplog.set_level(logging.DEBUG)
    async with serve_mcp() as url, serve_protected_mcp(fake) as (issuer, crm_url):
        servers = [
            http(url, headers={"Authorization": f"Bearer {token}"}),
            http(
                crm_url,
                name="crm",
                auth=OAuthApp(client_id="crm-client", client_secret=client_secret, issuer=issuer),
            ),
        ]
        async with manager(*servers) as m:
            # A tool error that echoes the Authorization header back.
            out = await m.call(APP, "web__error", {"echo_auth": True})
            assert out.is_error and "you sent" in out.text
            # The AS rejects the credential and echoes it in its error body.
            bad = await m.call(APP, "crm__echo", {"text": "x"})
            assert bad.is_error
            assert {t.server for t in await m.tools_for(APP)} == {"web"}
    for text in (out.text, out.summary, bad.text, bad.summary):
        assert token not in text and client_secret not in text
    assert "***" in out.text
    logged = caplog.text + "".join(str(r.args) for r in caplog.records)
    assert token not in logged
    assert client_secret not in logged
    assert "crm" in logged  # the failure itself was logged


async def test_unreachable_server_skipped_within_budget(caplog):
    dead = free_socket()  # bound, never listening: connection refused
    dead_url = f"http://127.0.0.1:{dead.getsockname()[1]}/mcp"
    hung = free_socket()
    hung.listen()  # accepts the TCP connection, never answers
    hung_url = f"http://127.0.0.1:{hung.getsockname()[1]}/mcp"
    try:
        async with serve_mcp() as url:
            servers = [http(url), http(dead_url, name="dead"), http(hung_url, name="hung")]
            async with manager(*servers) as m:
                with caplog.at_level(logging.WARNING, logger="loquent.mcp"):
                    t0 = time.monotonic()
                    tools = await m.tools_for(APP, budget_s=0.5)
                    assert time.monotonic() - t0 < 1.5
                    assert {t.server for t in tools} == {"web"}
                    await m.tools_for(APP, budget_s=0.2)
                warned = [r.getMessage() for r in caplog.records if r.name.startswith("loquent")]
                assert sum("'dead'" in w for w in warned) == 1  # once per server per minute
                assert sum("'hung'" in w for w in warned) == 1
    finally:
        dead.close()
        hung.close()


async def test_list_changed_refreshes_cache():
    srv = build()
    async with serve_mcp(srv) as url, manager(http(url)) as m:
        assert "web__quiet" not in by_exposed(await m.tools_for(APP))
        srv.add_tool(lambda: "q", name="quiet", description="Added without a notification.")
        assert "web__quiet" not in by_exposed(await m.tools_for(APP))  # served from cache
        await m.call(APP, "web__grow", {"tool": "loud"})
        for _ in range(100):
            tools = by_exposed(await m.tools_for(APP))
            if "web__loud" in tools:
                break
            await asyncio.sleep(0.02)
        assert {"web__loud", "web__quiet"} <= set(tools)
        assert (await m.call(APP, "web__loud", {})).text == "loud"


async def test_aclose_kills_stdio():
    m = MCPManager([stdio()], None, Settings())
    pid = int((await m.call(APP, "files__pid", {})).text)
    assert not gone(pid)
    await m.aclose()
    assert await wait_gone(pid)


async def test_crashed_stdio_child_recreated_on_next_call():
    async with manager(stdio()) as m:
        first = int((await m.call(APP, "files__pid", {})).text)
        crashed = await m.call(APP, "files__crash", {})
        assert crashed.is_error
        second = int((await m.call(APP, "files__pid", {})).text)
        assert second != first
        # A child killed while idle is noticed and replaced on the next call too.
        os.kill(second, signal.SIGKILL)
        assert await wait_gone(second)
        await asyncio.sleep(0.2)  # the session notices the closed pipe asynchronously
        out = await m.call(APP, "files__pid", {})
        assert not out.is_error, out.text
        assert int(out.text) not in (first, second)


async def test_app_owns_manager_and_closes_it(tmp_path):
    app = App(
        lambda messages: "x",
        settings=Settings(store_url=f"sqlite:///{tmp_path}/t.db", files_dir=str(tmp_path / "f")),
        mcp_servers=[stdio()],
    )
    assert isinstance(app.mcp, MCPManager)
    async with app.lifespan():
        pid = int((await app.mcp.call(APP, "files__pid", {})).text)
    assert await wait_gone(pid)


def test_identity():
    assert Identity.app() == Identity.app()
    assert Identity.user("u1") == Identity.user("u1") != Identity.user("u2")
    assert Identity.user("u1").user_id == "u1" and Identity.app().user_id is None
    with pytest.raises(ValueError):
        Identity.user("")
