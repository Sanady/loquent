import json
import traceback

import httpx
import httpx2
import pytest
from pydantic import ValidationError

from loquent import App
from loquent.mcp import config as cfg
from loquent.mcp.config import (
    CustomAuth,
    HeaderAuth,
    MCPConfigError,
    MCPServer,
    OAuthApp,
    OAuthUser,
    load_mcp_config,
    require_mcp_extra,
    validate_mcp,
)
from loquent.settings import Settings

KEY = "k" * 32


def write(tmp_path, servers):
    f = tmp_path / "mcp.json"
    f.write_text(json.dumps({"mcpServers": servers}))
    return f


def test_loads_claude_desktop_style_file(tmp_path):
    f = write(
        tmp_path,
        {
            "files": {"command": "npx", "args": ["-y", "srv"], "env": {"LOG": "warn"}},
            "search": {"url": "https://s.example.com/mcp", "headers": {"X-Key": "v"}},
        },
    )
    files, search = load_mcp_config(f, {})
    assert (files.name, files.transport, files.command, files.args) == (
        "files",
        "stdio",
        "npx",
        ["-y", "srv"],
    )
    assert files.env == {"LOG": "warn"}
    assert (search.transport, search.url) == ("http", "https://s.example.com/mcp")
    assert isinstance(search.auth, HeaderAuth) and search.auth.headers == {"X-Key": "v"}
    assert not search.per_user


def test_oauth_forms_parse(tmp_path):
    f = write(
        tmp_path,
        {
            "gh": {
                "url": "https://a/mcp",
                "auth": {"type": "oauth", "for": "user", "scope": "repo"},
            },
            "crm": {
                "url": "https://b/mcp",
                "auth": {"type": "oauth", "for": "app", "client_id": "i", "client_secret": "s"},
            },
        },
    )
    gh, crm = load_mcp_config(f, {})
    assert isinstance(gh.auth, OAuthUser) and gh.per_user
    assert (
        isinstance(crm.auth, OAuthApp)
        and crm.auth.token_endpoint_auth_method == "client_secret_basic"
    )


def test_env_reference_resolved(tmp_path):
    f = write(
        tmp_path,
        {
            "a": {
                "url": "https://${HOST}/mcp",
                "headers": {"Authorization": "Bearer ${TOK}"},
            },
            "b": {"command": "x", "env": {"K": "${TOK}"}},
            "c": {
                "url": "https://c/mcp",
                "auth": {
                    "type": "oauth",
                    "for": "app",
                    "client_id": "${CID}",
                    "client_secret": "${CS}",
                },
            },
        },
    )
    a, b, c = load_mcp_config(f, {"HOST": "h.example", "TOK": "t", "CID": "i", "CS": "s"})
    assert a.url == "https://h.example/mcp"
    assert a.headers == {"Authorization": "Bearer t"}
    assert b.env == {"K": "t"}
    assert (c.auth.client_id, c.auth.client_secret) == ("i", "s")


def test_missing_env_reference_names_server_and_var(tmp_path):
    f = write(tmp_path, {"a": {"command": "x", "env": {"K": "${NOPE_VAR}"}}})
    with pytest.raises(MCPConfigError) as e:
        load_mcp_config(f, {})
    assert "mcp server 'a'" in str(e.value) and "NOPE_VAR" in str(e.value)


def test_name_rules(tmp_path):
    for bad in ("GitHub", "a" * 33, "1a", "a b", ""):
        with pytest.raises(MCPConfigError):
            load_mcp_config(write(tmp_path, {bad: {"command": "x"}}), {})
    MCPServer(name="a" * 32, command="x")
    dup = [MCPServer(name="a", command="x"), MCPServer(name="a", command="y")]
    with pytest.raises(MCPConfigError, match="mcp server 'a': duplicate"):
        validate_mcp(dup, Settings(), auth_kind="none", insecure_no_auth=False)


def test_exactly_one_of_command_or_url(tmp_path):
    for body in ({}, {"command": "x", "url": "https://a/mcp"}):
        with pytest.raises(MCPConfigError, match="mcp server 'a'"):
            load_mcp_config(write(tmp_path, {"a": body}), {})


def test_http_url_requires_https_except_loopback(tmp_path):
    with pytest.raises(MCPConfigError, match="https"):
        load_mcp_config(write(tmp_path, {"a": {"url": "http://example.com/mcp"}}), {})
    for ok in ("http://localhost:9/mcp", "http://127.0.0.1/mcp", "http://[::1]:3/mcp"):
        load_mcp_config(write(tmp_path, {"a": {"url": ok}}), {})


