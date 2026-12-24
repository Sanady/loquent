"""MCP connections: one SDK client session per (server, identity), tool listing and calls.

Imported only once MCP servers are configured, so the SDK imports below never reach a base
install.

- **Sessions** are created lazily and run in a task of their own (the SDK's client is an
  anyio context manager that must be entered and left by one task). A broken session is
  retired, and the next use opens a fresh one, so a crashed stdio child is recreated once on
  the next call. One unused for ten minutes is closed, never with a call in flight. After a
  failed connect, listings skip that server for 30 seconds.
- **stdio children** get ``PATH`` plus the configured ``env`` and nothing else, except on
  Windows, where a few system variables are kept too (``stdio_env``). Their stderr goes to the ``loquent.mcp`` log at debug level. ``aclose()`` stops them.
- **HTTP servers** use the SDK's ``httpx2`` client with the configured static headers, an app
  ``client_credentials`` provider, the signed-in user's own token (``loquent.mcp.oauth``), or
  the developer's ``httpx2.Auth``. App OAuth tokens are cached in memory per replica and never
  stored; per-user tokens are only ever read from the store.
- **Tool lists** are cached per session for five minutes, and outdated by ``list_changed`` and by
  every gap in hearing about changes. A session has at most one listing under way.
- **Errors** never raise out of ``tools_for`` or ``call``: an unreachable server is skipped
  with one warning per server per minute, and a failed call is an error ``ToolOutcome``.
- **Secrets** are masked in every outcome (the calling server's and user's own) and in every log
  line (all of them); see ``loquent.mcp.redact``.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import fnmatch
import hashlib
import hmac
import itertools
import json
import logging
import math
import os
import re
import secrets as pysecrets
import sys
import threading
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, TextIO

import anyio
import httpx2
import mcp.types as mt
from mcp import Client
from mcp.client.auth.extensions.client_credentials import ClientCredentialsOAuthProvider
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.client.subscriptions import ListenNotSupportedError
from mcp.shared.exceptions import MCPError
from pydantic import TypeAdapter, ValidationError
from pydantic_core import PydanticSerializationError, to_json

from loquent.mcp.config import CustomAuth, MCPServer, OAuthApp, OAuthUser
from loquent.mcp.elicit import MAX_REQUESTS, MAX_STRING
from loquent.mcp.oauth import (
    OAuthUnavailable,
    RefusalNote,
    UserOAuth,
    UserTokenAuth,
    note_refusals,
    pass_on_refusal,
)
from loquent.mcp.paused import UNAVAILABLE
from loquent.mcp.redact import (
    Redactor,
    TooLarge,
    authorization_secrets,
    check_size,
    install_log_filter,
    server_secrets,
)
from loquent.mcp.results import (
    NoConnection,
    ServerFailed,
    ToolOutcome,
    error_outcome,
    outcome_steps,
    prompt_steps,
    read_steps,
)
from loquent.mcp.spelling import Steps, in_slices

if TYPE_CHECKING:
    from loquent.mcp.secrets import MCPSecrets
    from loquent.settings import Settings

log = logging.getLogger("loquent.mcp")

Approval = Literal["auto", "ask", "deny"]
BAD_ARGUMENTS = "The tool arguments were not a valid JSON object."
TOOL_TTL_S = 300.0
WARN_EVERY_S = 60.0
CLOSE_TIMEOUT_S = 10.0
IDLE_TIMEOUT_S = 600.0
IDLE_CHECK_S = 15.0
CONNECT_COOLDOWN_S = 30.0
# Changing credentials remembered per server for masking results: app OAuth tokens rotate
# slowly; a custom auth may sign every request afresh.
APP_TOKENS_KEPT = 4
CUSTOM_CREDENTIALS_KEPT = 64
LISTEN_BACKOFF_MAX_S = 60.0
# What model APIs accept as a tool name (OpenAI: ^[a-zA-Z0-9_-]{1,64}$).
_EXPOSED_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MAX_PAGES = 50
_MAX_NAMED = 20  # tools with a bad name that one listing logs one by one
_MAX_MESSAGE = 300  # of a failure that a server describes
_MAX_WARNING = 2000


@dataclass(frozen=True)
class Identity:
    """Whose credentials a session uses: the app's, or one chat user's (per-user servers)."""

    user_id: str | None = None

    @classmethod
    def app(cls) -> Identity:
        return cls(None)

    @classmethod
    def user(cls, user_id: str) -> Identity:
        if not user_id:
            raise ValueError("user_id must be a non-empty string")
        return cls(user_id)


@dataclass
class MCPTool:
    server: str
    name: str
    exposed: str
    description: str
    input_schema: dict
    approval: Approval
    reason: str = field(default="", repr=False, compare=False)  # for ``approval``, if not obvious


def can_be_called(exposed: str) -> bool:
    """Whether model APIs accept ``exposed`` as a tool name."""
    return _EXPOSED_RE.fullmatch(exposed) is not None


def _as_tool(server: MCPServer, t: mt.Tool) -> MCPTool:
    approval, reason = explain_approval(server, t.name, t.annotations)
    return MCPTool(
        server=server.name,
        name=t.name,
        exposed=f"{server.name}__{t.name}",
        description=t.description or "",
        input_schema=dict(t.input_schema or {}),
        approval=approval,
        reason=reason,
    )


def _masked_tools(tools: list[mt.Tool], redactor: Redactor) -> Steps[list[mt.Tool]]:
    """``tools`` with their descriptions and titles masked. Calls need the rest as it is."""
    out = []
    for t in tools:
        update: dict[str, Any] = {}
        for key in ("description", "title"):
            if text := getattr(t, key):
                update[key] = yield from redactor.redacting(text)
        if t.annotations is not None and t.annotations.title:
            title = yield from redactor.redacting(t.annotations.title)
            update["annotations"] = t.annotations.model_copy(update={"title": title})
        out.append(t.model_copy(update=update))
        yield
    return out


def _questions(result: mt.InputRequiredResult, redactor: Redactor) -> Steps[list[dict]]:
    """What the server asks for, masked. One that nobody could answer anyway loses its content.

    The keys go back to the server, so they stay as they are.
    """
    out, room = [], MAX_REQUESTS
    for key, req in (result.input_requests or {}).items():
        yield
        try:
            yield from check_size(req, room, MAX_STRING)
            body = req.model_dump(mode="json", by_alias=True, exclude_none=True)
            body = yield from redactor.redacting_value(body, room, MAX_STRING)
            room -= len(json.dumps(body))
        except TooLarge:
            body = {"method": req.method}
        out.append({"key": key, **body})
    return out


def _matches(name: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, g) for g in globs)


async def _no_open_call(_ctx: Any, _params: Any) -> mt.ErrorData:
    """Questions only come as results (MRTR); no call is kept open for one."""
    return mt.ErrorData(code=mt.INVALID_REQUEST, message="Ask with an input_required result")


def _declare_elicitation(client: Client) -> bool:
    """Declare elicitation, but only to a server that speaks a protocol version with MRTR.

    The SDK declares it to every server when given a callback, and an older one would then ask
    while its call stays open. So it is added once the version is known: requests to a modern
    server each carry the capabilities, and adopting the same discovery again renews them. The
    attribute is private to the SDK; False when it is gone, and then nothing was declared.
    """
    session = client.session
    if session.discover_result is None:
        return True
    if not hasattr(session, "_elicitation_callback"):
        return False
    session._elicitation_callback = _no_open_call
    session.adopt(session.discover_result)
    return True


_CALL_RESULT: TypeAdapter[Any] = TypeAdapter(mt.CallToolResult | mt.InputRequiredResult)


async def _call_tool(
    client: Client, tool: str, args: dict, input_responses: Any, request_state: str | None
) -> Any:
    """Send a ``tools/call``, and return whatever the tool gave back.

    Not ``ClientSession.call_tool``: that raises, once the tool has run, if the result doesn't fit
    the output schema of the latest listing. The schema may have changed since, before or after
    the tool ran, and an agent that is told of a failure may run the tool again. It may also list
    the tools by itself, at the same time as ``MCPManager._fetch_tools``. Results only become
    text for the agent, so nothing here depends on the schema.
    """
    params = mt.CallToolRequestParams(
        name=tool, arguments=args, input_responses=input_responses, request_state=request_state
    )
    return await client.session.send_request(mt.CallToolRequest(params=params), _CALL_RESULT)


def _read_only(annotations: Any) -> bool:
    if annotations is None:
        return False
    if isinstance(annotations, dict):
        value = annotations.get("readOnlyHint", annotations.get("read_only_hint"))
    else:
        value = getattr(annotations, "read_only_hint", None)
    return value is True


def resolve_approval(server: MCPServer, tool_name: str, annotations: Any) -> Approval:
    """Whether a tool runs by itself, needs the user's approval, or is not available.

    1. A ``tools.deny`` match is ``deny``.
    2. A ``tools.ask`` match is ``ask``, even when the tool is not on ``tools.allow``.
    3. With a non-empty ``tools.allow``, a tool it doesn't match is ``deny``. A match only
       makes the tool available; it is not an approval.
    4. ``server.approval``, when set.
    5. ``readOnlyHint: true`` is ``auto``.
    6. Anything else is ``ask``.

    Globs are case-sensitive ``fnmatch`` patterns.
    """
    return explain_approval(server, tool_name, annotations)[0]


def explain_approval(server: MCPServer, tool_name: str, annotations: Any) -> tuple[Approval, str]:
    """``resolve_approval``, and why; no reason where it is just the server's ``approval``."""
    rules = server.tools
    if _matches(tool_name, rules.deny):
        return "deny", "matches tools.deny"
    if _matches(tool_name, rules.ask):
        return "ask", "matches tools.ask"
    if rules.allow and not _matches(tool_name, rules.allow):
        return "deny", "not in tools.allow"
    if server.approval is not None:
        return server.approval, ""
    if _read_only(annotations):
        return "auto", "marked read-only by the server"
    also = "; tools.allow approves nothing" if rules.allow else ""
    return "ask", f"not marked read-only by the server{also}"


