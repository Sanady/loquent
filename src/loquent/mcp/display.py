"""Text from models and servers in a form a person can check.

``arguments_text`` is for the arguments of a call that needs approval. Built here from the parsed arguments the tool will get: a browser reads ``9007199254740993`` as
``...992``, and some characters are invisible or reorder what is around them. The card must show
this and only this.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterator
from typing import Any

MAX_CHARS = 100_000

# Controls, format characters (bidirectional, zero-width, tags), surrogates, private and
# unassigned ones, and every kind of space or separator but the plain space.
_ESCAPED = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"})
# Invisible ones that Unicode files under letters, marks or symbols.
_BLANK = [
    (0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F), (0x2800, 0x2800),
    (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0x13441, 0x13442),
    (0x16FE4, 0x16FE4), (0x1D159, 0x1D159), (0xE0100, 0xE01EF),
]  # fmt: skip


_CHUNK = 1024  # how much of a string is escaped before the limit is looked at again


def _visible(match: re.Match[str]) -> str:
    c = match[0]
    code = ord(c)
    if unicodedata.category(c) in _ESCAPED or any(a <= code <= b for a, b in _BLANK):
        return "\\u007f" if c == "\x7f" else json.dumps(c)[1:-1]
    return c


def _escape(text: str) -> str:
    # json.dumps escapes quotes, backslashes and the ASCII controls; the rest is done here.
    return re.sub("[^ -~]", _visible, json.dumps(text, ensure_ascii=False)[1:-1])


def plain_text(text: str, limit: int, *, lines: bool = False) -> str:
    """Prose from a server, escaped like the arguments but for quotes and backslashes, and cut.

    With ``lines``, line breaks stay line breaks.
    """
    if lines:
        text = text.replace("\r\n", "\n")
    shown = re.sub("[^ -~\n]" if lines else "[^ -~]", _visible, text[: limit + 1])
    return shown if len(shown) <= limit else shown[: limit - 1] + "…"


def _string(text: str) -> Iterator[str]:
    yield '"'
    for i in range(0, len(text), _CHUNK):
        yield _escape(text[i : i + _CHUNK])
    yield '"'


def _parts(value: Any, indent: str) -> Iterator[str]:
    if isinstance(value, str):
        yield from _string(value)
    elif isinstance(value, (dict, list)) and value:
        pairs = isinstance(value, dict)
        yield "{" if pairs else "["
        inner = indent + "  "
        for i, item in enumerate(value.items() if pairs else value):
            yield f",\n{inner}" if i else f"\n{inner}"
            if pairs:
                yield from _string(item[0])
                yield ": "
                item = item[1]
            yield from _parts(item, inner)
        yield f"\n{indent}{'}' if pairs else ']'}"
    else:
        yield json.dumps(value)  # numbers as they will be sent, true, false, null, {} and []


def arguments_text(args: dict) -> str | None:
    """``args`` pretty-printed in full, or None when that takes more than ``MAX_CHARS``.

    Never a part of it: a model could hide what matters behind the cut.
    """
    out: list[str] = []
    size = 0
    for part in _parts(args, ""):
        out.append(part)
        size += len(part)
        if size > MAX_CHARS:
            return None
    return "".join(out)
