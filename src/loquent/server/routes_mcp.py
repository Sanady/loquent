"""Per-user MCP connections: list, connect, the OAuth callback, disconnect, client document.

This module never imports the MCP SDK: without configured servers it must not be loaded, so
``loquent.mcp.oauth`` is imported only inside handlers that need it.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from loquent.mcp.config import (
    CALLBACK_PATH,
    CLIENT_DOCUMENT_PATH,
    client_document_url,
    oauth_redirect_uri,
)

from .deps import ApiError, Deps, invalid_input, json_body, not_found

if TYPE_CHECKING:
    from loquent.mcp.config import MCPServer
    from loquent.mcp.oauth import UserOAuth

log = logging.getLogger("loquent.mcp")

MAX_RETURN_TO = 2048


class ConnectBody(BaseModel):
    return_to: str


def is_local_path(value: str) -> bool:
    """Whether ``value`` is a path on this origin, however a browser reads it.

    Browsers treat ``\\`` as ``/`` and drop tabs and newlines, so any of those is refused, as
    is a second leading slash (``//host``).
    """
    return (
        len(value) <= MAX_RETURN_TO
        and value.startswith("/")
        and not value.startswith("//")
        and value.isprintable()
        and "\\" not in value
        and " " not in value
    )


def _with_result(return_to: str, result: str) -> str:
    """``return_to`` plus ``#mcp=<result>``, after what its fragment holds (``#t=<thread>``).

    An ``mcp`` key already there (an earlier result, or a forged one) is dropped.
    """
    base, _, fragment = return_to.partition("#")
    kept = [p for p in fragment.split("&") if p and unquote(p.partition("=")[0]) != "mcp"]
    return f"{base}#{'&'.join([*kept, f'mcp={result}'])}"


def routes(deps: Deps) -> list[Route]:
    settings = deps.settings
    oauth: UserOAuth | None = deps.mcp.oauth if deps.mcp is not None else None

    def target(request: Request) -> tuple[UserOAuth, MCPServer]:
        server = oauth.get(request.path_params["server"]) if oauth is not None else None
        if oauth is None or server is None:
            raise not_found()
        return oauth, server

    async def connections(request: Request) -> JSONResponse:
        user = await deps.user(request)
        rows = []
        for server in oauth.servers if oauth is not None else []:
            status = await oauth.status(server, user.id)  # type: ignore[union-attr]
            rows.append({"server": server.name, "title": server.name, "status": status})
        return JSONResponse(rows)

    async def connect(request: Request) -> JSONResponse:
        user = await deps.user(request)
        flow, server = target(request)
        # Each connect makes outbound requests and stores a row: the same policy as sends.
        if deps.rate_limiter is not None and not await deps.rate_limiter(request, user):
            raise ApiError(429, "rate_limited")
        body = await json_body(request, ConnectBody)
        if not is_local_path(body.return_to):
            raise invalid_input()
        from loquent.mcp.oauth import OAuthError, OAuthUnavailable

        try:
            url = await flow.start_connect(server, user.id, return_to=body.return_to)
        except OAuthError as e:
            log.warning("mcp server %r: connecting failed: %s", server.name, e)
            raise ApiError(
                502, "mcp_unavailable" if isinstance(e, OAuthUnavailable) else "mcp_setup"
            ) from None
        return JSONResponse({"authorize_url": url}, headers={"Cache-Control": "no-store"})

    def to(location: str) -> Response:
        return RedirectResponse(location, status_code=303, headers={"Cache-Control": "no-store"})

    async def callback(request: Request) -> Response:
        if request.method != "GET":  # Starlette adds HEAD; it must not spend the state
            raise ApiError(405, "method_not_allowed")
        # Where nothing is known, or may be said, about whose flow it was: just open the app.
        home = _with_result(f"{urlsplit(settings.public_url or '').path}/", "failed")
        try:
            user = await deps.user(request)
        except ApiError as e:
            if e.status != 401:
                raise
            # The session ended during the sign-in. The state stays good for its own user.
            return to(home)
        if oauth is None:
            raise not_found()
        from loquent.mcp.oauth import OAuthCallbackError

        q = request.query_params
        # "error" and "error_description" are the authorization server's words: only their
        # presence counts, they are never logged or shown.
        code = None if "error" in q else q.get("code")
        try:
            done = await oauth.finish_connect(q.get("state", ""), code, user.id, iss=q.get("iss"))
            location = _with_result(done.return_to, f"connected:{done.server}")
        except OAuthCallbackError as e:
            log.warning("mcp server %r: a sign-in did not complete: %s", e.server or "?", e)
            if e.server is not None:
                location = _with_result(e.return_to, f"failed:{e.server}")
            else:
                location = home
        return to(location)

    async def disconnect(request: Request) -> Response:
        user = await deps.user(request)
        flow, server = target(request)
        await flow.disconnect(server, user.id)
        return Response(status_code=204)

    async def client_document(request: Request) -> JSONResponse:
        # Public by design: authorization servers fetch it to learn who the client is.
        public_url = settings.public_url
        assert public_url is not None
        doc = {
            "client_id": client_document_url(public_url),
            "client_name": settings.app_name,
            "redirect_uris": [oauth_redirect_uri(public_url)],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }
        if settings.logo_path is not None:
            doc["logo_uri"] = f"{public_url}/branding/logo"
        return JSONResponse(doc)

    out = [
        Route("/api/mcp/connections", connections, methods=["GET"]),
        Route(CALLBACK_PATH, callback, methods=["GET"]),
        Route("/api/mcp/{server}/connect", connect, methods=["POST"]),
        Route("/api/mcp/{server}/connection", disconnect, methods=["DELETE"]),
    ]
    if settings.public_url:
        out.append(Route(CLIENT_DOCUMENT_PATH, client_document, methods=["GET"]))
    return out
