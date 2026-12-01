"""Serve the prebuilt UI (index.html + assets), the branding files and the plugin files."""

from __future__ import annotations

import html
import logging
import os
import re
import stat
from importlib.resources import files
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from starlette.routing import Match, Route
from starlette.types import Scope

from loquent.plugins import PluginSet
from loquent.settings import Settings

# Module-level so tests can point it at a temp dir.
STATIC_DIR: Path = Path(str(files("loquent.server") / "static"))

_HEAD_RE = re.compile(r"<head(\s[^>]*)?>", re.IGNORECASE)

MISSING_UI = "UI assets missing: build with `npm run build` in frontend/"

log = logging.getLogger("loquent.server")

# Never block on a FIFO or device; never follow a symlink swapped in after startup (the
# recorded path is already fully resolved).
_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_BINARY", 0)
)
_CHUNK = 64 * 1024


def _etag(st: os.stat_result) -> str:
    return f'"{st.st_mtime_ns:x}-{st.st_size:x}"'


def _read_regular(
    path: Path, root: Path, *, head: bool, if_none_match: str | None = None
) -> tuple[bytes, os.stat_result] | None:
    """Open ``path`` once and read it from that descriptor, if it is a regular file.

    The type check and the read use the same open file, so nothing swapped in between can
    be served; any failure is None (a 404), never an exception. Nothing is read (the bytes
    are empty) for HEAD, or when ``if_none_match`` is the file's ETag (a 304).
    """
    try:
        # Defence in depth where O_NOFOLLOW is missing (Windows).
        if not path.resolve(strict=True).is_relative_to(root):
            return None
        fd = os.open(path, _OPEN_FLAGS)
    except (OSError, RuntimeError):
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        if head or if_none_match == _etag(st):
            return b"", st
        parts: list[bytes] = []
        left = st.st_size  # what fstat saw: a file growing meanwhile is not read forever
        while left > 0:
            chunk = os.read(fd, min(_CHUNK, left))
            if not chunk:
                break
            parts.append(chunk)
            left -= len(chunk)
        return b"".join(parts), st
    except OSError:
        return None
    finally:
        os.close(fd)


def warn_missing_branding(settings: Settings) -> None:
    """At startup: a configured branding file that does not exist is served as a 404."""
    for name in ("custom_css_path", "logo_path"):
        p = getattr(settings, name)
        if p is not None and not Path(p).is_file():
            log.warning("%s is set but %s is not a file; it will be served as a 404", name, p)


def _normalize(root_path: str) -> str:
    rp = root_path.strip().rstrip("/")
    return ("/" + rp.lstrip("/")) if rp else ""


class _Fallback(Route):
    """GET/HEAD catch-all for non-API paths only.

    Anything else reports no match, so unknown ``/api/*`` paths and wrong methods keep the
    router's own 404/405 JSON handling instead of being swallowed by the UI fallback.
    """

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        match, child = super().matches(scope)
        if match is not Match.FULL:
            return Match.NONE, {}
        path = child["path_params"].get("path", "")
        if path == "api" or path.startswith("api/"):
            return Match.NONE, {}
        return match, child


def routes(settings: Settings, plugins: PluginSet | None = None) -> list[Route]:
    def base_prefix(request: Request) -> str:
        return _normalize(request.scope.get("root_path", "")) or _normalize(settings.root_path)

    async def index(request: Request) -> Response:
        index_file = STATIC_DIR / "index.html"
        if not index_file.is_file():
            return PlainTextResponse(MISSING_UI, status_code=503)
        page = index_file.read_text(encoding="utf-8")
        tag = f'<base href="{html.escape(base_prefix(request), quote=True)}/">'
        page, n = _HEAD_RE.subn(lambda m: m.group(0) + tag, page, count=1)
        if not n:
            page = tag + page
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})

    async def asset(request: Request) -> Response:
        root = (STATIC_DIR / "assets").resolve()
        try:
            target = (root / request.path_params["path"]).resolve()
            ok = target.is_relative_to(root) and target.is_file()
        except (ValueError, OSError):  # e.g. a NUL byte in the path
            ok = False
        if not ok:
            raise HTTPException(404)
        return FileResponse(
            target, headers={"Cache-Control": "public, max-age=31536000, immutable"}
        )

    async def logo(request: Request) -> Response:
        p = settings.logo_path
        if p is None or not Path(p).is_file():
            raise HTTPException(404)
        return FileResponse(p)

    async def custom_css(request: Request) -> Response:
        p = settings.custom_css_path
        if p is None:
            # The page always links this stylesheet: when none is configured, an empty one
            # keeps the console clean.
            return Response("", media_type="text/css")
        if not Path(p).is_file():
            # Configured but missing is a deployment error: keep it visible as a 404 (startup
            # also logs a warning, see warn_missing_branding).
            raise HTTPException(404)
        return FileResponse(p, media_type="text/css")

    served = dict(plugins.paths) if plugins is not None else {}
    root = plugins.root if plugins is not None else None

    async def plugin_file(request: Request) -> Response:
        # Only the exact names recorded when the plugins were loaded; the request never
        # becomes part of a filesystem path. ``{file:path}`` keeps "a/b", "../x" and the
        # like here (a 404) instead of falling through to the UI.
        name = request.path_params["file"]
        target = served.get(name)
        if target is None or root is None or plugins is None:
            raise HTTPException(404)
        head = request.method == "HEAD"
        if_none_match = request.headers.get("if-none-match")
        got = await run_in_threadpool(
            _read_regular, target, root, head=head, if_none_match=if_none_match
        )
        if got is None:
            raise HTTPException(404)
        content, st = got
        headers = {
            "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff",
            "ETag": _etag(st),
        }
        if if_none_match == headers["ETag"]:
            return Response(status_code=304, headers=headers)
        if head:
            headers["Content-Length"] = str(st.st_size)
        return Response(content, media_type=plugins.media_type(name), headers=headers)

    return [
        Route("/assets/{path:path}", asset, methods=["GET", "HEAD"]),
        Route("/plugins/{file:path}", plugin_file, methods=["GET", "HEAD"]),
        Route("/branding/logo", logo, methods=["GET", "HEAD"]),
        Route("/branding/custom.css", custom_css, methods=["GET", "HEAD"]),
        _Fallback("/", index),
        _Fallback("/{path:path}", index),
    ]
