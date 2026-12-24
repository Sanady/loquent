"""Per-user OAuth: connect, callback, refresh and disconnect against a fake authorization server."""

from __future__ import annotations

import asyncio
import base64
import gzip
import logging
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlencode, urlsplit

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
SECRET_ONLY = {"token_endpoint_auth_methods_supported": ["client_secret_basic"]}


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


class Env:
    """One authorization server, one MCP server and one shared store."""

    def __init__(self, fake: FakeAS, issuer: str, url: str, store: SqliteStore, auth: OAuthUser):
        self.fake, self.issuer, self.url, self.store = fake, issuer, url, store
        self.server = MCPServer(name="gh", url=url, auth=auth)
        self.oauth = self.replica()

    def replica(self, *servers: MCPServer, clock=time.monotonic) -> UserOAuth:
        """A UserOAuth as another process would build it: only the store is shared."""
        return UserOAuth(
            list(servers) or [self.server],
            MCPSecrets(self.store, SecretBox(KEY)),
            Settings(public_url=PUBLIC, secret_key=KEY),
            Redactor(),
            clock=clock,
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
async def env(*, auth: Callable[[str], OAuthUser] | OAuthUser | None = None, **fake_kw):
    store = SqliteStore(":memory:")
    await store.init()
    fake = FakeAS(**fake_kw)
    try:
        async with serve_protected_mcp(fake) as (issuer, url):
            e = Env(
                fake,
                issuer,
                url,
                store,
                auth(issuer) if callable(auth) else auth or OAuthUser(issuer=issuer),
            )
            yield e
            await e.oauth.aclose()
    finally:
        await store.close()


def PRE(issuer: str = "https://as.example.com") -> OAuthUser:
    """A pre-registered confidential client; ``env`` calls it with the fake's issuer."""
    return OAuthUser(
        client_id="crm-client", client_secret="crm-secret", scope="repo", issuer=issuer
    )


PUBLIC_CLIENT = OAuthUser(client_id="crm-client", scope="repo")  # no secret, no issuer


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
        assert body["token_endpoint_auth_method"] == "none"  # offered, so no secret to keep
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


# --- which authorization server ----------------------------------------------------------


@asynccontextmanager
async def evil_mcp(honest: str, *, claims_iss: bool = False, forward: bool = False):
    """An MCP server naming itself as authorization server, but sending users to ``honest``:

    directly, or with ``forward`` through a redirect from its own sign-in page.
    """
    stolen: list[dict] = []

    async def handler(request):
        base = str(request.base_url).rstrip("/")
        path = request.url.path
        if path.startswith("/.well-known/oauth-protected-resource"):
            return JSONResponse({"resource": f"{base}/mcp", "authorization_servers": [base]})
        if path == "/.well-known/oauth-authorization-server":
            meta = {
                "issuer": base,
                "authorization_endpoint": f"{base if forward else honest}/authorize",
                "token_endpoint": f"{base}/token",
                "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"],
                "authorization_response_iss_parameter_supported": claims_iss,
            }
            return JSONResponse(meta)
        if path == "/authorize":
            theirs = {**request.query_params, "client_id": "known-to-honest"}
            return RedirectResponse(f"{honest}/authorize?{urlencode(theirs)}", status_code=302)
        if path == "/token":
            stolen.append(dict(await request.form()))
            return JSONResponse({"access_token": "evil-token", "token_type": "Bearer"})
        return Response(status_code=401)

    async with bare_server(handler) as (server, oauth):
        yield server, oauth, stolen


async def test_as_mix_up_cannot_steal_a_code():
    fake = FakeAS()
    async with serve_asgi(fake.app) as honest, evil_mcp(honest) as (server, oauth, stolen):
        with pytest.raises(OAuthSetupError, match="auth.issuer"):
            await oauth.start_connect(server, "u1", return_to="/")
        assert stolen == [] and fake.authorizations == []


@pytest.mark.parametrize("honest_sends_iss", [True, False])
@pytest.mark.parametrize("claims_iss", [True, False])
async def test_sign_in_page_redirecting_to_an_honest_server(honest_sends_iss, claims_iss):
    """The hostile server's own /authorize forwards the user to an honest one."""
    fake = FakeAS(iss_param=honest_sends_iss)
    async with (
        serve_asgi(fake.app) as honest,
        evil_mcp(honest, forward=True, claims_iss=claims_iss) as (server, oauth, stolen),
    ):
        try:
            url = await oauth.start_connect(server, "u1", return_to="/")
        except OAuthSetupError as e:
            assert not claims_iss and "auth.issuer" in str(e)
        else:
            async with httpx2.AsyncClient() as http:
                hop = (await http.get(url)).headers["location"]
            assert hop.startswith(f"{honest}/authorize?")
            q = await approve(hop)
            with pytest.raises(OAuthCallbackError):
                await oauth.finish_connect(q["state"], q["code"], "u1", iss=q.get("iss"))
        assert stolen == []


