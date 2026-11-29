"""User appearance prefs: the schema, server-side validation and filtering by settings.

Prefs are untrusted user input, so every value is checked here before it is stored, and
again (key by key) before it is served, because settings can change after a row is written.

User CSS is the sensitive part. It only ever reaches the user's own page, as the
``textContent`` of a ``<style>`` element, and the CSP blocks external fetches from it. Two
extra rules keep it from defeating developer settings:

* ``</style`` is refused (defence in depth; ``textContent`` can't close the element anyway).
* ``@import``, ``@layer`` and ``@property`` are refused (Rulings Q22, Q27). ``@import`` and
  ``@layer`` could put rules into the ``lq.lock`` cascade layer; ``@property`` can register a
  locked token with a syntax its locked value fails, so the value falls back to the user's
  ``initial-value``. Each would beat ``lock_tokens``.

The check runs on CSS tokens, as a browser reads them: escapes are decoded (``@\\69mport``
is ``@import``), and comments, strings and ``url()`` contents are skipped, so a commented-out
``@import`` is allowed and a ``/*`` inside a string can't hide a real ``@layer``. Because
browsers have tokenized slightly differently (Ruling Q26), the scan runs once per variant and
refuses CSS that ANY variant reads as a forbidden at-rule:

* CSS Syntax 3 as specified today;
* with ``u+<hex>`` read as a unicode-range token (older spec, possibly WebKit);
* with the narrow non-ASCII ident set (newer spec drafts);
* both of the last two together.

A literal NUL is refused outright: no stylesheet needs one, and engines have differed on it.
The TS copy (frontend/src/state/userCss.ts) must give the same verdicts; both sides run
frontend/src/state/user-css-cases.json.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from loquent.settings import Settings, ThemeName

TextSize = Literal["s", "m", "l"]
Density = Literal["comfortable", "compact"]


class Prefs(BaseModel):
    """One user's appearance prefs. Every field is optional; unset means "the default"."""

    model_config = ConfigDict(extra="forbid")

    theme: ThemeName | None = None
    accent: str | None = None
    text: TextSize | None = None
    density: Density | None = None
    css: str | None = None


class _Shape(BaseModel):
    """The PUT body's shape and types, with any theme string (its value is checked after)."""

    model_config = ConfigDict(extra="forbid")

    theme: str | None = None
    accent: str | None = None
    text: TextSize | None = None
    density: Density | None = None
    css: str | None = None


class PrefsError(ValueError):
    """A validation failure; ``str(error)`` is the machine-readable reason code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---------- accent: a strict CSS color allowlist ----------

MAX_ACCENT_CHARS = 64

# CSS Color 4 named colors (transparent and currentcolor are not useful accents).
_NAMED_COLORS = """
    aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue
    blueviolet brown burlywood cadetblue chartreuse chocolate coral cornflowerblue
    cornsilk crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey
    darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon
    darkseagreen darkslateblue darkslategray darkslategrey darkturquoise darkviolet
    deeppink deepskyblue dimgray dimgrey dodgerblue firebrick floralwhite forestgreen
    fuchsia gainsboro ghostwhite gold goldenrod gray green greenyellow grey honeydew
    hotpink indianred indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon
    lightblue lightcoral lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey
    lightpink lightsalmon lightseagreen lightskyblue lightslategray lightslategrey
    lightsteelblue lightyellow lime limegreen linen magenta maroon mediumaquamarine
    mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue
    mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream mistyrose
    moccasin navajowhite navy oldlace olive olivedrab orange orangered orchid
    palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink
    plum powderblue purple rebeccapurple red rosybrown royalblue saddlebrown salmon
    sandybrown seagreen seashell sienna silver skyblue slateblue slategray slategrey
    snow springgreen steelblue tan teal thistle tomato turquoise violet wheat white
    whitesmoke yellow yellowgreen
