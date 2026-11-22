"""The signed-in user's appearance prefs: GET and PUT /api/prefs."""

from __future__ import annotations

from typing import Any

from pydantic import RootModel
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from loquent.prefs import PrefsError, filter_prefs, validate_prefs

from .deps import Deps, json_body


class _AnyJson(RootModel[Any]):
    """The raw PUT body; validate_prefs does the checking (with reason codes)."""


def routes(deps: Deps) -> list[Route]:
    store = deps.store

    async def get_prefs(request: Request) -> JSONResponse:
        user = await deps.user(request)
        # Settings may have changed since the row was written: serve only what they allow.
        return JSONResponse(filter_prefs(await store.get_user_prefs(user.id), deps.settings))

    async def put_prefs(request: Request) -> JSONResponse:
        user = await deps.user(request)  # CSRF as for every non-GET route
        body = await json_body(request, _AnyJson)
        try:
            prefs = validate_prefs(body.root, deps.settings)
        except PrefsError as e:
            return JSONResponse({"error": "invalid_prefs", "reason": e.code}, status_code=400)
        stored = prefs.model_dump(exclude_none=True)
        await store.set_user_prefs(user.id, stored)  # replace, not merge
        return JSONResponse(filter_prefs(stored, deps.settings))

    return [
        Route("/api/prefs", get_prefs, methods=["GET"]),
        Route("/api/prefs", put_prefs, methods=["PUT"]),
    ]
