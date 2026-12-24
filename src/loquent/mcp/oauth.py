"""Per-user OAuth for HTTP MCP servers: connect, callback, refresh and disconnect.

Imported only once MCP servers are configured (it uses the SDK's discovery helpers).

- **The flow spans processes.** ``start_connect`` puts everything the callback needs into one
  encrypted, single-use ``state`` record; ``finish_connect`` works from that record alone, so
  it can run on any replica. The SDK's own ``OAuthClientProvider`` keeps this in memory, so
  only its discovery and parsing helpers are used here.
- **Tokens** live in the store, encrypted, one row per (user, server). A row carries the
  client, endpoints and server URL it belongs to: a refresh never uses another client's
  credentials, and a token is never sent to a server whose configured URL has changed.
- **Broken connections** are marked in a row of their own naming the token generation (``gen``)
  that failed, so a late mark never hits newer tokens. Status is derived from stored rows.
  Only the token endpoint's ``invalid_grant`` (or ``invalid_client`` for a registration it
  dropped) breaks a connection; any other refusal is temporary and tried again later.
- **Discovered URLs are untrusted** (the MCP server supplies them): see ``check_url`` and
  ``UserOAuth._send`` for the scheme, host, size, time and redirect limits.
- **The authorization server must be verifiable.** A hostile MCP server can name an
  authorization server whose sign-in page passes the user on to an honest one, and collect the
  code at its own token endpoint. Nothing in its metadata shows this. So either the server
  supports ``iss`` (RFC 9207), and the callback must carry the right one, or the developer
  names the server to trust in ``auth.issuer``. Otherwise nobody can connect.
- **A known race.** The lock around storing and deleting tokens is per process. If replica A
  disconnects in the moment between replica B's last look at the row and its write of
  refreshed tokens, B's write brings the row back, and the user has to disconnect again.
  Those tokens belong to the same user and server, so nobody else gains access.
- **Error messages are Loquent's own.** Nothing from a token, registration or authorization
  response is put in an exception or a log line, except a standard OAuth error code. One setup
  error names the discovered issuer, JSON-escaped, so that the developer can check it.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import ipaddress
import json
import logging
import re
import secrets as pysecrets
import time
import weakref
from collections.abc import AsyncGenerator, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

import httpx2
from mcp.client.auth import OAuthFlowError, OAuthRegistrationError, OAuthTokenError, PKCEParameters
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_resource_metadata_from_www_auth,
    extract_scope_from_www_auth,
    get_client_metadata_scopes,
    handle_auth_metadata_response,
    handle_protected_resource_response,
    handle_registration_response,
    handle_token_response_scopes,
    is_valid_client_metadata_url,
    issuers_match,
    should_use_client_metadata_url,
    validate_metadata_issuer,
)
from mcp.shared.auth import OAuthMetadata, OAuthToken, ProtectedResourceMetadata
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url

from loquent.mcp.config import MCPServer, OAuthUser, client_document_url, oauth_redirect_uri
from loquent.mcp.redact import Redactor, install_access_filter
from loquent.mcp.secrets import MCPSecrets
from loquent.settings import Settings, is_loopback_url

log = logging.getLogger("loquent.mcp")

STATE_TTL_S = 600
MAX_STATE_LEN = 256
MAX_URL_LEN = 2048
MAX_BODY_BYTES = 256 * 1024
MAX_REDIRECTS = 3
REQUEST_TIMEOUT_S = 15.0
CONNECT_TIMEOUT_S = 45.0
REVOKE_TIMEOUT_S = 5.0
CLOSE_TIMEOUT_S = 10.0
REFRESH_SKEW_S = 60.0
REFRESH_COOLDOWN_S = 30.0  # after a temporary failure
REFUSED = "the MCP server refused the user's token"
# After a refused refresh: how long to wait for another replica to store what it got.
RECHECK_DELAYS_S = (0.0, 0.25, 0.75, 1.5)

GRANT_TYPES = ["authorization_code", "refresh_token"]
Status = Literal["connected", "needs_reconnect", "not_connected"]
Record = dict[str, Any]
# RFC 6749 §5.2 codes. Only these are ever repeated in a log line.
_TOKEN_ERRORS = frozenset(
    ("invalid_request", "invalid_client", "invalid_grant", "unauthorized_client",
     "unsupported_grant_type", "invalid_scope", "temporarily_unavailable")
)  # fmt: skip


class OAuthError(Exception):
    """Base class. Messages are safe to log; see the module docstring."""


class OAuthSetupError(OAuthError):
    """The server or authorization server cannot be used as configured (the developer's to fix)."""


class OAuthUnavailable(OAuthError):
    """A request failed in a way that may pass: timeout, connection error, 5xx."""


class _Refused(OAuthError):
    """The token endpoint said the grant (or our registration) is no good any more."""


class _Stale(Exception):
    """The tokens a refresh was started for have been replaced."""


class OAuthCallbackError(OAuthError):
    """The callback did not connect. ``server`` is None when the state was not this user's."""

    def __init__(self, message: str, server: str | None = None, return_to: str = "/") -> None:
        super().__init__(message)
        self.server = server
        self.return_to = return_to


@dataclass(frozen=True)
class Finished:
    server: str
    return_to: str


# --- untrusted URLs -----------------------------------------------------------------------


_HOST = re.compile(r"[A-Za-z0-9._-]+|[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*")


class _PrivateAddress(OAuthSetupError):
    """A URL is on a private address, which only a configured issuer allows."""


def _add_issuer(why: str, issuer: str, described: str | None) -> OAuthSetupError:
    """``why``, and the line that settles it, or what to enter if the line would be masked."""
    if described:
        return OAuthSetupError(
            f"{why}. Its address holds a masked value and can't be shown here. If it is the "
            f'provider you expect, set "issuer" in the server\'s auth to {described}. Write the '
            "address out: ${VAR} doesn't work there"
        )
    quoted = json.dumps(issuer)  # as JSON: it can't break the log line, or hide a lookalike
    return OAuthSetupError(
        f"{why}. If {quoted} is the provider you expect, add this line to the server's auth: "
        f'"issuer": {quoted}'
    )


_NUMERIC_LABEL = re.compile(r"[0-9]+|0[xX][0-9A-Fa-f]*")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


@dataclass(frozen=True)
class Reach:
    """Which non-public hosts a request may go to; see ``check_url``."""

    loopback: bool = False
    private: bool = False


def _host_kind(host: str) -> Literal["public", "loopback", "private", "malformed"]:
    """Classify a URL's host by how it is written; names are not resolved."""
    host = host.lower().removesuffix(".")
    if not _HOST.fullmatch(host):
        return "malformed"  # non-ASCII, percent-encoded or scoped: clients read these apart
    if host == "localhost" or host.endswith(".localhost"):
        return "loopback"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # A numeric last label makes it an IPv4 address to many resolvers: 127.1, 0x7f000001.
        numeric = ":" in host or _NUMERIC_LABEL.fullmatch(host.rpartition(".")[2])
        return "malformed" if numeric else "public"
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        else:
            ip = ip.ipv4_mapped or ip.sixtofour or ip
    if ip.is_loopback:
        return "loopback"
    return "public" if ip.is_global and not ip.is_multicast else "private"


def check_url(url: str, *, loopback: bool, private: bool = False) -> str:
    """Return ``url`` if Loquent may contact it, else raise.

    https only, without credentials or fragment, and not to an IP address outside the public
    internet. ``loopback`` (the configured MCP server or issuer is itself on loopback) allows
    loopback hosts, also over plain http. ``private`` (the developer configured this URL's
    issuer or origin) allows any address, still over https.
    """
    try:
        parts = urlsplit(url)
        host, _port = parts.hostname, parts.port
    except ValueError:
        raise OAuthSetupError("the server advertised a malformed OAuth URL") from None
    kind = _host_kind(host) if host else "malformed"
    if kind == "malformed" or len(url) > MAX_URL_LEN:
        raise OAuthSetupError("the server advertised a malformed OAuth URL")
    if parts.username is not None or parts.password is not None or parts.fragment:
        raise OAuthSetupError("the server advertised an OAuth URL with credentials or a fragment")
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback and kind == "loopback"):
        raise OAuthSetupError("the server advertised an OAuth URL that is not https")
    if not (kind == "public" or private or (kind == "loopback" and loopback)):
        raise _PrivateAddress(
            "the server advertised an OAuth URL on a private address; if its authorization "
            "server is meant to be there, set auth.issuer"
        )
    return url