"""
NAMED_COLORS = frozenset(_NAMED_COLORS.split())

_HEX = re.compile(r"#(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})", re.IGNORECASE)
_NUM = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:%|deg)?"
_FUNC = re.compile(
    rf"(?:rgba?|hsla?)\([ \t]*{_NUM}"
    rf"(?:[ \t]*,[ \t]*{_NUM}[ \t]*,[ \t]*{_NUM}(?:[ \t]*,[ \t]*{_NUM})?"  # legacy commas
    rf"|[ \t]+{_NUM}[ \t]+{_NUM}(?:[ \t]*/[ \t]*{_NUM})?)"  # space-separated, / alpha
    r"[ \t]*\)",
    re.IGNORECASE,
)


def is_css_color(value: str) -> bool:
    """True for ``#rgb``, ``#rrggbb``, ``#rrggbbaa``, numeric ``rgb()``/``rgba()``/``hsl()``/
    ``hsla()`` and CSS named colors. Everything else (``var()``, ``calc()``, escapes,
    anything that could end a declaration) is refused."""
    if not isinstance(value, str):
        return False
    v = value.strip()
    if not v or len(v) > MAX_ACCENT_CHARS or not v.isascii():
        return False
    return bool(_HEX.fullmatch(v) or _FUNC.fullmatch(v) or v.lower() in NAMED_COLORS)


# ---------- user CSS: a CSS Syntax 3 tokenizer, just enough to find at-keywords ----------

FORBIDDEN_AT_RULES = frozenset({"import", "layer", "property"})
_STYLE_CLOSE = re.compile(r"</style", re.IGNORECASE)
_HEXDIGITS = frozenset("0123456789abcdefABCDEF")
_WS = frozenset(" \t\n")


def _ascii_lower(s: str) -> str:
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


# The narrow non-ASCII ident code points (CSS Syntax 3, newer drafts).
_NARROW_RANGES = (
    (0xB7, 0xB7),
    (0xC0, 0xD6),
    (0xD8, 0xF6),
    (0xF8, 0x37D),
    (0x37F, 0x1FFF),
    (0x200C, 0x200D),
    (0x203F, 0x2040),
    (0x2070, 0x218F),
    (0x2C00, 0x2FEF),
    (0x3001, 0xD7FF),
    (0xF900, 0xFDCF),
    (0xFDF0, 0xFFFD),
    (0x10000, 0x10FFFF),
)


def _narrow_non_ascii(c: str) -> bool:
    o = ord(c)
    return any(lo <= o <= hi for lo, hi in _NARROW_RANGES)


def _non_printable(c: str) -> bool:
    o = ord(c)
    return o <= 0x08 or o == 0x0B or 0x0E <= o <= 0x1F or o == 0x7F


class _Scanner:
    """Walks the token stream and records every at-keyword's decoded name."""

    def __init__(self, css: str, *, unicode_range: bool = False, narrow: bool = False) -> None:
        self.unicode_range = unicode_range
        self.narrow = narrow
        # Input preprocessing: newlines normalised, NUL replaced.
        self.s = css.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
        self.s = self.s.replace("\0", "�")
        self.i = 0
        self.at_keywords: list[str] = []

    def name_start(self, c: str) -> bool:
        if c == "":
            return False
        if c.isascii():
            return c.isalpha() or c == "_"
        return _narrow_non_ascii(c) if self.narrow else True

    def name_char(self, c: str) -> bool:
        return self.name_start(c) or c.isdigit() and c.isascii() or c == "-"

    def peek(self, k: int = 0) -> str:
        j = self.i + k
        return self.s[j] if j < len(self.s) else ""

    def valid_escape(self, k: int = 0) -> bool:
        return self.peek(k) == "\\" and self.peek(k + 1) not in ("", "\n")

    def starts_ident(self, k: int = 0) -> bool:
        c1, c2 = self.peek(k), self.peek(k + 1)
        if c1 == "-":
            return self.name_start(c2) or c2 == "-" or self.valid_escape(k + 1)
        if c1 == "\\":
            return self.valid_escape(k)
        return self.name_start(c1)

    def starts_number(self, k: int = 0) -> bool:
        c1, c2, c3 = self.peek(k), self.peek(k + 1), self.peek(k + 2)
        if c1 in "+-" and c1:
            return c2.isdigit() and c2.isascii() or (c2 == "." and c3.isdigit() and c3.isascii())
        if c1 == ".":
            return c2.isdigit() and c2.isascii()
        return c1.isdigit() and c1.isascii()

    def escape(self) -> str:
        """Consume an escape (the backslash already consumed) and return its code point."""
        c = self.peek()
        if c == "":
            return "�"
        if c in _HEXDIGITS:
            digits = ""
            while len(digits) < 6 and self.peek() in _HEXDIGITS and self.peek():
                digits += self.peek()
                self.i += 1
            if self.peek() in _WS and self.peek():
                self.i += 1
            cp = int(digits, 16)
            if cp == 0 or 0xD800 <= cp <= 0xDFFF or cp > 0x10FFFF:
                return "�"
            return chr(cp)
        self.i += 1
        return c

    def name(self) -> str:
        out = []
        while True:
            c = self.peek()
            if self.name_char(c):
                out.append(c)
                self.i += 1
            elif self.valid_escape():
                self.i += 1
                out.append(self.escape())
            else:
                return "".join(out)

    def string(self, quote: str) -> None:
        while True:
            c = self.peek()
            if c == "":
                return
            self.i += 1
            if c == quote:
                return
            if c == "\n":  # bad string: the newline is reconsumed as whitespace
                self.i -= 1
                return
            if c == "\\":
                if self.peek() == "":
                    return
                if self.peek() == "\n":
                    self.i += 1
                else:
                    self.escape()

    def bad_url_remnants(self) -> None:
        while True:
            c = self.peek()
            if c == "" or c == ")":
                self.i += 1 if c else 0
                return
            if self.valid_escape():
                self.i += 1
                self.escape()
            else:
                self.i += 1

    def url(self) -> None:
        while self.peek() in _WS and self.peek():
            self.i += 1
        while True:
            c = self.peek()
            if c == "" or c == ")":
                self.i += 1 if c else 0
                return
            if c in _WS:
                while self.peek() in _WS and self.peek():
                    self.i += 1
                if self.peek() in ("", ")"):
                    self.i += 1 if self.peek() else 0
                    return
                self.bad_url_remnants()
                return
            if c in "\"'(" or _non_printable(c):
                self.bad_url_remnants()
                return
            if c == "\\":
                if self.valid_escape():
                    self.i += 1
                    self.escape()
                    continue
                self.bad_url_remnants()
                return
            self.i += 1

    def ident_like(self) -> None:
        name = self.name()
        if _ascii_lower(name) == "url" and self.peek() == "(":
            self.i += 1
            j = self.i
            while self.s[j : j + 1] in _WS and j < len(self.s):
                j += 1
            if self.s[j : j + 1] in ("'", '"'):
                return  # a function token; the string is tokenized normally
            self.url()
        elif self.peek() == "(":
            self.i += 1

    def numeric(self) -> None:
        if self.peek() in "+-" and self.peek():
            self.i += 1
        while self.peek().isdigit() and self.peek().isascii():
            self.i += 1
        if self.peek() == "." and self.peek(1).isdigit() and self.peek(1).isascii():
            self.i += 1
            while self.peek().isdigit() and self.peek().isascii():
                self.i += 1
        if self.peek() in ("e", "E") and self.peek():
            k = 2 if self.peek(1) in ("+", "-") and self.peek(1) else 1
            if self.peek(k).isdigit() and self.peek(k).isascii():
                self.i += k
                while self.peek().isdigit() and self.peek().isascii():
                    self.i += 1
        if self.starts_ident():
            self.name()
        elif self.peek() == "%":
            self.i += 1

    def starts_urange(self) -> bool:
        c2, c3 = self.peek(1), self.peek(2)
        return c2 == "+" and c3 != "" and (c3 in _HEXDIGITS or c3 == "?")

    def urange(self) -> None:
        """A unicode-range token (u+0-7f, u+4??), the u already peeked."""
        self.i += 2
        n = 0
        while n < 6 and self.peek() != "" and self.peek() in _HEXDIGITS:
            self.i += 1
            n += 1
        q = 0
        while n + q < 6 and self.peek() == "?":
            self.i += 1
            q += 1
        if q:
            return
        if self.peek() == "-" and self.peek(1) != "" and self.peek(1) in _HEXDIGITS:
            self.i += 1
            n = 0
            while n < 6 and self.peek() != "" and self.peek() in _HEXDIGITS:
                self.i += 1
                n += 1

    def run(self) -> list[str]:
        while self.i < len(self.s):
            c = self.peek()
            if c == "/" and self.peek(1) == "*":
                end = self.s.find("*/", self.i + 2)
                self.i = len(self.s) if end < 0 else end + 2
            elif c in ('"', "'"):
                self.i += 1
                self.string(c)
            elif c == "@":
                self.i += 1
                if self.starts_ident():
                    self.at_keywords.append(_ascii_lower(self.name()))
            elif c == "#":
                self.i += 1
                if self.name_char(self.peek()) or self.valid_escape():
                    self.name()
            elif self.starts_number():
                self.numeric()
            elif c == "-" and self.peek(1) == "-" and self.peek(2) == ">":
                self.i += 3  # CDC
            elif c == "<" and self.s.startswith("!--", self.i + 1):
                self.i += 4  # CDO (else "<!--url(" would read as the ident "--url")
            elif self.unicode_range and c in ("u", "U") and self.starts_urange():
                self.urange()
            elif self.starts_ident():
                self.ident_like()
            else:
                # whitespace, punctuation, CDO, a lone backslash and other delimiters
                self.i += 1
        return self.at_keywords