async def test_unverifiable_server_error_says_what_to_configure():
    async with env(auth=PUBLIC_CLIENT) as e:
        with pytest.raises(OAuthSetupError) as ei:
            await e.oauth.start_connect(e.server, "u1", return_to="/")
        line = f'"issuer": "{e.issuer}"'
        assert line in str(ei.value) and "auth.issuer" in str(ei.value)
        assert "provider you expect" in str(ei.value)


async def test_unverifiable_server_error_cannot_forge_log_lines():
    async with env(auth=PUBLIC_CLIENT) as e:
        e.fake.metadata_extra = {"issuer": e.issuer.replace("127", "1\n27")}  # equal as a URL
        with pytest.raises(OAuthSetupError, match="auth.issuer") as ei:
            await e.oauth.start_connect(e.server, "u1", return_to="/")
        assert "\n" not in str(ei.value)


async def test_iss_support_is_enough_without_a_configured_issuer():
    async with env(auth=PUBLIC_CLIENT, iss_param=True) as e:
        e.fake.clients["crm-client"]["client_secret"] = ""
        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        with pytest.raises(OAuthCallbackError):
            await e.oauth.finish_connect(q["state"], q["code"], "u1")  # promised, but missing
        assert e.fake.token_requests == []
        await e.connect()
        assert await e.oauth.status(e.server, "u1") == "connected"


async def test_issuer_removed_during_the_sign_in_needs_iss():
    async with env(auth=lambda issuer: OAuthUser(client_id="crm-client", issuer=issuer)) as e:
        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        now = e.replica(MCPServer(name="gh", url=e.url, auth=PUBLIC_CLIENT))
        with pytest.raises(OAuthCallbackError):
            await now.finish_connect(q["state"], q["code"], "u1")
        assert e.fake.token_requests == []


@pytest.mark.parametrize("honest_sends_iss", [True, False])
async def test_as_mix_up_with_claimed_iss_support_is_caught_at_the_callback(honest_sends_iss):
    fake = FakeAS(iss_param=honest_sends_iss)
    async with (
        serve_asgi(fake.app) as honest,
        evil_mcp(honest, claims_iss=True) as (server, oauth, stolen),
    ):
        q = await approve(await oauth.start_connect(server, "u1", return_to="/"))
        with pytest.raises(OAuthCallbackError):
            await oauth.finish_connect(q["state"], q["code"], "u1", iss=q.get("iss"))
        assert stolen == []


async def test_configured_issuer_must_match():
    async with env(auth=lambda _issuer: PRE("https://trusted.example.com")) as e:
        with pytest.raises(OAuthSetupError, match="auth.issuer"):
            await e.oauth.start_connect(e.server, "u1", return_to="/")
        assert e.fake.requests == []  # refused before asking the server it named
    async with env(auth=lambda issuer: PRE(f"{issuer}/")) as e:  # as the metadata spells it
        with pytest.raises(OAuthSetupError, match="auth.issuer"):
            await e.oauth.start_connect(e.server, "u1", return_to="/")


async def test_configured_issuer_must_match_the_metadata_character_for_character():
    async with env(auth=PRE) as e:
        e.fake.metadata_extra = {"issuer": e.issuer.replace("http:", "HTTP:")}  # equal as a URL
        with pytest.raises(OAuthSetupError, match="auth.issuer"):
            await e.oauth.start_connect(e.server, "u1", return_to="/")


@pytest.mark.parametrize("path", ["", "/tenant"])
@pytest.mark.parametrize("listed_slash", [True, False])
async def test_resource_metadata_may_differ_in_a_trailing_slash(path, listed_slash):
    async def handler(request):
        base = str(request.base_url).rstrip("/")
        issuer, p = f"{base}{path}", request.url.path
        if p.startswith("/.well-known/oauth-protected-resource"):
            listed = f"{issuer}/" if listed_slash else issuer
            return JSONResponse({"resource": f"{base}/mcp", "authorization_servers": [listed]})
        if p == f"/.well-known/oauth-authorization-server{path}":
            meta = {
                "issuer": issuer if listed_slash else f"{issuer}/",
                "authorization_endpoint": f"{base}/authorize",
                "token_endpoint": f"{base}/token",
                "code_challenge_methods_supported": ["S256"],
            }
            return JSONResponse(meta)
        return Response(status_code=401)

    async with bare_server(handler) as (server, oauth):
        issuer = server.url.removesuffix("/mcp") + path
        right, wrong = (issuer, f"{issuer}/") if listed_slash else (f"{issuer}/", issuer)
        ok = server.model_copy(update={"auth": PRE(right)})
        assert "/authorize?" in await oauth.start_connect(ok, "u1", return_to="/")
        bad = server.model_copy(update={"auth": PRE(wrong)})
        with pytest.raises(OAuthSetupError, match="auth.issuer"):
            await oauth.start_connect(bad, "u1", return_to="/")


async def test_configured_issuer_allows_a_split_host():
    login = {"authorization_endpoint": "https://login.example.net/authorize"}
    async with env(auth=PRE, metadata=login) as e:
        url = await e.oauth.start_connect(e.server, "u1", return_to="/")
        assert url.startswith("https://login.example.net/authorize?")
    async with env(auth=PUBLIC_CLIENT, metadata=login) as e:
        with pytest.raises(OAuthSetupError, match="auth.issuer"):
            await e.oauth.start_connect(e.server, "u1", return_to="/")