def _origin(url: str) -> tuple[str, str, int | None]:
    p = urlsplit(url)
    default = {"https": 443, "http": 80}.get(p.scheme)
    return p.scheme, (p.hostname or "").lower(), p.port or default


def _with_query(url: str, params: dict[str, str]) -> str:
    """``url`` with ``params`` added; parameters of its own that clash are dropped."""
    parts = urlsplit(url)
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in params]
    return urlunsplit(parts._replace(query=urlencode([*kept, *params.items()])))


# --- client authentication ----------------------------------------------------------------


def _secret_method(meta: OAuthMetadata) -> str:
    """How to send a client secret; RFC 8414's default when unstated is basic."""
    offered = meta.token_endpoint_auth_methods_supported or ["client_secret_basic"]
    for method in ("client_secret_basic", "client_secret_post"):
        if method in offered:
            return method
    raise OAuthSetupError("the authorization server accepts no client secret method Loquent has")


def _client_auth(client: Record, data: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """The form body and headers that authenticate ``client`` at the token endpoint."""
    data = {**data, "client_id": client["client_id"]}
    secret, method = client.get("client_secret"), client["method"]
    if not secret or method == "none":
        return data, {}
    if method == "client_secret_post":
        return {**data, "client_secret": secret}, {}
    pair = f"{quote(client['client_id'], safe='')}:{quote(secret, safe='')}"  # RFC 6749 §2.3.1
    return data, {"Authorization": f"Basic {base64.b64encode(pair.encode()).decode()}"}


@dataclass
class _Discovered:
    meta: OAuthMetadata
    issuer: str  # exactly as the metadata spells it, for the RFC 9207 comparison
    resource: str
    scope: str | None


class UserOAuth:
    def __init__(
        self,
        servers: list[MCPServer],
        secrets: MCPSecrets,
        settings: Settings,
        redactor: Redactor,
        *,
        on_change: Callable[[str, str], None] | None = None,
        on_secret: Callable[[str, str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``on_change(server, user_id)`` runs after this process connects or disconnects one.

        ``on_secret(user_id, value)`` gets each of a user's tokens as it is loaded or stored.
        """
        if not settings.public_url:
            raise ValueError("per-user OAuth needs public_url")
        self._servers = {s.name: s for s in servers if s.per_user}
        self._secrets = secrets
        self._settings = settings
        self._public_url = settings.public_url
        self._redirect_uri = oauth_redirect_uri(settings.public_url)
        self._redactor = redactor
        self._on_change = on_change
        self._on_secret = on_secret
        self._clock = clock
        self._locks: weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        self._tasks: set[asyncio.Task[Any]] = set()
        # Both keyed by (user, server, token generation).
        self._refreshing: dict[tuple[str, str, str], asyncio.Task[Any]] = {}
        self._cooldown: dict[tuple[str, str, str], tuple[float, str]] = {}
        install_access_filter()

    def __repr__(self) -> str:
        return f"UserOAuth({', '.join(self._servers)})"

    # -- public API ---------------------------------------------------------------------

    @property
    def servers(self) -> list[MCPServer]:
        """The per-user servers, in configuration order."""
        return list(self._servers.values())

    def get(self, name: str) -> MCPServer | None:
        return self._servers.get(name)

    async def start_connect(self, server: MCPServer, user_id: str, *, return_to: str) -> str:
        """Discover, pick a client registration, store the state; return the authorize URL."""
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_S):
                found = await self._discover(server)
                client = await self._client(server, found)
        except TimeoutError:
            raise OAuthUnavailable("OAuth discovery timed out") from None
        pkce = PKCEParameters.generate()
        state = pysecrets.token_urlsafe(32)
        for value in (state, pkce.code_verifier):
            self._redactor.add_rotating(value)
        meta = found.meta
        await self._secrets.put_state(
            state,
            {
                "user_id": user_id,
                "server": server.name,
                "url": server.url,
                "verifier": pkce.code_verifier,
                "issuer": found.issuer,
                "iss_required": bool(meta.authorization_response_iss_parameter_supported),
                "client": client,
                "redirect_uri": self._redirect_uri,
                "resource": found.resource,
                "scope": found.scope,
                "token_endpoint": str(meta.token_endpoint),
                "revocation_endpoint": str(meta.revocation_endpoint)
                if meta.revocation_endpoint
                else None,
                "return_to": return_to,
            },
            ttl_s=STATE_TTL_S,
        )
        params = {
            "response_type": "code",
            "client_id": client["client_id"],
            "redirect_uri": self._redirect_uri,
            "state": state,
            "code_challenge": pkce.code_challenge,
            "code_challenge_method": "S256",
            "resource": found.resource,  # RFC 8707
        }
        if found.scope:
            params["scope"] = found.scope
            if "offline_access" in found.scope.split():
                params["prompt"] = "consent"  # OpenID Connect Core §11
        return _with_query(str(meta.authorization_endpoint), params)

    async def check(self, server: MCPServer) -> None:
        """Raise what ``start_connect`` would, as far as that shows without registering a client
        or touching the store."""
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_S):
                found = await self._discover(server)
        except TimeoutError:
            raise OAuthUnavailable("OAuth discovery timed out") from None
        self._known_client(server, found)

    async def finish_connect(
        self, state: str, code: str | None, user_id: str, *, iss: str | None = None
    ) -> Finished:
        """Redeem the callback. ``code`` None means the authorization server reported an error.

        The state is spent whatever happens next, and only the user who started may finish.
        """
        rec = await self._secrets.take_state(state) if 0 < len(state) <= MAX_STATE_LEN else None
        if rec is None or rec["user_id"] != user_id:
            raise OAuthCallbackError("unknown, expired or foreign state")

        def fail(reason: str) -> OAuthCallbackError:
            return OAuthCallbackError(reason, rec["server"], rec["return_to"])

        server = self._servers.get(rec["server"])
        if server is None or server.url != rec["url"]:
            raise fail("the server's configuration changed during the sign-in")
        assert isinstance(server.auth, OAuthUser)
        if server.auth.issuer and server.auth.issuer != rec["issuer"]:
            raise fail("the configured issuer changed during the sign-in")
        # RFC 9207: an exact string comparison, before the code is sent anywhere.
        if iss is not None and iss != rec["issuer"]:
            raise fail("the response came from another issuer")
        if iss is None and (rec["iss_required"] or not server.auth.issuer):
            raise fail("the response does not say which issuer it is from")
        if not code:
            raise fail("the authorization server reported an error")
        self._redactor.add_rotating(code)
        try:
            token = await self._token_request(
                server,
                rec,
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": rec["redirect_uri"],
                    "code_verifier": rec["verifier"],
                },
            )
        except OAuthError as e:
            raise fail(str(e)) from None
        keep = ("url", "issuer", "client", "resource", "token_endpoint", "revocation_endpoint")
        base = {k: rec[k] for k in keep}
        # "cid" names this connection for as long as it lasts; refreshes keep it.
        base |= {"cid": pysecrets.token_urlsafe(9), "scope": rec["scope"]}
        owner = f"user:{user_id}"
        # Tokens this replaces are not revoked: some providers answer that by ending every grant
        # the user gave this client, including the one just made. An explicit disconnect does.
        async with self._lock(owner, server.name):
            await self._store(server, user_id, base, token)
        self._changed(server, user_id)
        return Finished(server.name, rec["return_to"])

    async def connection_id(self, server: MCPServer, user_id: str) -> str | None:
        """What names the user's connection while it lasts; None when there is no usable one."""
        rec, status = await self._load(server, user_id)
        return rec["cid"] if rec is not None and status == "connected" else None

    async def status(self, server: MCPServer, user_id: str) -> Status:
        return (await self._load(server, user_id))[1]

    async def refresh_if_needed(self, server: MCPServer, user_id: str) -> bool:
        """Whether the user has a usable access token now, refreshing it first if it is due."""
        try:
            return await self.credentials(server, user_id) is not None
        except OAuthUnavailable:
            return False

    async def credentials(
        self, server: MCPServer, user_id: str, *, rejected: str | None = None
    ) -> Record | None:
        """The usable token record, or None when the user has to connect.

        ``rejected`` is an access token the server just refused. It causes at most one refresh. If
        the provider answers with the same token, that is returned once, to retry with; refused
        again, it counts as a temporary failure.
        Raises ``OAuthUnavailable`` when a due refresh failed for a reason that may pass.

        Callers that need the same tokens refreshed share one attempt and its result. After a
        temporary failure there is no new attempt for ``REFRESH_COOLDOWN_S``.
        """
        while True:
            rec, status = await self._load(server, user_id)
            if rec is None or status != "connected":
                return None
            if time.time() < rec["refresh_at"] and rec["access_token"] != rejected:
                return rec
            # Per token generation: a new connection never waits for, or inherits, an old one's.
            key = (user_id, server.name, rec["gen"])
            failed = self._cooldown.get(key)
            if failed is not None and self._clock() - failed[0] < REFRESH_COOLDOWN_S:
                if self._still_valid(rec, rejected):
                    return rec
                raise OAuthUnavailable(failed[1])
            task = self._refreshing.get(key)
            if task is None:
                # A task of its own: a cancelled caller must not lose a rotated refresh token.
                task = self._spawn(self._refresh(server, user_id, rec["gen"], rejected))
                self._refreshing[key] = task
                task.add_done_callback(lambda _t, key=key: self._refreshing.pop(key, None))
            try:
                got = await asyncio.shield(task)
            except _Stale:
                continue  # refreshed or reconnected since the row was read: look again
            if got is None or got["access_token"] != rejected:
                return got
            if got["gen"] != rec["gen"]:
                return got  # refreshed, to the same token: ``_refresh`` has set the cooldown
            # The shared attempt was not told of the refusal and changed nothing: go round.

    @staticmethod
    def _still_valid(rec: Record, rejected: str | None) -> bool:
        return rec["access_token"] != rejected and (
            rec["expires_at"] is None or time.time() < rec["expires_at"]
        )

    async def mark_broken(self, server: MCPServer, user_id: str, rec: Record) -> None:
        log.warning("mcp server %r: a user's connection needs reconnecting", server.name)
        await self._secrets.set_broken(f"user:{user_id}", server.name, rec["gen"])

    async def disconnect(self, server: MCPServer, user_id: str) -> None:
        """Delete the user's tokens, then revoke them if the server offers that (best effort)."""
        owner = f"user:{user_id}"
        async with self._lock(owner, server.name):  # not between a refresh's check and write
            rec = await self._secrets.get_tokens(owner, server.name)
            await self._secrets.delete_tokens(owner, server.name)
            await self._secrets.delete_broken(owner, server.name)
        self._changed(server, user_id)
        if rec is not None:
            await self._revoke(server, rec)

    async def aclose(self) -> None:
        """Let refreshes in flight store their result before the store closes."""
        if self._tasks:
            await asyncio.wait(list(self._tasks), timeout=CLOSE_TIMEOUT_S)

    # -- stored tokens ------------------------------------------------------------------

    def _lock(self, owner: str, name: str) -> asyncio.Lock:
        return self._locks.setdefault((owner, name), asyncio.Lock())

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._tasks.add(task)

        def done(t: asyncio.Task[Any]) -> None:
            self._tasks.discard(t)
            if not t.cancelled():
                t.exception()  # retrieved, in case the caller was cancelled

        task.add_done_callback(done)
        return task

    def _changed(self, server: MCPServer, user_id: str) -> None:
        if self._on_change is not None:
            self._on_change(server.name, user_id)

    def _remember(self, user_id: str, rec: Record) -> None:
        client_secret = rec["client"].get("client_secret")
        for value in (rec["access_token"], rec.get("refresh_token"), client_secret):
            self._redactor.add_rotating(value)
            if value and self._on_secret is not None:
                self._on_secret(user_id, value)

    async def _load(self, server: MCPServer, user_id: str) -> tuple[Record | None, Status]:
        owner = f"user:{user_id}"
        rec = await self._secrets.get_tokens(owner, server.name)
        if rec is None:
            return None, "not_connected"
        self._remember(user_id, rec)
        auth, client = server.auth, rec["client"]
        assert isinstance(auth, OAuthUser)
        # Compared on every read rather than marked, so undoing a config mistake undoes this.
        reconfigured = (
            rec["url"] != server.url  # issued for another server: never sent to this one
            or (auth.issuer is not None and auth.issuer != rec["issuer"])
            or (client["kind"] == "preregistered" and client["client_id"] != auth.client_id)
        )
        expired = rec["expires_at"] is not None and time.time() >= rec["expires_at"]
        if (
            reconfigured
            or (expired and not rec.get("refresh_token"))
            or await self._secrets.get_broken(owner, server.name) == rec["gen"]
        ):
            return rec, "needs_reconnect"
        return rec, "connected"

    async def _store(
        self,
        server: MCPServer,
        user_id: str,
        base: Record,
        token: OAuthToken,
        *,
        gen: str | None = None,
    ) -> Record:
        now = time.time()
        life = token.expires_in
        rec = {
            **base,
            "gen": gen or pysecrets.token_urlsafe(9),
            "access_token": token.access_token,
            # RFC 6749 §6: a refresh response may leave out what did not change.
            "refresh_token": token.refresh_token or base.get("refresh_token"),
            "scope": token.scope or base.get("scope"),
            "expires_at": None if life is None else now + life,
            "refresh_at": float("1e18")
            if life is None
            else now + life - min(REFRESH_SKEW_S, life * 0.2),
        }
        self._remember(user_id, rec)
        await self._secrets.set_tokens(f"user:{user_id}", server.name, rec)
        return rec

    async def _refresh(
        self, server: MCPServer, user_id: str, gen: str, rejected: str | None
    ) -> Record | None:
        """Refresh token generation ``gen``; ``credentials`` runs at most one of these for it.

        No lock is held during the request, so a connect or disconnect never waits for it; the
        row is checked again before anything is written.
        """
        owner = f"user:{user_id}"
        rec, status = await self._load(server, user_id)
        if rec is None or status != "connected":
            return None
        if rec["gen"] != gen:
            raise _Stale
        if not rec.get("refresh_token"):
            if self._still_valid(rec, rejected):
                return rec
            await self.mark_broken(server, user_id, rec)
            return None
        try:
            token = await self._token_request(
                server,
                rec,
                {"grant_type": "refresh_token", "refresh_token": rec["refresh_token"]},
            )
        except _Refused:
            # Another replica may have spent this refresh token first: look for its result.
            for delay in RECHECK_DELAYS_S:
                await asyncio.sleep(delay)
                now, status = await self._load(server, user_id)
                if now is None or status != "connected":
                    return None
                if now["gen"] != gen:
                    return now
            await self.mark_broken(server, user_id, rec)
            return None
        except OAuthError as e:
            log.warning("mcp server %r: a token refresh failed and will be tried again: %s",
                        server.name, e)  # fmt: skip
            self._cool_down((user_id, server.name, gen), str(e))
            if self._still_valid(rec, rejected):
                return rec
            raise OAuthUnavailable(str(e)) from None
        async with self._lock(owner, server.name):
            current = await self._secrets.get_tokens(owner, server.name)
            if current is not None and current["gen"] == gen:
                new_gen = pysecrets.token_urlsafe(9)
                if token.access_token == rec["access_token"]:
                    # If the server refuses this token, refreshing again at once is pointless, and
                    # the two could keep it up for ever. Set before the row can be read, and here
                    # rather than by a waiting caller, who may be gone.
                    self._cool_down((user_id, server.name, new_gen), REFUSED)
                return await self._store(server, user_id, rec, token, gen=new_gen)
        # Disconnected, reconnected or refreshed elsewhere meanwhile: that result stands. Only
        # after a disconnect are the late tokens revoked: see finish_connect for why not
        # otherwise.
        if current is None:
            await self._revoke(server, {**rec, **token.model_dump(exclude_none=True)})
        return current

    def _cool_down(self, key: tuple[str, str, str], reason: str) -> None:
        now = self._clock()
        self._cooldown = {
            k: v for k, v in self._cooldown.items() if now - v[0] < REFRESH_COOLDOWN_S
        }
        self._cooldown[key] = (now, reason)

    def accepted(self, server: MCPServer, user_id: str, rec: Record) -> None:
        """The server took ``rec``'s token, so a cooldown for its refusal is over."""
        key = (user_id, server.name, rec["gen"])
        if self._cooldown.get(key, (0.0, ""))[1] == REFUSED:
            del self._cooldown[key]

    # -- discovery and registration -----------------------------------------------------

    async def _discover(self, server: MCPServer) -> _Discovered:
        """Protected Resource Metadata, then the authorization server's metadata or OIDC's."""
        assert server.url is not None and isinstance(server.auth, OAuthUser)
        url, configured = server.url, server.auth.issuer
        local = is_loopback_url(url)
        challenge = await self._challenge(url)
        prm_url = extract_resource_metadata_from_www_auth(challenge) if challenge else None
        www_scope = extract_scope_from_www_auth(challenge) if challenge else None
        # RFC 8707: identify the server without its query, which may hold a configured secret.
        resource = urlunsplit(urlsplit(resource_url_from_server_url(url))._replace(query=""))

        prm: ProtectedResourceMetadata | None = None
        for candidate in build_protected_resource_metadata_discovery_urls(prm_url, url):
            # The configured server's own origin is the developer's choice, private or not.
            own = _origin(candidate) == _origin(url)
            r = await self._send("GET", candidate, reach=Reach(loopback=local, private=own))
            if r.status_code >= 500 or r.status_code == 429:
                raise OAuthUnavailable("protected resource metadata is unavailable")
            prm = await handle_protected_resource_response(r)
            if prm is not None:
                break
        if prm is not None:
            if not check_resource_allowed(resource, str(prm.resource)):
                raise OAuthSetupError("the server's metadata names another resource")
            resource = str(prm.resource)
            # The two documents often disagree on a trailing slash. The authorization server's own
            # metadata has the last word, and is compared exactly below.
            listed = json.loads(r.content)["authorization_servers"]
            if configured and configured.removesuffix("/") not in [
                str(entry).removesuffix("/") for entry in listed
            ]:
                raise OAuthSetupError(
                    "the server names another authorization server than auth.issuer"
                )

        # Without that metadata (servers before 2025-06-18) the server is its own issuer.
        auth_server = str(prm.authorization_servers[0]) if prm is not None else None
        # As the server wrote it, for the messages: parsing can add a slash to a URL.
        if prm is not None:
            issuer = str(listed[0])
        else:
            parts = urlsplit(url)
            issuer = f"{parts.scheme}://{parts.netloc.rpartition('@')[2].lower()}"
        described = None
        if self._redactor.redact(issuer) != issuer:
            described = (
                'the server\'s url without its path, such as "https://mcp.example.com"'
                if prm is None
                else 'the first of the "authorization_servers" that the server lists at '
                "/.well-known/oauth-protected-resource"
            )
        reach = self._reach(server, configured)
        try:
            meta, issuer = await self._as_metadata(server, configured or auth_server, reach)
            for endpoint in (
                meta.authorization_endpoint,
                meta.token_endpoint,
                meta.registration_endpoint,
                meta.revocation_endpoint,
            ):
                if endpoint is not None:
                    check_url(str(endpoint), loopback=reach.loopback, private=reach.private)
        except _PrivateAddress:
            if configured or len(issuer) > MAX_URL_LEN:
                raise
            raise _add_issuer(
                "the authorization server that this server names is on a private address, so "
                "auth.issuer is needed",
                issuer,
                described,
            ) from None
        if not configured and server.auth.client_secret:  # only ``check`` gets here
            raise _add_issuer("auth.client_secret needs auth.issuer", issuer, described)
        if not configured and not meta.authorization_response_iss_parameter_supported:
            raise _add_issuer(
                "cannot verify the authorization server that this server names: it does not "
                "support the 'iss' parameter (RFC 9207), so auth.issuer is needed",
                issuer,
                described,
            )
        # The MCP spec: without advertised PKCE support, clients must not proceed.
        if "S256" not in (meta.code_challenge_methods_supported or []):
            raise OAuthSetupError("the authorization server does not advertise PKCE (S256)")

        if server.auth.scope is not None:
            scope: str | None = server.auth.scope  # the developer's choice, verbatim
        else:
            stated = www_scope is not None or (prm is not None and prm.scopes_supported is not None)
            # Never fall back to everything the authorization server supports.
            scope = get_client_metadata_scopes(
                www_scope, prm, meta if stated else None, GRANT_TYPES
            )
        return _Discovered(meta, issuer, resource, scope or None)

    async def _challenge(self, url: str) -> httpx2.Response | None:
        """The server's 401 to an unauthenticated request; its headers name the metadata."""
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "loquent", "version": "0"},
            },
        }
        headers = {"Accept": "application/json, text/event-stream"}
        try:
            async with (
                asyncio.timeout(REQUEST_TIMEOUT_S),
                self._http() as http,
                http.stream("POST", url, json=body, headers=headers) as r,
            ):
                return httpx2.Response(r.status_code, headers=r.headers)
        except (httpx2.HTTPError, httpx2.InvalidURL, TimeoutError):
            return None  # the well-known locations are still worth trying

    async def _as_metadata(
        self, server: MCPServer, auth_server: str | None, reach: Reach
    ) -> tuple[OAuthMetadata, str]:
        assert server.url is not None
        parts = urlsplit(server.url)
        expected = auth_server or f"{parts.scheme}://{parts.netloc.lower()}"
        for candidate in build_oauth_authorization_server_metadata_discovery_urls(
            auth_server, server.url
        ):
            r = await self._send("GET", candidate, reach=reach)
            go_on, meta = await handle_auth_metadata_response(r)
            if not go_on:
                raise OAuthUnavailable("authorization server metadata is unavailable")
            if meta is None:
                continue
            if auth_server is None and issuers_match(str(meta.issuer), expected):
                expected = str(meta.issuer)
            issuer = str(json.loads(r.content)["issuer"])
            if len(issuer) > MAX_URL_LEN:  # as sent: parsing drops padding
                raise OAuthSetupError("the authorization server's issuer is too long")
            assert isinstance(server.auth, OAuthUser)
            if server.auth.issuer:
                if issuer != server.auth.issuer:
                    if issuer.removesuffix("/") == server.auth.issuer.removesuffix("/"):
                        if self._redactor.redact(issuer) != issuer:
                            how = "with a" if issuer.endswith("/") else "without the"
                            raise OAuthSetupError(
                                f"auth.issuer has to be {how} slash at its end, as the "
                                "authorization server spells it"
                            )
                        raise OAuthSetupError(
                            "auth.issuer has to be as the authorization server spells it, also in "
                            f'the last slash: "issuer": {json.dumps(issuer)}'
                        )
                    raise OAuthSetupError(
                        "the authorization server's metadata does not match auth.issuer exactly"
                    )
                return meta, issuer
            try:
                validate_metadata_issuer(meta, expected)  # RFC 8414 §3.3
            except OAuthFlowError:
                raise OAuthSetupError(
                    "the authorization server's metadata names another issuer"
                ) from None
            return meta, issuer
        raise OAuthSetupError("no authorization server metadata was found for this server")

    async def _client(self, server: MCPServer, found: _Discovered) -> Record:
        """Pre-registered, then a Client ID Metadata Document, then dynamic registration."""
        return self._known_client(server, found) or await self._register(server, found)

    def _known_client(self, server: MCPServer, found: _Discovered) -> Record | None:
        """The client to use without registering one; None when that is the way to go."""
        assert isinstance(server.auth, OAuthUser)
        auth, meta = server.auth, found.meta
        if auth.client_id:
            method = _secret_method(meta) if auth.client_secret else "none"
            # The secret stays in the config; it is looked up again when it is needed.
            return {"kind": "preregistered", "client_id": auth.client_id, "method": method}
        document = client_document_url(self._public_url)
        if is_valid_client_metadata_url(document) and should_use_client_metadata_url(
            meta, document
        ):
            return {"kind": "cimd", "client_id": document, "method": "none"}
        if meta.registration_endpoint is None:
            raise OAuthSetupError("this server needs a client ID; set auth.client_id")
        return None

    async def _register(self, server: MCPServer, found: _Discovered) -> Record:
        """The dynamic registration every user of this issuer shares, made when missing."""
        owner = f"as:{found.issuer}"
        wanted = set((found.scope or "").split())
        async with self._lock(owner, ""):
            known = await self._secrets.get_client(owner, "")
            if (
                known is not None
                and known["redirect_uri"] == self._redirect_uri
                and wanted <= set(known["scope"].split())
                and (not known["expires_at"] or known["expires_at"] > time.time() + STATE_TTL_S)
            ):
                self._redactor.add_rotating(known["client"].get("client_secret"))
                return known["client"]
            if known is not None and known["redirect_uri"] == self._redirect_uri:
                wanted |= set(known["scope"].split())
            scope = " ".join(sorted(wanted))
            offered = found.meta.token_endpoint_auth_methods_supported or ["client_secret_basic"]
            # PKCE already ties the code to this server: no secret means none to leak.
            method = "none" if "none" in offered else _secret_method(found.meta)
            body: Record = {
                "client_name": self._settings.app_name,
                "redirect_uris": [self._redirect_uri],
                "grant_types": GRANT_TYPES,
                "response_types": ["code"],
                "token_endpoint_auth_method": method,
                "application_type": "native" if is_loopback_url(self._public_url) else "web",
            }
            if scope:
                body["scope"] = scope
            r = await self._send(
                "POST",
                str(found.meta.registration_endpoint),
                reach=self._reach(server, found.issuer),
                json_body=body,
            )
            if r.status_code >= 500 or r.status_code == 429:
                raise OAuthUnavailable("client registration is unavailable")
            try:
                info = await handle_registration_response(r)
            except OAuthRegistrationError:  # its message quotes the response
                raise OAuthSetupError(
                    f"client registration was refused (HTTP {r.status_code}); set auth.client_id"
                ) from None
            method = info.token_endpoint_auth_method or (method if info.client_secret else "none")
            if method not in ("none", "client_secret_basic", "client_secret_post") or (
                method != "none" and not info.client_secret
            ):
                raise OAuthSetupError("client registration gave an unusable client")
            client = {"kind": "dcr", "client_id": info.client_id, "method": method}
            if info.client_secret and method != "none":
                client["client_secret"] = info.client_secret
                self._redactor.add_rotating(info.client_secret)
            await self._secrets.set_client(
                owner,
                "",
                {
                    "client": client,
                    "redirect_uri": self._redirect_uri,
                    "scope": scope,
                    "expires_at": info.client_secret_expires_at,
                },
            )
            return client

    # -- requests to the authorization server -------------------------------------------

    @staticmethod
    def _reach(server: MCPServer, issuer: str | None) -> Reach:
        """Where ``issuer``'s endpoints may be: anywhere, if the developer configured it."""
        assert isinstance(server.auth, OAuthUser)
        trusted = issuer is not None and issuer == server.auth.issuer
        return Reach(
            loopback=is_loopback_url(server.url or "")
            or (trusted and is_loopback_url(issuer or "")),
            private=trusted,
        )

    def _credentials_of(self, server: MCPServer, rec: Record) -> Record:
        client = rec["client"]
        if client["kind"] != "preregistered":
            return client
        assert isinstance(server.auth, OAuthUser)
        if server.auth.client_id != client["client_id"]:
            raise OAuthSetupError("the configured client ID changed")
        if server.auth.issuer and server.auth.issuer != rec["issuer"]:
            raise OAuthSetupError("the configured issuer changed")  # never send it the secret
        return {**client, "client_secret": server.auth.client_secret}

    async def _token_request(
        self, server: MCPServer, rec: Record, grant: dict[str, str]
    ) -> OAuthToken:
        client = self._credentials_of(server, rec)
        data, headers = _client_auth(client, {**grant, "resource": rec["resource"]})
        r = await self._send(
            "POST",
            rec["token_endpoint"],
            reach=self._reach(server, rec["issuer"]),
            data=data,
            headers=headers,
        )
        code = r.status_code
        if code == 200:
            try:
                return await handle_token_response_scopes(r)
            except OAuthTokenError:  # its message quotes the response
                raise OAuthUnavailable("the token endpoint gave an invalid response") from None
        error = self._error_code(r)
        reason = f"the token endpoint answered HTTP {code}" + (f" ({error})" if error else "")
        if 400 <= code < 500:
            if error == "invalid_client" and client["kind"] == "dcr":
                await self._forget_client(rec["issuer"], client["client_id"])
                raise _Refused(reason)
            if error == "invalid_grant":
                raise _Refused(reason)
        # A firewall, a deploy, a mistyped client secret: it may work again later.
        raise OAuthUnavailable(reason)

    @staticmethod
    def _error_code(r: httpx2.Response) -> str | None:
        """The standard OAuth error code in the body, if it holds one."""
        try:
            body = json.loads(r.content)
        except (ValueError, RecursionError):
            return None
        error = body.get("error") if isinstance(body, dict) else None
        return error if isinstance(error, str) and error in _TOKEN_ERRORS else None

    async def _forget_client(self, issuer: str, client_id: str) -> None:
        """The issuer dropped our registration: the next connect registers again."""
        known = await self._secrets.get_client(f"as:{issuer}", "")
        if known is not None and known["client"]["client_id"] == client_id:
            await self._secrets.delete_client(f"as:{issuer}", "")

    async def _revoke(self, server: MCPServer, rec: Record) -> None:
        """Revoke ``rec``'s tokens, best effort."""
        if not rec.get("revocation_endpoint"):
            return
        try:
            client = self._credentials_of(server, rec)
            async with asyncio.timeout(REVOKE_TIMEOUT_S):
                for hint in ("refresh_token", "access_token"):  # RFC 7009
                    if not rec.get(hint):
                        continue
                    data, headers = _client_auth(
                        client, {"token": rec[hint], "token_type_hint": hint}
                    )
                    await self._send(
                        "POST",
                        rec["revocation_endpoint"],
                        reach=self._reach(server, rec["issuer"]),
                        data=data,
                        headers=headers,
                    )
        except (OAuthError, TimeoutError):
            log.info("mcp server %r: revoking a user's tokens failed", server.name)

    def _http(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            timeout=REQUEST_TIMEOUT_S,
            follow_redirects=False,
            headers={"User-Agent": "loquent", "Accept-Encoding": "identity"},
        )

    async def _send(
        self,
        method: Literal["GET", "POST"],
        url: str,
        *,
        reach: Reach,
        data: dict[str, str] | None = None,
        json_body: Record | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx2.Response:
        """One request to an untrusted URL; the whole response, within the size and time caps.

        A GET follows a few redirects within its origin. A POST, which carries credentials,
        follows none; the redirect response is returned and counts as a failure.
        """
        headers = {"Accept": "application/json", **(headers or {})}
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_S), self._http() as http:
                for _ in range(MAX_REDIRECTS + 1):
                    check_url(url, loopback=reach.loopback, private=reach.private)
                    async with http.stream(
                        method, url, data=data, json=json_body, headers=headers
                    ) as r:
                        target = urljoin(url, r.headers.get("location", ""))
                        if (
                            method == "GET"
                            and r.status_code in (301, 302, 303, 307, 308)
                            and target != url
                            and _origin(target) == _origin(url)
                        ):
                            url = target
                            continue
                        return httpx2.Response(
                            r.status_code,
                            headers={"content-type": r.headers.get("content-type", "")},
                            content=await self._body(r),
                        )
        except TimeoutError:
            raise OAuthUnavailable("an OAuth request timed out") from None
        except (httpx2.HTTPError, httpx2.InvalidURL, ValueError) as e:
            raise OAuthUnavailable(f"an OAuth request failed ({type(e).__name__})") from None
        raise OAuthUnavailable("an OAuth request was redirected too often")

    @staticmethod
    async def _body(r: httpx2.Response) -> bytes:
        # Identity only: a compressed body could unpack to far more than the cap.
        if r.headers.get("content-encoding", "identity").lower() != "identity":
            raise OAuthUnavailable("an OAuth response was compressed")
        out = bytearray()
        async for chunk in r.aiter_raw():
            out += chunk
            if len(out) > MAX_BODY_BYTES:
                raise OAuthUnavailable("an OAuth response was too large")
        return bytes(out)


class RefusalNote:
    """Why the latest request made in this context got a 401 for the user's token, if it did."""

    def __init__(self) -> None:
        self.reason: str | None = None


# The SDK sends each request in a copy of its caller's context, so a note a call puts here is
# written by that call's own requests and by no other call sharing the session.
_NOTE: contextvars.ContextVar[RefusalNote | None] = contextvars.ContextVar(
    "loquent_mcp_refusal", default=None
)


def note_refusals() -> RefusalNote:
    """A note for the requests made from here on in the current context."""
    note = RefusalNote()
    _NOTE.set(note)
    return note


def pass_on_refusal(note: RefusalNote | None) -> None:
    """Take over the reason of a request that another context made for this one."""
    mine = _NOTE.get()
    if mine is not None and note is not None and note.reason:
        mine.reason = note.reason


class UserTokenAuth(httpx2.Auth):
    """Puts one user's current access token on one MCP session's requests.

    The token is read from the store for every request, so a disconnect or reconnect on any
    replica takes effect at once. ``cid`` pins the connection: a session opened for one
    account never carries the token of another. Without a usable token it raises, so no
    request goes out bare. A 401 gets one refresh and one retry; if the server refuses the new
    token too, that 401 stands, and the connection stays: the fault may be the server's.
    The caller's ``RefusalNote`` then says so.
    """

    def __init__(self, oauth: UserOAuth, server: MCPServer, user_id: str, cid: str) -> None:
        self._oauth, self._server, self._user_id, self._cid = oauth, server, user_id, cid

    def __repr__(self) -> str:
        return f"UserTokenAuth({self._server.name})"

    async def _record(self, rejected: str | None = None) -> Record:
        rec = await self._oauth.credentials(self._server, self._user_id, rejected=rejected)
        if rec is None or rec["cid"] != self._cid:
            raise OAuthError("this session has no usable token")
        return rec

    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        if _origin(str(request.url)) != _origin(self._server.url or ""):
            raise OAuthError("a request left the MCP server's origin")
        note = _NOTE.get() or RefusalNote()
        note.reason = None  # whatever happens to this request, it is not an earlier one's 401
        rec = await self._record()
        request.headers["Authorization"] = f"Bearer {rec['access_token']}"
        response = yield request
        if response.status_code == 401:
            try:
                rec = await self._record(rejected=rec["access_token"])
            except OAuthError as e:
                note.reason = str(e)
                return  # the 401 stands
            request.headers["Authorization"] = f"Bearer {rec['access_token']}"
            response = yield request
        if response.status_code == 401:
            note.reason = REFUSED
        elif response.is_success:
            self._oauth.accepted(self._server, self._user_id, rec)


__all__ = [
    "Finished",
    "OAuthCallbackError",
    "OAuthError",
    "OAuthSetupError",
    "OAuthUnavailable",
    "Reach",
    "UserOAuth",
    "UserTokenAuth",
    "check_url",
    "note_refusals",
]
