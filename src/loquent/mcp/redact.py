"""Keep MCP secrets out of tool results, error text and logs.

``server_secrets`` is the one rule for what counts as a secret in a server's configuration. A
``Redactor`` replaces such values, and the OAuth tokens it is told about, with ``***``:

- **Logs:** one redactor per ``MCPManager`` holds every server's secrets and every token. It also
  masks anything shaped like a bearer/basic credential or a ``token=...`` pair.
- **Tool outcomes:** only the calling server's secrets (with its app OAuth tokens or the
  credential its custom auth sends) and the calling user's tokens, so one
  server's configuration never alters another's results. A tool's own result gets no shape
  matching either: ordinary text such as "Basic usage" stays as it is.

A secret is found as it is and as text written by programs holds it: escaped for JSON (also twice),
by ``repr`` or for a URL. Of a secret with several lines, each longer line is one too. Text that
arrives in pieces goes through ``Redactor.stream``.

The SDK and its HTTP client log on their own (an OAuth error body, an exception repr), so
``install_log_filter`` also puts a filter on their loggers that runs every live redactor
over each record before any handler sees it. The filter formats a record's traceback, redacts
it into ``exc_text`` and drops ``exc_info``, because the exception object itself can hold a
secret: handlers that need the live exception (Sentry, for one) get only the redacted text for
these loggers.
"""

from __future__ import annotations

import json
import logging
import re
import weakref
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, quote_plus, unquote, unquote_plus, urlsplit

from loquent.mcp.config import CALLBACK_PATH

if TYPE_CHECKING:
    from loquent.mcp.config import MCPServer

MASK = "***"
# Shorter values are too likely to be ordinary words to mask everywhere.
MIN_SECRET_LEN = 4
# A line of a longer secret is masked by itself from this length on.
MIN_LINE_LEN = 8
# Per-user OAuth values come and go, so only the most recently used ones are remembered.
MAX_ROTATING = 1024

_AUTH_SCHEME = re.compile(r"(?i)\b(bearer|basic)(\s+)[A-Za-z0-9._~+/=-]+")
_TOKEN_PAIR = re.compile(
    r"(?i)([\"']?\b(?:access_token|refresh_token|id_token|client_secret|api[_-]?key|token|"
    r"password)[\"']?\s*[:=]\s*[\"']?)[^\s\"'&,;}]+"
)

_SECRET_NAME = re.compile(r"(?i)cookie|token|key|secret|password|auth")
_CREDENTIAL = re.compile(r"(?i)(?:bearer|basic|digest|token|apikey|negotiate)\s+(\S.*)", re.DOTALL)
# What the HTTP client leaves unescaped in a URL's userinfo, path, query and fragment.
_VISIBLE = {chr(i) for i in range(0x21, 0x7F)}
_URL_SAFE = tuple(
    "".join(sorted(_VISIBLE - set(escaped)))
    for escaped in ('"#<>?`{}/;=@[\\]^|', '"#<>?`{}', '"#<>', '"<>`')
)

_HEX = re.compile(r"\\u[0-9a-f]{4}|%[0-9A-F]{2}")

_live: weakref.WeakSet[Redactor] = weakref.WeakSet()


def _swap_hex(text: str) -> str:
    """``\\u00e4`` as ``\\u00E4``, and ``%C3`` as ``%c3``."""
    return _HEX.sub(
        lambda m: m[0][:2] + m[0][2:].upper() if m[0][0] == "\\" else m[0].lower(), text
    )


def _escaped(value: str) -> set[str]:
    """``value`` as it is inside a JSON string, and inside the ``repr`` of a str or bytes."""
    out = {json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]}
    # A repr escapes a quote only if it has to, which depends on the text around the value.
    raw = value.encode("utf-8", "surrogatepass")
    for body in (
        "".join(c if c in "'\"" else repr(c)[1:-1] for c in value),
        "".join(c if c in "'\"" else ascii(c)[1:-1] for c in value),
        "".join(chr(b) if b in b"'\"" else repr(bytes([b]))[2:-1] for b in raw),
    ):
        out |= {body, body.replace("'", "\\'"), body.replace('"', '\\"')}
    return out