def at_keywords(css: str, *, unicode_range: bool = False, narrow: bool = False) -> list[str]:
    """The decoded, ASCII-lowercased names of every at-keyword token in ``css``, as one
    tokenizer variant reads it (default: CSS Syntax 3 as specified)."""
    return _Scanner(css, unicode_range=unicode_range, narrow=narrow).run()


# (unicode_range, narrow): CSS Syntax 3, unicode-range, narrow idents, both.
SCAN_VARIANTS = ((False, False), (True, False), (False, True), (True, True))

# The version of the user-CSS rules above. Stored with prefs that carry CSS, so a GET skips the
# scan for CSS this version already accepted; bump it whenever the rules change, and stored CSS
# is checked again under the new rules.
RULES_VERSION = 2
_URANGE_START = re.compile(r"[uU]\+")


def scan_variants(css: str) -> list[tuple[bool, bool]]:
    """The tokenizer variants that can read ``css`` differently from each other.

    The unicode-range variant only differs where a literal ``u+``/``U+`` starts a token, and
    the narrow-ident variant only where there is a non-ASCII character; without either, those
    variants tokenize exactly like the plain scan and are skipped.
    """
    urange = bool(_URANGE_START.search(css))
    narrow = not css.isascii()
    return [(u, n) for u, n in SCAN_VARIANTS if (urange or not u) and (narrow or not n)]