class _Moved(Exception):
    """The user's connection is no longer the one the call was approved for."""


class _Unavailable(Exception):
    """A session could not be opened; the message is already redacted."""


class _NoListing(_Unavailable):
    """The session is fine as far as anyone knows, but its tools could not be listed."""


@dataclass
class _Phase:
    """What a call is doing, for when it times out."""

    relisting: bool = False  # finding out what its tool's rules are by now


# --- stdio environment ------------------------------------------------------------------

_MINIMAL_ENV: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "loquent_mcp_minimal_env", default=False
)


# Without these, most Windows programs (Python included) fail to start or find their tools.
_WINDOWS_ENV = ("SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP")


def stdio_env(server: MCPServer) -> dict[str, str]:
    """A stdio child's whole environment: ``PATH`` plus the configured ``env``.

    On Windows it also keeps SYSTEMROOT, SYSTEMDRIVE, COMSPEC, PATHEXT, TEMP and TMP where they
    are set. The configured ``env`` wins; names there are case-insensitive, so ``Path``
    replaces ``PATH``.
    """
    env = {"PATH": os.environ.get("PATH", os.defpath)}
    if sys.platform == "win32":
        env.update({n: os.environ[n] for n in _WINDOWS_ENV if n in os.environ})
        configured = {n.upper() for n in server.env}
        env = {n: v for n, v in env.items() if n not in configured}
    return {**env, **server.env}


def _guard_stdio_env() -> None:
    """Make the SDK's inherited-env default empty for Loquent's own spawns.

    The SDK merges HOME, USER, SHELL, TERM and LOGNAME into every child's env. Loquent's
    rule is ``stdio_env`` and nothing more, so the SDK default is wrapped: inside
    a Loquent session task (``_MINIMAL_ENV`` set) it is empty, and everyone else still gets
    the SDK's behaviour. The context variable is per task, so concurrent spawns are safe.
    """
    from mcp.client import stdio as sdk_stdio

    current = sdk_stdio.get_default_environment
    if getattr(current, "_loquent_guard", False):
        return

    def guarded() -> dict[str, str]:
        return {} if _MINIMAL_ENV.get() else current()

    guarded._loquent_guard = True  # type: ignore[attr-defined]
    sdk_stdio.get_default_environment = guarded  # type: ignore[assignment]


_STDERR_CHUNK = 65_536  # a longer line is read in parts


class StderrThread(threading.Thread):
    """Logs a child's stderr line by line at debug level, masked."""

    def __init__(self, server: str, fd: int, redactor: Redactor) -> None:
        super().__init__(name=f"mcp-stderr-{server}", daemon=True)
        self.server = server
        self.stream = redactor.stream()  # a secret can have several lines
        self._fd = fd

    def run(self) -> None:
        rest = b""
        with os.fdopen(self._fd, "rb") as f:
            while line := f.readline(_STDERR_CHUNK):
                text, rest = self.stream.decode(rest + line, final=line.endswith(b"\n"))
                self._log(self.stream.feed(text))
        text, _ = self.stream.decode(rest, final=True)
        self._log(self.stream.feed(text) + self.stream.flush())

    def _log(self, masked: str) -> None:
        for text in filter(None, map(str.rstrip, masked.split("\n"))):
            log.debug("mcp server %r stderr: %s", self.server, text,
                      extra={"mcp_stderr_of": self.server})  # fmt: skip


def _stderr_to_log(server: str, redactor: Redactor) -> TextIO:
    """A pipe for a child's stderr; a daemon thread logs what comes through it."""
    read_fd, write_fd = os.pipe()
    StderrThread(server, read_fd, redactor).start()
    return os.fdopen(write_fd, "w")


# --- app OAuth token storage --------------------------------------------------------------


class _MemoryTokens:
    """The SDK's ``TokenStorage``, in memory: one per server, per replica, never persisted."""

    def __init__(self, *redactors: Redactor) -> None:
        self._redactors = redactors
        self._tokens: Any = None
        self._client: Any = None

    def __repr__(self) -> str:
        return "_MemoryTokens(***)"

    async def get_tokens(self) -> Any:
        return self._tokens

    async def set_tokens(self, tokens: Any) -> None:
        self._tokens = tokens
        for redactor in self._redactors:
            redactor.add_rotating(getattr(tokens, "access_token", None))
            redactor.add_rotating(getattr(tokens, "refresh_token", None))

    async def get_client_info(self) -> Any:
        return self._client

    async def set_client_info(self, client_info: Any) -> None:
        self._client = client_info


