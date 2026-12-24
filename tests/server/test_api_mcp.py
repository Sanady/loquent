"""/api/mcp: connections, connect, the OAuth callback, disconnect and the client document."""

from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from srv import add_user, echo, login, make_client, new_client, password_settings

from loquent import App
from loquent.auth import NoAuth
from loquent.mcp.config import MCPServer, OAuthUser
from loquent.settings import Settings
from loquent.store.sqlite import SqliteStore

sys.path.insert(0, str(Path(__file__).parents[1] / "mcp"))
from fake_as import FakeAS, approve, serve_protected_mcp

PUBLIC = "https://chat.example.com"


def pre(issuer="https://as.example.com"):
    return OAuthUser(client_id="crm-client", client_secret="crm-secret", issuer=issuer)


@asynccontextmanager
async def app_client(path, *servers, public_url=PUBLIC, rate_limiter=None, **kw):
    """One replica: its own App and store handle on a shared SQLite file."""
    store = SqliteStore(str(path / "t.db"))
    settings = password_settings(public_url=public_url, files_dir=str(path / "f"), **kw)
    app = App(
        echo, settings=settings, store=store, mcp_servers=list(servers), rate_limiter=rate_limiter
    )
    async with app.lifespan(), new_client(app) as c:
        c.app, c.store = app, store
        yield c


async def sign_in(c, name, *, create=True):
    if create:
        await add_user(c, name)
    c.headers["X-Loquent-CSRF"] = await login(c, name)


@asynccontextmanager
async def protected(**kw):
    fake = FakeAS(**kw)
    async with serve_protected_mcp(fake) as (issuer, url):
        yield fake, MCPServer(name="gh", url=url, auth=pre(issuer))


async def start(c, return_to="/"):
    r = await c.post("/api/mcp/gh/connect", json={"return_to": return_to})
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"authorize_url"}
    return r.json()["authorize_url"]


async def callback(c, params, **kw):
    return await c.get("/api/mcp/oauth/callback", params=params, **kw)


async def status_of(c):
    r = await c.get("/api/mcp/connections")
    assert r.status_code == 200
    return {x["server"]: x["status"] for x in r.json()}


async def test_connect_callback_disconnect(tmp_path):
    async with protected() as (fake, gh), app_client(tmp_path, gh) as c:
        await sign_in(c, "ann")
        r = await callback(c, await approve(await start(c, "/?x=1#t=abc")))
        assert r.status_code == 303
        assert r.headers["location"] == "/?x=1#t=abc&mcp=connected:gh"
        assert r.headers["cache-control"] == "no-store"
        r = await c.get("/api/mcp/connections")
        assert r.json() == [{"server": "gh", "title": "gh", "status": "connected"}]
        assert (await c.delete("/api/mcp/gh/connection")).status_code == 204
        assert await status_of(c) == {"gh": "not_connected"}
        assert len(fake.revoked) == 2


async def test_redirect_uri_from_public_url_not_host(tmp_path):
    spoof = {"Host": "evil.example.com", "X-Forwarded-Host": "evil.example.com"}
    async with protected(dcr=True) as (fake, gh):
        gh = MCPServer(name="gh", url=gh.url, auth=OAuthUser(issuer=gh.auth.issuer))
        async with app_client(tmp_path, gh) as c:
            await sign_in(c, "ann")
            r = await c.post("/api/mcp/gh/connect", json={"return_to": "/"}, headers=spoof)
            url = r.json()["authorize_url"]
            want = f"{PUBLIC}/api/mcp/oauth/callback"
            assert parse_qs(urlsplit(url).query)["redirect_uri"] == [want]
            assert fake.registrations[0]["redirect_uris"] == [want]
            assert "evil" not in url + repr(fake.registrations)


async def test_state_single_use_and_user_bound(tmp_path):
    async with (
        protected() as (fake, gh),
        app_client(tmp_path, gh) as a,
        new_client(a.app) as b,
    ):
        b.store = a.store
        await sign_in(a, "ann")
        await sign_in(b, "bob")
        params = await approve(await start(a, "/private-path"))
        r = await callback(b, params)
        assert r.status_code == 303 and r.headers["location"] == "/#mcp=failed"
        assert "gh" not in r.headers["location"]
        assert fake.token_requests == []
        assert await status_of(a) == await status_of(b) == {"gh": "not_connected"}
        params = await approve(await start(a))
        assert "connected:gh" in (await callback(a, params)).headers["location"]
        assert (await callback(a, params)).headers["location"] == "/#mcp=failed"