def forbidden_css(css: str) -> bool:
    """True when user CSS contains ``</style``, a NUL, or an ``@import``, ``@layer`` or
    ``@property`` at-rule as any tokenizer variant reads it."""
    if "\0" in css or _STYLE_CLOSE.search(css):
        return True
    # An at-keyword token starts with a literal "@": the tokenizer only produces one when it
    # meets the "@" code point itself. An escape such as "\40" never makes one (at the start of
    # a token it begins an ident, and inside a name it is part of that name), and input
    # preprocessing only rewrites newlines and NUL. No "@", no at-rule: skip the scan.
    if "@" not in css:
        return False
    return any(
        name in FORBIDDEN_AT_RULES
        for u, n in scan_variants(css)
        for name in at_keywords(css, unicode_range=u, narrow=n)
    )


# ---------- validation ----------


def _clean(raw: dict[str, Any]) -> dict[str, Any]:
    """Null and empty-string values mean "unset". Lone surrogates are not valid UTF-8."""
    out = {}
    for k, v in raw.items():
        if v is None or v == "":
            continue
        if isinstance(v, str):
            try:
                v.encode("utf-8")
            except UnicodeEncodeError:
                raise PrefsError("invalid") from None
        out[k] = v
    return out


def validate_prefs(raw: dict, settings: Settings, *, scan_css: bool = True) -> Prefs:
    """Check a PUT body against the schema and the current settings.

    Raises ``PrefsError`` (a ``ValueError``) whose message is one of:
    ``prefs_disabled``, ``theme_not_allowed``, ``invalid`` (unknown key, wrong type or enum),
    ``accent_locked``, ``accent_invalid``, ``css_forbidden`` (``</style``, a NUL, ``@import``,
    ``@layer``, ``@property``, or any CSS while ``allow_user_css`` is off) and
    ``css_too_large``.
    An empty body is always valid: it clears the prefs (Reset). ``scan_css=False`` skips
    the (costly) at-rule scan for CSS already accepted under the current ``RULES_VERSION``;
    every other check still runs.

    CPU-bound on large CSS: call it off the event loop (``run_in_threadpool``).
    """
    if not isinstance(raw, dict):
        raise PrefsError("invalid")
    data = _clean(raw)
    if data and not settings.allow_user_prefs:
        raise PrefsError("prefs_disabled")
    # Shape and types first: a non-string theme is `invalid`, an unknown name not allowed.
    try:
        shape = _Shape.model_validate(data, strict=True)
    except ValidationError:
        raise PrefsError("invalid") from None
    if shape.theme is not None and shape.theme != "system" and shape.theme not in settings.themes:
        raise PrefsError("theme_not_allowed")
    prefs = Prefs.model_validate(shape.model_dump(exclude_none=True), strict=True)
    if prefs.accent is not None:
        if "accent" in settings.lock_tokens:
            raise PrefsError("accent_locked")
        if not is_css_color(prefs.accent):
            raise PrefsError("accent_invalid")
        prefs.accent = prefs.accent.strip()
    if prefs.css is not None:
        if not settings.allow_user_css:
            raise PrefsError("css_forbidden")
        if len(prefs.css.encode("utf-8")) > settings.max_user_css_kb * 1024:
            raise PrefsError("css_too_large")
        if scan_css and forbidden_css(prefs.css):
            raise PrefsError("css_forbidden")
        if not scan_css and ("\0" in prefs.css or _STYLE_CLOSE.search(prefs.css)):
            raise PrefsError("css_forbidden")
    return prefs