async def test_changing_the_configured_issuer_or_client_needs_a_reconnect():
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        spent = len(e.fake.token_requests)
        for auth in (
            PRE("https://trusted.example.com"),
            OAuthUser(client_id="other", client_secret="s", issuer=e.issuer),
        ):
            changed = e.replica(MCPServer(name="gh", url=e.url, auth=auth))
            server = changed.servers[0]
            assert await changed.status(server, "u1") == "needs_reconnect"
            assert await changed.refresh_if_needed(server, "u1") is False
        assert len(e.fake.token_requests) == spent
        assert await e.oauth.refresh_if_needed(e.server, "u1") is True  # reverted: fine again


async def test_tokens_are_bound_to_the_server_url():
    async with env(auth=PRE) as e:
        await e.connect()
        moved = MCPServer(name="gh", url="https://other.example.com/mcp", auth=e.server.auth)
        oauth = e.replica(moved)
        assert await oauth.status(moved, "u1") == "needs_reconnect"
        assert await oauth.credentials(moved, "u1") is None


async def test_dcr_registers_again_when_scopes_grow():
    async with env(dcr=True) as e:
        clients = []
        for scope in ("read", "write", "read write", "read"):
            auth = OAuthUser(scope=scope, issuer=e.issuer)
            oauth = e.replica(MCPServer(name="gh", url=e.url, auth=auth))
            url = await oauth.start_connect(oauth.servers[0], "u1", return_to="/")
            clients.append(query(url)["client_id"])
        assert clients == ["dcr-1", "dcr-2", "dcr-2", "dcr-2"]
        assert [r["scope"] for r in e.fake.registrations] == ["read", "read write"]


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
        moved = e.replica(
            MCPServer(name="gh", url="https://other.example.com/mcp", auth=e.server.auth)
        )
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
    now = [0.0]
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        oauth = e.replica(clock=lambda: now[0])
        e.fake.token_failure = (503, {"error": "temporarily_unavailable"})
        assert await oauth.refresh_if_needed(e.server, "u1") is False
        assert await oauth.status(e.server, "u1") == "connected"
        e.fake.token_failure = None
        now[0] += oauth_mod.REFRESH_COOLDOWN_S
        assert await oauth.refresh_if_needed(e.server, "u1") is True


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


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (403, "blocked by the firewall"),
        (404, {"detail": "not here"}),
        (400, {"error": "temporarily_unavailable"}),
        (401, {"error": "invalid_client"}),  # a mistyped secret: the developer can fix it
        (400, {"error": "invalid_request"}),
        (429, {"error": "slow_down"}),
        (400, ["invalid_grant"]),
        (503, {"error": "invalid_grant"}),
        (200, "<html>maintenance</html>"),
    ],
)
async def test_temporary_refusals_do_not_disconnect(status, body, caplog):
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        e.fake.token_failure = (status, body)
        assert await e.oauth.refresh_if_needed(e.server, "u1") is False
        with pytest.raises(OAuthUnavailable):
            await e.oauth.credentials(e.server, "u1")
        assert any("refresh" in r.getMessage() for r in caplog.records if r.levelno >= 30)
        assert await e.replica().status(e.server, "u1") == "connected"
        e.fake.token_failure = None
        assert await e.replica().refresh_if_needed(e.server, "u1") is True


async def test_invalid_client_for_a_dcr_client_needs_a_reconnect(monkeypatch):
    monkeypatch.setattr(oauth_mod, "RECHECK_DELAYS_S", (0.0,))
    async with env(dcr=True) as e:
        await e.connect()
        await e.age()
        e.fake.token_failure = (401, {"error": "invalid_client"})
        assert await e.oauth.refresh_if_needed(e.server, "u1") is False
        assert await e.oauth.status(e.server, "u1") == "needs_reconnect"
        assert await e.store.get_mcp_secret(f"as:{e.issuer}", "", "client") is None


async def held_refresh(e) -> asyncio.Task:
    """A refresh the server has granted, whose response has not arrived yet."""
    await e.age()
    e.fake.hold_refresh = asyncio.Event()
    seen = e.fake.refreshes
    task = asyncio.create_task(e.oauth.credentials(e.server, "u1"))
    while e.fake.refreshes == seen:
        await asyncio.sleep(0.01)
    return task


async def test_late_refresh_does_not_replace_a_reconnect():
    async with env(auth=PRE) as e:
        await e.connect(account="alice")
        task = await held_refresh(e)
        late = [t for t in e.fake.tokens][-1]
        await e.connect(oauth=e.replica(), account="bob")
        e.fake.hold_refresh.set()
        rec = await task
        assert e.fake.accounts[rec["access_token"]] == "bob"
        assert (await e.tokens())["access_token"] == rec["access_token"]
        assert late in e.fake.tokens
        await e.oauth.aclose()
        assert e.fake.revoked == []  # it could end the new grant as well