async def test_callback_needs_a_session_and_keeps_the_state(tmp_path):
    async with protected() as (fake, gh), app_client(tmp_path, gh) as c:
        await sign_in(c, "ann")
        params = await approve(await start(c, "/private-path"))
        async with new_client(c.app) as anon:
            for given in (params, {"state": "unknown", "code": "x"}, {}):  # nobody can tell which
                r = await callback(anon, given)
                assert (r.status_code, r.text) == (303, "")
                assert r.headers["location"] == "/#mcp=failed"
                assert r.headers["cache-control"] == "no-store"
        assert fake.token_requests == []
        assert (await c.head("/api/mcp/oauth/callback", params=params)).status_code == 405
        assert "connected:gh" in (await callback(c, params)).headers["location"]


async def test_callback_on_another_app_instance(tmp_path):
    async with (
        protected() as (_fake, gh),
        app_client(tmp_path, gh) as one,
        app_client(tmp_path, gh) as two,
    ):
        await sign_in(one, "ann")
        await sign_in(two, "ann", create=False)
        r = await callback(two, await approve(await start(one, "/here")))
        assert r.headers["location"] == "/here#mcp=connected:gh"
        assert await status_of(one) == {"gh": "connected"}


async def test_sub_path(tmp_path):
    kw = {"public_url": f"{PUBLIC}/chat", "root_path": "/chat"}
    async with protected() as (_fake, gh), app_client(tmp_path, gh, **kw) as c:
        await add_user(c, "ann")
        body = {"username": "ann", "password": "pw-" + "x" * 8}
        csrf = (await c.post("/chat/api/auth/login", json=body)).json()["csrf"]
        c.headers["X-Loquent-CSRF"] = csrf
        r = await c.post("/chat/api/mcp/gh/connect", json={"return_to": "/chat/"})
        params = await approve(r.json()["authorize_url"])
        r = await c.get("/chat/api/mcp/oauth/callback", params=params)
        assert r.headers["location"] == "/chat/#mcp=connected:gh"
        r = await c.get("/chat/api/mcp/oauth/callback", params=params)
        assert r.headers["location"] == "/chat/#mcp=failed"
        c.cookies.clear()
        r = await c.get("/chat/api/mcp/oauth/callback", params=params)
        assert (r.status_code, r.headers["location"]) == (303, "/chat/#mcp=failed")


async def test_as_error_is_never_echoed(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    async with protected() as (fake, gh), app_client(tmp_path, gh) as c:
        await sign_in(c, "ann")
        state = (await approve(await start(c, "/back")))["state"]
        r = await callback(
            c, {"state": state, "error": "LEAK-err", "error_description": "LEAK-desc<script>"}
        )
        assert r.status_code == 303 and r.headers["location"] == "/back#mcp=failed:gh"
        assert "LEAK" not in r.text + repr(r.headers)
        assert fake.token_requests == []
        params = await approve(await start(c, "/back"))
        fake.token_failure = (400, {"error": "LEAK-err", "error_description": "LEAK-desc"})
        r = await callback(c, params)
        assert r.headers["location"] == "/back#mcp=failed:gh"
        assert "LEAK" not in r.text + repr(r.headers)
    logged = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("loquent"))
    assert "LEAK" not in logged


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.example.com/", "//evil.example.com", "/\\evil.example.com", "javascript:x",
        "", "chat", "/\t/evil.example.com", "/a\r\nSet-Cookie: x=1", "/" + "a" * 3000, "\\\\evil",
        " /x",
    ],
)  # fmt: skip
async def test_return_to_must_be_relative(tmp_path, bad):
    gh = MCPServer(name="gh", url="https://gh.example.com/mcp", auth=pre())
    async with app_client(tmp_path, gh) as c:
        await sign_in(c, "ann")
        r = await c.post("/api/mcp/gh/connect", json={"return_to": bad})
        assert r.status_code == 400 and r.json() == {"error": "invalid_input"}


async def test_connections_list_owner_scoped(tmp_path):
    shared = MCPServer(name="web", url="https://web.example.com/mcp")
    async with (
        protected() as (_fake, gh),
        app_client(tmp_path, gh, shared) as a,
        new_client(a.app) as b,
    ):
        b.store = a.store
        assert (await a.get("/api/mcp/connections")).status_code == 401
        await sign_in(a, "ann")
        await sign_in(b, "bob")
        await callback(a, await approve(await start(a)))
        assert await status_of(a) == {"gh": "connected"}  # per-user servers only
        assert await status_of(b) == {"gh": "not_connected"}
        assert (await b.delete("/api/mcp/gh/connection")).status_code == 204
        assert await status_of(a) == {"gh": "connected"}