def _forms(secret: str) -> set[str]:
    """Every way of writing ``secret`` that is masked. All but its lines are at least as long."""
    unix = secret.replace("\r\n", "\n")
    whole = {secret, unix, unix.replace("\n", "\r\n"), secret.strip("\r\n")}
    if "\n" in unix.strip("\n"):
        lines = (line.strip() for line in unix.split("\n"))
        whole |= {line for line in lines if len(line) >= MIN_LINE_LEN}
    if not secret.isascii():
        # UTF-8 bytes of an HTTP header, which many servers read as Latin-1.
        whole |= {v.encode("utf-8", "surrogatepass").decode("latin-1") for v in whole}
    out = set(whole)
    for value in whole:
        once = _escaped(value)
        for form in {f for v in once for f in _escaped(v)} | once:
            out |= {form, _swap_hex(form), form.replace("/", "\\/")}
        for safe in ("", "/", *_URL_SAFE):
            url = quote(value, safe=safe, errors="surrogatepass")
            out |= {url, _swap_hex(url)}
        url = quote_plus(value, errors="surrogatepass")
        out |= {url, _swap_hex(url)}
    return {form for form in out if len(form) >= MIN_SECRET_LEN}


@dataclass(frozen=True)
class _Known:
    """What a ``Redactor`` looks for, made anew when its secrets change."""

    version: int
    # Longest first. The second is a character that has to be in the text for the form to be, or
    # "": most text has no backslash or percent sign, so most forms need no search.
    forms: tuple[tuple[str, str], ...]
    multiline: tuple[str, ...]


