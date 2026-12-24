"""``loquent mcp check`` against real servers, run the way a shell runs it."""

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fake_as import FakeAS, serve_protected_mcp
from servers import build, serve_asgi, serve_mcp, wait_gone

from loquent import cli
from loquent.mcp import check
from loquent.mcp import manager as manager_mod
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


async def test_a_hung_server_does_not_hold_up_the_others(run):
    async with silent() as hung, serve_mcp() as url:
        code, out, _ = await run(
            {
                "hung": {"url": hung, "timeout_s": 2},
                "short": {"url": hung, "timeout_s": 0.5},
                "fine": {"url": url},
            }
        )
    assert code == 1
    lines = rows(out)
    assert lines[0].startswith("fine ok")  # shown as they finish
    assert "short FAILED: The MCP server 'short' timed out after 0.5 s." in lines
    assert "hung FAILED: The MCP server 'hung' timed out after 2 s." in lines


async def test_a_slow_server_gets_its_own_timeout(run, monkeypatch):
    """However long that is; the limit around everything only comes after it."""
    limits = []
    timeout = asyncio.timeout
    monkeypatch.setattr(check.asyncio, "timeout", lambda s: limits.append(s) or timeout(s))
    async with serve_mcp() as url:
        code, _, _ = await run({"slow": {"url": url, "timeout_s": 600}})
    assert code == 0 and max(limits) > 1200  # connecting and listing get 600 each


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
    one, two = build(extra_tools=("_same", "has space")), build(extra_tools=("same",))
    async with serve_mcp(one) as a, serve_mcp(two) as b:
        code, out, _ = await run({"a": {"url": a}, "a_": {"url": b}})
    assert code == 0
    assert any("has space" in r and "models can't call this name" in r for r in rows(out))
    assert "a___same is a tool of both a and a_, so models get neither" in rows(out)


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


async def test_what_a_hung_child_wrote_last_is_shown_masked(run, monkeypatch):
    """Something has the pipe open still, so the line that may begin a secret stays held."""
    monkeypatch.setenv("CHECK_PEM", "BEGIN\nabcdefgh\nEND")
    monkeypatch.setattr(check, "_STDERR_WAIT_S", 0.2)
    # Not a process of the child's: on Windows those end with it.
    real, held = manager_mod._stderr_to_log, []

    def held_open(*args):
        err = real(*args)
        held.append(os.dup(err.fileno()))
        return err

    monkeypatch.setattr(manager_mod, "_stderr_to_log", held_open)
    script = "import sys; sys.exit('first\\nlast words: BEGIN')"
    env = {"PEM": "${CHECK_PEM}"}
    try:
        _, out, _ = await run(
            {"t": {"command": sys.executable, "args": ["-c", script], "env": env}}
        )
    finally:
        for fd in held:
            os.close(fd)
    assert "stderr: first" in out and "stderr: last words: ***" in out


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
        assert "connecting failed: %s" in Path(routes_mcp.__file__).read_text(encoding="utf-8")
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
    script = (
        "import os, runpy, sys; del sys.argv[0];"
        f"open({str(pid)!r}, 'w').write(str(os.getpid()));"
        "runpy.run_path(sys.argv[0], run_name='__main__')"
    )
    code, _, _ = await run({"s": {"command": sys.executable, "args": ["-c", script, SERVERS]}})
    assert code == 0
    assert await wait_gone(int(pid.read_text()))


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


NASTY = "hunter2'very\"secret\\x"


@pytest.mark.parametrize("secret", [NASTY, "hunter2-pässwörd", "hunter2-one\n\nhunter2-two\nend"])
async def test_an_escaped_secret_is_masked_everywhere(run, monkeypatch, secret):
    monkeypatch.setenv("CHECK_TOKEN", secret)
    script = (
        "import json, os, sys; s = os.environ['K']; print(json.dumps(s), file=sys.stderr);"
        "print(s, file=sys.stderr); raise ValueError(repr(s), {s: 1})"
    )
    _, out, err = await run(
        {"t": {"command": sys.executable, "args": ["-c", script], "env": {"K": "${CHECK_TOKEN}"}}}
    )
    assert "ValueError" in out and "***" in out
    assert "hunter2" not in out + err


def per_user(url, **auth):
    return {"url": url, "auth": {"type": "oauth", "for": "user", **auth}}


@pytest.mark.parametrize("iss", [True, False])
async def test_a_client_secret_without_issuer_gives_the_line(run, iss):
    fake = FakeAS(iss_param=iss)
    async with serve_protected_mcp(fake) as (issuer, url), serve_mcp() as other:
        gh = per_user(url, client_id="crm-client", client_secret="crm-secret-value")
        code, out, err = await run({"gh": gh, "other": {"url": other}})
        assert code == 2  # the app would not start with this
        assert f'"issuer": "{issuer}"' in out and "auth.client_secret needs auth.issuer" in out
        assert any(r.startswith("other ok") for r in rows(out))
        gh["auth"]["issuer"] = issuer
        assert (await run({"gh": gh}))[0] == 0
    assert "crm-secret-value" not in out + err + repr(fake.requests + fake.seen_headers)
    assert fake.token_requests == [] and fake.registrations == []


