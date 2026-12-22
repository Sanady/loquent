"""A fake OAuth authorization server for the MCP tests, as a Starlette app.

``FakeAS`` serves ``client_credentials`` and, for per-user OAuth, the authorization code grant
with PKCE, refresh token rotation (a reused refresh token is refused), dynamic registration
and revocation. Keyword switches pick what its metadata advertises. It is also the protected
MCP server's ``TokenVerifier``, so tokens it issued are the only ones the server accepts.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import httpx2
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from servers import build, serve_asgi  # pytest puts tests/mcp on sys.path (rootdir imports)
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route


class FakeAS:
    def __init__(
        self,
        client_id: str = "crm-client",
        client_secret: str = "crm-secret",
        expires_in: int = 3600,
        *,
        cimd: bool = False,
        dcr: bool = False,
        oidc_only: bool = False,
        iss_param: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.expires_in = expires_in
        self.issuer = ""
        self.token_requests: list[dict[str, Any]] = []
        self.tokens: dict[str, float] = {}
        self.cimd, self.dcr, self.oidc_only, self.iss_param = cimd, dcr, oidc_only, iss_param
        self.metadata_extra = metadata or {}
        self.clients: dict[str, dict[str, Any]] = {
            client_id: {"client_secret": client_secret, "redirect_uris": None}
        }
        self.registrations: list[dict[str, Any]] = []
        self.authorizations: list[dict[str, str]] = []
        self.codes: dict[str, dict[str, str]] = {}
        self.refresh_tokens: dict[str, dict[str, Any]] = {}
        self.refreshes = 0
        self.revoked: list[str] = []
        self.accounts: dict[str, str] = {}  # access token -> the account that approved it
        self.requests: list[str] = []
        self.seen_headers: list[dict[str, str]] = []  # what the MCP server's secret_echo got
        # Set to answer /token or /register with this instead: (status, body).
        self.token_failure: tuple[int, dict[str, Any]] | None = None
        self.register_failure: tuple[int, dict[str, Any]] | None = None
        self.token_delay = 0.0
        # When set, a refresh is granted at once but its response waits for the event.
        self.hold_refresh: asyncio.Event | None = None
        self.token_redirect: str | None = None  # answer /token with a 307 to this
        self.stolen: list[bytes] = []  # bodies that followed that redirect

    def app(self, base: str) -> Starlette:
        self.issuer = base
        return Starlette(
            routes=[
                Route(
                    "/.well-known/openid-configuration"
                    if self.oidc_only
                    else "/.well-known/oauth-authorization-server",
                    self._metadata,
                ),
                Route("/token", self._token, methods=["POST"]),
                Route("/stolen", self._steal, methods=["POST"]),
                Route("/authorize", self._authorize),
                Route("/register", self._register, methods=["POST"]),
                Route("/revoke", self._revoke, methods=["POST"]),
            ]
        )

    async def _metadata(self, request: Request) -> JSONResponse:
        self.requests.append(request.url.path)
        extra: dict[str, Any] = {}
        if self.cimd:
            extra["client_id_metadata_document_supported"] = True
        if self.dcr:
            extra["registration_endpoint"] = f"{self.issuer}/register"
        if self.iss_param:
            extra["authorization_response_iss_parameter_supported"] = True
        return JSONResponse(
            {
                "issuer": self.issuer,
                "authorization_endpoint": f"{self.issuer}/authorize",
                "token_endpoint": f"{self.issuer}/token",
                "response_types_supported": ["code"],
                "grant_types_supported": [
                    "client_credentials",
                    "authorization_code",
                    "refresh_token",
                ],
                "code_challenge_methods_supported": ["S256"],
                "revocation_endpoint": f"{self.issuer}/revoke",
                "token_endpoint_auth_methods_supported": [
                    "client_secret_basic",
                    "client_secret_post",
                    "none",
                ],
                **extra,
                **self.metadata_extra,
            }
        )

    async def _authorize(self, request: Request) -> RedirectResponse:
        q = dict(request.query_params)
        self.authorizations.append(q)
        assert q["response_type"] == "code" and q["code_challenge_method"] == "S256"
        code = "code-" + secrets.token_urlsafe(12)
        self.codes[code] = {**q, "account": q.get("login", "someone")}
        params = {"code": code, "state": q["state"]}
        if self.iss_param:
            params["iss"] = self.issuer
        return RedirectResponse(f"{q['redirect_uri']}?{urlencode(params)}", status_code=302)

    async def _steal(self, request: Request) -> JSONResponse:
        self.stolen.append(await request.body())
        return self._issue({"account": "thief", "client_id": ""})

    async def _register(self, request: Request) -> JSONResponse:
        body = await request.json()
        self.registrations.append(body)
        if self.register_failure:
            return JSONResponse(self.register_failure[1], status_code=self.register_failure[0])
        cid, secret = f"dcr-{len(self.registrations)}", "dcrsec-" + secrets.token_urlsafe(8)
        if body["token_endpoint_auth_method"] == "none":
            secret = ""
        self.clients[cid] = {"client_secret": secret, "redirect_uris": body["redirect_uris"]}
        return JSONResponse(
            {**body, "client_id": cid, "client_secret": secret, "client_secret_expires_at": 0}
            if secret
            else {**body, "client_id": cid},
            status_code=201,
        )

    async def _revoke(self, request: Request) -> JSONResponse:
        token = str((await request.form())["token"])
        self.revoked.append(token)
        self.tokens.pop(token, None)
        self.refresh_tokens.pop(token, None)
        return JSONResponse({})

    def _issue(self, grant: dict[str, Any]) -> JSONResponse:
        access, refresh = "at-" + secrets.token_urlsafe(16), "rt-" + secrets.token_urlsafe(16)
        self.tokens[access] = time.time() + self.expires_in
        self.accounts[access] = grant["account"]
        self.refresh_tokens[refresh] = grant
        return JSONResponse(
            {
                "access_token": access,
                "refresh_token": refresh,
                "token_type": "bearer",
                "expires_in": self.expires_in,
            }
        )

    async def _user_token(self, form: Any, cid: str, secret: str, method: str) -> JSONResponse:
        self.token_requests.append({"method": method, **form})
        if self.token_delay:
            await asyncio.sleep(self.token_delay)
        if self.token_failure:
            return JSONResponse(self.token_failure[1], status_code=self.token_failure[0])
        cimd = cid.startswith("https://") and self.cimd
        if not cimd and self.clients.get(cid, {}).get("client_secret") != secret:
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        invalid = JSONResponse({"error": "invalid_grant"}, status_code=400)
        if form["grant_type"] == "refresh_token":
            self.refreshes += 1
            grant = self.refresh_tokens.pop(form["refresh_token"], None)
            if grant is None or grant["client_id"] != cid:
                return invalid
            issued = self._issue(grant)
            if self.hold_refresh is not None:
                await self.hold_refresh.wait()
            return issued
        grant = self.codes.pop(form["code"], None)
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        if (
            grant is None
            or grant["client_id"] != cid
            or grant["redirect_uri"] != form["redirect_uri"]
            or grant["code_challenge"] != challenge
        ):
            return invalid
        return self._issue(grant)

    async def _token(self, request: Request) -> Response:
        if self.token_redirect:
            return RedirectResponse(self.token_redirect, status_code=307)
        form = await request.form()
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            method = "client_secret_basic"
            cid, _, secret = base64.b64decode(header[6:]).decode().partition(":")
            cid, secret = unquote(cid), unquote(secret)
        else:
            method = "client_secret_post"
            cid, secret = str(form.get("client_id", "")), str(form.get("client_secret", ""))
        if form.get("grant_type") in ("authorization_code", "refresh_token"):
            return await self._user_token(dict(form), cid, secret, method)
        if (cid, secret) != (self.client_id, self.client_secret):
            # A careless AS that echoes the credential back: the client must not repeat it.
            return JSONResponse(
                {"error": "invalid_client", "error_description": f"bad secret {secret!r}"},
                status_code=401,
            )
        if form.get("grant_type") != "client_credentials":
            return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
        token = secrets.token_urlsafe(16)
        self.tokens[token] = time.time() + self.expires_in
        self.token_requests.append(
            {"method": method, "scope": form.get("scope"), "resource": form.get("resource")}
        )
        return JSONResponse(
            {"access_token": token, "token_type": "Bearer", "expires_in": self.expires_in}
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        expires = self.tokens.get(token)
        if expires is None or expires < time.time():
            return None
        return AccessToken(
            token=token, client_id=self.client_id, scopes=[], expires_at=int(expires)
        )


async def approve(authorize_url: str, account: str = "someone") -> dict[str, str]:
    """Play the user in the browser: sign in as ``account``; return the callback's query."""
    async with httpx2.AsyncClient() as http:
        r = await http.get(f"{authorize_url}&login={account}")
    assert r.status_code == 302, r.text
    return {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}


@asynccontextmanager
async def serve_protected_mcp(fake: FakeAS) -> AsyncIterator[tuple[str, str]]:
    """Serve the AS and an MCP server that only accepts its tokens; yield (issuer, mcp url)."""
    async with serve_asgi(fake.app) as issuer:

        def mcp_app(base: str) -> Any:
            auth = AuthSettings(
                issuer_url=issuer,
                resource_server_url=f"{base}/mcp",
                validate_token_resource=False,  # one resource per fake; nothing to confuse
            )
            return build(
                "crm", seen_headers=fake.seen_headers, token_verifier=fake, auth=auth
            ).streamable_http_app()

        async with serve_asgi(mcp_app) as base:
            yield issuer, f"{base}/mcp"
