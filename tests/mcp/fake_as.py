"""A fake OAuth authorization server for the MCP tests, as a Starlette app.

Task 3 needs ``client_credentials``: RFC 8414 metadata and a token endpoint taking
``client_secret_basic`` or ``client_secret_post``. ``FakeAS`` is also the protected MCP
server's ``TokenVerifier``, so tokens it issued are the only ones the server accepts.
"""

from __future__ import annotations

import base64
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import unquote

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from servers import build, serve_asgi  # pytest puts tests/mcp on sys.path (rootdir imports)
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route


class FakeAS:
    def __init__(
        self,
        client_id: str = "crm-client",
        client_secret: str = "crm-secret",
        expires_in: int = 3600,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.expires_in = expires_in
        self.issuer = ""
        self.token_requests: list[dict[str, Any]] = []
        self.tokens: dict[str, float] = {}

    def app(self, base: str) -> Starlette:
        self.issuer = base
        return Starlette(
            routes=[
                Route("/.well-known/oauth-authorization-server", self._metadata),
                Route("/token", self._token, methods=["POST"]),
            ]
        )

    async def _metadata(self, request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "issuer": self.issuer,
                "authorization_endpoint": f"{self.issuer}/authorize",
                "token_endpoint": f"{self.issuer}/token",
                "response_types_supported": ["code"],
                "grant_types_supported": ["client_credentials"],
                "token_endpoint_auth_methods_supported": [
                    "client_secret_basic",
                    "client_secret_post",
                ],
            }
        )

    async def _token(self, request: Request) -> JSONResponse:
        form = await request.form()
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            method = "client_secret_basic"
            cid, _, secret = base64.b64decode(header[6:]).decode().partition(":")
            cid, secret = unquote(cid), unquote(secret)
        else:
            method = "client_secret_post"
            cid, secret = str(form.get("client_id", "")), str(form.get("client_secret", ""))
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
            return build("crm", token_verifier=fake, auth=auth).streamable_http_app()

        async with serve_asgi(mcp_app) as base:
            yield issuer, f"{base}/mcp"