def test_unknown_key_rejected(tmp_path):
    with pytest.raises(MCPConfigError, match="mcp server 'a'"):
        load_mcp_config(write(tmp_path, {"a": {"command": "x", "bogus": 1}}), {})
    with pytest.raises(MCPConfigError, match="mcp server 'a'"):
        load_mcp_config(
            write(
                tmp_path,
                {"a": {"url": "https://a/m", "auth": {"type": "oauth", "for": "user", "x": 1}}},
            ),
            {},
        )


HTTP, STDIO = {"url": "https://a/m"}, {"command": "x"}


@pytest.mark.parametrize(
    ("kind", "entry"), [("stdio", STDIO), ("http", HTTP), ("streamable-http", HTTP)]
)
def test_type_is_accepted_when_it_agrees(tmp_path, kind, entry):
    (s,) = load_mcp_config(write(tmp_path, {"a": {"type": kind, **entry}}), {})
    assert s == MCPServer(name="a", **entry)


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"type": "sse", **HTTP}, "'sse'.*not supported.*Streamable HTTP"),
        ({"type": "stdio", **HTTP}, "type 'stdio' goes with 'command', not with 'url'"),
        ({"type": "http", **STDIO}, "type 'http' goes with 'url', not with 'command'"),
        ({"type": "streamable-http", **STDIO}, "'streamable-http' goes with 'url'"),
        ({"type": "http"}, "exactly one of 'command' or 'url'"),
        ({"type": "stdio", **HTTP, **STDIO}, "exactly one of 'command' or 'url'"),
        ({"type": "s3cret", **HTTP}, "type must be one of: stdio, http, streamable-http"),
        ({"type": None, **HTTP}, "type must be one of"),
        ({"type": ["http"], **HTTP}, "type must be one of"),
        ({"disabled": True, **HTTP}, "'disabled'.*remove the server"),
        ({"disabled": False, **HTTP}, "'disabled'.*remove the server"),
    ],
)
def test_type_and_disabled_are_refused_with_a_clear_message(tmp_path, entry, message):
    with pytest.raises(MCPConfigError, match=f"mcp server 'a'.*{message}") as e:
        load_mcp_config(write(tmp_path, {"a": entry}), {})
    assert "s3cret" not in str(e.value) and "Extra inputs" not in str(e.value)


@pytest.mark.parametrize("name", ["a__b", "a__", "a___b"])
def test_a_name_with_two_underscores_is_refused(tmp_path, name):
    with pytest.raises(MCPConfigError, match=f"'{name}' must not contain '__'"):
        load_mcp_config(write(tmp_path, {name: STDIO}), {})
    assert MCPServer(name="a_b-c_d", command="x").name == "a_b-c_d"


def user_server(**kw):
    return MCPServer(name="gh", url="https://a/mcp", auth=OAuthUser(), **kw)


def check(servers, *, auth_kind="password", insecure=False, **settings):
    validate_mcp(servers, Settings(**settings), auth_kind=auth_kind, insecure_no_auth=insecure)


GOOD = {"public_url": "https://chat.example.com", "secret_key": KEY}


def test_per_user_requires_public_url():
    with pytest.raises(MCPConfigError, match="mcp server 'gh'.*public_url"):
        check([user_server()], secret_key=KEY)
    check([user_server()], **GOOD)


def test_per_user_client_secret_requires_an_issuer():
    def gh(**kw):
        return MCPServer(name="gh", url="https://a/mcp", auth=OAuthUser(client_id="i", **kw))

    with pytest.raises(MCPConfigError, match="mcp server 'gh'.*auth.issuer.*loquent mcp check"):
        check([gh(client_secret="s")], **GOOD)
    check([gh(client_secret="s", issuer="https://as.example.com")], **GOOD)
    check([gh()], **GOOD)  # a public client has nothing to steal


@pytest.mark.parametrize(
    "bad", ["", "as.example.com", "http://as.example.com", "https://a/?q=1", "https://a/#f"]
)
def test_issuer_must_be_an_https_url(bad):
    with pytest.raises(ValueError, match="issuer"):
        OAuthUser(issuer=bad)
    assert OAuthUser(issuer="http://127.0.0.1:9000").issuer == "http://127.0.0.1:9000"


def test_per_user_requires_stable_secret_key():
    with pytest.raises(MCPConfigError, match="mcp server 'gh'.*secret_key"):
        check([user_server()], public_url="https://chat.example.com")


def test_per_user_refused_with_insecure_no_auth():
    with pytest.raises(MCPConfigError, match="mcp server 'gh'.*insecure_no_auth"):
        check([user_server()], auth_kind="none", insecure=True, **GOOD)
    check([user_server()], auth_kind="none", **GOOD)  # loopback no-auth: single local user
    # With these it only allows the public address: each user still has an account of their own.
    check([user_server()], auth_kind="custom", insecure=True, **GOOD)
    check([user_server()], auth_kind="password", insecure=True, **GOOD)


