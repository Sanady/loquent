"""The public API: ``App`` (an ASGI callable) and ``serve``."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loquent.adapters.resolve import resolve_agent
from loquent.auth import (
    Authenticator,
    NoAuth,
    PasswordAuth,
    SessionManager,
    check_bind_safety,
    check_secret_key,
)
from loquent.context import PublicUser
from loquent.files import FileStore, LocalFileStore
from loquent.mcp.config import (
    MCPConfigError,
    MCPServer,
    load_mcp_config,
    require_mcp_extra,
    validate_mcp,
)
from loquent.plugins import load_plugins
from loquent.server.app import create_app
from loquent.server.deps import RateLimiter
from loquent.settings import Settings
from loquent.store.base import Store
from loquent.store.factory import open_store
from loquent.store.models import RunStatus

if TYPE_CHECKING:
    from loquent.mcp.manager import MCPManager

log = logging.getLogger("loquent.store")

# What per-user MCP servers need from a store; not in the 0.2 protocol.
_MCP_STORE_METHODS = (
    "get_mcp_secret",
    "set_mcp_secret",
    "delete_mcp_secret",
    "pop_mcp_secret",
    "list_mcp_secret_servers",
)


def _check_mcp_store(store: Store, servers: list[MCPServer]) -> None:
    """Refuse per-user servers at startup when the store has nowhere to keep their tokens."""

    def lacks(name: str) -> bool:
        # A store that subclasses the protocol inherits an empty body for what it doesn't define.
        inherited = getattr(type(store), name, None) is getattr(Store, name)
        return inherited or not callable(getattr(store, name, None))

    missing = [name for name in _MCP_STORE_METHODS if lacks(name)]
    if missing:
        names = ", ".join(repr(s.name) for s in servers)
        raise MCPConfigError(
            f"MCP server {names}: per-user accounts need a store with these methods, which "
            f"{type(store).__name__} lacks: {', '.join(missing)} (see loquent.store.Store)"
        )


def _checked(overrides: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(overrides) - set(Settings.model_fields))
    if unknown:
        raise TypeError(f"unknown setting(s): {', '.join(unknown)}")
    return overrides


def _parameter_names(fn: Callable[..., Any]) -> set[str]:
    """The parameters of ``fn``; empty when it has no readable signature."""
    kw: dict[str, Any] = {}
    if sys.version_info >= (3, 14):
        # From 3.14 on, reading a signature evaluates its annotations, which may well use names
        # imported only under TYPE_CHECKING. This format leaves those unresolved.
        import annotationlib

        kw["annotation_format"] = annotationlib.Format.FORWARDREF
    try:
        return set(inspect.signature(fn, **kw).parameters)
    except (TypeError, ValueError):
        return set()


class _LifecycleStore:
    """Makes ``init``/``close`` idempotent and reference-counted.

    ``Mount`` does not run a sub-app's lifespan, so ``App`` also initialises the store
    lazily on the first request; this keeps that from clashing with a real lifespan.

    It also lets stores written for 0.2 work: their ``finish_run`` has no ``heartbeat_at``.
    """

    def __init__(self, store: Store) -> None:
        self._store = store
        self._users = 0
        self._ready = False
        self._lock = asyncio.Lock()
        self._checks_heartbeat: bool | None = None  # decided once, when the store is ready

    def _takes_heartbeat(self) -> bool:
        if self._checks_heartbeat is None:
            # It has to be there by name: a bare **kwargs may just pass it on to an older store.
            self._checks_heartbeat = "heartbeat_at" in _parameter_names(self._store.finish_run)
            if not self._checks_heartbeat:
                log.warning(
                    "%s.finish_run does not accept heartbeat_at; add it (see loquent.store.Store) "
                    "to close a rare race in which a retried run repeats what a stalled one does",
                    type(self._store).__name__,
                )
        return self._checks_heartbeat

    async def finish_run(
        self,
        run_id: str,
        status: RunStatus,
        error: str | None = None,
        *,
        heartbeat_at: datetime | None = None,
    ) -> None:
        if heartbeat_at is not None and self._takes_heartbeat():
            await self._store.finish_run(run_id, status, error, heartbeat_at=heartbeat_at)
        else:
            await self._store.finish_run(run_id, status, error)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    async def _start(self) -> None:
        """Open and check the store once. Ready only when both worked, so a failure repeats."""
        if self._ready:
            return
        await self._store.init()
        try:
            self._takes_heartbeat()  # here, so that any warning comes at startup
        except BaseException:
            await self._store.close()
            raise
        self._ready = True

    async def init(self) -> None:
        async with self._lock:
            await self._start()
            self._users += 1

    async def ensure(self) -> None:
        async with self._lock:
            await self._start()

    async def close(self) -> None:
        async with self._lock:
            self._users = max(0, self._users - 1)
            if self._users == 0 and self._ready:
                await self._store.close()
                self._ready = False


class App:
    def __init__(
        self,
        agent: Any,
        *,
        settings: Settings | None = None,
        store: Store | None = None,
        file_store: FileStore | None = None,
        authenticator: Authenticator | None = None,
        rate_limiter: RateLimiter | None = None,
        mcp_servers: list[MCPServer] | None = None,
        tool_limiter: Callable[[PublicUser | None, str, str], Awaitable[bool]] | None = None,
        **overrides: Any,
    ) -> None:
        if settings is None:
            settings = Settings(**_checked(overrides))
        elif overrides:
            _checked(overrides)
            settings = Settings.model_validate({**settings.model_dump(), **overrides})
        check_secret_key(settings)
        self.settings = settings
        # Read once, here: a broken plugin tools file stops startup with its name.
        self.plugins = load_plugins(settings.plugins_dir)
        adapter = resolve_agent(
            agent,
            model=settings.model,
            api_key=settings.api_key.get_secret_value() if settings.api_key else None,
        )
        if store is None:
            store = open_store(settings.store_url)
        if file_store is None:
            file_store = LocalFileStore(Path(settings.files_dir))
        if authenticator is None:
            authenticator = (
                NoAuth(allow_remote=settings.insecure_no_auth)
                if settings.auth == "none"
                else PasswordAuth(SessionManager(settings.effective_secret()))
            )
        self.tool_limiter = tool_limiter
        servers = list(mcp_servers or [])
        if settings.mcp_config is not None:
            servers = [*load_mcp_config(settings.mcp_config, os.environ), *servers]
        self.mcp_servers: list[MCPServer] = servers
        if servers:
            require_mcp_extra()
            validate_mcp(
                servers,
                settings,
                auth_kind=(
                    "none"
                    if isinstance(authenticator, NoAuth)
                    else "password"
                    if isinstance(authenticator, PasswordAuth)
                    else "custom"
                ),
                insecure_no_auth=settings.insecure_no_auth,
            )
        self._store = _LifecycleStore(store)
        # The MCP manager (and so the SDK) is imported only when servers are configured.
        self.mcp: MCPManager | None = None
        if servers:
            from loquent.mcp.manager import MCPManager

            secrets = None
            if per_user := [s for s in servers if s.per_user]:
                _check_mcp_store(store, per_user)
                # validate_mcp ensured a stable secret_key
                from loquent.mcp.secrets import MCPSecrets, SecretBox

                secrets = MCPSecrets(self._store, SecretBox(settings.effective_secret()))
            self.mcp = MCPManager(
                servers,
                secrets,
                settings,
                elicitation=adapter.supports_widgets and settings.widgets,
            )
        self._app = create_app(
            adapter,
            settings,
            self._store,
            file_store,
            authenticator,
            rate_limiter,  # type: ignore[arg-type]
            plugins=self.plugins,
            mcp=self.mcp,
            tool_limiter=tool_limiter,
        )

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        """Run startup/shutdown by hand, for hosts that don't forward lifespan events."""
        async with self._app.router.lifespan_context(self._app):
            yield

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            await self._store.ensure()
        await self._app(scope, receive, send)


def prepare(agent: Any, **overrides: Any) -> tuple[App, Settings]:
    """Validate settings and bind safety and build the ``App``, without starting a server."""
    settings = Settings(**_checked(overrides))
    check_bind_safety(settings)
    return App(agent, settings=settings), settings


def run(app: App, settings: Settings) -> None:
    import uvicorn

    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        proxy_headers=True,
        forwarded_allow_ips=",".join(settings.forwarded_allow_ips),
    )


def serve(agent: Any, **overrides: Any) -> None:
    """Build an ``App`` from ``agent`` and run it with uvicorn."""
    run(*prepare(agent, **overrides))