class Redactor:
    def __init__(
        self,
        secrets: Iterable[str] = (),
        *,
        logs: bool = True,
        shapes: bool = True,
        keep: int | None = None,
    ) -> None:
        """``logs`` applies it to the SDK's log records; ``shapes`` masks credential shapes too.

        ``keep`` is how many rotating values to remember (default ``MAX_ROTATING``).
        """
        self._keep = keep
        self._shapes = shapes
        # Secret -> its forms. ``_version`` goes up after each change: other threads mask too.
        self._secrets: dict[str, set[str]] = {}
        self._rotating: OrderedDict[str, set[str]] = OrderedDict()
        self._version = 0
        self._known = _Known(0, (), ())
        for s in secrets:
            self.add(s)
        if logs:
            _live.add(self)

    def __repr__(self) -> str:
        return f"Redactor({len(self._secrets)} secrets)"

    @classmethod
    def joined(cls, *redactors: Redactor, shapes: bool = True) -> Redactor:
        """One that masks what each of ``redactors`` knows now, and is not used for logs."""
        out = cls(logs=False, shapes=shapes)
        for r in redactors:
            out._secrets |= r._rotating.copy() | r._secrets.copy()
        out._version += 1
        return out

    def add(self, value: str | None) -> None:
        if value and len(value) >= MIN_SECRET_LEN and value not in self._secrets:
            self._secrets[value] = _forms(value)
            self._version += 1

    def add_rotating(self, value: str | None) -> None:
        """Like ``add``, for short-lived values (user tokens, codes): bounded, oldest out."""
        if value and len(value) >= MIN_SECRET_LEN:
            if value in self._rotating:
                self._rotating.move_to_end(value)
                return
            self._rotating[value] = _forms(value)
            while len(self._rotating) > (self._keep or MAX_ROTATING):
                self._rotating.popitem(last=False)
            self._version += 1

    @property
    def values(self) -> set[str]:
        return {*self._secrets, *self._rotating}

    @property
    def longest(self) -> int:
        """Length of the longest text to mask: how much of one a cut can leave behind."""
        forms = self._look_for().forms
        return len(forms[0][0]) if forms else 0

    def _look_for(self) -> _Known:
        known, version = self._known, self._version  # the version first: see __init__
        if known.version != version:
            found: dict[str, str] = {}
            for secret, forms in [*self._secrets.items(), *self._rotating.items()]:
                for form in forms:
                    new = "\\%"
                    marker = next((c for c in new if c in form and c not in secret), "")
                    found[form] = marker if found.get(form, marker) == marker else ""
            known = _Known(
                version,
                tuple(sorted(found.items(), key=lambda f: len(f[0]), reverse=True)),
                tuple(f for f in found if "\n" in f),
            )
            self._known = known
        return known

    def redact(self, text: str) -> str:
        absent = {c for c in "\\%" if c not in text}
        for form, marker in self._look_for().forms:
            if marker not in absent and form in text:
                text = text.replace(form, MASK)
        if not self._shapes:
            return text
        text = _AUTH_SCHEME.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
        return _TOKEN_PAIR.sub(lambda m: f"{m.group(1)}{MASK}", text)

    def stream(self) -> RedactedStream:
        """For text that arrives in pieces."""
        return RedactedStream(self)

    def redact_value(self, value: Any, *, keys: bool = False) -> Any:
        """``redact`` every string in JSON-like data; dict keys too with ``keys``."""
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {
                self.redact(k) if keys and isinstance(k, str) else k: self.redact_value(
                    v, keys=keys
                )
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [self.redact_value(v, keys=keys) for v in value]
        return value


class RedactedStream:
    """Masks text that arrives in pieces, whole lines at a time.

    Lines that may be the beginning of a secret with several lines are kept back until it is
    clear whether they are.
    """

    def __init__(self, redactor: Redactor) -> None:
        self._redactor = redactor
        self._kept = ""

    def feed(self, text: str) -> str:
        """Take in ``text``; return what can be shown now, masked. It ends with a line's end."""
        self._kept += text
        if "\n" not in text:
            return ""
        end = self._safe_end(self._kept[: self._kept.rfind("\n") + 1])
        out, self._kept = self._kept[:end], self._kept[end:]
        return self._redactor.redact(out)

    def flush(self) -> str:
        """The rest, once there is no more text."""
        out, self._kept = self._kept, ""
        return self._redactor.redact(out)

    def _safe_end(self, text: str) -> int:
        """Where ``text``, which ends with a line's end, can be cut without cutting a secret."""
        secrets = self._redactor._look_for().multiline
        end = len(text)
        for secret in secrets:
            at = secret.find("\n") + 1
            while 0 < at < len(secret):
                if secret[:at].strip() and text.endswith(secret[:at]):
                    end = min(end, len(text) - at)
                at = secret.find("\n", at) + 1
        while end < len(text):
            before, end = end, text.rfind("\n", 0, end) + 1
            for secret in secrets:  # complete ones that this would cut
                at = text.find(secret, max(0, end - len(secret) + 1), end + len(secret) - 1)
                if 0 <= at < end:
                    end = at
            if end == before:
                break
        return end


def _url_forms(value: str) -> set[str]:
    """``value`` as written, decoded, and as the HTTP client may encode it in a URL."""
    plain = unquote(value)
    forms = {value, plain, unquote_plus(value), value.lower()}  # hosts are lowercased
    for v in (value, plain):
        forms |= {quote(v, safe=safe) for safe in ("", *_URL_SAFE)}
    return forms


def _credential(value: str) -> str:
    """The credential of a ``Bearer abc`` style value, or the value itself."""
    m = _CREDENTIAL.fullmatch(value.strip())
    return m.group(1) if m else value


def _basic(user: str, password: str) -> str:
    import base64

    return base64.b64encode(f"{user}:{password}".encode()).decode()


def authorization_secrets(value: str) -> set[str]:
    """What to mask of an ``Authorization`` value: all after the scheme, and a Basic password."""
    import base64

    scheme, _, rest = value.strip().partition(" ")
    credential = rest.strip() or scheme
    out = {credential}
    if rest and scheme.lower() == "basic":
        try:
            user, _, password = base64.b64decode(credential).decode().partition(":")
        except ValueError:  # not base64, or not text
            return out
        out.add(password or user)
    return out


def _cookie_values(header: str) -> set[str]:
    return {pair.partition("=")[2].strip().strip('"') for pair in header.split(";")}


def server_secrets(server: MCPServer) -> list[str]:
    """Every configured value of ``server`` to mask. The rule is in ``MCPServer``'s docstring."""
    from loquent.mcp.config import OAuthApp, OAuthUser

    url = server.url or ""
    out: set[str] = set()
    for value in server._substituted:
        out |= {value, value.strip(), _credential(value)}
        if value and value in url:
            out |= _url_forms(value)
    for name, value in server.headers.items():
        if name.lower() == "authorization":
            out |= authorization_secrets(value)
        elif _SECRET_NAME.search(name):
            out.add(_credential(value))
        if name.lower() == "cookie":
            out |= _cookie_values(value)
    for name, value in server.env.items():
        if _SECRET_NAME.search(name):
            out.add(value)
    auth = server.auth
    if isinstance(auth, OAuthApp | OAuthUser) and auth.client_secret:
        out |= {auth.client_secret, _basic(auth.client_id or "", auth.client_secret)}
    parts = urlsplit(url)
    user, _, password = parts.netloc.rpartition("@")[0].partition(":")
    if user or password:
        out |= _url_forms(password or user)  # a username on its own is a token
        out.add(_basic(unquote(user), unquote(password)))  # what the HTTP client sends
    for pair in parts.query.split("&"):
        name, _, value = pair.partition("=")
        if _SECRET_NAME.search(unquote_plus(name)):
            out |= _url_forms(value)
    return sorted(v for v in out if len(v) >= MIN_SECRET_LEN)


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
