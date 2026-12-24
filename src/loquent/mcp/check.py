"""``loquent mcp check``: what the app would get from each configured MCP server.

It connects with the app's own ``MCPManager`` and closes everything afterwards. No store is
opened and nothing is registered: for a per-user server it only looks up the sign-in service.

What servers send is untrusted. Every line goes out through ``_safe``: secrets masked by the
manager's redactors, as in the app's log, and then control, bidirectional and invisible characters
escaped. Whatever is written to stderr meanwhile (a traceback, an interpreter warning) is held
back and goes the same way.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import sys
import threading
import traceback
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from loquent.mcp.config import lacks_issuer
from loquent.mcp.display import plain_text
from loquent.mcp.manager import (
    Identity,
    MCPManager,
    MCPTool,
    StderrThread,
    can_be_called,
)
from loquent.mcp.oauth import CONNECT_TIMEOUT_S, OAuthError
from loquent.mcp.redact import redact_all
from loquent.mcp.results import ServerFailed
from loquent.mcp.secrets import MCPSecrets, SecretBox

if TYPE_CHECKING:
    from loquent.mcp.config import MCPServer
    from loquent.settings import Settings

STDERR_LINES = 10  # shown of what a failed stdio server wrote last
_STDERR_WAIT_S = 1.0
_MAX_CHARS = 100_000
_SDK = ("mcp", "httpx2", "httpcore2")


def _safe(text: str, *, lines: bool = False) -> str:
    return plain_text(redact_all(text, _MAX_CHARS), _MAX_CHARS, lines=lines)


def _print(text: str, file: io.TextIOBase | None = None) -> None:
    out = file or sys.stdout
    encoding = getattr(out, "encoding", None) or "utf-8"
    print(text.encode(encoding, "backslashreplace").decode(encoding), file=out, flush=True)


class _Logs(logging.Handler):
    """Keeps the end of each stdio server's stderr, which the manager logs line by line.

    Warnings of the SDK's and the manager's are left out: the report says what failed.
    """

    def __init__(self) -> None:
        super().__init__()
        self.stderr: dict[str, deque[str]] = defaultdict(lambda: deque(maxlen=200))

    def emit(self, record: logging.LogRecord) -> None:
        server = getattr(record, "mcp_stderr_of", None)
        if server is not None:
            self.stderr[server].append(record.getMessage().partition(" stderr: ")[2])
        elif record.levelno >= logging.WARNING and not (
            record.name == "loquent.mcp" or record.name.split(".")[0] in _SDK
        ):
            print(self.format(record), file=sys.stderr)


@dataclass
class _Report:
    server: MCPServer
    status: str
    code: int = 0  # 1: it failed; 2: the app won't start with this configuration
    tools: list[MCPTool] = field(default_factory=list)
    stderr: list[str] = field(default_factory=list)


def time_limit(server: MCPServer) -> float:
    """Connecting and listing each keep to timeout_s, and looking up a sign-in service to
    ``CONNECT_TIMEOUT_S``, as in the app. This is only for what might not."""
    limit = 2 * server.timeout_s + 10
    return max(limit, CONNECT_TIMEOUT_S + 5) if server.per_user else limit


async def _check(manager: MCPManager, server: MCPServer, logs: _Logs) -> _Report:
    limit = time_limit(server)
    try:
        async with asyncio.timeout(limit):
            if server.per_user:
                assert manager.oauth is not None
                await manager.oauth.check(server)
                return _Report(server, "per-user (connect in the app)")
            tools = await manager.tools_on(Identity.app(), server.name)
            return _Report(server, f"ok, {len(tools)} tool{'' if len(tools) == 1 else 's'}",
                           tools=tools)  # fmt: skip
    except (ServerFailed, OAuthError) as exc:
        why = str(exc)
    except TimeoutError:
        why = f"no answer within {limit:g} s"
    except Exception as exc:  # noqa: BLE001  (whatever a server sets off, go on with the others)
        traceback.print_exc()
        why = f"unexpected {type(exc).__name__}"
    if lacks_issuer(server):
        if "auth.issuer" not in why:
            why = f"auth.client_secret needs auth.issuer, which could not be looked up: {why}"
        return _Report(server, f"FAILED: {why}", code=2)
    report = _Report(server, f"FAILED: {why}", code=1)
    if server.transport == "stdio":
        held = await asyncio.to_thread(_drain, server.name)
        # Masked line by line already; once more, for a secret that spans several.
        text = _safe("\n".join([*logs.stderr[server.name], *held]), lines=True)
        report.stderr = text.splitlines()[-STDERR_LINES:]
    return report


def _drain(server: str) -> list[str]:
    """Wait for the threads that read a stopped server's stderr to come to its end.

    A process that the server started can keep it open. Then return what they hold back.
    """
    held = []
    for thread in threading.enumerate():
        if isinstance(thread, StderrThread) and thread.server == server:
            thread.join(_STDERR_WAIT_S)
            if thread.is_alive():
                held += filter(None, map(str.rstrip, thread.stream.held().split("\n")))
    return held


def _show(report: _Report, width: int, *, widgets: bool) -> None:
    _print(f"{report.server.name:<{width}}  {_safe(report.status)}")
    names = [_safe(t.name) for t in report.tools]
    column = min(40, max(map(len, names), default=0))
    for tool, name in zip(report.tools, names, strict=True):
        rule, why = tool.approval, tool.reason
        if rule == "ask" and not widgets:
            rule, why = "deny", "needs approval, and widgets are off"
        if not can_be_called(tool.exposed):
            why = f"{why}; models can't call this name".removeprefix("; ")
        _print(f"  {rule:<4}  {name:<{column}}  {why}".rstrip())
    for line in report.stderr:
        _print(f"  stderr: {line}")


async def _check_all(manager: MCPManager, logs: _Logs, *, widgets: bool) -> int:
    servers = list(manager.servers.values())
    width = max(len(s.name) for s in servers)
    code = 0
    owners: dict[str, list[str]] = defaultdict(list)
    try:
        for job in asyncio.as_completed([_check(manager, s, logs) for s in servers]):
            report = await job
            code = max(code, report.code)
            _show(report, width, widgets=widgets)
            for tool in report.tools:
                owners[tool.exposed].append(tool.server)
    finally:
        await manager.aclose()
    for name, of in owners.items():
        if len(of) > 1:
            _print(f"{_safe(name)} is a tool of both {' and '.join(sorted(of))}, "
                   "so models get neither")  # fmt: skip
    return code


def run_check(servers: list[MCPServer], settings: Settings) -> int:
    """Check every server, print the report, and return the exit code (see ``_Report.code``)."""
    secrets = None
    if any(s.per_user for s in servers):
        # The store is left out on purpose: looking up a sign-in service needs none.
        secrets = MCPSecrets(None, SecretBox(settings.effective_secret()))  # type: ignore[arg-type]
    logs, held = _Logs(), io.StringIO()
    root, ours = logging.getLogger(), logging.getLogger("loquent.mcp")
    level = ours.level
    root.addHandler(logs)  # also keeps logging's last resort from writing to stderr itself
    ours.setLevel(logging.DEBUG)  # for the stdio servers' stderr
    # Kept until the end: its redactors mask what is held back.
    manager = MCPManager(servers, secrets, settings, elicitation=settings.widgets)
    try:
        with contextlib.redirect_stderr(held):
            try:
                return asyncio.run(_check_all(manager, logs, widgets=settings.widgets))
            except Exception:  # noqa: BLE001  (Python would print it unmasked)
                traceback.print_exc()
                return 1
    finally:
        ours.setLevel(level)
        root.removeHandler(logs)
        if text := held.getvalue().rstrip():
            _print(_safe(text, lines=True), sys.stderr)