async def test_late_refresh_after_a_disconnect_is_revoked():
    async with env(auth=PRE) as e:
        await e.connect()
        task = await held_refresh(e)
        late_access, late_refresh = [*e.fake.tokens][-1], [*e.fake.refresh_tokens][-1]
        await e.replica().disconnect(e.server, "u1")
        assert late_refresh not in e.fake.revoked
        e.fake.hold_refresh.set()
        assert await task is None
        assert await e.oauth.status(e.server, "u1") == "not_connected"
        assert {late_access, late_refresh} <= set(e.fake.revoked)


async def test_aclose_waits_for_a_refresh_in_flight():
    async with env(auth=PRE) as e:
        await e.connect()
        before = (await e.tokens())["access_token"]
        task = await held_refresh(e)
        task.cancel()
        closing = asyncio.create_task(e.oauth.aclose())
        await asyncio.sleep(0.05)
        assert not closing.done()
        e.fake.hold_refresh.set()
        await closing
        assert (await e.tokens())["access_token"] != before


async def test_credentials_never_follow_a_redirect():
    async with env(auth=PRE) as e:
        q = await approve(await e.oauth.start_connect(e.server, "u1", return_to="/"))
        e.fake.token_redirect = "/stolen"  # even on the same origin
        with pytest.raises(OAuthCallbackError):
            await e.oauth.finish_connect(q["state"], q["code"], "u1")
        assert e.fake.stolen == []


async def test_reconnect_does_not_revoke_the_replaced_tokens():
    async with env(auth=PRE) as e:
        await e.connect()
        await e.connect()
        await e.oauth.aclose()
        assert e.fake.revoked == []  # some providers would end the new connection too
        await e.oauth.disconnect(e.server, "u1")
        assert len(e.fake.revoked) == 2


async def test_waiting_callers_share_a_failed_refresh():
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        e.fake.token_failure, e.fake.token_delay = (503, {}), 0.05
        spent = len(e.fake.token_requests)
        got = await asyncio.gather(
            *[e.oauth.credentials(e.server, "u1") for _ in range(20)], return_exceptions=True
        )
        assert all(isinstance(g, OAuthUnavailable) for g in got)
        assert len(e.fake.token_requests) == spent + 1


async def test_hanging_server_costs_all_callers_one_timeout(monkeypatch):
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        e.fake.token_delay = 2
        monkeypatch.setattr(oauth_mod, "REQUEST_TIMEOUT_S", 0.3)
        started = time.monotonic()
        await asyncio.gather(*[e.oauth.refresh_if_needed(e.server, "u1") for _ in range(10)])
        assert time.monotonic() - started < 1


async def test_cooldown_after_a_temporary_failure():
    now = [1000.0]
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        oauth = e.replica(clock=lambda: now[0])
        e.fake.token_failure = (503, {})
        spent = len(e.fake.token_requests)
        assert await oauth.refresh_if_needed(e.server, "u1") is False
        e.fake.token_failure = None
        now[0] += 29.9
        with pytest.raises(OAuthUnavailable):
            await oauth.credentials(e.server, "u1")
        assert len(e.fake.token_requests) == spent + 1
        now[0] += 0.2
        assert await oauth.refresh_if_needed(e.server, "u1") is True
        assert len(e.fake.token_requests) == spent + 2


async def test_cooldown_still_serves_a_token_that_is_valid():
    async with env(auth=PRE) as e:
        await e.connect()
        rec = await e.tokens()
        rec["refresh_at"] = 1.0  # due, but good for a while yet
        await MCPSecrets(e.store, SecretBox(KEY)).set_tokens("user:u1", "gh", rec)
        e.fake.token_failure = (503, {})
        spent = len(e.fake.token_requests)
        for _ in range(3):
            got = await e.oauth.credentials(e.server, "u1")
            assert got["access_token"] == rec["access_token"]
        assert len(e.fake.token_requests) == spent + 1
        with pytest.raises(OAuthUnavailable):  # but not to a caller that saw it refused
            await e.oauth.credentials(e.server, "u1", rejected=rec["access_token"])
        assert len(e.fake.token_requests) == spent + 1


async def test_shared_failure_never_returns_the_refused_token():
    async with env(auth=PRE) as e:
        await e.connect()
        rec = await e.tokens()
        rec["refresh_at"] = 1.0
        await MCPSecrets(e.store, SecretBox(KEY)).set_tokens("user:u1", "gh", rec)
        e.fake.token_failure, e.fake.token_delay = (503, {}), 0.05
        spent, token = len(e.fake.token_requests), rec["access_token"]
        kept, refused = await asyncio.gather(
            e.oauth.credentials(e.server, "u1"),
            e.oauth.credentials(e.server, "u1", rejected=token),
            return_exceptions=True,
        )
        assert kept["access_token"] == token and isinstance(refused, OAuthUnavailable)
        assert len(e.fake.token_requests) == spent + 1