async def test_a_client_secret_without_issuer_and_no_answer(run):
    gh = per_user("http://127.0.0.1:9/mcp", client_id="c", client_secret="crm-secret-value")
    code, out, _ = await run({"gh": gh})
    assert code == 2 and "auth.client_secret needs auth.issuer" in out
    assert "could not be looked up" in out


async def test_a_sign_in_service_on_a_private_address_gives_the_line(run):
    """The address itself is not contacted for that: naming it in the config allows it."""
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    def app(base):
        async def resource(_request):
            servers = ["https://10.255.255.1/realms/a"]
            return JSONResponse({"resource": f"{base}/mcp", "authorization_servers": servers})

        path = "/.well-known/oauth-protected-resource/mcp"
        return Starlette(routes=[Route(path, resource)])

    async with serve_asgi(app) as base:
        code, out, _ = await run({"gh": per_user(f"{base}/mcp")})
        assert code == 1
        assert '"issuer": "https://10.255.255.1/realms/a"' in out and "private address" in out
        code, out, _ = await run(
            {"gh": per_user(f"{base}/mcp", client_id="c", client_secret="sssss")}
        )
        assert code == 2 and '"issuer": "https://10.255.255.1/realms/a"' in out


async def test_an_endpoint_on_a_private_address_gives_the_line(run):
    fake = FakeAS(iss_param=True, dcr=True, metadata={"token_endpoint": "https://10.0.0.5/token"})
    async with serve_protected_mcp(fake) as (issuer, url):
        code, out, _ = await run({"gh": per_user(url)})
    assert code == 1 and f'"issuer": "{issuer}"' in out and "private address" in out


@pytest.mark.parametrize("own", [True, False])
async def test_an_issuer_that_is_masked_is_described(run, monkeypatch, own):
    """The line would read ``"issuer": "***"``, which nobody can use."""
    fake = FakeAS(iss_param=False)
    async with serve_protected_mcp(fake) as (issuer, url):
        address = issuer if own else url.removesuffix("/mcp")
        monkeypatch.setenv("CHECK_HOST", (address if own else issuer).partition("://")[2])
        if own:  # no resource metadata: the server is its own sign-in service
            gh = per_user("http://${CHECK_HOST}/mcp")
        else:
            gh = per_user(url, client_id="${CHECK_HOST}")
        code, out, _ = await run({"gh": gh})
    assert code == 1 and "auth.issuer is needed" in out
    assert '"issuer": ' not in out and issuer.partition("://")[2] not in out
    assert 'set "issuer" in the server\'s auth to ' in out
    assert ("the server's url without its path" if own else "authorization_servers") in out


def test_the_check_waits_longer_for_a_sign_in_service_than_the_app():
    from loquent.mcp.config import MCPServer
    from loquent.mcp.oauth import CONNECT_TIMEOUT_S

    server = MCPServer(name="a", **per_user("https://a.example/mcp"), timeout_s=5)
    assert check.time_limit(server) > CONNECT_TIMEOUT_S
    assert check.time_limit(MCPServer(name="a", url="https://a.example/mcp", timeout_s=5)) == 20


async def test_an_issuer_that_is_off_by_a_slash_gives_the_exact_line(run):
    fake = FakeAS(iss_param=True, dcr=True)
    async with serve_protected_mcp(fake) as (issuer, url):
        code, out, _ = await run({"gh": per_user(url, issuer=f"{issuer}/")})
    assert code == 1 and f'"issuer": "{issuer}"' in out


async def test_an_issuer_that_is_masked_and_off_by_a_slash_says_so(run, monkeypatch):
    fake = FakeAS(iss_param=True, dcr=True)
    async with serve_protected_mcp(fake) as (issuer, url):
        monkeypatch.setenv("CHECK_HOST", issuer.partition("://")[2])
        auth = {"issuer": f"{issuer}/", "client_id": "${CHECK_HOST}"}
        code, out, _ = await run({"gh": per_user(url, **auth)})
    assert code == 1 and "auth.issuer has to be without the slash at its end" in out
    assert '"issuer": ' not in out


async def test_deeply_nested_json_is_a_config_error(tmp_path, capsys):
    path = tmp_path / "mcp.json"
    path.write_text('{"mcpServers": {"a": {"env": ' + "[" * 200_000 + "]" * 200_000 + "}}}")
    assert await asyncio.to_thread(cli.main, ["mcp", "check", "--mcp", str(path)]) == 2
    assert "nested too deeply" in capsys.readouterr().err
