"""Keep MCP secrets out of tool results, error text and logs.

``server_secrets`` is the one rule for what counts as a secret in a server's configuration. A
``Redactor`` replaces such values, and the OAuth tokens it is told about, with ``***``:

- **Logs:** one redactor per ``MCPManager`` holds every server's secrets and every token. It also
  masks anything shaped like a bearer/basic credential or a ``token=...`` pair.
- **Tool outcomes, descriptions and titles:** only the server's own secrets (with its app OAuth
  tokens or the credential its custom auth sends) and the calling user's tokens, so one
  server's configuration never alters another's results. They get no shape matching either:
  ordinary text such as "Basic usage" stays as it is.

A secret is found however each of its characters is written, raw or escaped: see
``loquent.mcp.spelling``. Of a secret with several lines, each longer line is one too. Text that
arrives in pieces goes through ``Redactor.stream``, which also reads a child's bytes, whatever
their encoding.

The SDK and its HTTP client log on their own (an OAuth error body, an exception repr), so
``install_log_filter`` also puts a filter on their loggers that runs every live redactor
over each record before any handler sees it. The filter formats a record's traceback, redacts
it into ``exc_text`` and drops ``exc_info``, because the exception object itself can hold a
secret: handlers that need the live exception (Sentry, for one) get only the redacted text for
these loggers.
"""

from __future__ import annotations

import codecs
import locale
import logging
import re
import threading
import weakref
from collections import OrderedDict
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote, unquote_plus, urlsplit

from pydantic import BaseModel

from loquent.mcp.config import CALLBACK_PATH
from loquent.mcp.spelling import Beginning, Steps, Value, Values, at_once

if TYPE_CHECKING:
    from loquent.mcp.config import MCPServer

MASK = "***"
# Shorter values are too likely to be ordinary words to mask everywhere.
MIN_SECRET_LEN = 4
# A line of a longer secret is masked by itself from this length on.
MIN_LINE_LEN = 8
# Per-user OAuth values come and go, so only the most recently used ones are remembered.
MAX_ROTATING = 1024
# A longer line is shown before it is complete.
MAX_STREAM_LINE = 65_536
# What a log record keeps of a message and of a traceback: servers can make both long.
MAX_LOG_MESSAGE = 10_000
MAX_LOG_TRACEBACK = 50_000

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

# Encodings of a program's output that are looked through for secrets, whatever the system uses:
# the Windows and DOS code pages for Latin and Cyrillic letters, and UTF-16.
_CODE_PAGES = ("cp1252", "cp1250", "cp1251", "cp437", "cp850")
_UTF_16 = ("utf-16-le", "utf-16-be")
# cp1252, with a control character for each of the five bytes that mean nothing there.
_CP1252 = "".join(bytes([i]).decode("cp1252", "ignore") or chr(i) for i in range(256))

_live: weakref.WeakSet[Redactor] = weakref.WeakSet()


def _values(secret: str) -> tuple[Value, ...]:
    """What to look for: ``secret``, and each of its lines that is long enough."""
    if "\n" not in secret and "\r" not in secret:
        return (Value(secret),)
    unix = secret.replace("\r\n", "\n")
    # A stream doesn't wait after a blank line, so without the ones before it too.
    out = {unix, unix.strip("\r\n"), unix.strip()}
    if "\n" in unix.strip("\n"):
        out |= {line.strip() for line in unix.split("\n") if len(line.strip()) >= MIN_LINE_LEN}
    return tuple(Value(v) for v in out if len(v) >= MIN_SECRET_LEN or v == unix)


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
        # Secret -> what to look for. ``_version`` goes up after each change: other threads mask too.
        self._secrets: dict[str, tuple[Value, ...]] = {}
        self._rotating: OrderedDict[str, tuple[Value, ...]] = OrderedDict()
        self._version = 0
        self._known = 0, Values(())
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
            self._secrets[value] = _values(value)
            self._version += 1

    def add_rotating(self, value: str | None) -> None:
        """Like ``add``, for short-lived values (user tokens, codes): bounded, oldest out."""
        if value and len(value) >= MIN_SECRET_LEN:
            if value in self._rotating:
                self._rotating.move_to_end(value)
                return
            self._rotating[value] = _values(value)
            while len(self._rotating) > (self._keep or MAX_ROTATING):
                self._rotating.popitem(last=False)
            self._version += 1

    @property
    def values(self) -> set[str]:
        return {*self._secrets, *self._rotating}

    @property
    def longest(self) -> int:
        """Length of the longest text to mask: how much of one a cut can leave behind."""
        return self._look_for().longest

    def _look_for(self) -> Values:
        (made, known), version = self._known, self._version  # the version first: see __init__
        if made != version:
            secrets = [*self._secrets.values(), *self._rotating.values()]
            known = Values(value for values in secrets for value in values)
            self._known = version, known
        return known

    def redact(self, text: str, limit: int | None = None) -> str:
        """``text`` masked. With ``limit``, only its first ``limit`` characters."""
        return at_once(self.redacting(text, limit))

    def redacting(self, text: str, limit: int | None = None) -> Steps[str]:
        """``redact`` in steps, for a text whose length somebody else decides.

        What is after ``limit`` costs nothing. A secret that goes over it is still recognised.
        """
        known = self._look_for()
        if limit is not None:
            text = text[: limit + known.longest]
        spans = yield from known.search(text)
        end = len(text) if limit is None else min(limit, len(text))
        out, start = [], 0
        for i in range(0, len(spans), 10_000):
            some = spans[i : i + 10_000]
            stop = max(start, min(some[-1][1], end))
            out.append(_masked(text, some, start, stop))
            start = max(start, some[-1][1])
            yield
        out.append(text[start:end])
        return self._mask_shapes("".join(out))

    def _mask_shapes(self, text: str) -> str:
        if not self._shapes:
            return text
        text = _AUTH_SCHEME.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
        return _TOKEN_PAIR.sub(lambda m: f"{m.group(1)}{MASK}", text)

    def stream(self) -> RedactedStream:
        """For text that arrives in pieces."""
        return RedactedStream(self)

    def redacting_value(self, value: Any, room: int, each: int | None = None) -> Steps[Any]:
        """``value``, which is JSON-like, with each string masked, but not the dicts' keys.

        Raises ``TooLarge`` if it has more than ``room`` characters. Longer strings than
        ``each`` count as that long, and are cut there, with a "…".
        """
        yield from check_size(value, room, each)
        return (yield from self._redacting_value(value, each))

    def _redacting_value(self, value: Any, each: int | None) -> Steps[Any]:
        yield
        if isinstance(value, str):
            masked = yield from self.redacting(value, each)
            return masked if each is None or len(value) <= each else masked + "…"
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                out[k] = yield from self._redacting_value(v, each)
            return out
        if isinstance(value, list):
            items = []
            for v in value:
                items.append((yield from self._redacting_value(v, each)))
            return items
        return value


