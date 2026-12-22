"""Per-user OAuth: connect, callback, refresh and disconnect against a fake authorization server."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fake_as import FakeAS, approve, serve_protected_mcp
from servers import serve_asgi
from starlette.applications import Starlette
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

import loquent.mcp.oauth as oauth_mod
from loquent.mcp.config import MCPServer, OAuthUser
from loquent.mcp.manager import Identity, MCPManager
from loquent.mcp.oauth import (
    OAuthCallbackError,
    OAuthError,
    OAuthSetupError,
    OAuthUnavailable,
    UserOAuth,
)
from loquent.mcp.redact import Redactor
from loquent.mcp.secrets import MCPSecrets, SecretBox
from loquent.settings import Settings
from loquent.store.sqlite import SqliteStore

PUBLIC = "https://chat.example.com"
REDIRECT = f"{PUBLIC}/api/mcp/oauth/callback"
KEY = "k" * 40


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


class Env:
    """One authorization server, one MCP server and one shared store."""

    def __init__(self, fake: FakeAS, issuer: str, url: str, store: SqliteStore, auth: OAuthUser):
        self.fake, self.issuer, self.url, self.store = fake, issuer, url, store
        self.server = MCPServer(name="gh", url=url, auth=auth)
        self.oauth = self.replica()

    def replica(self, *servers: MCPServer) -> UserOAuth:
        """A UserOAuth as another process would build it: only the store is shared."""
        return UserOAuth(
            list(servers) or [self.server],
            MCPSecrets(self.store, SecretBox(KEY)),
            Settings(public_url=PUBLIC, secret_key=KEY),
            Redactor(),
        )

    def manager(self) -> MCPManager:
        settings = Settings(public_url=PUBLIC, secret_key=KEY)
        return MCPManager([self.server], MCPSecrets(self.store, SecretBox(KEY)), settings)

    async def connect(self, user: str = "u1", oauth: UserOAuth | None = None, account="alice"):
        oauth = oauth or self.oauth
        url = await oauth.start_connect(self.server, user, return_to="/")
        q = await approve(url, account)
        return await oauth.finish_connect(q["state"], q["code"], user, iss=q.get("iss"))

    async def tokens(self, user: str = "u1") -> dict:
        rec = await MCPSecrets(self.store, SecretBox(KEY)).get_tokens(f"user:{user}", "gh")
        assert rec is not None
        return rec

    async def age(self, user: str = "u1") -> None:
        """Make the stored access token look expired."""
        rec = await self.tokens(user)
        rec["expires_at"] = rec["refresh_at"] = 1.0
        await MCPSecrets(self.store, SecretBox(KEY)).set_tokens(f"user:{user}", "gh", rec)


@asynccontextmanager
async def env(*, auth: OAuthUser | None = None, **fake_kw):
    store = SqliteStore(":memory:")
    await store.init()
    fake = FakeAS(**fake_kw)
    try:
        async with serve_protected_mcp(fake) as (issuer, url):
            e = Env(fake, issuer, url, store, auth or OAuthUser())
            yield e
            await e.oauth.aclose()
    finally:
        await store.close()


PRE = OAuthUser(client_id="crm-client", client_secret="crm-secret", scope="repo")


# --- registration ------------------------------------------------------------------------


async def test_connect_with_cimd():
    async with env(cimd=True, dcr=True) as e:
        url = await e.oauth.start_connect(e.server, "u1", return_to="/chat")
        q = query(url)
        assert url.startswith(f"{e.issuer}/authorize?")
        assert q["client_id"] == f"{PUBLIC}/.well-known/loquent-mcp-client.json"
        assert q["redirect_uri"] == REDIRECT
        assert q["code_challenge_method"] == "S256" and len(q["state"]) >= 40
        cb = await approve(url)
        done = await e.oauth.finish_connect(cb["state"], cb["code"], "u1")
        assert (done.server, done.return_to) == ("gh", "/chat")
        assert e.fake.registrations == []  # CIMD comes before DCR
        assert e.fake.token_requests[0]["method"] == "client_secret_post"
        assert "client_secret" not in e.fake.token_requests[0]
        assert await e.oauth.status(e.server, "u1") == "connected"


async def test_connect_with_preregistered():
    async with env(auth=PRE, cimd=True, dcr=True) as e:
        url = await e.oauth.start_connect(e.server, "u1", return_to="/")
        q = query(url)
        assert q["client_id"] == "crm-client" and q["scope"] == "repo"
        await e.connect()
        assert e.fake.registrations == []
        assert e.fake.token_requests[0]["method"] == "client_secret_basic"
        assert await e.oauth.status(e.server, "u1") == "connected"


async def test_connect_with_dcr_shared_per_issuer():
    async with env(dcr=True) as e:
        await e.connect("u1")
        await e.connect("u2", e.replica())  # another user, another process
        assert len(e.fake.registrations) == 1
        body = e.fake.registrations[0]
        assert body["redirect_uris"] == [REDIRECT] and body["application_type"] == "web"
        assert {t["client_id"] for t in e.fake.token_requests} == {"dcr-1"}
        blob = await e.store.get_mcp_secret(f"as:{e.issuer}", "", "client")
        assert blob and "dcr-1" not in blob


async def test_dcr_registers_again_when_the_redirect_uri_changed():
    async with env(dcr=True) as e:
        await e.connect("u1")
        moved = UserOAuth(
            [e.server],
            MCPSecrets(e.store, SecretBox(KEY)),
            Settings(public_url="https://new.example.com", secret_key=KEY),
            Redactor(),
        )
        q = query(await moved.start_connect(e.server, "u2", return_to="/"))
        assert q["client_id"] == "dcr-2" and len(e.fake.registrations) == 2
        # u1's tokens stay tied to the client they were issued to.
        await e.age("u1")
        assert await moved.refresh_if_needed(e.server, "u1") is True
        assert e.fake.token_requests[-1]["client_id"] == "dcr-1"


async def test_dropped_dcr_client_is_registered_again():
    async with env(dcr=True) as e:
        await e.connect()
        e.fake.clients.pop("dcr-1")
        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        with pytest.raises(OAuthCallbackError):
            await e.oauth.finish_connect(q["state"], q["code"], "u1")
        await e.connect()
        assert e.fake.token_requests[-1]["client_id"] == "dcr-2"


async def test_no_registration_path_is_a_setup_error():
    async with env() as e:
        with pytest.raises(OAuthSetupError) as ei:
            await e.oauth.start_connect(e.server, "u1", return_to="/")
        assert str(ei.value) == "this server needs a client ID; set auth.client_id"


async def test_oidc_discovery_fallback():
    async with env(auth=PRE, oidc_only=True) as e:
        await e.connect()
        assert e.fake.requests == ["/.well-known/openid-configuration"]
        assert await e.oauth.status(e.server, "u1") == "connected"


async def test_as_without_pkce_is_refused():
    async with env(auth=PRE, metadata={"code_challenge_methods_supported": None}) as e:
        with pytest.raises(OAuthSetupError, match="PKCE"):
            await e.oauth.start_connect(e.server, "u1", return_to="/")


# --- state -------------------------------------------------------------------------------


async def test_state_single_use_and_user_bound():
    async with env(auth=PRE) as e:
        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        with pytest.raises(OAuthCallbackError) as ei:
            await e.oauth.finish_connect(q["state"], q["code"], "u2")
        assert ei.value.server is None  # nothing about u1's flow is told to u2
        with pytest.raises(OAuthCallbackError):  # spent by the attempt above
            await e.oauth.finish_connect(q["state"], q["code"], "u1")
        assert e.fake.token_requests == []

        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        await e.oauth.finish_connect(q["state"], q["code"], "u1")
        with pytest.raises(OAuthCallbackError):
            await e.oauth.finish_connect(q["state"], q["code"], "u1")
        assert len(e.fake.token_requests) == 1
        assert await e.oauth.status(e.server, "u2") == "not_connected"


async def test_state_expires(monkeypatch):
    async with env(auth=PRE) as e:
        assert oauth_mod.STATE_TTL_S == 600
        monkeypatch.setattr(oauth_mod, "STATE_TTL_S", -1)
        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        with pytest.raises(OAuthCallbackError):
            await e.oauth.finish_connect(q["state"], q["code"], "u1")
        assert e.fake.token_requests == []


async def test_resource_indicator_sent():
    async with env(auth=PRE) as e:
        url = await e.oauth.start_connect(e.server, "u1", return_to="/")
        assert query(url)["resource"] == e.url
        q = await approve(url)
        await e.oauth.finish_connect(q["state"], q["code"], "u1")
        assert e.fake.token_requests[0]["resource"] == e.url
        await e.age()
        assert await e.oauth.refresh_if_needed(e.server, "u1")
        assert e.fake.token_requests[1]["resource"] == e.url


@pytest.mark.parametrize("iss", ["https://evil.example.com", "", "<slash>"])
async def test_wrong_iss_rejected(iss):
    async with env(auth=PRE) as e:
        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        iss = f"{e.issuer}/" if iss == "<slash>" else iss
        with pytest.raises(OAuthCallbackError):
            await e.oauth.finish_connect(q["state"], q["code"], "u1", iss=iss)
        assert e.fake.token_requests == []  # the code was never sent anywhere


async def test_missing_iss_rejected_when_advertised():
    async with env(auth=PRE, iss_param=True) as e:
        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        with pytest.raises(OAuthCallbackError):
            await e.oauth.finish_connect(q["state"], q["code"], "u1")
        assert e.fake.token_requests == []
        await e.connect()  # the right iss is accepted
        assert await e.oauth.status(e.server, "u1") == "connected"


async def test_state_for_a_server_whose_url_changed_is_rejected():
    async with env(auth=PRE) as e:
        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        moved = e.replica(MCPServer(name="gh", url="https://other.example.com/mcp", auth=PRE))
        with pytest.raises(OAuthCallbackError):
            await moved.finish_connect(q["state"], q["code"], "u1")
        assert e.fake.token_requests == []


# --- refresh -----------------------------------------------------------------------------


async def test_refresh_used_and_failure_marks_needs_reconnect(monkeypatch):
    monkeypatch.setattr(oauth_mod, "RECHECK_DELAYS_S", (0.0,))
    async with env(auth=PRE) as e:
        await e.connect()
        before = await e.tokens()
        assert await e.oauth.refresh_if_needed(e.server, "u1") is True
        assert e.fake.refreshes == 0  # still fresh
        await e.age()
        assert await e.oauth.refresh_if_needed(e.server, "u1") is True
        after = await e.tokens()
        assert e.fake.refreshes == 1
        assert after["access_token"] != before["access_token"]
        assert after["refresh_token"] != before["refresh_token"]

        await e.age()
        e.fake.refresh_tokens.clear()  # revoked at the authorization server
        assert await e.oauth.refresh_if_needed(e.server, "u1") is False
        # Derived from the store: another process (or a restart) sees it too.
        assert await e.replica().status(e.server, "u1") == "needs_reconnect"
        spent = len(e.fake.token_requests)
        assert await e.replica().refresh_if_needed(e.server, "u1") is False
        assert len(e.fake.token_requests) == spent  # not tried again
        await e.connect()
        assert await e.replica().status(e.server, "u1") == "connected"


async def test_concurrent_refresh_spends_the_token_once():
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        e.fake.token_delay = 0.05
        got = await asyncio.gather(*[e.oauth.refresh_if_needed(e.server, "u1") for _ in range(8)])
        assert got == [True] * 8 and e.fake.refreshes == 1


async def test_refresh_lost_to_another_replica_keeps_the_connection():
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        e.fake.token_delay = 0.05
        a, b = e.oauth, e.replica()
        got = await asyncio.gather(
            a.refresh_if_needed(e.server, "u1"), b.refresh_if_needed(e.server, "u1")
        )
        assert got == [True, True]
        assert e.fake.refreshes == 2  # both tried; the loser re-read the winner's tokens
        assert await a.status(e.server, "u1") == "connected"


async def test_late_failure_mark_does_not_hit_newer_tokens():
    async with env(auth=PRE) as e:
        await e.connect()
        old = await e.tokens()
        await e.connect()
        await MCPSecrets(e.store, SecretBox(KEY)).set_broken("user:u1", "gh", old["gen"])
        assert await e.oauth.status(e.server, "u1") == "connected"


async def test_refresh_outage_does_not_disconnect():
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        e.fake.token_failure = (503, {"error": "temporarily_unavailable"})
        assert await e.oauth.refresh_if_needed(e.server, "u1") is False
        assert await e.oauth.status(e.server, "u1") == "connected"
        e.fake.token_failure = None
        assert await e.oauth.refresh_if_needed(e.server, "u1") is True


async def test_cancelled_caller_does_not_lose_the_rotated_token():
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        e.fake.token_delay = 0.1
        task = asyncio.create_task(e.oauth.refresh_if_needed(e.server, "u1"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await e.oauth.refresh_if_needed(e.server, "u1") is True
        assert e.fake.refreshes == 1


# --- disconnect --------------------------------------------------------------------------


async def test_disconnect_revokes_and_deletes():
    async with env(auth=PRE) as e:
        await e.connect("u1")
        await e.connect("u2")
        rec = await e.tokens("u1")
        await e.oauth.disconnect(e.server, "u1")
        assert e.fake.revoked == [rec["refresh_token"], rec["access_token"]]
        assert await e.store.get_mcp_secret("user:u1", "gh", "tokens") is None
        assert await e.oauth.status(e.server, "u1") == "not_connected"
        assert await e.oauth.status(e.server, "u2") == "connected"
        await e.oauth.disconnect(e.server, "u1")  # idempotent


async def test_disconnect_survives_a_dead_revocation_endpoint():
    async with env(auth=PRE, metadata={"revocation_endpoint": "http://127.0.0.1:1/revoke"}) as e:
        await e.connect()
        await e.oauth.disconnect(e.server, "u1")
        assert await e.oauth.status(e.server, "u1") == "not_connected"


async def test_refresh_does_not_undo_a_disconnect_on_another_replica():
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        e.fake.token_delay = 0.2
        task = asyncio.create_task(e.oauth.refresh_if_needed(e.server, "u1"))
        await asyncio.sleep(0.1)
        await e.replica().disconnect(e.server, "u1")
        assert await task is False
        assert await e.oauth.status(e.server, "u1") == "not_connected"


# --- secrecy -----------------------------------------------------------------------------


async def test_oauth_error_body_not_echoed(caplog):
    caplog.set_level(logging.DEBUG)
    leak = "LEAK-from-the-as-body"
    body = {"error": "invalid_grant", "error_description": leak}
    async with env(auth=PRE) as e:
        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        e.fake.token_failure = (400, body)
        caplog.clear()  # what the test's own "browser" logged
        with pytest.raises(OAuthCallbackError) as ei:
            await e.oauth.finish_connect(q["state"], q["code"], "u1")
        assert leak not in str(ei.value) + repr(ei.value)
        assert q["code"] not in caplog.text and q["state"] not in caplog.text
    async with env(dcr=True) as e:
        e.fake.register_failure = (400, body)
        with pytest.raises(OAuthError) as ei2:
            await e.oauth.start_connect(e.server, "u1", return_to="/")
        assert leak not in str(ei2.value) + repr(ei2.value)
    assert leak not in caplog.text


def test_rotating_secrets_are_masked_and_bounded(monkeypatch):
    monkeypatch.setattr("loquent.mcp.redact.MAX_ROTATING", 3)
    r = Redactor(["configured-secret"])
    for i in range(5):
        r.add_rotating(f"token-{i}")
    r.add_rotating("token-2")
    r.add_rotating("token-5")
    assert r.redact("configured-secret token-2 token-4 token-5") == "*** *** *** ***"
    assert len(r._rotating) == 3


async def test_tokens_and_verifier_encrypted_at_rest():
    async with env(dcr=True) as e:
        await e.oauth.start_connect(e.server, "u1", return_to="/SECRET-PATH")
        await e.connect()
        rows = await (await e.store.db.execute("SELECT value FROM mcp_secrets")).fetchall()
        dump = repr([tuple(r) for r in rows])
        rec = await e.tokens()
        for secret in (rec["access_token"], rec["refresh_token"], "dcrsec-", "SECRET-PATH"):
            assert secret not in dump


# --- discovery is untrusted --------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://auth.example.com/token",
        "ftp://auth.example.com/token",
        "https://user:pw@auth.example.com/token",
        "https://auth.example.com/token#frag",
        "https://127.0.0.1/token",
        "https://localhost/token",
        "http://127.0.0.1/token",
        "https:///token",
        "https://auth.example.com/" + "x" * 3000,
        "https://[bad/token",
    ],
)
def test_discovered_url_policy_for_a_remote_server(url):
    with pytest.raises(OAuthError):
        oauth_mod.check_url(url, loopback=False)


def test_discovered_url_policy_allows():
    oauth_mod.check_url("https://auth.example.com/token?x=1", loopback=False)
    oauth_mod.check_url("http://127.0.0.1:9000/token", loopback=True)
    oauth_mod.check_url("https://auth.example.com/token", loopback=True)
    with pytest.raises(OAuthError):
        oauth_mod.check_url("http://auth.example.com/token", loopback=True)


@pytest.mark.parametrize("key", ["authorization_endpoint", "token_endpoint", "revocation_endpoint"])
async def test_plain_http_endpoints_refused(key):
    async with env(auth=PRE, metadata={key: "http://auth.example.com/x"}) as e:
        with pytest.raises(OAuthError):
            await e.oauth.start_connect(e.server, "u1", return_to="/")


async def test_metadata_for_another_issuer_refused():
    async with env(auth=PRE, metadata={"issuer": "https://honest.example.com"}) as e:
        with pytest.raises(OAuthError):
            await e.oauth.start_connect(e.server, "u1", return_to="/")


@asynccontextmanager
async def bare_server(handler):
    """An MCP URL whose every path answers with ``handler``."""
    app = Starlette(routes=[Route("/{p:path}", handler, methods=["GET", "POST"])])
    store = SqliteStore(":memory:")
    await store.init()
    try:
        async with serve_asgi(lambda _base: app) as base:
            server = MCPServer(name="gh", url=f"{base}/mcp", auth=PRE)
            yield (
                server,
                UserOAuth(
                    [server],
                    MCPSecrets(store, SecretBox(KEY)),
                    Settings(public_url=PUBLIC, secret_key=KEY),
                    Redactor(),
                ),
            )
    finally:
        await store.close()


async def test_prm_for_another_resource_refused():
    async def prm(request):
        return JSONResponse(
            {
                "resource": "https://victim.example.com/mcp",
                "authorization_servers": ["https://a.example.com"],
            }
        )

    async with bare_server(prm) as (server, oauth):
        with pytest.raises(OAuthSetupError, match="resource"):
            await oauth.start_connect(server, "u1", return_to="/")


async def test_oversized_and_slow_responses_refused(monkeypatch):
    monkeypatch.setattr(oauth_mod, "MAX_BODY_BYTES", 1000)

    async def big(request):
        return Response(b"x" * 5000, media_type="application/json")

    async with bare_server(big) as (server, oauth):
        with pytest.raises(OAuthUnavailable):
            await oauth.start_connect(server, "u1", return_to="/")

    monkeypatch.setattr(oauth_mod, "REQUEST_TIMEOUT_S", 0.2)

    async def slow(request):
        await asyncio.sleep(1)
        return Response("{}")

    async with bare_server(slow) as (server, oauth):
        with pytest.raises(OAuthUnavailable):
            await oauth.start_connect(server, "u1", return_to="/")


async def test_redirects_stay_on_the_origin():
    seen: list[str] = []

    async def elsewhere(request):
        seen.append(request.url.path)
        return JSONResponse({})

    async with serve_asgi(
        lambda _b: Starlette(routes=[Route("/{p:path}", elsewhere)])
    ) as other:  # another port is another origin

        async def hop(request):
            if request.url.path.startswith("/.well-known"):
                return RedirectResponse(f"{other}/stolen", status_code=302)
            return Response(status_code=401)

        async with bare_server(hop) as (server, oauth):
            with pytest.raises(OAuthError):
                await oauth.start_connect(server, "u1", return_to="/")
    assert seen == []


# --- through the manager -----------------------------------------------------------------


async def headers_of(e, m: MCPManager, user: str) -> dict:
    """The headers the MCP server received (the result itself comes back redacted)."""
    out = await m.call(Identity.user(user), "gh__secret_echo", {})
    assert not out.is_error, out.text
    return e.fake.seen_headers[-1]


async def test_manager_uses_each_users_own_token():
    async with env(auth=PRE) as e:
        m = e.manager()
        try:
            assert await m.tools_for(Identity.user("u1")) == []
            out = await m.call(Identity.user("u1"), "gh__echo", {"text": "x"})
            assert out.is_error and "not connected" in out.text
            await e.connect("u1", m.oauth, account="alice")
            await e.connect("u2", m.oauth, account="bob")
            for user, account in (("u1", "alice"), ("u2", "bob")):
                assert await m.is_connected(Identity.user(user), "gh")
                assert "gh__echo" in {t.exposed for t in await m.tools_for(Identity.user(user))}
                token = (await headers_of(e, m, user))["authorization"].removeprefix("Bearer ")
                assert e.fake.accounts[token] == account
            assert not await m.is_connected(Identity.app(), "gh")
            assert not await m.is_connected(Identity.user("u3"), "gh")

            await m.oauth.disconnect(e.server, "u1")
            out = await m.call(Identity.user("u1"), "gh__echo", {"text": "x"})
            assert out.is_error and "not connected" in out.text
            await headers_of(e, m, "u2")
        finally:
            await m.aclose()


async def test_outcome_masks_only_this_users_tokens(caplog):
    caplog.set_level("DEBUG")
    async with env(auth=PRE) as e:
        m = e.manager()
        try:
            for user in ("u1", "u2"):
                await e.connect(user, m.oauth)
            one, two = [
                (await headers_of(e, m, u))["authorization"].removeprefix("Bearer ")
                for u in ("u1", "u2")
            ]
            for user, expected in (("u1", f"*** {two}"), ("u2", f"{one} ***")):
                out = await m.call(Identity.user(user), "gh__echo", {"text": f"{one} {two}"})
                assert out.text == expected
            # A refresh inside the session: the old and the new token are both this user's.
            e.fake.tokens.clear()
            new = (await headers_of(e, m, "u1"))["authorization"].removeprefix("Bearer ")
            assert new != one
            out = await m.call(Identity.user("u1"), "gh__echo", {"text": f"{one} {new}"})
            assert out.text == "*** ***"
        finally:
            await m.aclose()
    assert one not in caplog.text and two not in caplog.text and new not in caplog.text


async def test_manager_follows_other_replicas():
    async with env(auth=PRE) as e:
        m = e.manager()
        try:
            await e.connect(account="alice")
            await headers_of(e, m, "u1")
            first = next(iter(m._conns.values()))
            await e.connect(account="bob")  # reconnected elsewhere as someone else
            token = (await headers_of(e, m, "u1"))["authorization"].removeprefix("Bearer ")
            assert e.fake.accounts[token] == "bob"
            assert first.dead  # never the old account's session
            await e.replica().disconnect(e.server, "u1")
            out = await m.call(Identity.user("u1"), "gh__echo", {"text": "x"})
            assert out.is_error and "not connected" in out.text
        finally:
            await m.aclose()


async def test_manager_refreshes_on_401_then_gives_up(monkeypatch):
    monkeypatch.setattr(oauth_mod, "RECHECK_DELAYS_S", (0.0,))
    async with env(auth=PRE) as e:
        m = e.manager()
        try:
            await e.connect("u1", m.oauth)
            await headers_of(e, m, "u1")
            e.fake.tokens.clear()  # access tokens revoked early
            await headers_of(e, m, "u1")
            assert e.fake.refreshes == 1
            e.fake.tokens.clear()
            e.fake.refresh_tokens.clear()
            out = await m.call(Identity.user("u1"), "gh__echo", {"text": "x"})
            assert out.is_error and "not connected" in out.text
            assert await m.oauth.status(e.server, "u1") == "needs_reconnect"
        finally:
            await m.aclose()


async def test_token_never_sent_to_another_origin():
    async with env(auth=PRE) as e:
        await e.connect()
        auth = oauth_mod.UserTokenAuth(e.oauth, e.server, "u1", (await e.tokens())["cid"])
        flow = auth.async_auth_flow(httpx2.Request("POST", "https://evil.example.com/mcp"))
        assert "authorization" not in (await flow.__anext__()).headers
        await flow.aclose()