def filter_prefs(stored: dict, settings: Settings) -> dict:
    """The stored prefs the current settings still allow, key by key.

    A theme no longer in ``themes``, ``css`` while ``allow_user_css`` is off, ``accent`` while
    it is locked, and anything that fails today's validation are dropped silently (Review
    Focus 2). With ``allow_user_prefs`` off the result is ``{}``.

    Stored CSS is scanned for forbidden at-rules only when the row's ``rules_version`` is not
    the current one (older rows have none, so they are scanned).
    """
    if not settings.allow_user_prefs or not isinstance(stored, dict):
        return {}
    scan = stored.get("rules_version") != RULES_VERSION
    out: dict[str, Any] = {}
    for key, value in stored.items():
        if key == "rules_version":
            continue
        try:
            one = validate_prefs({key: value}, settings, scan_css=scan)
            one = one.model_dump(exclude_none=True)
        except ValueError:
            continue
        out.update(one)
    return out


def to_stored(prefs: Prefs) -> dict:
    """The row to store for prefs that passed ``validate_prefs``: CSS carries the rules
    version it was checked under."""
    row = prefs.model_dump(exclude_none=True)
    if "css" in row:
        row["rules_version"] = RULES_VERSION
    return row


def hidden_stored(stored: dict, settings: Settings) -> dict:
    """The stored keys today's settings hide from the client, to keep through a PUT.

    A PUT replaces the keys the client can see; it must not delete what the client was never
    shown (Ruling Q31): a locked ``accent``, a ``theme`` no longer in ``themes``, and ``css``
    (with the ``rules_version`` it was checked under, absent for older rows) while
    ``allow_user_css`` is off, or when GET leaves it out because it is over today's
    ``max_user_css_kb`` or today's rules (``RULES_VERSION``) refuse it. Such CSS is kept until
    the client sends CSS of its own or Reset (DELETE) clears the row. The values go back as
    stored, without re-validation: GET still filters them. With ``allow_user_prefs`` off
    nothing is kept, so PUT ``{}`` still clears the row.

    CPU-bound on large CSS (the rules scan of an older row): call it off the event loop.
    """
    if not isinstance(stored, dict) or not settings.allow_user_prefs:
        return {}
    out: dict[str, Any] = {}
    if "accent" in settings.lock_tokens and "accent" in stored:
        out["accent"] = stored["accent"]
    css = stored.get("css")
    if "css" in stored and (
        not settings.allow_user_css or _css_hidden_by_get(css, stored, settings)
    ):
        out["css"] = css
        if "rules_version" in stored:
            out["rules_version"] = stored["rules_version"]
    theme = stored.get("theme")
    if isinstance(theme, str) and theme != "system" and theme not in settings.themes:
        out["theme"] = theme
    return out


