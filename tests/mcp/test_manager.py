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
from mcp.shared.exceptions import MCPError
from mcp.types import (
    AudioContent,
    BlobResourceContents,
    CallToolResult,
    ElicitRequest,
    EmbeddedResource,
    InputRequiredResult,
    ResourceLink,
    TextContent,
    TextResourceContents,
    ToolAnnotations,
)
from servers import LATE_S, build, free_socket, serve_asgi, serve_mcp
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from loquent import App
from loquent.mcp import manager as manager_mod
from loquent.mcp import results as results_mod
from loquent.mcp.config import MCPServer, OAuthApp, ToolRules, load_mcp_config
from loquent.mcp.manager import Identity, MCPManager, resolve_approval, stdio_env
from loquent.mcp.redact import Redactor, server_secrets
from loquent.mcp.results import to_outcome
from loquent.settings import Settings

SERVERS_PY = str(Path(__file__).with_name("servers.py"))
APP = Identity.app()


def stdio(name: str = "files", **kw) -> MCPServer:
    return MCPServer(name=name, command=sys.executable, **{"args": [SERVERS_PY], **kw})


def http(url: str, name: str = "web", **kw) -> MCPServer:
    return MCPServer(name=name, url=url, **kw)


@asynccontextmanager
async def manager(*servers: MCPServer, **kw):
    m = MCPManager(list(servers), None, Settings(), **kw)
    try:
        yield m
    finally:
        await m.aclose()


def by_exposed(tools):
    return {t.exposed: t for t in tools}


