"""Keep MCP secrets out of tool results, error text and logs.

One ``Redactor`` per ``MCPManager`` knows the configured secret values (header values,
``client_secret``, URL passwords and query values, secret stdio env values) and every OAuth
token the manager has seen. Its ``redact`` replaces them, plus anything shaped like a
bearer/basic credential or a ``token=...`` pair, with ``***``. It is applied to every
``ToolOutcome``, successful or not, and to every log line Loquent writes about MCP.

The SDK and its HTTP client log on their own (an OAuth error body, an exception repr), so
``install_log_filter`` also puts a filter on their loggers that runs every live redactor
over each record before any handler sees it. The filter formats a record's traceback, redacts
it into ``exc_text`` and drops ``exc_info``, because the exception object itself can hold a
secret: handlers that need the live exception (Sentry, for one) get only the redacted text for
these loggers.
"""

from __future__ import annotations

import logging
import re
import weakref
from collections import OrderedDict
from collections.abc import Iterable
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, unquote_plus, urlsplit

from loquent.mcp.config import CALLBACK_PATH

if TYPE_CHECKING:
    from loquent.mcp.config import MCPServer

MASK = "***"
# Shorter values are too likely to be ordinary words to mask everywhere.
MIN_SECRET_LEN = 4
# Per-user OAuth values come and go, so only the most recently used ones are remembered.
MAX_ROTATING = 1024

_AUTH_SCHEME = re.compile(r"(?i)\b(bearer|basic)(\s+)[A-Za-z0-9._~+/=-]+")
_TOKEN_PAIR = re.compile(
    r"(?i)([\"']?\b(?:access_token|refresh_token|id_token|client_secret|api[_-]?key|token|"
    r"password)[\"']?\s*[:=]\s*[\"']?)[^\s\"'&,;}]+"
)

_SECRET_ENV_KEY = re.compile(r"(?i)token|key|secret|password")

_live: weakref.WeakSet[Redactor] = weakref.WeakSet()


class Redactor:
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: set[str] = set()
        self._rotating: OrderedDict[str, None] = OrderedDict()
        for s in secrets:
            self.add(s)
        _live.add(self)

    def __repr__(self) -> str:
        return f"Redactor({len(self._secrets)} secrets)"

    def add(self, value: str | None) -> None:
        if value and len(value) >= MIN_SECRET_LEN:
            self._secrets.add(value)

    def add_rotating(self, value: str | None) -> None:
        """Like ``add``, for short-lived values (user tokens, codes): bounded, oldest out."""
        if value and len(value) >= MIN_SECRET_LEN:
            self._rotating[value] = None
            self._rotating.move_to_end(value)
            while len(self._rotating) > MAX_ROTATING:
                self._rotating.popitem(last=False)

    @property
    def longest(self) -> int:
        """Length of the longest known secret: how much of one a cut can leave behind."""
        return max(map(len, (*self._secrets, *self._rotating)), default=0)

    def redact(self, text: str) -> str:
        for s in sorted({*self._secrets, *self._rotating}, key=len, reverse=True):
            if s in text:
                text = text.replace(s, MASK)
        text = _AUTH_SCHEME.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
        return _TOKEN_PAIR.sub(lambda m: f"{m.group(1)}{MASK}", text)


def _url_secrets(url: str) -> list[str]:
    """The password (or a lone username, which is then a token) and every query value.

    Each as written, decoded, and percent-encoded the way the HTTP client may write it.
    """
    import base64

    parts = urlsplit(url)
    out: list[str] = []
    userinfo = parts.netloc.rpartition("@")[0]
    if userinfo:
        user, _, password = userinfo.partition(":")
        raw = password or user
        out += [raw, unquote(raw), quote(unquote(raw), safe="")]
        out.append(base64.b64encode(f"{unquote(user)}:{unquote(password)}".encode()).decode())
    for pair in parts.query.split("&"):
        raw = pair.partition("=")[2]
        out += [raw, unquote_plus(raw), quote(unquote_plus(raw), safe="")]
    return out


def server_secrets(server: MCPServer) -> list[str]:
    """Every configured value of ``server`` that must never be shown."""
    import base64

    from loquent.mcp.config import OAuthApp, OAuthUser

    out: list[str] = []
    for value in server.headers.values():
        out.append(value)
        scheme, _, cred = value.partition(" ")
        if cred and scheme.lower() in ("bearer", "basic", "token"):
            out.append(cred.strip())
    # Plain settings like LOG=info stay readable.
    out.extend(server._env_refs)
    out.extend(v for k, v in server.env.items() if _SECRET_ENV_KEY.search(k))
    if server.url:
        out.extend(_url_secrets(server.url))
    auth = server.auth
    if isinstance(auth, OAuthApp | OAuthUser) and auth.client_secret:
        out.append(auth.client_secret)
        if auth.client_id:
            pair = f"{auth.client_id}:{auth.client_secret}".encode()
            out.append(base64.b64encode(pair).decode())
    return out


def redact_all(text: str) -> str:
    for r in list(_live):
        text = r.redact(text)
    return text


class _Filter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not _live:
            return True
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001  (a broken record is the handler's problem)
            return True
        record.msg, record.args = redact_all(message), None
        if record.exc_info:
            text = record.exc_text or logging.Formatter().formatException(record.exc_info)
            record.exc_info, record.exc_text = None, redact_all(text)
        elif record.exc_text:
            record.exc_text = redact_all(record.exc_text)
        return True


class _AccessFilter(logging.Filter):
    """Drop the OAuth callback's query (``code``, ``state``) from uvicorn's access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                f"{a.partition('?')[0]}?{MASK}"
                if isinstance(a, str) and f"{CALLBACK_PATH}?" in a
                else a
                for a in record.args
            )
        return True


def install_access_filter() -> None:
    logger = logging.getLogger("uvicorn.access")
    if _ACCESS_FILTER not in logger.filters:
        logger.addFilter(_ACCESS_FILTER)


_FILTER = _Filter()
_ACCESS_FILTER = _AccessFilter()
_PREFIXES = ("mcp", "httpx2", "httpcore2", "loquent.mcp")


def install_log_filter() -> None:
    """Attach the redacting filter to every logger the SDK and its HTTP client have created."""
    manager = logging.Logger.manager
    names = [n for n in list(manager.loggerDict) if n.split(".")[0] in _PREFIXES[:3]]
    for name in [*names, *_PREFIXES]:
        logger = logging.getLogger(name)
        if _FILTER not in logger.filters:
            logger.addFilter(_FILTER)