def test_per_user_refused_for_stdio():
    s = MCPServer.model_construct(name="gh", command="x", auth=OAuthUser())
    with pytest.raises(MCPConfigError, match="mcp server 'gh'.*HTTP"):
        check([s], **GOOD)
    with pytest.raises(ValueError):
        MCPServer(name="gh", command="x", auth=OAuthUser())


def test_per_user_allowed_with_custom_authenticator():
    check([user_server()], auth_kind="custom", **GOOD)


def test_app_oauth_needs_no_public_url():
    s = MCPServer(name="crm", url="https://a/m", auth=OAuthApp(client_id="i", client_secret="s"))
    check([s])


def test_custom_auth_is_python_only(tmp_path):
    class A(httpx2.Auth):
        pass

    s = MCPServer(name="c", url="https://a/m", auth=CustomAuth(A()))
    assert s.transport == "http" and not s.per_user
    with pytest.raises(MCPConfigError):
        load_mcp_config(
            write(tmp_path, {"c": {"url": "https://a/m", "auth": {"type": "custom"}}}), {}
        )


def test_missing_extra_hint(monkeypatch):
    monkeypatch.setattr(cfg.importlib.util, "find_spec", lambda name, *a: None)
    with pytest.raises(MCPConfigError) as e:
        require_mcp_extra()
    assert str(e.value) == 'MCP servers need the mcp extra: pip install "loquent[mcp]"'


def test_extra_present_here():
    require_mcp_extra()


def test_public_url_rules():
    assert Settings(public_url="https://a.example").public_url == "https://a.example"
    assert Settings(public_url="http://localhost:8000").public_url == "http://localhost:8000"
    for bad in ("http://a.example", "https://a.example/", "a.example", "https://a.example/x/"):
        with pytest.raises(ValueError):
            Settings(public_url=bad)


def test_max_tool_steps_bounds():
    assert Settings().max_tool_steps == 10
    for bad in (0, 51):
        with pytest.raises(ValueError):
            Settings(max_tool_steps=bad)


def echo(messages):
    return "x"


def test_app_merges_file_and_python_servers(tmp_path):
    f = write(tmp_path, {"a": {"command": "x"}})
    app = App(echo, mcp_config=f, mcp_servers=[MCPServer(name="b", command="y")])
    assert [s.name for s in app.mcp_servers] == ["a", "b"]


def test_app_duplicate_across_sources_is_an_error(tmp_path):
    f = write(tmp_path, {"a": {"command": "x"}})
    with pytest.raises(MCPConfigError, match="mcp server 'a': duplicate"):
        App(echo, mcp_config=f, mcp_servers=[MCPServer(name="a", command="y")])


def test_app_without_servers_needs_nothing(monkeypatch):
    monkeypatch.setattr(cfg.importlib.util, "find_spec", lambda name, *a: None)
    assert App(echo).mcp_servers == []


def test_app_with_servers_checks_extra(monkeypatch):
    monkeypatch.setattr(cfg.importlib.util, "find_spec", lambda name, *a: None)
    with pytest.raises(MCPConfigError, match="loquent\\[mcp\\]"):
        App(echo, mcp_servers=[MCPServer(name="a", command="y")])


def test_app_per_user_with_custom_authenticator_and_limiter():
    class Auth:
        async def current_user(self, request, store):
            return None

    async def limiter(user, server, tool):
        return True

    app = App(
        echo,
        authenticator=Auth(),
        tool_limiter=limiter,
        mcp_servers=[user_server()],
        **GOOD,
    )
    assert app.tool_limiter is limiter
    with pytest.raises(MCPConfigError, match="mcp server 'gh'"):
        App(echo, mcp_servers=[user_server()])


def test_bare_httpx2_auth_becomes_custom_auth():
    class A(httpx2.Auth):
        pass

    a = A()
    s = MCPServer(name="c", url="https://a/m", auth=a)
    assert isinstance(s.auth, CustomAuth) and s.auth.auth is a


def test_httpx_auth_is_refused_with_a_hint():
    class A(httpx.Auth):
        pass

    with pytest.raises(ValueError, match="httpx2.Auth"):
        MCPServer(name="c", url="https://a/m", auth=A())
    with pytest.raises(TypeError, match="httpx2.Auth"):
        CustomAuth(A())