def _css_hidden_by_get(css: Any, stored: dict, settings: Settings) -> bool:
    """True for stored CSS that GET leaves out for its size or today's rules (CSS allowed)."""
    if not isinstance(css, str) or not css:
        return False
    try:
        validate_prefs(
            {"css": css}, settings, scan_css=stored.get("rules_version") != RULES_VERSION
        )
    except PrefsError:
        return True
    return False


def prefs_for_get(stored: dict, settings: Settings) -> dict:
    """GET: the prefs to serve. Scans the CSS at most once, and never changes the row.

    CSS checked under the current ``RULES_VERSION`` (stored by a PUT) is not scanned again. A
    row with an older version, or none, is scanned on every GET until the user's next PUT
    rewrites it: a GET never writes (a write-back could overwrite a concurrent PUT). CSS that
    today's rules refuse is left out of the answer and stays stored.

    CPU-bound on large CSS: call it off the event loop (``run_in_threadpool``).
    """
    if not isinstance(stored, dict) or stored.get("rules_version") == RULES_VERSION:
        return filter_prefs(stored, settings)
    css = stored.get("css")
    # Only scan CSS today's settings would serve: prefs or CSS turned off, or CSS over today's
    # size limit, is dropped by filter_prefs anyway, so it is dropped here without a scan.
    served = (
        settings.allow_user_prefs
        and settings.allow_user_css
        and isinstance(css, str)
        and bool(css)
        and len(css.encode("utf-8", "surrogatepass")) <= settings.max_user_css_kb * 1024
    )
    passes = served and not forbidden_css(css)
    # Scanned just now: mark a local copy as checked so filter_prefs doesn't scan it again.
    view = {k: v for k, v in stored.items() if k != "css" or passes}
    return filter_prefs({**view, "rules_version": RULES_VERSION}, settings)