class TooLarge(ValueError):
    """More than somebody is going to look at."""


def check_size(value: Any, room: int, each: int | None = None) -> Steps[None]:
    """Raise ``TooLarge`` if JSON-like data or a model of it has more than ``room`` characters.

    Everything counts as one at least, and a string as ``each`` at most.
    """
    left, waiting = room, [iter((value,))]
    while waiting:
        yield
        item = next(waiting[-1], waiting)
        if item is waiting:
            waiting.pop()
            continue
        left -= 1
        if isinstance(item, str):
            left -= len(item) if each is None else min(each, len(item))
        elif isinstance(item, dict):
            waiting.append(iter(item.values()))
            waiting.append(iter(item))
        elif isinstance(item, (list, tuple)):
            waiting.append(iter(item))
        elif isinstance(item, BaseModel):
            waiting.append(iter((item.__dict__, item.model_extra or {})))
        if left < 0:
            raise TooLarge


def _masked(text: str, spans: list[tuple[int, int]], start: int = 0, end: int | None = None) -> str:
    """``text[start:end]`` with ``spans`` masked, also those that are partly in it."""
    end = len(text) if end is None else end
    out = []
    for a, b in spans:
        if b > start and a < end:
            out += [text[start:a], MASK]
            start = b
    return "".join([*out, text[start:end]])


def _system_encoding() -> str:
    """What programs here write if it isn't UTF-8."""
    try:
        name = codecs.lookup(locale.getencoding()).name
    except LookupError:
        name = "ascii"
    return "cp1252" if name in ("utf-8", "ascii") else name


def _legacy_forms(known: Values, system: str) -> list[bytes]:
    """Values that aren't ASCII as bytes, as text that is read as UTF-8 or ``system`` lacks them."""
    out: set[bytes] = set()
    for text in known.wide:
        read = text.encode(system, "backslashreplace")
        for encoding in _CODE_PAGES:
            form = text.encode(encoding, "backslashreplace")
            if form != read and not form.isascii():
                out.add(form)
        out |= {text.encode(e, "backslashreplace").replace(b"\0", b"") for e in _UTF_16}
    return sorted(out, key=len, reverse=True)


