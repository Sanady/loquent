"""The arguments of a call as text a person can check before approving it.

Built from the agent's own text: a browser reads ``9007199254740993`` as ``...992``, and some
characters are invisible or reorder what is around them. The card must show this and only this.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterator
from typing import Any

MAX_CHARS = 20_000

# Controls, format characters (bidirectional, zero-width, tags), surrogates, private and
# unassigned ones, and every kind of space or separator but the plain space.
_ESCAPED = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"})
# Invisible ones that Unicode files under letters, marks or symbols.
_BLANK = [
    (0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F), (0x2800, 0x2800),
    (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0xE0100, 0xE01EF),
]  # fmt: skip


class _Number:
    """A number exactly as it was written."""

    def __init__(self, text: str) -> None:
        self.text = text


def _char(c: str) -> str:
    if c == " " or (c.isascii() and c.isprintable()):
        return c
    code = ord(c)
    if unicodedata.category(c) in _ESCAPED or any(a <= code <= b for a, b in _BLANK):
        return json.dumps(c)[1:-1] if code != 0x7F else "\\u007f"
    return c


def _string(text: str) -> str:
    # json.dumps escapes quotes, backslashes and the ASCII controls; the rest is done here.
    return "".join(map(_char, json.dumps(text, ensure_ascii=False)))


def _parts(value: Any, indent: str) -> Iterator[str]:
    if isinstance(value, _Number):
        yield value.text
    elif isinstance(value, str):
        yield _string(value)
    elif isinstance(value, (dict, list)) and value:
        pairs = isinstance(value, dict)
        yield "{" if pairs else "["
        inner = indent + "  "
        for i, item in enumerate(value.items() if pairs else value):
            yield f",\n{inner}" if i else f"\n{inner}"
            if pairs:
                yield f"{_string(item[0])}: "
                item = item[1]
            yield from _parts(item, inner)
        yield f"\n{indent}{'}' if pairs else ']'}"
    else:
        yield json.dumps(value)  # true, false, null, {} and []


def arguments_text(raw: str, *, max_chars: int = MAX_CHARS) -> tuple[str, bool]:
    """``raw`` (a JSON object, or empty for none) pretty-printed, and whether it was cut.

    A cut text ends with a line that says so. No argument can imitate that line: a line break
    inside a string is shown as ``\\n``.
    """
    value = json.loads(raw, parse_int=_Number, parse_float=_Number) if raw.strip() else {}
    out: list[str] = []
    size = 0
    for part in _parts(value, ""):
        out.append(part)
        size += len(part)
        if size > max_chars:
            note = f"[Cut here: only part of the {len(raw)} characters is shown]"
            return f"{''.join(out)[:max_chars]}\n{note}", True
    return "".join(out), False