# --- sessions -----------------------------------------------------------------------------


# Numbers what happens to lists of tools, in order, across all sessions.
_moments = itertools.count(1)


@dataclass(frozen=True)
class _Use:
    """When a use of a session's tools began. See ``MCPManager._current``."""

    since: int  # the moment of the last thing that may have changed them
    at: float  # by the manager's clock


class _Listing:
    """One listing of a session's tools, from its start on."""

    def __init__(self, started: int) -> None:
        self.started = started
        self.tools: list[mt.Tool] = []
        self.at: float | None = None  # when the list was complete
        self.task: asyncio.Task[None]
        self.note: RefusalNote | None = None


class _Conn:
    def __init__(self, server: MCPServer, key: tuple[str, str], cid: str | None = None) -> None:
        self.server = server
        self.key = key
        self.cid = cid  # per-user servers: the stored connection this session belongs to
        self.client: Client | None = None
        self.ready = asyncio.Event()
        self.closing = asyncio.Event()
        # Around the whole session, and the only thing that may cut its connecting short. The SDK
        # shields the stopping of a child from this, but not from a cancelled task.
        self.scope = anyio.CancelScope()
        self.error: str | None = None
        self.dead = False
        self.task: asyncio.Task[None] | None = None
        self.listed: _Listing | None = None  # the latest one that worked
        # The latest one; until its task is done, no other starts. The SDK keeps what the last
        # reply says about the tools, so replies must not come in another order than requests.
        self.listing: _Listing | None = None
        # When the server last said that its tools changed, and when it last did or may have done
        # so unheard. See ``MCPManager._current``.
        self.last_change = self.last_event = next(_moments)
        self.users = 0  # listings and calls using the session right now
        self.last_used = 0.0
        self.user_tokens: Redactor | None = None  # keeps the user's entry in the manager alive

    @property
    def alive(self) -> bool:
        if self.dead or self.closing.is_set() or (self.task is not None and self.task.done()):
            return False
        # Best effort: the SDK marks its dispatcher closed when the transport ends (a stdio
        # child exited, an HTTP stream dropped). Not public API, so a missing attribute
        # just means "assume alive"; the call path retires a broken session anyway.
        session = getattr(self.client, "_session", None)
        return not getattr(getattr(session, "_dispatcher", None), "_closed", False)

    def invalidate(self) -> None:
        """The server said that its tools changed."""
        self.last_change = self.last_event = next(_moments)

    def missed(self) -> None:
        """The tools may change, or have changed, without Loquent hearing of it."""
        self.last_event = next(_moments)


