"""The signed-in user's appearance prefs: GET, PUT and DELETE /api/prefs.

Validating and filtering user CSS is CPU-bound (up to ``max_user_css_kb``), so both run in the
threadpool: one user's stylesheet never stalls the event loop that streams everyone's runs.
Each response names its owner in ``X-Loquent-User`` (the id prefs are scoped by), so a client
can tell when the session changed under it (another tab signed in as someone else).
"""

from __future__ import annotations

from typing import Any

from pydantic import RootModel
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from loquent.prefs import (
    PrefsError,
    filter_prefs,
    hidden_stored,
    prefs_for_get,
    to_stored,
    validate_prefs,
)

from .deps import ApiError, Deps, json_body

USER_HEADER = "X-Loquent-User"


class _AnyJson(RootModel[Any]):
    """The raw PUT body; validate_prefs does the checking (with reason codes)."""


def routes(deps: Deps) -> list[Route]:
    store = deps.store

    async def get_prefs(request: Request) -> JSONResponse:
        user = await deps.user(request)
        stored = await store.get_user_prefs(user.id)
        # Settings may have changed since the row was written: serve only what they allow.
        # Read-only: a GET never writes the row (it could overwrite a concurrent PUT).
        out = await run_in_threadpool(prefs_for_get, stored, deps.settings)
        return JSONResponse(out, headers={USER_HEADER: user.id})

    async def put_prefs(request: Request) -> JSONResponse:
        user = await deps.user(request)  # CSRF as for every non-GET route
        # The same policy as sends and uploads: a PUT can cost a large CSS scan.
        if deps.rate_limiter is not None and not await deps.rate_limiter(request, user):
            raise ApiError(429, "rate_limited")
        body = await json_body(request, _AnyJson)
        try:
            prefs = await run_in_threadpool(validate_prefs, body.root, deps.settings)
        except PrefsError as e:
            return JSONResponse(
                {"error": "invalid_prefs", "reason": e.code},
                status_code=400,
                headers={USER_HEADER: user.id},
            )
        # Replace what the client can see; keep what today's settings hide from it (a locked
        # accent, a theme no longer allowed, CSS while user CSS is off or that GET leaves out
        # for its size or today's rules: Ruling Q31). The visible set wins where both apply.
        # In the threadpool: an older row's CSS is scanned.
        current = await store.get_user_prefs(user.id)
        hidden = await run_in_threadpool(hidden_stored, current, deps.settings)
        stored = {**hidden, **to_stored(prefs)}  # new CSS carries RULES_VERSION
        await store.set_user_prefs(user.id, stored)
        out = await run_in_threadpool(filter_prefs, stored, deps.settings)
        return JSONResponse(out, headers={USER_HEADER: user.id})

    async def delete_prefs(request: Request) -> JSONResponse:
        # Reset appearance: the recovery path. CSRF and owner scope as for PUT, but no rate
        # limit: it is idempotent, cheap (no CSS to scan) and must always work.
        user = await deps.user(request)
        await store.set_user_prefs(user.id, {})
        return JSONResponse({}, headers={USER_HEADER: user.id})

    return [
        Route("/api/prefs", get_prefs, methods=["GET"]),
        Route("/api/prefs", put_prefs, methods=["PUT"]),
        Route("/api/prefs", delete_prefs, methods=["DELETE"]),
    ]
