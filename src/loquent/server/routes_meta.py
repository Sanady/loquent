"""Health check and public UI configuration."""

from __future__ import annotations

import logging

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ..ui import REGISTRY
from .deps import Deps

log = logging.getLogger("loquent.server")


def routes(deps: Deps) -> list[Route]:
    async def healthz(request: Request) -> JSONResponse:
        try:
            ok = await deps.store.ping()
        except Exception:
            log.exception("store ping failed")
            ok = False
        if not ok:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    async def config(request: Request) -> JSONResponse:
        # Built from an explicit allowlist: never secrets, model names or backend URLs.
        s = deps.settings
        return JSONResponse(
            {
                "app_name": s.app_name,
                "logo_url": "branding/logo" if s.logo_path is not None else None,
                "theme": dict(s.theme),
                "hide": list(s.hide),
                "auth": deps.authenticator.mode,
                "widgets": bool(deps.adapter.supports_widgets) and s.widgets,
                "attachments": bool(deps.adapter.supports_attachments)
                and deps.file_store is not None,
                "max_upload_mb": s.max_upload_mb,
                "allowed_upload_types": list(s.allowed_upload_types),
                "default_theme": s.default_theme,
                "themes": list(s.themes),
                "allow_user_css": s.allow_user_css,
                "allow_user_prefs": s.allow_user_prefs,
                "lock_tokens": list(s.lock_tokens),
                "max_user_css_kb": s.max_user_css_kb,
                "plugins": list(deps.plugins.files),
                "plugin_css": list(deps.plugins.css),
                # The widget tools plugins declare: the UI renders their calls as widgets
                # (the built-in Fallback when no plugin draws one, e.g. with ?safe=1).
                "plugin_widgets": sorted(
                    t.name for t in deps.plugins.registry.tools() if not REGISTRY.is_widget(t.name)
                ),
                # Whether any MCP server has per-user accounts to connect.
                "mcp_connections": deps.mcp is not None and deps.mcp.oauth is not None,
            }
        )

    return [
        Route("/healthz", healthz, methods=["GET"]),
        Route("/api/config", config, methods=["GET"]),
    ]