async def test_csrf_and_unknown_servers(tmp_path):
    shared = MCPServer(name="web", url="https://web.example.com/mcp")
    gh = MCPServer(name="gh", url="https://gh.example.com/mcp", auth=pre())
    async with app_client(tmp_path, gh, shared) as c:
        await sign_in(c, "ann")
        for name in ("web", "nope"):
            r = await c.post(f"/api/mcp/{name}/connect", json={"return_to": "/"})
            assert r.status_code == 404
            assert (await c.delete(f"/api/mcp/{name}/connection")).status_code == 404
        del c.headers["X-Loquent-CSRF"]
        r = await c.post("/api/mcp/gh/connect", json={"return_to": "/"})
        assert r.status_code == 403 and r.json() == {"error": "csrf"}
        assert (await c.delete("/api/mcp/gh/connection")).status_code == 403


async def test_connect_failures_have_generic_codes(tmp_path):
    async with protected() as (_fake, gh):
        no_client = MCPServer(name="gh", url=gh.url, auth=OAuthUser(issuer=gh.auth.issuer))
        dead = MCPServer(name="dead", url="http://127.0.0.1:1/mcp", auth=pre())
        async with app_client(tmp_path, no_client, dead) as c:
            await sign_in(c, "ann")
            r = await c.post("/api/mcp/gh/connect", json={"return_to": "/"})
            assert (r.status_code, r.json()) == (502, {"error": "mcp_setup"})
            r = await c.post("/api/mcp/dead/connect", json={"return_to": "/"})
            assert (r.status_code, r.json()) == (502, {"error": "mcp_unavailable"})


async def test_cimd_document(tmp_path):
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"x")
    settings = Settings(
        public_url=f"{PUBLIC}/chat", root_path="/chat", app_name="Acme", logo_path=logo
    )
    async with make_client(settings=settings, authenticator=NoAuth(allow_remote=True)) as c:
        r = await c.get("/chat/.well-known/loquent-mcp-client.json", headers={"Host": "evil"})
        assert r.status_code == 200 and r.headers["content-type"] == "application/json"
        assert r.json() == {
            "client_id": f"{PUBLIC}/chat/.well-known/loquent-mcp-client.json",
            "client_name": "Acme",
            "redirect_uris": [f"{PUBLIC}/chat/api/mcp/oauth/callback"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "logo_uri": f"{PUBLIC}/chat/branding/logo",
        }
    async with make_client(settings=Settings(public_url=PUBLIC)) as c:
        assert "logo_uri" not in (await c.get("/.well-known/loquent-mcp-client.json")).json()
    async with make_client() as c:
        r = await c.get("/.well-known/loquent-mcp-client.json")
        assert "client_id" not in r.text


async def test_config_flag(tmp_path):
    gh = MCPServer(name="gh", url="https://gh.example.com/mcp", auth=pre())
    async with app_client(tmp_path, gh) as c:
        assert (await c.get("/api/config")).json()["mcp_connections"] is True
    web = MCPServer(name="web", url="https://web.example.com/mcp")
    async with app_client(tmp_path, web) as c:
        assert (await c.get("/api/config")).json()["mcp_connections"] is False
    async with make_client() as c:
        assert (await c.get("/api/config")).json()["mcp_connections"] is False
        assert (await c.get("/api/mcp/connections")).json() == []


def test_access_log_hides_the_callback_query(caplog):
    from loquent.mcp.redact import install_access_filter

    install_access_filter()
    log = logging.getLogger("uvicorn.access")
    line = '%s - "%s %s HTTP/%s" %d'
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        log.info(
            line, "1.2.3.4:5", "GET", "/chat/api/mcp/oauth/callback?code=C0DE&state=ST", "1.1", 303
        )
        log.info(line, "1.2.3.4:5", "GET", "/api/threads?limit=5", "1.1", 200)
    assert "C0DE" not in caplog.text and "ST " not in caplog.text
    assert "/chat/api/mcp/oauth/callback?***" in caplog.text
    assert "/api/threads?limit=5" in caplog.text


async def test_connect_is_rate_limited(tmp_path):
    async def never(request, user):
        return False

    async with protected() as (fake, gh), app_client(tmp_path, gh, rate_limiter=never) as c:
        await sign_in(c, "ann")
        r = await c.post("/api/mcp/gh/connect", json={"return_to": "/"})
        assert (r.status_code, r.json()) == (429, {"error": "rate_limited"})
        assert fake.requests == []


@pytest.mark.parametrize(
    ("return_to", "location"),
    [
        ("/#mcp=connected:evil", "/#mcp=connected:gh"),
        ("/#t=abc&mcp=failed:gh&x=1", "/#t=abc&x=1&mcp=connected:gh"),
        ("/#%6dcp=failed:gh", "/#mcp=connected:gh"),
        ("/#mcpx=1", "/#mcpx=1&mcp=connected:gh"),
    ],
)
async def test_old_result_is_dropped_from_the_fragment(tmp_path, return_to, location):
    async with protected() as (_fake, gh), app_client(tmp_path, gh) as c:
        await sign_in(c, "ann")
        r = await callback(c, await approve(await start(c, return_to)))
        assert r.headers["location"] == location
