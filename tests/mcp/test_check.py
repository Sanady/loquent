"""``loquent mcp check`` against real servers, run the way a shell runs it."""

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fake_as import FakeAS, serve_protected_mcp
from servers import build, serve_asgi, serve_mcp

from loquent import cli
from loquent.mcp import check
from loquent.mcp.manager import MCPManager
from loquent.mcp.secrets import MCPSecrets, SecretBox
from loquent.server import routes_mcp
from loquent.store.sqlite import SqliteStore

SERVERS = str(Path(__file__).with_name("servers.py"))
KEY = "k" * 32


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """``await run(servers)`` -> (exit code, stdout, stderr)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOQUENT_SECRET_KEY", KEY)
    monkeypatch.setenv("LOQUENT_PUBLIC_URL", "https://chat.example.com")

    async def run(servers):
        (tmp_path / "mcp.json").write_text(json.dumps({"mcpServers": servers}))
        code = await asyncio.to_thread(cli.main, ["mcp", "check", "--mcp", "mcp.json"])
        out, err = capsys.readouterr()
        assert os.listdir(tmp_path) == ["mcp.json"]  # no store is opened, let alone made
        return code, out, err

    return run


def rows(out):
    return [" ".join(line.split()) for line in out.splitlines()]


@asynccontextmanager
async def silent():
    """A port that takes connections and never answers."""
    writers = []
    server = await asyncio.start_server(lambda _r, w: writers.append(w), "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/mcp"
    finally:
        for w in writers:
            w.close()
        server.close()


async def test_a_hung_server_does_not_hold_up_the_others(run, monkeypatch):
    monkeypatch.setattr(check, "LIMIT_S", 2.0)
    async with silent() as hung, serve_mcp() as url:
        code, out, _ = await run(
            {
                "hung": {"url": hung, "timeout_s": 3600},
                "short": {"url": hung, "timeout_s": 0.5},
                "fine": {"url": url},
            }
        )
    assert code == 1
    lines = rows(out)
    assert lines[0].startswith("fine ok")  # shown as they finish
    assert "short FAILED: The MCP server 'short' timed out after 0.5 s." in lines
    assert "hung FAILED: no answer within 2 s" in lines


@pytest.mark.parametrize(
    ("config", "rows_"),
    [
        ({}, ["auto lookup marked read-only by the server",
              "ask echo not marked read-only by the server"]),
        ({"approval": "auto"}, ["auto lookup", "auto echo"]),
        ({"approval": "ask"}, ["ask lookup", "ask echo"]),
        ({"tools": {"allow": ["e*"]}},
         ["deny lookup not in tools.allow",
          "ask echo not marked read-only by the server; tools.allow approves nothing"]),
        ({"approval": "auto", "tools": {"ask": ["echo"], "deny": ["lookup"]}},
         ["deny lookup matches tools.deny", "ask echo matches tools.ask"]),
    ],
)  # fmt: skip
async def test_each_rule_says_why(run, config, rows_):
    async with serve_mcp() as url:
        code, out, _ = await run({"s": {"url": url, **config}})
    assert code == 0
    assert set(rows_) <= set(rows(out))


async def test_without_widgets_nothing_can_be_approved(run, monkeypatch):
    monkeypatch.setenv("LOQUENT_WIDGETS", "false")
    async with serve_mcp() as url:
        _, out, _ = await run({"s": {"url": url}})
    assert "deny echo needs approval, and widgets are off" in rows(out)
    assert "auto lookup marked read-only by the server" in rows(out)


async def test_names_that_models_cannot_call_are_pointed_out(run):
    one, two = build(extra_tools=("b__same", "has space")), build(extra_tools=("same",))
    async with serve_mcp(one) as a, serve_mcp(two) as b:
        code, out, _ = await run({"a": {"url": a}, "a__b": {"url": b}})
    assert code == 0
    assert any("has space" in r and "models can't call this name" in r for r in rows(out))
    assert "a__b__same is a tool of both a and a__b, so models get neither" in rows(out)


async def test_server_text_cannot_touch_the_terminal_or_show_a_secret(run, monkeypatch):
    monkeypatch.setenv("CHECK_TOKEN", "hunter2-very-secret")
    names = ("\x1b[2Jwiped", "x\u202etxt", "a\nfake  ok, 3 tools", "is-hunter2-very-secret")
    script = (
        "import sys; sys.stderr.buffer.write('\\x1b]0;pwn\\x07 \\u202e \\x9b2J\\r"
        "hunter2-very-secret\\n'.encode()); sys.exit(1)"
    )
    async with serve_mcp(build(extra_tools=names)) as url:
        code, out, err = await run(
            {
                "s": {"url": url, "headers": {"X-Any": "${CHECK_TOKEN}"}},
                "t": {"command": sys.executable, "args": ["-c", script]},
            }
        )
    assert code == 1
    assert "\\u001b[2Jwiped" in out and "x\\u202etxt" in out and "is-***" in out
    assert "\\u001b]0;pwn\\u0007 \\u202e \\u009b2J\\r***" in out
    assert "hunter2" not in out + err
    assert all(c.isprintable() or c == "\n" for c in out + err)
    assert not any(line.startswith("fake") for line in out.splitlines())


async def test_a_secret_over_several_lines_of_stderr_is_masked(run, monkeypatch):
    monkeypatch.setenv("CHECK_PEM", "-----BEGIN-----\nabcdefgh\n-----END-----")
    script = "import os, sys; sys.exit('key: ' + os.environ['PEM'])"
    env = {"PEM": "${CHECK_PEM}"}
    _, out, _ = await run({"t": {"command": sys.executable, "args": ["-c", script], "env": env}})
    assert "stderr: key: ***" in out and "abcdefgh" not in out


async def test_a_traceback_is_masked_and_escaped(run, monkeypatch):
    async def broken(self, identity, server):
        raise LookupError("no hunter2-very-secret here \x1b[31m")

    monkeypatch.setattr(MCPManager, "tools_on", broken)
    server = {"url": "https://a.example/mcp", "headers": {"X-Key": "hunter2-very-secret"}}
    code, out, err = await run({"s": server})
    assert code == 1 and "s FAILED: unexpected LookupError" in rows(out)
    assert "Traceback" in err and "LookupError: no *** here \\u001b[31m" in err
    assert "hunter2" not in out + err and "\x1b" not in out + err


async def test_app_oauth(run):
    fake = FakeAS()
    async with serve_protected_mcp(fake) as (issuer, url):
        auth = {"type": "oauth", "for": "app", "client_id": "crm-client", "issuer": issuer}
        good = {"url": url, "auth": {**auth, "client_secret": "crm-secret"}}
        bad = {"url": url, "auth": {**auth, "client_secret": "mistyped-secret"}}
        code, out, err = await run({"good": good, "bad": bad})
    assert code == 1
    assert any(r.startswith("good ok, ") for r in rows(out))
    assert any(r.startswith("bad FAILED: ") for r in rows(out))
    assert "mistyped" not in out + err and not any(t in out + err for t in fake.tokens)


async def test_a_per_user_server_is_checked_without_registering(run):
    fake = FakeAS(dcr=True, iss_param=True)
    async with serve_protected_mcp(fake) as (_, url):
        code, out, err = await run({"gh": {"url": url, "auth": {"type": "oauth", "for": "user"}}})
    assert (code, rows(out), err) == (0, ["gh per-user (connect in the app)"], "")
    assert fake.registrations == []


async def test_a_missing_issuer_gives_the_line_that_the_server_logs(run, monkeypatch):
    fake = FakeAS(dcr=True)
    async with serve_protected_mcp(fake) as (issuer, url):
        config = {"url": url, "auth": {"type": "oauth", "for": "user"}}
        code, out, _ = await run({"gh": config})
        with pytest.raises(Exception) as logged:
            await _connect(url)
        assert code == 1
        assert rows(out) == [f"gh FAILED: {logged.value}"]
        assert f'"issuer": "{issuer}"' in out
        assert "connecting failed: %s" in Path(routes_mcp.__file__).read_text()
        config["auth"]["issuer"] = issuer
        assert (await run({"gh": config}))[0] == 0


async def _connect(url):
    from loquent.mcp.config import MCPServer, OAuthUser
    from loquent.settings import Settings

    server = MCPServer(name="gh", url=url, auth=OAuthUser())
    settings = Settings(public_url="https://chat.example.com", secret_key=KEY)
    secrets = MCPSecrets(SqliteStore(":memory:"), SecretBox(KEY))
    manager = MCPManager([server], secrets, settings)
    await manager.oauth.start_connect(server, "u1", return_to="/")


async def test_a_provider_that_needs_a_client_id(run):
    async with serve_protected_mcp(FakeAS(iss_param=True)) as (_, url):
        code, out, _ = await run({"gh": {"url": url, "auth": {"type": "oauth", "for": "user"}}})
    assert code == 1 and "set auth.client_id" in out


async def test_everything_is_closed_afterwards(run, tmp_path_factory):
    pid = tmp_path_factory.mktemp("pid") / "pid"
    script = f"echo $$ > {pid}; exec {sys.executable} {SERVERS}"
    code, _, _ = await run({"s": {"command": "/bin/sh", "args": ["-c", script]}})
    assert code == 0
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


async def test_an_empty_config_is_fine(run):
    assert await run({}) == (0, "no MCP servers are configured\n", "")


async def test_a_response_of_the_wrong_kind_fails_only_that_server(run):
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    async def page(_request):
        return PlainTextResponse("\x1b[2J<html>", 200)

    app = Starlette(routes=[Route("/mcp", page, methods=["GET", "POST"])])
    async with serve_asgi(lambda _base: app) as base, serve_mcp() as url:
        code, out, err = await run({"web": {"url": f"{base}/mcp"}, "fine": {"url": url}})
    assert code == 1 and "\x1b" not in out + err
    assert any(r.startswith("web FAILED: ") for r in rows(out))
    assert any(r.startswith("fine ok") for r in rows(out))