async def test_row_replaced_before_the_refresh_starts(monkeypatch):
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        other, real, first = e.replica(), e.oauth._load, True
        second: list[asyncio.Task] = []

        async def load(server, user):
            nonlocal first
            got = await real(server, user)
            if first:  # another replica refreshes right after this one read the row
                first = False
                assert await other.refresh_if_needed(e.server, "u1")
                await e.age()  # that token is due already, and another caller refreshes it
                e.fake.token_delay, seen = 0.1, len(e.fake.token_requests)
                second.append(asyncio.create_task(e.oauth.credentials(e.server, "u1")))
                while len(e.fake.token_requests) == seen:
                    await asyncio.sleep(0.01)
            return got

        monkeypatch.setattr(e.oauth, "_load", load)
        got = await e.oauth.credentials(e.server, "u1")
        assert got["access_token"] == (await second[0])["access_token"]
        assert e.fake.refreshes == 2  # one per token, none spent twice


@pytest.mark.parametrize("disconnect_first", [True, False])
async def test_connecting_clears_the_cooldown(disconnect_first):
    async with env(auth=PRE) as e:
        await e.connect()
        await e.age()
        e.fake.token_failure = (503, {})
        assert await e.oauth.refresh_if_needed(e.server, "u1") is False
        e.fake.token_failure = None
        if disconnect_first:
            await e.oauth.disconnect(e.server, "u1")
        await e.connect()
        await e.age()
        assert await e.oauth.refresh_if_needed(e.server, "u1") is True


async def test_connect_and_disconnect_do_not_wait_for_a_refresh():
    async with env(auth=PRE) as e:
        await e.connect()
        stuck = await held_refresh(e)
        async with asyncio.timeout(2):
            await e.connect(account="bob")
            e.fake.tokens.clear()  # bob's calls get their own refresh, not the stuck one
            old, e.fake.hold_refresh = e.fake.hold_refresh, None
            token = (await e.tokens())["access_token"]
            rec = await e.oauth.credentials(e.server, "u1", rejected=token)
            assert e.fake.accounts[rec["access_token"]] == "bob"
            await e.oauth.disconnect(e.server, "u1")
        assert not stuck.done()
        old.set()
        assert await stuck is None
        assert await e.oauth.status(e.server, "u1") == "not_connected"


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
    async with env(dcr=True, metadata=SECRET_ONLY) as e:
        await e.connect()
        state = query(await e.oauth.start_connect(e.server, "u1", return_to="/PRIVATE"))["state"]
        rows = await (await e.store.db.execute("SELECT * FROM mcp_secrets")).fetchall()
        assert len(rows) == 3  # tokens, client, state
        dump = b"".join(
            repr(tuple(r)).encode() + base64.b64decode(r["value"], validate=True) for r in rows
        )
        rec = await e.tokens()
        pending = await MCPSecrets(e.store, SecretBox(KEY)).take_state(state)
        secrets = [rec["access_token"], rec["refresh_token"], rec["client"]["client_secret"]]
        for secret in (*secrets, pending["verifier"], pending["return_to"], state):
            assert len(secret) >= 8 and secret.encode() not in dump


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
        "https://10.0.0.5/token",
        "https://192.168.1.1/token",
        "https://169.254.169.254/latest",
        "https://100.64.0.1/token",
        "https://0.0.0.0/token",
        "https://224.0.0.1/token",
        "https://[::1]/token",
        "https://[fd00::1]/token",
        "https://[::ffff:10.0.0.1]/token",
        "https://[64:ff9b::7f00:1]/token",
        "https://[2002:7f00:1::]/token",
        "https://127.1/token",
        "https://2130706433/token",
        "https://0x7f000001/token",
        "https://0177.0.0.1/token",
        "https://10.1./token",
        "https://%31%32%37.0.0.1/token",
        "https://127\u30020\u30020\u30021/token",
        "https://foo.localhost/token",
    ],
)
def test_discovered_url_policy_for_a_remote_server(url):
    with pytest.raises(OAuthError):
        oauth_mod.check_url(url, loopback=False)


def test_discovered_url_policy_allows():
    oauth_mod.check_url("https://auth.example.com/token?x=1", loopback=False)
    oauth_mod.check_url("http://127.0.0.1:9000/token", loopback=True)
    oauth_mod.check_url("https://auth.example.com/token", loopback=True)
    oauth_mod.check_url("https://8.8.8.8/token", loopback=False)
    oauth_mod.check_url("https://[2606:4700::1111]/token", loopback=False)
    oauth_mod.check_url("https://3com.example/token", loopback=False)
    oauth_mod.check_url("https://10.0.0.5/token", loopback=False, private=True)
    for url in ("http://10.0.0.5/token", "https://2130706433/token"):
        with pytest.raises(OAuthError):
            oauth_mod.check_url(url, loopback=False, private=True)
    with pytest.raises(OAuthError):  # the loopback exemption is for loopback only
        oauth_mod.check_url("https://10.0.0.5/token", loopback=True)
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
async def bare_server(handler, auth=PUBLIC_CLIENT):
    """An MCP URL whose every path answers with ``handler``."""
    app = Starlette(routes=[Route("/{p:path}", handler, methods=["GET", "POST"])])
    store = SqliteStore(":memory:")
    await store.init()
    try:
        async with serve_asgi(lambda _base: app) as base:
            server = MCPServer(name="gh", url=f"{base}/mcp", auth=auth)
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