class RedactedStream:
    """Masks text that arrives in pieces, whole lines at a time.

    Lines that may be the beginning of a secret with several lines are kept back until it is
    clear whether they are. That is never more than the secret can be long, and a line that
    doesn't come to an end is shown in parts.
    """

    def __init__(self, redactor: Redactor) -> None:
        self._redactor = redactor
        self._lock = threading.Lock()  # ``held`` is for other threads
        self._kept = ""
        self._shown = 0  # up to here ``_kept`` is out already, as a mask
        self._lines = 0  # up to here ``_kept`` is whole lines that ``_open`` knows of
        self._values: Values | None = None
        self._open: list[Beginning] = []
        self._forms: tuple[Values, str, list[bytes]] | None = None  # see ``_legacy_forms``

    def decode(self, data: bytes, *, final: bool) -> tuple[str, bytes]:
        """A line of a program's output as text for ``feed``, and the bytes to put before the next.

        There are such bytes only when the line isn't ``final``, but goes on: it can end within a
        character. A line that isn't UTF-8 is read in the system's encoding. In others a secret
        would look different, so it is masked here.
        """
        known, system = self._redactor._look_for(), _system_encoding()
        if self._forms is None or self._forms[0] is not known or self._forms[1] != system:
            self._forms = known, system, _legacy_forms(known, system)
        data = data.replace(b"\0", b"")  # leaves the ASCII and Latin-1 characters of UTF-16
        mask = MASK.encode()
        for form in self._forms[2]:
            data = data.replace(form, mask)
        try:
            text, used = codecs.utf_8_decode(data, "strict", final)
            return text, data[used:]
        except UnicodeDecodeError:
            pass
        for value in known.wide:  # a program can write both
            data = data.replace(value.encode(errors="backslashreplace"), mask)
        if system == "cp1252":
            return codecs.charmap_decode(data, "strict", _CP1252)[0], b""
        return data.decode(system, "replace"), b""

    def feed(self, text: str) -> str:
        """Take in ``text``; return what can be shown now, masked."""
        with self._lock:
            self._kept += text
            known = self._redactor._look_for()
            out = ""
            if "\n" in text:
                out = self._show(known, self._whole_lines(known))
            if len(self._kept) - self._lines > MAX_STREAM_LINE + known.longest:
                # What is given up here is too long to be the beginning of a secret.
                out += self._show(known, len(self._kept) - known.longest, force=True)
            return out

    def flush(self) -> str:
        """The rest, once there is no more text."""
        with self._lock:
            out = self._show(self._redactor._look_for(), len(self._kept), force=True)
            self._kept, self._shown, self._lines, self._values = "", 0, 0, None
            return out

    def held(self) -> str:
        """The whole lines kept back now, masked, with what may be the beginning of a secret."""
        with self._lock:
            text = self._kept[: self._lines]
            spans = self._redactor._look_for().spans(text)
            start = self._begins()
            if start is not None:
                start = min([start, *(a for a, b in spans if a < start < b)])
                spans = [s for s in spans if s[1] <= start] + [(start, len(text))]
            return self._redactor._mask_shapes(_masked(text, spans, self._shown))

    def _begins(self) -> int | None:
        """Where the earliest part starts that may be the beginning of a secret."""
        return min((s for b in self._open if (s := b.start()) is not None), default=None)

    def _whole_lines(self, known: Values) -> int:
        """Go through the new lines; return up to where they can be shown."""
        if known is not self._values:  # secrets came or went: look at all that is kept anew
            self._values, self._lines = known, 0
            self._open = [Beginning(v) for v in known.multiline]
        end = self._kept.rfind("\n") + 1
        if self._open:
            new = self._kept[self._lines : end]
            for beginning in self._open:
                beginning.feed(new, self._lines)
        self._lines = end
        start = self._begins()
        return end if start is None else self._kept.rfind("\n", 0, start) + 1

    def _show(self, known: Values, end: int, *, force: bool = False) -> str:
        """``_kept`` up to ``end``, masked."""
        if end <= self._shown:
            return ""
        spans = known.spans(self._kept)
        if not force:
            # Rather keep a whole line that a secret goes through, unless this goes on and on.
            for a, b in reversed(spans):
                if a < end < b and len(self._kept) - a <= 3 * known.longest_raw:
                    end = self._kept.rfind("\n", 0, a) + 1
            if end <= self._shown:
                return ""
        out = self._redactor._mask_shapes(_masked(self._kept, spans, self._shown, end))
        self._shown = max([end, *(b for a, b in spans if a < end)]) - end
        self._kept, self._lines = self._kept[end:], max(0, self._lines - end)
        for beginning in self._open:
            beginning.move(end)
        return out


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


def redact_all(text: str, limit: int) -> str:
    """``text`` masked by every live redactor, and cut to ``limit`` characters."""
    known = list(_live)
    reach = limit + sum(r.longest for r in known)
    cut, text = len(text) > reach, text[:reach]
    for r in known:
        # What may be the beginning of a secret that was cut isn't shown. Counted from the end,
        # as the text gets shorter with each mask.
        text = r.redact(text, max(0, len(text) - r.longest) if cut else None)
    return text if len(text) <= limit and not cut else text[:limit] + "…"


class _Filter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not _live:
            return True
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001  (a broken record is the handler's problem)
            return True
        # A stdio server's stderr comes in parts of a limited size already, and all of it counts.
        whole = hasattr(record, "mcp_stderr_of")
        limit = len(message) if whole else MAX_LOG_MESSAGE
        record.msg, record.args = redact_all(message, limit), None
        if record.exc_info:
            text = record.exc_text or logging.Formatter().formatException(record.exc_info)
            record.exc_info, record.exc_text = None, redact_all(text, MAX_LOG_TRACEBACK)
        elif record.exc_text:
            record.exc_text = redact_all(record.exc_text, MAX_LOG_TRACEBACK)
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