def test_duplicate_server_key_is_an_error(tmp_path):
    f = tmp_path / "mcp.json"
    f.write_text(
        '{"mcpServers": {"files": {"command": "a"}, "other": {"command": "b"},'
        ' "files": {"command": "c"}}}'
    )
    with pytest.raises(MCPConfigError, match="duplicate key 'files'"):
        load_mcp_config(f, {})


def test_double_dollar_escapes_a_reference(tmp_path):
    f = write(tmp_path, {"a": {"command": "x", "env": {"K": "$${TOK}-${TOK}", "L": "$$5"}}})
    (a,) = load_mcp_config(f, {"TOK": "t"})
    assert a.env == {"K": "${TOK}-t", "L": "$$5"}


@pytest.mark.parametrize("ref", ["${}", "${ }"])
def test_empty_reference_is_a_clear_error(tmp_path, ref):
    f = write(tmp_path, {"a": {"command": "x", "env": {"K": ref}}})
    with pytest.raises(MCPConfigError, match="'a': empty environment variable reference"):
        load_mcp_config(f, {})


def test_base_install_never_imports_the_sdk(tmp_path):
    import subprocess
    import sys

    code = (
        "import sys, loquent\n"
        "from loquent import App\n"
        "App(lambda m: 'x', store_url='sqlite:///" + str(tmp_path / "t.db") + "')\n"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in ('mcp', 'httpx2'))\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)


def test_substituted_values_stay_out_of_repr_dump_and_errors(tmp_path):
    environ = {"T": "s3cr3t-val"}
    (plain,) = load_mcp_config(write(tmp_path, {"a": {"command": "x"}}), environ)
    entry = {"command": "x", "env": {"K": "${T}"}}
    (server,) = load_mcp_config(write(tmp_path, {"a": entry}), environ)
    assert "s3cr3t-val" not in repr(server)
    # The dump has the value where the config put it, and nowhere else.
    assert str(server.model_dump()).count("s3cr3t-val") == 1
    assert server.model_dump().keys() == plain.model_dump().keys()

    oauth = {"type": "oauth", "for": "app", "client_secret": "${T}"}
    for bad in (
        {"url": "https://a/m", "auth": oauth},  # client_id is missing
        {"url": "http://host/${T}"},  # plain http
        {"command": "x", "env": {"K": "${T}"}, "headers": {"X": "y"}},
        {"command": "x", "env": {"K": "${T}"}, "nope": 1},
    ):
        with pytest.raises(MCPConfigError) as e:
            load_mcp_config(write(tmp_path, {"a": bad}), environ)
        assert "s3cr3t-val" not in "".join(traceback.format_exception(e.value))


def test_substitutions_are_remembered_per_server_only_from_the_file(tmp_path):
    from loquent.mcp.redact import server_secrets

    servers = {
        "a": {"url": "https://h/${ONE}/mcp"},
        "b": {"command": "x", "env": {"MODE": "${TWO}", "ESC": "$${ONE}"}},
    }
    a, b = load_mcp_config(write(tmp_path, servers), {"ONE": "first-1", "TWO": "second-2"})
    assert "first-1" in server_secrets(a) and "second-2" not in server_secrets(a)
    assert set(server_secrets(b)) == {"second-2"}
    # Built in Python there is no substitution to remember: the key name decides.
    assert server_secrets(MCPServer(name="p", command="x", env={"MODE": "second-2"})) == []


def test_repr_shows_no_secrets():
    secret = "s3cr3t-val"
    app = OAuthApp(client_id="i", client_secret=secret)
    user = OAuthUser(client_id="i", client_secret=secret)
    for server in (
        MCPServer(name="a", command="x", env={"K": secret}),
        MCPServer(name="a", url=f"https://{secret}@h/m"),
        MCPServer(name="a", url="https://h/m", headers={"X-Key": secret}),
        MCPServer(name="a", url="https://h/m", auth=HeaderAuth(headers={"X-Key": secret})),
        MCPServer(name="a", url="https://h/m", auth=app),
        MCPServer(name="a", url="https://h/m", auth=user),
    ):
        assert secret not in repr(server) and secret not in str(server)
        assert secret in str(server.model_dump())
    assert secret not in repr(app) + repr(user)


@pytest.mark.parametrize(
    "url",
    [
        "https://user:p\u2100ss-hunter2@h.example/mcp",
        "http://user:p\u2100ss-hunter2@h.example/mcp",
        "https://user:hunter2@[::1/mcp",
    ],
)
def test_a_malformed_url_fails_at_startup_without_its_password(url):
    # urllib's own message quotes the part of the URL that holds the password.
    with pytest.raises(ValidationError, match="url is malformed") as ei:
        MCPServer(name="a", url=url)
    assert "hunter2" not in str(ei.value)