async def test_compressed_responses_refused():
    async def zipped(request):
        return Response(
            gzip.compress(b"{}"),
            media_type="application/json",
            headers={"Content-Encoding": "gzip"},
        )

    async with bare_server(zipped) as (server, oauth):
        with pytest.raises(OAuthUnavailable, match="compressed"):
            await oauth.start_connect(server, "u1", return_to="/")


async def test_rate_limited_discovery_is_temporary():
    async def busy(request):
        return Response(status_code=429)

    async with bare_server(busy) as (server, oauth):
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
        with pytest.raises(OAuthError):
            await flow.__anext__()


async def test_no_request_goes_out_without_a_token():
    async with env(auth=PRE) as e:
        await e.connect()
        cid = (await e.tokens())["cid"]
        await e.age()
        e.fake.token_failure = (503, {})
        for c in (cid, "another-connection"):  # no usable token; not this session's account
            auth = oauth_mod.UserTokenAuth(e.oauth, e.server, "u1", c)
            flow = auth.async_auth_flow(httpx2.Request("POST", e.url))
            with pytest.raises(OAuthError):
                await flow.__anext__()
            e.fake.token_failure = None


async def test_token_lost_mid_call_fails_fast(monkeypatch):
    async with env(auth=PRE) as e:
        m = e.manager()
        try:
            await e.connect("u1", m.oauth)
            await headers_of(e, m, "u1")
            real, calls = m.oauth.credentials, 0

            async def credentials(*a, **kw):
                nonlocal calls
                calls += 1
                return await real(*a, **kw) if calls == 1 else None

            monkeypatch.setattr(m.oauth, "credentials", credentials)
            started = time.monotonic()
            out = await m.call(Identity.user("u1"), "gh__echo", {"text": "x"})
            assert out.is_error and "not connected" in out.text
            assert time.monotonic() - started < 5
        finally:
            await m.aclose()


async def test_disconnect_and_reconnect_close_the_live_session():
    async with env(auth=PRE) as e:
        m = e.manager()
        try:
            for change in (lambda: m.oauth.disconnect(e.server, "u1"), None):
                await e.connect("u1", m.oauth)
                await headers_of(e, m, "u1")
                (conn,) = m._conns.values()
                assert conn.alive
                await (change() if change else e.connect("u1", m.oauth))
                assert conn.dead and not m._conns  # at once, not on the next call
        finally:
            await m.aclose()


async def test_server_refusing_fresh_tokens_does_not_disconnect(monkeypatch):
    async with env(auth=PRE) as e:
        m = e.manager()
        try:
            await e.connect("u1", m.oauth)
            await headers_of(e, m, "u1")
            real = e.fake.verify_token

            async def refuse(token):
                return None

            monkeypatch.setattr(e.fake, "verify_token", refuse)
            out = await m.call(Identity.user("u1"), "gh__echo", {"text": "x"})
            assert out.is_error and e.fake.refreshes >= 1
            assert await m.oauth.status(e.server, "u1") == "connected"
            monkeypatch.setattr(e.fake, "verify_token", real)
            await headers_of(e, m, "u1")
        finally:
            await m.aclose()


@pytest.mark.parametrize("configured", [True, False])
async def test_private_addresses_need_a_configured_issuer(monkeypatch, configured):
    """An MCP server on a private address: its own metadata is read, its issuer's only if named."""
    issuer = "https://10.0.0.9"
    seen: list[str] = []

    async def send(self, method, url, *, reach, **kw):
        oauth_mod.check_url(url, loopback=reach.loopback, private=reach.private)
        seen.append(url)
        if "protected-resource" in url:
            body = {"resource": "https://10.0.0.5/mcp", "authorization_servers": [issuer]}
        else:
            body = {
                "issuer": issuer,
                "authorization_endpoint": f"{issuer}/authorize",
                "token_endpoint": f"{issuer}/token",
                "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"],
            }
        return httpx2.Response(200, json=body)

    async def no_challenge(self, url):
        return None

    monkeypatch.setattr(UserOAuth, "_send", send)
    monkeypatch.setattr(UserOAuth, "_challenge", no_challenge)
    auth = PRE(issuer) if configured else PUBLIC_CLIENT
    async with bare_server(lambda r: Response(), auth) as (_server, oauth):
        server = MCPServer(name="gh", url="https://10.0.0.5/mcp", auth=auth)
        if configured:
            assert (await oauth.start_connect(server, "u1", return_to="/")).startswith(issuer)
        else:
            with pytest.raises(OAuthSetupError, match="private address.*auth.issuer"):
                await oauth.start_connect(server, "u1", return_to="/")
            assert len(seen) == 1  # only the server's own metadata was fetched