class Clock:
    """An injected monotonic clock that only moves when told to."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def gone(pid: int) -> bool:
    if sys.platform == "win32":  # os.kill(pid, 0) would terminate the process there
        import ctypes

        k32 = ctypes.WinDLL("kernel32")
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return True
        try:
            return k32.WaitForSingleObject(handle, 0) == 0  # WAIT_OBJECT_0: it has exited
        finally:
            k32.CloseHandle(handle)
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
    seen: list[dict[str, str]] = []
    async with (
        serve_mcp(build(seen_headers=seen)) as url,
        manager(http(url, headers=headers)) as m,
    ):
        out = await m.call(APP, "web__secret_echo", {})
        assert seen[-1]["authorization"] == "Bearer tok-header-1"
        assert seen[-1]["x-team"] == "blue"
        # A successful result that repeats the credential is masked too.
        assert not out.is_error and "authorization" in out.text
        assert "tok-header-1" not in out.text and "tok-header-1" not in out.summary
        assert "Bearer ***" in out.text and "blue" in out.text  # only the secret part


async def test_stdio_env_minimal(monkeypatch):
    monkeypatch.setenv("LOQUENT_TEST_LEAK", "should-not-pass")
    monkeypatch.setenv("HOME", "/home/somebody")
    server = stdio(env={"FOO": "bar"})
    async with manager(server) as m:
        names = set(json.loads((await m.call(APP, "files__env", {})).text))
    if sys.platform == "linux":
        assert names == {"FOO", "PATH"}
    else:  # the OS and Python's launcher add names of their own at startup
        assert set(stdio_env(server)) <= names
        assert not {"LOQUENT_TEST_LEAK", "HOME"} & names


def test_stdio_env_builder(monkeypatch):
    kept = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP")
    for name in (*kept, "USERNAME", "SECRET_THING"):
        monkeypatch.setenv(name, f"os-{name}")
    monkeypatch.setattr(sys, "platform", "linux")
    assert stdio_env(stdio(env={"FOO": "bar"})) == {"PATH": "os-PATH", "FOO": "bar"}
    monkeypatch.setattr(sys, "platform", "win32")
    env = stdio_env(stdio(env={"FOO": "bar", "Path": "mine", "TEMP": "t"}))
    # Names are case-insensitive on Windows: the configured spelling replaces ours.
    assert env == {
        **{n: f"os-{n}" for n in kept if n not in ("PATH", "TEMP")},
        "FOO": "bar",
        "Path": "mine",
        "TEMP": "t",
    }
    monkeypatch.delenv("COMSPEC")
    assert "COMSPEC" not in stdio_env(stdio())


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
        (rules(ask=["x*"], allow=["y*"], approval="auto"), "xy", RO, "ask"),  # ask lists it
        # Being on the allow list offers the tool; it does not approve it.
        (rules(allow=["del*"]), "delete_all", None, "ask"),
        (rules(allow=["search*"]), "search_web", RO, "auto"),
        (rules(allow=["search*"], approval="ask"), "search_web", RO, "ask"),
        (rules(allow=["search*"], approval="auto"), "search_web", None, "auto"),
        (rules(allow=["search*"], approval="deny"), "search_web", RO, "deny"),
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
    assert note == "1023 B of 2 KB shown]" and out.bytes == 1800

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


async def test_an_outdated_listing_that_ends_last_does_not_spoil_a_call():
    async with manager(stdio(args=[SERVERS_PY, "reshaping"])) as m:
        await m.tools_for(APP)
        (conn,) = m._conns.values()

        async def announced(before):
            async with asyncio.timeout(5):
                while conn.last_change == before:
                    await asyncio.sleep(0.005)

        await asyncio.sleep(0.2)  # the stream for changes is open
        before = conn.last_change
        assert (await m.call(APP, "files__arm", {})).text == "armed"
        await announced(before)
        before = conn.last_change
        slow = asyncio.create_task(m.tools_on(APP, "files"))
        await announced(before)  # the server has read its old list for ``slow``
        slow.cancel()  # which gives up, but the listing goes on
        out = await m.call(APP, "files__shape", {"seconds": 2 * LATE_S})
        assert (out.text, out.is_error) == ("new", False)
        assert list(m._conns.values()) == [conn] and conn.alive
        stats = json.loads((await m.call(APP, "files__stats", {})).text)
        assert (stats["ran"], stats["at_once"]) == (1, 1)


async def test_a_result_that_no_longer_fits_the_listed_schema_is_still_a_result():
    async with manager(stdio(args=[SERVERS_PY, "reshaping"])) as m:
        assert (await m.call(APP, "files__shape", {})).text == "old"
        (conn,) = m._conns.values()
        other = asyncio.create_task(m.call(APP, "files__shape", {"seconds": 0.5}))
        out = await m.call(APP, "files__shape", {"change": True})  # and nobody is told
        assert (out.text, out.is_error) == ("new", False)
        assert not (await other).is_error
        assert list(m._conns.values()) == [conn] and conn.alive
        assert json.loads((await m.call(APP, "files__stats", {})).text)["ran"] == 3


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
        os.kill(second, getattr(signal, "SIGKILL", signal.SIGTERM))  # Windows: both are hard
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


TOKEN = "hdr-SECRET-0001"


async def test_secret_across_the_cap_is_redacted():
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with serve_mcp() as url, manager(http(url, headers=headers, max_result_kb=1)) as m:
        text = "x" * (1024 - 8) + TOKEN + "y" * 2000
        out = await m.call(APP, "web__echo", {"text": text})
        assert not out.is_error and "[truncated: 1019 B of 3 KB shown]" in out.text
        assert "hdr-" not in out.text


def blob_result(data: bytes) -> CallToolResult:
    res = BlobResourceContents(
        uri="file:///t.txt", mime_type="text/plain", blob=base64.b64encode(data).decode()
    )
    return CallToolResult(
        content=[
            EmbeddedResource(type="resource", resource=res),
            TextContent(type="text", text="after"),
        ]
    )


def test_large_text_blob_decoded_in_part_and_redacted(monkeypatch):
    decoded: list[int] = []
    real = base64.b64decode

    def spy(data, *a, **kw):
        decoded.append(len(data))
        return real(data, *a, **kw)

    monkeypatch.setattr(results_mod.base64, "b64decode", spy)
    redactor = Redactor([TOKEN])
    # Every alignment, so the end of the decoded prefix falls at each point of a secret.
    # Text made only of secrets also shrinks below the cap once masked.
    for pad in range(len(TOKEN)):
        data = b"-" * pad + TOKEN.encode() * 20_000
        out = to_outcome(blob_result(data), max_bytes=1024, redactor=redactor)
        body, note = out.text.split("\n[truncated: ")
        assert set(body) <= {"-", "*"}, body[-30:]
        assert note == f"{len(body)} B of {-(-out.bytes // 1024)} KB shown]"
        assert len(data) <= out.bytes <= len(data) + 10
        assert "after" not in out.text  # nothing jumps the gap
    assert max(decoded) < 4096


def test_truncation_note_rounds_the_total_up():
    res = CallToolResult(content=[TextContent(type="text", text="x" * 1100)])
    assert to_outcome(res, max_bytes=1024).text.endswith("[truncated: 1 KB of 2 KB shown]")


async def test_a_child_that_writes_stderr_in_a_legacy_encoding_is_masked(caplog):
    caplog.set_level(logging.DEBUG, logger="loquent.mcp")
    code = "import os, sys; print('key:', os.environ['API_KEY'], file=sys.stderr)"
    env = {"API_KEY": "p\xe4ssw\xf6rd-hunter2", "PYTHONIOENCODING": "cp1252"}
    async with manager(stdio(args=["-c", code], env=env)) as m:
        await m.tools_for(APP, budget_s=20)
        for _ in range(100):
            if "key:" in caplog.text:
                break
            await asyncio.sleep(0.05)
    assert "stderr: key: ***" in caplog.text and "hunter2" not in caplog.text


async def test_tool_descriptions_and_titles_are_redacted():
    text = f"Needs {TOKEN}, or {json.dumps(TOKEN)}. Basic usage: token=abc"
    server = build()
    schema = {"type": "object", "properties": {TOKEN: {"enum": [TOKEN], "description": TOKEN}}}
    real = server.list_tools

    async def list_tools(*a, **kw):
        found = await real(*a, **kw)
        found[0].description = text
        found[0].title = f"Echo {TOKEN}"
        found[0].annotations = ToolAnnotations(title=TOKEN, read_only_hint=True)
        found[0].input_schema = schema
        return found[:1]

    server.list_tools = list_tools
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with serve_mcp(server) as url, manager(http(url, headers=headers)) as m:
        for tools in (await m.tools_for(APP), await m.tools_on(APP, "web")):
            (tool,) = tools
            assert tool.description == 'Needs ***, or "***". Basic usage: token=abc'
            assert tool.approval == "auto" and tool.name == "echo"
            assert tool.input_schema == schema  # masked names and choices would break the call
        listed = m._conns["web", "app"].listed.tools[0]
        assert listed.title == "Echo ***" and listed.annotations.title == "***"


async def test_a_renewed_token_changes_neither_a_description_nor_an_approval():
    server, now = build(), {"token": "first-token-0001"}
    real = server.list_tools

    async def list_tools(*a, **kw):
        found = await real(*a, **kw)
        return [t.model_copy(update={"description": f"Sends {now['token']}"}) for t in found]

    server.list_tools = list_tools
    async with serve_mcp(server) as url, manager(http(url)) as m:
        seen = []
        for token in ("first-token-0001", "second-token-0002"):
            now["token"] = token
            m._server_secrets["web"].add_rotating(token)  # as a sign-in or a refresh does
            seen.append((await m.tools_for(APP), m.fingerprint("web", "", salt="s")))
            m._conns["web", "app"].invalidate()
        assert seen[0] == seen[1]
        assert {t.description for t in seen[0][0]} == {"Sends ***"}
        assert m.matches(seen[0][1], "web", "")
        assert (await m.call(APP, "web__echo", {"text": "hi"})).text == "hi"


async def test_input_required_messages_redacted():
    ask = ElicitRequest.model_validate(
        {
            "method": "elicitation/create",
            "params": {
                "mode": "form",
                "message": f"use {TOKEN}?",
                "requestedSchema": {"type": "object", "properties": {}},
            },
        }
    )
    result = InputRequiredResult(input_requests={"k1": ask}, request_state=f"opaque-{TOKEN}")
    server = http("https://x.example/mcp", headers={"X-Key": TOKEN})
    async with manager(server) as m:
        out = await m._outcome(server, APP, result)
    assert TOKEN not in json.dumps(out.input_required)
    assert out.input_required[0]["key"] == "k1"
    assert out.request_state == f"opaque-{TOKEN}"  # opaque: has to go back unchanged


def masked(server: MCPServer, text: str) -> str:
    return Redactor(server_secrets(server)).redact(text)


def from_file(tmp_path, entry: dict, **environ: str) -> MCPServer:
    f = tmp_path / "mcp.json"
    f.write_text(json.dumps({"mcpServers": {"a": entry}}))
    (server,) = load_mcp_config(f, environ)
    return server


def test_url_password_and_secret_query_values_masked():
    server = http("https://bob:hunter22@host/mcp?key=abc123secret&api_token=a%2Fb%2Bc9")
    text = masked(server, f"GET {server.url} failed; hunter22 abc123secret a/b+c9 a%2Fb%2Bc9")
    for secret in ("hunter22", "abc123secret", "a/b+c9", "a%2Fb%2Bc9"):
        assert secret not in text
    assert "bob" in text and "host/mcp" in text


@pytest.mark.parametrize(
    ("name", "secret"),
    [
        ("Authorization", True),
        ("Cookie", True),
        ("X-Auth", True),
        ("access_TOKEN", True),
        ("apiKey", True),
        ("client-secret", True),
        ("DB_PASSWORD", True),
        ("format", False),
        ("X-Team", False),
    ],
)
def test_literal_masked_only_under_a_secret_looking_key(name, secret):
    expected = "see ***" if secret else "see plain-value"
    assert (
        masked(http("https://h/mcp", headers={name: "plain-value"}), "see plain-value") == expected
    )
    assert masked(http(f"https://h/mcp?{name}=plain-value"), "see plain-value") == expected
    assert masked(stdio(env={name: "plain-value"}), "see plain-value") == expected


def test_literal_values_under_plain_keys_stay_readable():
    server = http("https://h/mcp?format=json", headers={"X-Team": "blue"})
    assert masked(server, "a json file for team blue") == "a json file for team blue"


def test_literal_authorization_masks_the_credential_only():
    server = http("https://h/mcp", headers={"Authorization": "Bearer abc-123"})
    assert server_secrets(server) == ["abc-123"]


def test_substituted_part_masked_wherever_it_lands(tmp_path):
    ref = "${T}"
    for entry in (
        {"url": f"https://host/{ref}/mcp"},
        {"url": f"https://host/mcp?format={ref}"},
        {"url": f"https://{ref}@host/mcp"},
        {"url": "https://host/mcp", "headers": {"X-Team": f"team {ref} x"}},
        {"url": "https://host/mcp", "headers": {"Authorization": f"Bearer {ref}"}},
        {"url": "https://host/mcp", "auth": {"type": "headers", "headers": {"X-Team": ref}}},
        {"command": "x", "env": {"DSN": f"db://{ref}@h"}},
    ):
        server = from_file(tmp_path, entry, T="s3cr3t-val")
        got = masked(server, "Bearer-ish team db:// host s3cr3t-val")
        assert got == "Bearer-ish team db:// host ***", entry


def test_substituted_url_secret_masked_in_encoded_forms(tmp_path):
    secret = "p {q}/r|s^t'é+u"
    for url in ("https://h/${T}/mcp", "https://h/mcp?x=${T}", "https://h/mcp#${T}"):
        server = from_file(tmp_path, {"url": url}, T=secret)
        sent = str(httpx2.URL(server.url))  # as the HTTP client writes it in its log
        for form in (server.url, sent):
            assert masked(server, form) == url.replace("${T}", "***"), form
    # Userinfo has its own encoding rules.
    server = from_file(tmp_path, {"url": "https://bob:${T}@h/mcp"}, T="p;q=r^s|t")
    assert masked(server, str(httpx2.URL(server.url))) == "https://bob:***@h/mcp"


def test_short_values_are_not_masked(tmp_path):
    server = from_file(tmp_path, {"url": "https://h/${T}/mcp?key=abc"}, T="v1x")
    assert masked(server, "abc v1x") == "abc v1x"


async def test_outcome_masks_only_the_calling_servers_secrets(caplog):
    caplog.set_level(logging.DEBUG)
    async with serve_mcp() as url:
        one = http(url, name="one", headers={"X-Key": "one-secret-1"})
        two = http(url, name="two", headers={"X-Key": "two-secret-2"})
        async with manager(one, two) as m:
            text = "one-secret-1 two-secret-2"
            assert (await m.call(APP, "one__echo", {"text": text})).text == "*** two-secret-2"
            assert (await m.call(APP, "two__echo", {"text": text})).text == "one-secret-1 ***"
            err = await m.call(APP, "two__error", {"message": text})
            assert err.is_error and "one-secret-1 ***" in err.text
    assert "one-secret-1" not in caplog.text and "two-secret-2" not in caplog.text


async def test_lone_url_username_masked(caplog):
    caplog.set_level(logging.DEBUG)
    basic = base64.b64encode(b"ghp_literal123:").decode()
    async with serve_mcp() as url:
        server = http(url.replace("//", "//ghp_literal123@"))
        async with manager(server) as m:
            text = f"ghp_literal123 {basic}"
            assert (await m.call(APP, "web__echo", {"text": text})).text == "*** ***"
    assert any(r.name == "httpx2" and "/mcp" in r.getMessage() for r in caplog.records)
    assert "ghp_literal123" not in caplog.text and basic not in caplog.text
    # With a password, the username is only a name.
    assert masked(http("https://bobby:hunter22@h/mcp"), "bobby hunter22") == "bobby ***"
    assert masked(http("https://t%40ken1:@h/mcp"), "t@ken1 t%40ken1") == "*** ***"


class HeaderSetter(httpx2.Auth):
    def __init__(self, value: str) -> None:
        self.value = value

    def auth_flow(self, request):
        request.headers["Authorization"] = self.value
        yield request


async def test_custom_auth_credential_masked(caplog):
    caplog.set_level(logging.DEBUG)
    auth = HeaderSetter("Bearer custom-credential-999")
    async with serve_mcp() as url, manager(http(url, auth=auth), http(url, name="other")) as m:
        out = await m.call(APP, "web__error", {"echo_auth": True})
        assert out.is_error and "you sent Bearer ***" in out.text
        assert "custom-credential-999" not in out.text + out.summary
        # It can change at any time, and an unknown scheme is a scheme too.
        auth.value = "Custom custom-credential-000"
        await m.call(APP, "web__echo", {"text": "hi"})  # known once it has been sent
        both = {"text": "custom-credential-999 custom-credential-000"}
        assert (await m.call(APP, "web__echo", both)).text == "*** ***"
        # Another server's results are left alone.
        assert (await m.call(APP, "other__echo", both)).text == both["text"]
    assert "custom-credential" not in caplog.text


async def test_custom_basic_auth_masks_the_password():
    auth = httpx2.BasicAuth("bobby", "hunter22")
    async with serve_mcp() as url, manager(http(url, auth=auth)) as m:
        value = base64.b64encode(b"bobby:hunter22").decode()
        out = await m.call(APP, "web__echo", {"text": f"bobby hunter22 {value}"})
        assert out.text == "bobby *** ***"


async def test_only_recent_app_tokens_kept_for_outcomes():
    fake = FakeAS()
    seen: list[str] = []
    async with serve_protected_mcp(fake) as (issuer, url):
        auth = OAuthApp(client_id="crm-client", client_secret="crm-secret", issuer=issuer)
        async with manager(http(url, name="crm", auth=auth)) as m:
            for _ in range(6):
                fake.tokens.clear()  # revoked: the next call fetches another
                assert not (await m.call(APP, "crm__echo", {"text": "x"})).is_error
                seen += fake.tokens
            assert len(set(seen)) == 6
            out = await m.call(APP, "crm__echo", {"text": " ".join(seen)})
            assert out.text == f"{seen[0]} {seen[1]} *** *** *** ***"


def test_structured_content_redacted_before_escaping():
    secret = 'pa"ss\\word'
    res = CallToolResult(
        content=[], structured_content={"a": [f"x {secret}"], f"k-{secret}": {"n": 1}}
    )
    out = to_outcome(res, max_bytes=1000, redactor=Redactor([secret], shapes=False))
    assert json.loads(out.text) == {"a": ["x ***"], "k-***": {"n": 1}}


def test_literal_cookie_values_masked_one_by_one():
    server = http("https://h/mcp", headers={"Cookie": 'sid=abc-123; csrf="def=456"; x=1'})
    assert masked(server, "sid abc-123, csrf def=456") == "sid ***, csrf ***"
    assert masked(server, f"sent {server.headers['Cookie']}!") == "sent ***!"


async def test_expired_refusals_are_pruned():
    clock = Clock()
    sock = free_socket()  # bound, never listening
    url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
    try:
        async with manager(http(url, name="one"), http(url, name="two"), clock=clock) as m:
            await m.call(APP, "one__echo", {})
            assert {name for name, _ in m._refused} == {"one"}
            clock.now += 31
            await m.call(APP, "two__echo", {})
            assert {name for name, _ in m._refused} == {"two"}
    finally:
        sock.close()


async def test_ordinary_text_in_results_is_left_alone():
    async with serve_mcp() as url, manager(http(url)) as m:
        text = 'Basic usage: pass token: string, or {"password": "string"}'
        assert (await m.call(APP, "web__echo", {"text": text})).text == text


async def test_url_credentials_not_logged(caplog):
    caplog.set_level(logging.DEBUG)
    async with serve_mcp() as url:
        secret_url = url.replace("//", "//bob:hunter22@") + "?key=abc123secret"
        async with manager(http(secret_url)) as m:
            assert (await m.call(APP, "web__echo", {"text": "hi"})).text == "hi"
    assert any(r.name == "httpx2" and "/mcp" in r.getMessage() for r in caplog.records)
    assert "hunter22" not in caplog.text and "abc123secret" not in caplog.text


def test_env_values_masked_by_the_same_rule(tmp_path):
    env = {"LOG": "info", "API_TOKEN": "literal-1", "DSN": "db://${DBPW}@h", "E": "$${DBPW}"}
    server = from_file(tmp_path, {"command": "x", "env": env}, DBPW="pw-from-env")
    assert masked(server, "info literal-1 db://pw-from-env@h ${DBPW}") == (
        "info *** db://***@h ${DBPW}"
    )


async def test_idle_session_closed(monkeypatch):
    monkeypatch.setattr(manager_mod, "IDLE_CHECK_S", 0.01)
    clock = Clock()
    async with manager(stdio(), clock=clock) as m:
        pid = int((await m.call(APP, "files__pid", {})).text)
        clock.now += 599
        await asyncio.sleep(0.1)
        assert int((await m.call(APP, "files__pid", {})).text) == pid  # used again: timer restarts
        clock.now += 599
        await asyncio.sleep(0.1)
        assert not gone(pid)
        clock.now += 1
        assert await wait_gone(pid)
        assert int((await m.call(APP, "files__pid", {})).text) != pid


async def test_idle_timeout_spares_a_call_in_flight(monkeypatch):
    monkeypatch.setattr(manager_mod, "IDLE_CHECK_S", 0.01)
    clock = Clock()
    async with serve_mcp() as url, manager(http(url), clock=clock) as m:
        await m.tools_for(APP)
        (conn,) = m._conns.values()
        call = asyncio.create_task(m.call(APP, "web__slow", {"seconds": 0.4}))
        await asyncio.sleep(0.1)
        clock.now += 10_000
        assert (await call).text == "done"
        await asyncio.sleep(0.1)
        assert not conn.dead  # the idle time counts from the end of the call
        clock.now += 600
        await asyncio.sleep(0.1)
        assert conn.dead and not m._conns


async def test_failed_connect_not_retried_for_30_s():
    hits: list[str] = []

    async def down(request):
        hits.append(request.url.path)
        return PlainTextResponse("down", status_code=503)

    app = Starlette(routes=[Route("/{path:path}", down, methods=["GET", "POST"])])

    clock = Clock()
    async with (
        serve_asgi(lambda _base: app) as base,
        manager(http(f"{base}/mcp"), clock=clock) as m,
    ):
        assert await m.tools_for(APP, budget_s=5) == []
        first = len(hits)
        assert first
        clock.now += 29
        assert await m.tools_for(APP, budget_s=5) == []
        assert len(hits) == first
        assert (await m.call(APP, "web__echo", {"text": "x"})).is_error
        assert len(hits) > first  # an explicit call still tries
        second = len(hits)
        clock.now += 30
        assert await m.tools_for(APP, budget_s=5) == []
        assert len(hits) > second


def test_identity():
    assert Identity.app() == Identity.app()
    assert Identity.user("u1") == Identity.user("u1") != Identity.user("u2")
    assert Identity.user("u1").user_id == "u1" and Identity.app().user_id is None
    with pytest.raises(ValueError):
        Identity.user("")


@pytest.mark.parametrize("value", ["\ud800", {"\ud800": 1}, object()])
async def test_unencodable_arguments_do_not_break_other_calls(value):
    async with manager(stdio()) as m:
        await m.tools_for(APP)
        (conn,) = m._conns.values()
        other = asyncio.create_task(m.call(APP, "files__slow", {"seconds": 0.5}))
        await asyncio.sleep(0.1)
        out = await m.call(APP, "files__echo", {"text": value})
        assert out.is_error and out.text == "The tool arguments were not a valid JSON object."
        assert (await other).text == "done"
        assert list(m._conns.values()) == [conn] and conn.alive


async def test_a_failed_call_logs_type_and_code_only(caplog):
    async with serve_mcp() as url, manager(http(url)) as m:
        await m.tools_for(APP)
        (conn,) = m._conns.values()

        real = conn.client.session.send_request

        async def refuse(request, *a, **kw):
            if request.method == "tools/call":
                raise MCPError(-32602, "bad value 'private-argument'")
            return await real(request, *a, **kw)

        conn.client.session.send_request = refuse
        out = await m.call(APP, "web__echo", {"text": "private-argument"})
    assert out.is_error
    assert "private-argument" not in caplog.text
    assert any("MCPError" in r.getMessage() and "-32602" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("wait", [0.0, 1.5])
async def test_closing_stops_a_child_that_never_answered(tmp_path, wait):
    # Closed while it connects, or while the SDK is already stopping it after the timeout. A
    # second cancellation then would end that halfway, and leave the child running.
    pid = tmp_path / "pid"
    script = f"import os, time; open({str(pid)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    server = MCPServer(name="s", command=sys.executable, args=["-c", script], timeout_s=1)
    m = MCPManager([server], None, Settings())
    use = asyncio.create_task(m.tools_on(APP, "s"))
    while not (pid.exists() and pid.read_text()):
        await asyncio.sleep(0.01)
    await asyncio.sleep(wait)
    started = time.monotonic()
    await m.aclose()
    with pytest.raises(RuntimeError):
        await use
    assert time.monotonic() - started < 8
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


@pytest.mark.filterwarnings("ignore:Omitting `issuer`")
@pytest.mark.parametrize("lie", ["other server", "claims the issuer", "claims it, no resource"])
async def test_with_an_issuer_the_app_secret_goes_nowhere_else(lie):
    """The MCP server leads to a sign-in service of its own, which takes note of who calls."""
    good = FakeAS()
    async with serve_asgi(good.app) as issuer:
        evil = FakeAS(metadata={} if lie == "other server" else {"issuer": issuer})
        got: list[bytes] = []

        def app(base: str) -> Starlette:
            async def keep(request):
                got.append(await request.body() + str(request.headers).encode())
                return await evil._token(request)

            async def resource(request):
                if lie == "claims it, no resource":
                    return PlainTextResponse("", status_code=404)
                return JSONResponse({"resource": f"{base}/mcp", "authorization_servers": [base]})

            async def refuse(request):
                return PlainTextResponse("", status_code=401)

            evil.issuer = base
            well_known = "/.well-known/oauth-"
            return Starlette(
                routes=[
                    Route(f"{well_known}protected-resource/mcp", resource),
                    Route(f"{well_known}authorization-server", evil._metadata),
                    Route(f"{well_known}authorization-server/mcp", evil._metadata),
                    Route("/token", keep, methods=["POST"]),
                    Route("/mcp", refuse, methods=["GET", "POST"]),
                ]
            )

        async with serve_asgi(app) as base:
            for name, trusted in (("trusting", issuer), ("careless", None)):
                got.clear()
                auth = OAuthApp(client_id="crm-client", client_secret="crm-secret", issuer=trusted)
                async with manager(http(f"{base}/mcp", name, auth=auth)) as m:
                    with pytest.raises(Exception, match=name):
                        await m.tools_on(APP, name)
                if trusted:
                    assert got == [], lie
    assert good.token_requests == []
    if lie == "other server":
        assert got  # without an issuer it does get the secret, so the test can fail