def _leaves(exc: BaseException) -> Iterator[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            yield from _leaves(inner)
    else:
        yield exc


def _broken(exc: BaseException) -> bool:
    """Whether a call failure means the session itself is unusable."""
    if isinstance(exc, MCPError):
        return exc.code == mt.CONNECTION_CLOSED
    if isinstance(exc, _NoListing):
        return False
    # Local encoding errors say nothing about the session, which other calls may be using.
    return not isinstance(exc, ValidationError | PydanticSerializationError | UnicodeError)


def encodable(value: Any) -> bool:
    """Whether the SDK can send ``value`` as JSON.

    A message it can't encode (a lone surrogate, say, or very deep nesting) ends the stdio
    session for everyone sharing it, so this is checked before anything is sent.
    """
    try:
        # Nested as deep as a request puts it, and then some: the encoder has a depth limit.
        for _ in range(8):
            value = [value]
        to_json(value)
    except (ValueError, RecursionError):  # PydanticSerializationError is a ValueError
        return False
    return True


def _error_label(exc: BaseException) -> str:
    """The type of ``exc``, and its code: messages can quote a call's arguments."""
    if isinstance(exc, _Unavailable):
        return str(exc)  # Loquent's own text about the connection
    leaf = next((e for e in _leaves(exc) if not isinstance(e, asyncio.CancelledError)), exc)
    name = type(leaf).__name__
    return f"{name} (code {leaf.code})" if isinstance(leaf, MCPError) else name


def _version() -> str:
    try:
        from importlib.metadata import version

        return version("loquent")
    except Exception:  # noqa: BLE001
        return "0"


class MCPManager:
    def __init__(
        self,
        servers: list[MCPServer],
        secrets: MCPSecrets | None,
        settings: Settings,
        *,
        clock: Callable[[], float] = time.monotonic,
        elicitation: bool = False,
    ) -> None:
        """``elicitation``: tell servers that they may ask the user questions (with MRTR)."""
        self._clock = clock
        self._servers = {s.name: s for s in servers}
        self._secrets = secrets
        self.settings = settings
        # For logs: everything. For outcomes: per server, and per user while one is in use.
        self._redactor = Redactor(v for s in servers for v in server_secrets(s))
        self._server_secrets = {
            s.name: Redactor(
                server_secrets(s),
                keep=CUSTOM_CREDENTIALS_KEPT if isinstance(s.auth, CustomAuth) else APP_TOKENS_KEPT,
            )
            for s in servers
        }
        self._user_tokens: weakref.WeakValueDictionary[str, Redactor] = (
            weakref.WeakValueDictionary()
        )
        self._conns: dict[tuple[str, str], _Conn] = {}
        self._owners: set[asyncio.Task[None]] = set()
        self._jobs: set[asyncio.Task[Any]] = set()
        self._oauth: dict[str, httpx2.Auth] = {}
        self._listed: dict[str, tuple[str, str]] = {}
        self._collided: set[str] = set()
        self._warned: dict[str, float] = {}
        self._said: set[str] = set()
        self._elicitation = elicitation
        # Session key -> the listing under way for a server that overran the budget. It stays
        # until a listing succeeds, and until then nobody waits for that server.
        self._lagging: dict[tuple[str, str], asyncio.Task[Any]] = {}
        # Session key -> (when the connect failed, the error, the user's connection id).
        self._refused: dict[tuple[str, str], tuple[float, str, str | None]] = {}
        self._client_info = mt.Implementation(name="loquent", version=_version())
        # Per-user sign-in; None when no server needs it.
        self.oauth: UserOAuth | None = None
        if secrets is not None and any(s.per_user for s in servers):
            self.oauth = UserOAuth(
                servers,
                secrets,
                settings,
                self._redactor,
                on_change=self._drop_user_session,
                on_secret=self._remember_user_token,
                clock=clock,
            )
        install_log_filter()
        _guard_stdio_env()

    def __repr__(self) -> str:
        return f"MCPManager({', '.join(self._servers)})"

    # -- public API ---------------------------------------------------------------------

    async def tools_for(
        self, identity: Identity, *, connected_only: bool = True, budget_s: float = 2.0
    ) -> list[MCPTool]:
        """The tools of every reachable server for ``identity``, namespaced and resolved.

        Servers that do not answer within ``budget_s`` are skipped (their connection keeps
        trying in the background, and until it succeeds later listings skip them at once);
        failures are logged, never raised. A per-user server this
        user has not connected has no tools to list; ``connected_only=False`` only skips the
        check up front.
        """
        now = self._clock()
        uses = {s.name: _Use(self._heard(self._session_key(s, identity)), now)
                for s in self._servers.values()}  # fmt: skip
        servers = [
            s
            for s in self._servers.values()
            if not s.per_user
            or (
                identity.user_id is not None
                and (not connected_only or await self._seems_connected(identity, s))
            )
        ]
        jobs: dict[str, asyncio.Task[Any]] = {}
        waiting: list[asyncio.Task[Any]] = []
        for s in servers:
            key = self._session_key(s, identity)
            job = self._lagging.get(key)
            if job is None:
                job = self._job(self._list(s, identity))
                waiting.append(job)
            elif job.done():  # that attempt failed: try again, still without waiting for it
                job = self._lag(key, self._job(self._list(s, identity)))
            jobs[s.name] = job
        if waiting:
            await asyncio.wait(waiting, timeout=budget_s)
        listed: list[tuple[MCPServer, list[mt.Tool]]] = []
        for s in servers:
            job = jobs[s.name]
            if not job.done() and job in waiting:
                self._lag(self._session_key(s, identity), job)
            exc = job.exception() if job.done() and not job.cancelled() else None
            if isinstance(exc, NoConnection):
                continue
            if exc is not None:
                self._warn(s.name, f"mcp server {s.name!r} is unavailable "
                           f"({self._describe(exc)}); its tools are skipped")  # fmt: skip
            # An earlier use's job may have a list that this use can't take. The next use waits
            # for one of its own.
            elif (
                job.done()
                and not job.cancelled()
                and self._current(found := job.result(), uses[s.name])
            ):
                listed.append((s, found.tools))
            else:
                self._warn(s.name, f"mcp server {s.name!r} did not answer within {budget_s:g} s; "
                           "its tools are skipped")  # fmt: skip
        return self._expose(listed)

    async def call(
        self,
        identity: Identity,
        exposed: str,
        args: dict,
        *,
        input_responses: dict | None = None,
        request_state: str | None = None,
        allow_ask: bool = True,
        connection: str | None = None,
        target: tuple[str, str] | None = None,
    ) -> ToolOutcome:
        """Run one tool. Never raises: failures, timeouts and unknown tools are error outcomes.

        With ``allow_ask=False`` a tool that resolves to ``ask`` at call time is refused, so
        one that stopped being read-only after it was offered can't run unapproved. With
        ``connection`` (see ``connection_id``), the call only runs over that connection of the
        user's; otherwise nothing runs and the outcome is ``moved``. ``target`` is the server and
        tool, when the caller knows them better than ``exposed`` can say. The caller
        logs the call (``MCPLoop.execute``).
        """
        found = (self._servers[target[0]], target[1]) if target else self._resolve(exposed)
        if found is None:
            return error_outcome(UNAVAILABLE)
        server, tool = found
        if server.per_user and identity.user_id is None:
            return error_outcome(UNAVAILABLE)
        if not encodable([args, input_responses, request_state]):
            return error_outcome(BAD_ARGUMENTS)
        phase = _Phase()
        try:
            async with asyncio.timeout(server.timeout_s):
                return await self._call(server, identity, tool, args, input_responses,
                                        request_state, allow_ask, connection,
                                        phase)  # fmt: skip
        except _Moved:
            return replace(error_outcome(UNAVAILABLE), moved=True)
        except TimeoutError:
            if phase.relisting:  # not run: nobody knows yet whether it may
                self._warn_unlisted(server, "timed out")
                return error_outcome(UNAVAILABLE)
            return error_outcome(f"The MCP tool {exposed} timed out after {server.timeout_s:g} s.")
        except NoConnection:
            return error_outcome(f"The MCP server {server.name!r} is not connected.")
        except Exception as exc:  # noqa: BLE001  (a tool call must never crash the run)
            log.warning("mcp server %r: calling %s failed: %s", server.name, tool,
                        _error_label(exc))  # fmt: skip
            text = self._describe(exc, self._outcome_redactor(server, identity, shapes=True))
            return error_outcome(f"The MCP server {server.name!r} failed: {text}")

    async def tools_on(self, identity: Identity, server: str) -> list[MCPTool]:
        """One server's tools, waiting for it as long as a call would.

        Raises ``NoConnection`` or ``ServerFailed``.
        """
        s = self._servers[server]
        with self._failures(s, identity):
            found = await self._list(s, identity, listing=False)
            return [_as_tool(s, t) for t in found.tools]

    async def resources(self, identity: Identity, server: str) -> list[dict]:
        return await self._listing(
            identity, server, "resources", lambda c, cursor: c.list_resources(cursor=cursor)
        )

    async def prompts(self, identity: Identity, server: str) -> list[dict]:
        return await self._listing(
            identity, server, "prompts", lambda c, cursor: c.list_prompts(cursor=cursor)
        )

    async def read(self, identity: Identity, server: str, uri: str) -> ToolOutcome:
        """Read a resource. Failures are error outcomes, but for ``NoConnection``."""
        s = self._servers[server]
        redactor = self._outcome_redactor

        async def fetch(client: Client) -> Any:
            result = await client.session.read_resource(uri, allow_input_required=True)
            if isinstance(result, mt.InputRequiredResult):
                return result
            return await in_slices(read_steps(result, max_bytes=s.max_result_kb * 1024,
                                              redactor=redactor(s, identity)))  # fmt: skip

        try:
            return await self._request(identity, server, fetch)
        except ServerFailed as exc:
            return error_outcome(str(exc))

    async def prompt(self, identity: Identity, server: str, name: str, args: dict) -> list[dict]:
        s = self._servers[server]
        redactor = self._outcome_redactor

        async def fetch(client: Client) -> Any:
            result = await client.session.get_prompt(name, args, allow_input_required=True)
            if isinstance(result, mt.InputRequiredResult):
                return result
            return await in_slices(prompt_steps(result, max_bytes=s.max_result_kb * 1024,
                                                redactor=redactor(s, identity)))  # fmt: skip

        return await self._request(identity, server, fetch)

    async def _listing(
        self, identity: Identity, server: str, what: str, page: Callable[[Client, Any], Any]
    ) -> list[dict]:
        """Everything in a paged list, masked, as far as the server's result cap allows."""
        s = self._servers[server]
        out: list[dict] = []

        def keep(items: list[Any], left: int) -> Steps[int]:
            """Add ``items`` to ``out``; return how many bytes are left, below 0 if they ran out."""
            redactor = self._outcome_redactor(s, identity)
            for item in items:
                try:
                    yield from check_size(item, left + 1000)  # it also counts what is not sent
                    body = item.model_dump(mode="json", by_alias=True, exclude_none=True)
                    body = yield from redactor.redacting_value(body, left)
                except TooLarge:
                    return -1
                left -= len(json.dumps(body, ensure_ascii=False).encode(errors="replace"))
                if left < 0:
                    break
                out.append(body)
            return left

        async def fetch(client: Client) -> int:
            cursor, left = None, s.max_result_kb * 1024
            for _ in range(_MAX_PAGES):
                result = await page(client, cursor)
                left = await in_slices(keep(getattr(result, what), left))
                cursor = result.next_cursor
                if not cursor or left < 0:
                    break
            return left

        if await self._request(identity, server, fetch) < 0:
            self._warn(f"{what}:{server}", f"mcp server {server!r}: its list of {what} is over "
                       f"{s.max_result_kb} KB; the rest is left out")  # fmt: skip
        return out

    async def _request(
        self, identity: Identity, server: str, send: Callable[[Client], Awaitable[Any]]
    ) -> Any:
        """Send something other than a tool call, under the same connection and timeout rules."""
        s = self._servers[server]
        with self._failures(s, identity):
            async with (
                asyncio.timeout(s.timeout_s),
                self._session(s, identity) as conn,
                self._retiring(conn, identity),
            ):
                assert conn.client is not None
                result = await send(conn.client)
        if isinstance(result, mt.InputRequiredResult):
            raise ServerFailed(f"The MCP server {server!r} asked a question, which only works "
                               "in a tool call.")  # fmt: skip
        return result

    @contextlib.contextmanager
    def _failures(self, server: MCPServer, identity: Identity) -> Iterator[None]:
        """Turn whatever goes wrong into ``ServerFailed`` with a masked message."""
        try:
            yield
        except NoConnection:
            raise
        except TimeoutError:
            raise ServerFailed(
                f"The MCP server {server.name!r} timed out after {server.timeout_s:g} s."
            ) from None
        except Exception as exc:  # noqa: BLE001
            log.warning("mcp server %r: a request failed: %s", server.name, _error_label(exc))
            text = self._describe(exc, self._outcome_redactor(server, identity, shapes=True))
            raise ServerFailed(f"The MCP server {server.name!r} failed: {text}") from None

    def _lag(self, key: tuple[str, str], job: asyncio.Task[Any]) -> asyncio.Task[Any]:
        """Remember ``job`` as a listing nobody waits for, until it succeeds."""
        self._lagging[key] = job

        def done(t: asyncio.Task[Any]) -> None:
            if self._lagging.get(key) is t and (t.cancelled() or t.exception() is None):
                del self._lagging[key]

        job.add_done_callback(done)
        return job

    async def _seems_connected(self, identity: Identity, server: MCPServer) -> bool:
        """``is_connected`` for listings: one unreadable connection must not hide the rest."""
        try:
            return await self.is_connected(identity, server)
        except Exception as exc:  # noqa: BLE001
            self._warn(server.name, f"mcp server {server.name!r}: could not read the user's "
                       f"connection ({type(exc).__name__}); its tools are skipped")  # fmt: skip
            return False

    async def is_connected(self, identity: Identity, server: str | MCPServer) -> bool:
        """App-wide servers are always connected; for a per-user one the stored tokens decide."""
        server = server if isinstance(server, str) else server.name
        s = self._servers.get(server)
        if s is None:
            return False
        if not s.per_user:
            return True
        if identity.user_id is None or self.oauth is None:
            return False
        return await self.oauth.status(s, identity.user_id) == "connected"

    async def connection_id(self, identity: Identity, server: str) -> str | None:
        """What names the user's connection to a per-user server; None when not connected.

        Empty for an app-wide server, which has none and is always connected.
        """
        s = self._servers.get(server)
        if s is None:
            return None
        if not s.per_user:
            return ""
        if identity.user_id is None or self.oauth is None:
            return None
        return await self.oauth.connection_id(s, identity.user_id)

    def fingerprint(self, server: str, connection: str, *, salt: str | None = None) -> str:
        """What an approval is bound to: the server's address and the user's connection to it.

        A URL can hold secrets and browsers see this, so it is a keyed hash. Every replica with
        the same config and ``secret_key`` can check it. Without a ``secret_key`` the key is
        random per process: after a restart, cards that are still open ask again once answered.
        """
        s = self._servers[server]
        salt = salt or pysecrets.token_hex(16)
        key = self.settings.effective_secret()
        bound = json.dumps(["loquent-approval", salt, s.name, s.url, s.command, s.args, connection])
        return f"{salt}:{hmac.new(key.encode(), bound.encode(), hashlib.sha256).hexdigest()}"

    def matches(self, fingerprint: Any, server: str, connection: str) -> bool:
        """Whether ``fingerprint`` was made for this server and connection as they are now."""
        salt, _, digest = fingerprint.partition(":") if isinstance(fingerprint, str) else ("",) * 3
        if not salt or not digest or server not in self._servers:
            return False
        now = self.fingerprint(server, connection, salt=salt)
        return hmac.compare_digest(now.encode(), fingerprint.encode())

    async def unconnected(self, identity: Identity) -> list[str]:
        """The per-user servers this user has to connect (or connect again) first."""
        if identity.user_id is None:
            return []
        return [
            s.name
            for s in self._servers.values()
            if s.per_user and not await self.is_connected(identity, s)
        ]

    @property
    def servers(self) -> dict[str, MCPServer]:
        return self._servers

    def server_of(self, exposed: str) -> MCPServer | None:
        target = self._resolve(exposed)
        return target[0] if target else None

    def target_of(self, exposed: str) -> tuple[str, str] | None:
        """The server name and original tool name behind an exposed name."""
        target = self._resolve(exposed)
        return (target[0].name, target[1]) if target else None

    def is_per_user(self, server: Any) -> bool:
        """Whether ``server`` names a server that each user connects with their own account."""
        return (
            isinstance(server, str) and server in self._servers and self._servers[server].per_user
        )

    def owns_name(self, exposed: str) -> bool:
        """Whether ``exposed`` is in a configured server's ``<server>__`` namespace."""
        return any(exposed.startswith(f"{name}__") for name in self._servers)

    def first_time(self, key: str) -> bool:
        """True the first time ``key`` comes up in this app."""
        new = key not in self._said
        self._said.add(key)
        return new

    def warn_once(self, key: str, message: str) -> None:
        """Log a warning the first time ``key`` comes up in this app."""
        if self.first_time(key):
            log.warning("%s", self._redactor.redact(message, _MAX_WARNING))

    async def aclose(self) -> None:
        """Close every session and stop every stdio child. The manager can be reused after."""
        for job in list(self._jobs):
            job.cancel()
        conns = list(self._conns.values())
        self._conns.clear()
        self._refused.clear()
        self._lagging.clear()
        for conn in conns:
            conn.closing.set()
            if not conn.ready.is_set():
                conn.scope.cancel()  # still connecting: nothing to close gracefully
        tasks = [t for t in (*self._owners, *self._jobs) if not t.done()]
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=CLOSE_TIMEOUT_S)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=CLOSE_TIMEOUT_S)
        if self.oauth is not None:
            await self.oauth.aclose()

    # -- listing ------------------------------------------------------------------------

    def _job(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._jobs.add(task)

        def done(t: asyncio.Task[Any]) -> None:
            self._jobs.discard(t)
            if not t.cancelled():
                t.exception()  # retrieved here, so a skipped server never warns at GC

        task.add_done_callback(done)
        return task

    async def _list(
        self, server: MCPServer, identity: Identity, *, listing: bool = True
    ) -> _Listing:
        # Bounded even when tools_for stopped waiting, so a hung server can't pile up work.
        async with asyncio.timeout(server.timeout_s):
            for attempt in (0, 1):
                async with self._session(server, identity, listing=listing) as conn:
                    try:
                        return await self._tools_of(conn)
                    except Exception as exc:
                        if attempt or not _broken(exc):
                            raise
                        self._retire(conn)  # listing is safe to retry on a fresh session
        raise AssertionError("unreachable")  # pragma: no cover

    def _current(self, listing: _Listing, use: _Use) -> bool:
        """Whether ``use`` may take this list.

        The invariant, for every reader of a list: neither a change nor the end or reopening of
        the stream that announces changes was recorded between the start of the listing and the
        beginning of the use. Otherwise the use needs a listing that started after it began. So
        ``use.since`` is ``_heard`` at the beginning of the use, and the list must be from a
        listing that started later than that. A list may still be on its way; once in, it is good
        for uses that begin within ``TOOL_TTL_S``.

        Nothing else may decide this. What happens during the use is up to ``_tools_of``.
        """
        if listing.started <= use.since:
            return False
        return listing.at is None or use.at - listing.at < TOOL_TTL_S

    def _heard(self, key: tuple[str, str]) -> int:
        """When something was last recorded that may have changed the tools of a session."""
        conn = self._conns.get(key)
        return conn.last_event if conn is not None and conn.alive else next(_moments)

    async def _tools_of(self, conn: _Conn) -> _Listing:
        """The list of the session's tools for a use that begins now.

        If a change is announced while the use waits for it, the tools are listed once more, and
        that list will do even if they change again; the next use won't take it. The end or the
        reopening of the stream voids nothing for the uses that have begun.
        """
        use = _Use(conn.last_event, self._clock())
        listing = await self._listing_for(conn, use)
        changed = replace(use, since=conn.last_change)
        if not self._current(listing, changed):
            listing = await self._listing_for(conn, changed)
        return listing

    async def _listing_for(self, conn: _Conn, use: _Use) -> _Listing:
        """The latest list if ``use`` may take it, else that of a listing to come.

        The listings of a session run one after another. Those who can't take the one under way
        wait for it to end, and then for the next one together: it starts after all of them
        began, so it will do for each. A listing goes on when they give up.
        """
        while True:
            if conn.listed is not None and self._current(conn.listed, use):
                return conn.listed
            listing = conn.listing
            if listing is None or listing.task.done():
                listing = conn.listing = _Listing(next(_moments))
                listing.task = self._job(self._fetch_tools(conn, listing))
            await asyncio.wait({listing.task})  # cancelling this leaves the listing alone
            if listing.task.cancelled():
                raise _NoListing("the connection was closed")
            exc = listing.task.exception()
            if exc is not None and self._current(listing, use):
                pass_on_refusal(listing.note)
                raise exc

    async def _fetch_tools(self, conn: _Conn, listing: _Listing) -> None:
        """List the tools of ``conn``. Unless that works, it keeps the list it has."""
        assert conn.client is not None
        listing.note = note_refusals()
        cursor: str | None = None
        conn.users += 1
        try:
            async with asyncio.timeout(conn.server.timeout_s):
                for _ in range(_MAX_PAGES):
                    page = await conn.client.list_tools(cursor=cursor)
                    # Only now: the request may have been the first to need a token.
                    known = [self._server_secrets[conn.server.name]]
                    if conn.user_tokens is not None:
                        known.append(conn.user_tokens)
                    redactor = Redactor.joined(*known, shapes=False)
                    listing.tools += await in_slices(_masked_tools(page.tools, redactor))
                    cursor = page.next_cursor
                    if not cursor:
                        break
        except TimeoutError:
            raise _NoListing(
                f"listing its tools timed out after {conn.server.timeout_s:g} s"
            ) from None
        finally:
            conn.users -= 1
            conn.last_used = self._clock()
        listing.at = self._clock()
        conn.listed = listing

    async def _tools_for_call(self, conn: _Conn, phase: _Phase) -> dict[str, mt.Tool] | None:
        """The tools by name; None when only an outdated list is to be had."""
        phase.relisting = conn.listed is not None
        try:
            tools = {t.name: t for t in (await self._tools_of(conn)).tools}
            phase.relisting = False  # but still true if this is cancelled, by a timeout say
            return tools
        except NoConnection:
            raise
        except Exception as exc:
            if not phase.relisting:
                raise
            if _broken(exc):
                self._retire(conn)
            self._warn_unlisted(conn.server, _error_label(exc))
            return None

    def _warn_unlisted(self, server: MCPServer, why: str) -> None:
        self._warn(f"relist:{server.name}", f"mcp server {server.name!r}: its tools could not be "
                   f"listed again ({why}); none run until they are")  # fmt: skip

    def _expose(self, listed: list[tuple[MCPServer, list[mt.Tool]]]) -> list[MCPTool]:
        by_name: dict[str, list[MCPTool]] = {}
        for server, tools in listed:
            skipped = 0
            for t in tools:
                exposed = f"{server.name}__{t.name}"
                if not can_be_called(exposed):
                    skipped += 1
                    if skipped <= _MAX_NAMED:
                        self._warn(
                            f"name:{self._short(exposed)}",
                            f"mcp server {server.name!r}: tool {self._short(t.name)!r} gives the "
                            f"name {self._short(exposed)!r}, which models cannot call; it is skipped",
                        )
                    continue
                by_name.setdefault(exposed, []).append(_as_tool(server, t))
            if skipped > _MAX_NAMED:
                self._warn(f"names:{server.name}", f"mcp server {server.name!r}: {skipped} tools "
                           "have names that models cannot call; they are skipped")  # fmt: skip
        out: list[MCPTool] = []
        collisions = 0
        for exposed, tools in by_name.items():
            if len(tools) > 1:
                self._collided.add(exposed)
                self._listed.pop(exposed, None)
                collisions += 1
                if collisions > _MAX_NAMED:
                    continue
                owners = ", ".join(repr(t.server) for t in tools[:_MAX_NAMED])
                self._warn(
                    f"collision:{exposed}",
                    f"mcp tool name {exposed!r} is exposed by servers {owners}; it is skipped",
                )
                continue
            self._collided.discard(exposed)
            self._listed[exposed] = (tools[0].server, tools[0].name)
            out.append(tools[0])
        return out

    def _resolve(self, exposed: str) -> tuple[MCPServer, str] | None:
        if exposed in self._collided:
            return None
        known = self._listed.get(exposed)
        if known is not None and known[0] in self._servers:
            return self._servers[known[0]], known[1]
        # Not listed yet in this process (another replica offered it): parse, if unambiguous.
        found = [
            (s, exposed[len(s.name) + 2 :])
            for s in self._servers.values()
            if exposed.startswith(f"{s.name}__") and len(exposed) > len(s.name) + 2
        ]
        return found[0] if len(found) == 1 else None

    # -- calling ------------------------------------------------------------------------

    async def _call(
        self,
        server: MCPServer,
        identity: Identity,
        tool: str,
        args: dict,
        input_responses: dict | None,
        request_state: str | None,
        allow_ask: bool,
        connection: str | None,
        phase: _Phase,
    ) -> ToolOutcome:
        reached = False
        try:
            async with self._session(server, identity) as conn:
                # The session only ever uses the tokens of its own connection.
                if connection is not None and conn.cid != connection:
                    raise _Moved
                reached = True
                outcome = await self._call_on(conn, identity, tool, args, input_responses,
                                              request_state, allow_ask, phase)  # fmt: skip
                return replace(outcome, connection=conn.cid)
        except NoConnection:
            if connection is None or reached:  # once reached, the tool may have run
                raise
            raise _Moved from None

    async def _call_on(
        self,
        conn: _Conn,
        identity: Identity,
        tool: str,
        args: dict,
        input_responses: dict | None,
        request_state: str | None,
        allow_ask: bool,
        phase: _Phase,
    ) -> ToolOutcome:
        server = conn.server
        async with self._retiring(conn, identity):
            # The listing tells us the tool still exists and what its annotations say, and a
            # 2026-07-28 server refuses calls to tools this client has not listed.
            listing = await self._tools_for_call(conn, phase)
            for attempt in (0, 1):
                found = listing.get(tool) if listing is not None else None
                if found is None:
                    return error_outcome(UNAVAILABLE)
                approval = resolve_approval(server, tool, found.annotations)
                if approval == "deny" or (approval == "ask" and not allow_ask):
                    return error_outcome(UNAVAILABLE)
                assert conn.client is not None
                try:
                    result = await _call_tool(
                        conn.client, tool, args, input_responses, request_state
                    )
                    break
                except MCPError as exc:
                    # Refused before running: the listing is stale. Re-list and resend once.
                    if exc.code != mt.HEADER_MISMATCH or attempt:
                        raise
                    conn.invalidate()
                    listing = await self._tools_for_call(conn, phase)
        return await self._outcome(server, identity, result)

    @contextlib.asynccontextmanager
    async def _retiring(self, conn: _Conn, identity: Identity) -> AsyncIterator[None]:
        """Around a request on ``conn``: a broken session is retired, a refused token named."""
        refusal = note_refusals()
        try:
            yield
        except Exception as exc:
            if _broken(exc):
                # Not retried here: the server may have run the tool before the connection
                # broke. The next call opens a fresh session.
                self._retire(conn)
            if conn.server.per_user:
                await self._connection_id(conn.server, identity)  # the token may be what failed
                if refusal.reason:
                    raise _Unavailable(refusal.reason) from None
            raise

    def _outcome_redactor(
        self, server: MCPServer, identity: Identity, *, shapes: bool = False
    ) -> Redactor:
        """Masks this server's secrets and this user's tokens, and nobody else's."""
        known = [self._server_secrets[server.name]]
        user = self._user_tokens.get(identity.user_id) if identity.user_id else None
        if user is not None:
            known.append(user)
        return Redactor.joined(*known, shapes=shapes)

    def _remember_user_token(self, user_id: str, value: str) -> None:
        user = self._user_tokens.get(user_id)
        if user is not None:
            user.add_rotating(value)

    async def _outcome(self, server: MCPServer, identity: Identity, result: Any) -> ToolOutcome:
        redactor = self._outcome_redactor(server, identity)
        if isinstance(result, mt.InputRequiredResult):
            return ToolOutcome(
                text="",
                is_error=False,
                summary="input required",
                bytes=0,
                input_required=await in_slices(_questions(result, redactor)),
                request_state=result.request_state,
            )
        max_bytes = server.max_result_kb * 1024
        return await in_slices(outcome_steps(result, max_bytes=max_bytes, redactor=redactor))

    # -- sessions -----------------------------------------------------------------------

    def _session_key(self, server: MCPServer, identity: Identity) -> tuple[str, str]:
        if server.per_user:
            return server.name, f"user:{identity.user_id}"
        return server.name, "app"

    def _drop_user_session(self, server: str, user_id: str) -> None:
        key = (server, f"user:{user_id}")
        self._refused.pop(key, None)
        self._lagging.pop(key, None)  # another connection may be fine
        conn = self._conns.get(key)
        if conn is not None:
            self._retire(conn)

    async def _connection_id(self, server: MCPServer, identity: Identity) -> str:
        """The id of the user's stored connection, its token refreshed if due.

        Raises ``NoConnection`` (and drops the session) when the user has to connect.
        """
        if self.oauth is None or identity.user_id is None:
            raise NoConnection(server.name)
        try:
            rec = await self.oauth.credentials(server, identity.user_id)
        except OAuthUnavailable as exc:
            raise _Unavailable(str(exc)) from None
        if rec is None:
            self._drop_user_session(server.name, identity.user_id)
            raise NoConnection(server.name)
        return rec["cid"]

    @contextlib.asynccontextmanager
    async def _session(
        self, server: MCPServer, identity: Identity, *, listing: bool = False
    ) -> AsyncIterator[_Conn]:
        """The open session for ``identity``, marked in use so the idle timeout spares it.

        ``listing`` respects the cooldown after a failed connect; a call always tries.
        """
        key = self._session_key(server, identity)
        tokens: Redactor | None = None
        if server.per_user and identity.user_id is not None:
            # Before the tokens are loaded, so that every one this session uses is recorded.
            tokens = self._user_tokens.get(identity.user_id) or Redactor(logs=False)
            self._user_tokens[identity.user_id] = tokens
        cid = await self._connection_id(server, identity) if server.per_user else None
        conn = self._conns.get(key)
        # Another cid: the user reconnected, maybe as someone else, here or on another replica.
        if conn is not None and (conn.cid != cid or (conn.ready.is_set() and not conn.alive)):
            self._retire(conn)
            conn = None
        if conn is None:
            refused = self._refused.get(key)
            if listing and refused is not None:
                since, error, refused_cid = refused
                if refused_cid == cid and self._clock() - since < CONNECT_COOLDOWN_S:
                    raise _Unavailable(error)
            conn = _Conn(server, key, cid)
            conn.user_tokens = tokens
            self._conns[key] = conn
            task = asyncio.create_task(self._run(conn, identity), name=f"mcp:{server.name}")
            conn.task = task
            self._owners.add(task)
            task.add_done_callback(self._owners.discard)
        conn.users += 1  # no await since the lookup, so it can't have been closed as idle
        try:
            await conn.ready.wait()
            if conn.error is not None:
                if conn.error == "not connected":
                    raise NoConnection(server.name)
                raise _Unavailable(conn.error)
            yield conn
        finally:
            conn.users -= 1
            conn.last_used = self._clock()

    def _retire(self, conn: _Conn) -> None:
        conn.dead = True
        conn.closing.set()
        if self._conns.get(conn.key) is conn:
            del self._conns[conn.key]

    async def _run(self, conn: _Conn, identity: Identity) -> None:
        """Own one session: open it, serve list_changed, close it when asked."""
        _MINIMAL_ENV.set(True)
        refusal = note_refusals()
        install_log_filter()  # also covers SDK loggers created since the manager was built
        server = conn.server
        errlog: TextIO | None = None
        try:
            with conn.scope:
                async with contextlib.AsyncExitStack() as stack:
                    if server.transport == "stdio":
                        errlog = _stderr_to_log(server.name, self._redactor)
                        assert server.command is not None
                        params = StdioServerParameters(
                            command=server.command,
                            args=list(server.args),
                            env=stdio_env(server),
                        )
                        transport: Any = stdio_client(params, errlog=errlog)
                    else:
                        assert server.url is not None
                        http = httpx2.AsyncClient(
                            headers=dict(server.headers),
                            auth=self._http_auth(server, identity, conn.cid),
                            timeout=httpx2.Timeout(30.0, read=300.0),
                            event_hooks={"request": [self._credential_recorder(server)]}
                            if isinstance(server.auth, CustomAuth)
                            else None,
                        )
                        await stack.enter_async_context(http)
                        transport = streamable_http_client(server.url, http_client=http)

                    async def on_message(message: Any) -> None:
                        if isinstance(message, mt.ToolListChangedNotification):
                            conn.invalidate()  # handshake-era servers announce changes this way

                    client = Client(
                        transport,
                        cache=None,
                        message_handler=on_message,
                        client_info=self._client_info,
                    )
                    try:
                        conn.scope.deadline = anyio.current_time() + server.timeout_s
                        await stack.enter_async_context(client)
                        conn.scope.deadline = math.inf
                    finally:
                        if errlog is not None:
                            errlog.close()  # the child holds its own copy now
                    if self._elicitation and not _declare_elicitation(client):
                        self.warn_once(
                            "elicitation",
                            "this version of the mcp package has changed: servers are not told that "
                            "they may ask the user questions (elicitation)",
                        )
                    conn.client = client
                    conn.last_used = self._clock()
                    self._refused.pop(conn.key, None)
                    conn.ready.set()
                    async with anyio.create_task_group() as tg:
                        tg.start_soon(self._listen, conn)
                        tg.start_soon(self._close_when_idle, conn)
                        await conn.closing.wait()
                        tg.cancel_scope.cancel()
            if conn.scope.cancelled_caught and not conn.closing.is_set():
                raise TimeoutError
        except NoConnection:
            conn.error = "not connected"
        except asyncio.CancelledError:
            if not conn.ready.is_set():
                conn.error = "connection cancelled"
            raise
        except Exception as exc:  # noqa: BLE001  (reported to callers, never raised here)
            text = self._describe(exc)
            if not conn.ready.is_set():
                # Callers put this in outcomes, so it gets the outcome's masking.
                text = refusal.reason or self._describe(
                    exc, self._outcome_redactor(server, identity, shapes=True)
                )
                conn.error = text
                now = self._clock()
                self._refused = {
                    k: v for k, v in self._refused.items() if now - v[0] < CONNECT_COOLDOWN_S
                }
                self._refused[conn.key] = (now, text, conn.cid)
            elif not conn.closing.is_set():
                log.warning("mcp server %r: session ended: %s", server.name, text)
        finally:
            if errlog is not None and not errlog.closed:
                errlog.close()  # the spawn never happened: let the stderr thread end
            conn.dead = True
            if conn.error is None and not conn.ready.is_set():
                conn.error = "connection closed"
            conn.ready.set()
            if self._conns.get(conn.key) is conn:
                del self._conns[conn.key]

    async def _close_when_idle(self, conn: _Conn) -> None:
        while True:
            await anyio.sleep(IDLE_CHECK_S)
            if conn.users == 0 and self._clock() - conn.last_used >= IDLE_TIMEOUT_S:
                log.debug("mcp server %r: closing an idle session", conn.server.name)
                self._retire(conn)
                return

    async def _listen(self, conn: _Conn) -> None:
        """Hear about changes of the tools; notice a transport that went away.

        Changes made between two streams are never announced. So both the end of one and the
        opening of the next are recorded: lists read before the next was open are outdated.
        """
        assert conn.client is not None
        backoff, again = 1.0, False
        while not conn.closing.is_set():
            try:
                async with conn.client.listen(tools_list_changed=True) as sub:
                    backoff = 1.0
                    if again:
                        conn.missed()
                    async for _event in sub:
                        conn.invalidate()
            except ListenNotSupportedError:
                return  # handshake-era server: notifications come through on_message
            except MCPError as exc:
                if exc.code == mt.METHOD_NOT_FOUND:
                    return  # the server serves no subscriptions; the TTL still applies
            except Exception as exc:  # noqa: BLE001
                log.debug("mcp server %r: listen ended: %s", conn.server.name,
                          self._describe(exc))  # fmt: skip
            conn.missed()
            again = True
            if not conn.alive:
                self._retire(conn)  # the child exited or the server went away
                return
            await anyio.sleep(backoff)
            backoff = min(backoff * 2, LISTEN_BACKOFF_MAX_S)

    def _credential_recorder(self, server: MCPServer) -> Callable[[Any], Awaitable[None]]:
        """A request hook that learns what a custom auth sends; it runs after the auth."""
        redactor = self._server_secrets[server.name]

        async def record(request: httpx2.Request) -> None:
            for value in authorization_secrets(request.headers.get("Authorization", "")):
                redactor.add_rotating(value)

        return record

    def _http_auth(
        self, server: MCPServer, identity: Identity, cid: str | None
    ) -> httpx2.Auth | None:
        auth = server.auth
        if isinstance(auth, CustomAuth):
            return auth.auth
        if isinstance(auth, OAuthUser):
            if self.oauth is None or identity.user_id is None or cid is None:
                raise NoConnection(server.name)
            return UserTokenAuth(self.oauth, server, identity.user_id, cid)
        if isinstance(auth, OAuthApp):
            provider = self._oauth.get(server.name)
            if provider is None:
                assert server.url is not None
                provider = ClientCredentialsOAuthProvider(
                    server_url=server.url,
                    storage=_MemoryTokens(self._redactor, self._server_secrets[server.name]),
                    client_id=auth.client_id,
                    client_secret=auth.client_secret,
                    token_endpoint_auth_method=auth.token_endpoint_auth_method,
                    scope=auth.scope,
                    issuer=auth.issuer,
                )
                self._oauth[server.name] = provider
            return provider
        return None  # no auth, or static headers (already on the client)

    # -- logging ------------------------------------------------------------------------

    def _describe(self, exc: BaseException, redactor: Redactor | None = None) -> str:
        """One line for ``exc``, masked for the log unless given an outcome's ``redactor``."""
        redactor = redactor or self._redactor
        if isinstance(exc, _Unavailable | NoConnection):
            return redactor.redact(str(exc), _MAX_WARNING)
        leaves = [e for e in _leaves(exc) if not isinstance(e, asyncio.CancelledError)]
        leaf = leaves[0] if leaves else exc
        message = str(leaf).strip()
        text = f"{type(leaf).__name__}: {message}" if message else type(leaf).__name__
        text = redactor.redact(text, _MAX_WARNING)
        return text if len(text) <= _MAX_MESSAGE else text[: _MAX_MESSAGE - 1] + "…"

    def _short(self, name: str) -> str:
        """A name from a server, for a log message."""
        text = self._redactor.redact(name, 100)
        return text if len(name) <= 100 else text[:99] + "…"

    def _warn(self, key: str, message: str) -> None:
        """Log ``message`` at most once per minute per ``key`` (debug level in between)."""
        now = self._clock()
        last = self._warned.get(key)
        text = self._redactor.redact(message, _MAX_WARNING)
        if last is not None and now - last < WARN_EVERY_S:
            log.debug("%s", text)
            return
        self._warned[key] = now
        log.warning("%s", text)


__all__ = ["Identity", "MCPManager", "MCPTool", "ToolOutcome", "resolve_approval"]