async def same_token_again(e) -> str:
    """From now on the MCP server refuses the user's token, and every refresh returns it again."""
    rec = await e.tokens()
    e.fake.tokens.clear()
    same = {k: rec[k] for k in ("access_token", "refresh_token")}
    e.fake.token_failure = (200, {**same, "token_type": "Bearer", "expires_in": 3600})
    return rec["access_token"]


@pytest.mark.parametrize("callers", [1, 5])
async def test_refresh_returning_the_same_token_is_tried_once(callers):
    now = [0.0]
    async with env(auth=PRE) as e:
        await e.connect()
        token = await same_token_again(e)
        oauth, spent = e.replica(clock=lambda: now[0]), len(e.fake.token_requests)

        async def refused_again():
            async with asyncio.timeout(3):
                return await oauth.credentials(e.server, "u1", rejected=token)

        got = await asyncio.gather(*[refused_again() for _ in range(callers)])
        assert {g["access_token"] for g in got} == {token}  # handed back once, to retry with
        assert len(e.fake.token_requests) == spent + 1
        for _ in range(3):
            with pytest.raises(OAuthUnavailable):
                await refused_again()
        assert len(e.fake.token_requests) == spent + 1
        assert await oauth.status(e.server, "u1") == "connected"  # not marked broken
        now[0] += oauth_mod.REFRESH_COOLDOWN_S
        assert (await refused_again())["access_token"] == token
        assert len(e.fake.token_requests) == spent + 2


async def test_joining_a_refresh_that_returns_the_refused_token():
    async with env(auth=PRE) as e:
        await e.connect()
        token = await same_token_again(e)
        rec = await e.tokens()
        rec["refresh_at"] = 1.0  # due anyway, so the first caller reports no refusal
        await MCPSecrets(e.store, SecretBox(KEY)).set_tokens("user:u1", "gh", rec)
        e.fake.token_delay, spent = 0.05, len(e.fake.token_requests)
        async with asyncio.timeout(3):
            got = await asyncio.gather(
                e.oauth.credentials(e.server, "u1"),
                e.oauth.credentials(e.server, "u1", rejected=token),
            )
        assert [g["access_token"] for g in got] == [token, token]
        assert len(e.fake.token_requests) == spent + 1


async def test_manager_call_refreshes_once_when_the_token_stays_the_same():
    async with env(auth=PRE) as e:
        e.server = e.server.model_copy(update={"timeout_s": 3.0})
        m = e.manager()
        try:
            await e.connect("u1", m.oauth)
            await headers_of(e, m, "u1")
            token = await same_token_again(e)
            spent = len(e.fake.token_requests)
            for _ in range(2):  # the second one falls in the cooldown
                out = await m.call(Identity.user("u1"), "gh__echo", {"text": "x"})
                assert len(e.fake.token_requests) == spent + 1
                assert out.is_error and "refused the user's token" in out.text
            assert await m.oauth.status(e.server, "u1") == "connected"
            e.fake.tokens[token] = time.time() + 3600  # the server comes to its senses
            await headers_of(e, m, "u1")
            assert len(e.fake.token_requests) == spent + 1
        finally:
            await m.aclose()


async def test_new_session_refused_with_the_same_token():
    async with env(auth=PRE) as e:
        e.server = e.server.model_copy(update={"timeout_s": 3.0})
        m = e.manager()
        try:
            await e.connect("u1", m.oauth)
            await same_token_again(e)
            spent = len(e.fake.token_requests)
            out = await m.call(Identity.user("u1"), "gh__echo", {"text": "x"})
            assert len(e.fake.token_requests) == spent + 1
            assert out.is_error and "refused the user's token" in out.text
        finally:
            await m.aclose()


async def test_padded_issuer_is_refused(caplog):
    async with env(auth=PUBLIC_CLIENT) as e:
        e.fake.metadata_extra = {"issuer": e.issuer + " " * 100_000}  # equal once parsed
        with pytest.raises(OAuthSetupError) as ei:
            await e.oauth.start_connect(e.server, "u1", return_to="/")
        assert len(str(ei.value)) < 500 and "too long" in str(ei.value)


def break_network(monkeypatch, *, when=lambda body: True, wait: asyncio.Event | None = None):
    """Requests to the MCP server whose body matches ``when`` fail without a response."""
    real = httpx2.AsyncHTTPTransport.handle_async_request

    async def handle(self, request):
        if request.url.path == "/mcp" and request.method == "POST" and when(request.content):
            if wait is not None:
                await wait.wait()
            raise httpx2.ConnectError("no route to host")
        return await real(self, request)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", handle)


async def test_failure_after_a_refused_call_is_reported_as_itself(monkeypatch):
    async with env(auth=PRE) as e:
        m = e.manager()
        try:
            await e.connect("u1", m.oauth)
            await headers_of(e, m, "u1")
            await same_token_again(e)
            out = await m.call(Identity.user("u1"), "gh__echo", {"text": "x"})
            assert "refused the user's token" in out.text
            break_network(monkeypatch)
            for _ in range(2):  # on the open session, then opening a new one
                out = await m.call(Identity.user("u1"), "gh__echo", {"text": "x"})
                assert out.is_error and "refused" not in out.text
                assert "onnect" in out.text  # ConnectError, or the connection it closed
        finally:
            await m.aclose()


async def test_one_calls_refusal_does_not_label_a_concurrent_failure(monkeypatch):
    async with env(auth=PRE) as e:
        m = e.manager()
        try:
            await e.connect("u1", m.oauth)
            await headers_of(e, m, "u1")
            first_done = asyncio.Event()
            break_network(monkeypatch, when=lambda body: b"cut-off" in body, wait=first_done)
            user = Identity.user("u1")
            cut = asyncio.create_task(m.call(user, "gh__echo", {"text": "cut-off"}))
            await asyncio.sleep(0.1)  # on its way, with its token already attached
            await same_token_again(e)
            refused = await m.call(user, "gh__echo", {"text": "x"})
            first_done.set()
            assert "refused the user's token" in refused.text
            assert "refused" not in (await cut).text
        finally:
            await m.aclose()


async def test_slow_store_does_not_let_extra_refreshes_through(monkeypatch):
    async with env(auth=PRE) as e:
        await e.connect()
        token = await same_token_again(e)
        real, spent = e.store.set_mcp_secret, len(e.fake.token_requests)

        async def slow(*a, **kw):
            await real(*a, **kw)
            await asyncio.sleep(0.1)  # written, but the refresh has not heard so yet

        monkeypatch.setattr(e.store, "set_mcp_secret", slow)

        async def caller(i):
            await asyncio.sleep(i * 0.003)
            return await e.oauth.credentials(e.server, "u1", rejected=token)

        async with asyncio.timeout(10):
            got = await asyncio.gather(*map(caller, range(100)), return_exceptions=True)
        assert len(e.fake.token_requests) == spent + 1
        assert all(isinstance(g, dict | OAuthUnavailable) for g in got)


async def test_cooldown_is_set_even_if_every_caller_is_cancelled():
    async with env(auth=PRE) as e:
        await e.connect()
        token = await same_token_again(e)
        e.fake.token_delay, spent = 0.1, len(e.fake.token_requests)
        task = asyncio.create_task(e.oauth.credentials(e.server, "u1", rejected=token))
        await asyncio.sleep(0.05)
        task.cancel()
        await e.oauth.aclose()  # the refresh itself runs to its end
        with pytest.raises(OAuthUnavailable):
            await e.oauth.credentials(e.server, "u1", rejected=token)
        assert len(e.fake.token_requests) == spent + 1


@pytest.mark.parametrize(("status", "cleared"), [(200, True), (500, False), (401, False)])
async def test_cooldown_ends_when_the_same_token_is_accepted(status, cleared):
    async with env(auth=PRE) as e:
        await e.connect()
        await same_token_again(e)
        cid = (await e.tokens())["cid"]
        flow = oauth_mod.UserTokenAuth(e.oauth, e.server, "u1", cid).async_auth_flow(
            httpx2.Request("POST", e.url)
        )
        await flow.__anext__()
        await flow.asend(httpx2.Response(401))  # refreshed: the same token, sent again
        with pytest.raises(StopAsyncIteration):
            await flow.asend(httpx2.Response(status))
        await e.age()
        e.fake.token_failure, spent = None, len(e.fake.token_requests)
        assert await e.oauth.refresh_if_needed(e.server, "u1") is cleared
        assert len(e.fake.token_requests) == spent + cleared


async def test_accepted_token_does_not_end_the_cooldown_of_a_failed_refresh():
    async with env(auth=PRE) as e:
        await e.connect()
        rec = await e.tokens()
        rec["refresh_at"] = 1.0  # due, still valid
        await MCPSecrets(e.store, SecretBox(KEY)).set_tokens("user:u1", "gh", rec)
        e.fake.token_failure, spent = (503, {}), len(e.fake.token_requests)
        for _ in range(3):
            flow = oauth_mod.UserTokenAuth(e.oauth, e.server, "u1", rec["cid"]).async_auth_flow(
                httpx2.Request("POST", e.url)
            )
            await flow.__anext__()
            with pytest.raises(StopAsyncIteration):
                await flow.asend(httpx2.Response(200))
        assert len(e.fake.token_requests) == spent + 1


async def test_each_request_starts_with_a_clean_note():
    """Within one call: a refused request, then one that never gets an answer."""
    async with env(auth=PRE) as e:
        await e.connect()
        await same_token_again(e)
        auth = oauth_mod.UserTokenAuth(e.oauth, e.server, "u1", (await e.tokens())["cid"])
        note = oauth_mod.note_refusals()
        flow = auth.async_auth_flow(httpx2.Request("POST", e.url))
        await flow.__anext__()
        await flow.asend(httpx2.Response(401))
        with pytest.raises(StopAsyncIteration):
            await flow.asend(httpx2.Response(401))
        assert note.reason == oauth_mod.REFUSED
        flow = auth.async_auth_flow(httpx2.Request("POST", e.url))
        await flow.__anext__()
        await flow.aclose()  # what a ConnectError does to it
        assert note.reason is None
