"""Find values in text whichever way each of their characters is written there.

A character can stand for itself or be escaped, as programs do it in JSON, a ``repr`` or a URL:
``\\n``, ``\\"``, ``\\x2b``, ``\\u002B``, ``%2b``, a surrogate pair, the UTF-8 bytes of a character, or
``+`` for a space. Every character is matched on its own, so it doesn't matter which program wrote
the text or which characters it escapes. A backslash may itself be escaped once more (JSON inside
JSON), and ``\\r\\n`` counts as ``\\n``.

What makes this work in a time that no text can blow up:

- Most values are ASCII without a backslash or percent sign. They are searched for in the text
  with all escapes undone, which is one pass over the text for all values together.
- Undoing escapes is ambiguous in the other cases: ``\\new`` can be a line's end and ``ew``, or the
  end of a path and ``new``. There ``Bits`` follows every reading at once. It keeps a set of
  positions as the bits of one integer, so a step takes the same time however many there are. It
  looks only at the surroundings of the value's ``core``, a part that undoing can't have changed.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator
from functools import cached_property
from itertools import accumulate

Span = tuple[int, int]

# How a character can be written, as something to go through from left to right: a string is one
# character out of several, ``_RUN`` is one to three backslashes, and a tuple is a choice of
# sequences of these.
_RUN = object()

_LETTERS = {"\a": "a", "\b": "b", "\t": "t", "\n": "n", "\v": "v", "\f": "f", "\r": "r"}
_CONTROL = {letter: char for char, letter in _LETTERS.items()}
_H = "[0-9a-fA-F]"
_LF = r"(?:\n|\\{1,3}(?:n|x0[aA]|u000[aA])|%0[aA])"
# A CR LF, however each of the two is written.
_CR_LF = rf"\r{_LF}|\\\\{{0,2}}(?:r|x0[dD]|u000[dD]){_LF}|%0[dD]{_LF}"
# Each part starts with a plain character: the search is several times faster that way.
_ESCAPE = (
    rf"{_CR_LF}"
    rf"|\\\\{{0,2}}(?:u{_H}{{4}}|x{_H}{{2}}|U00(?:0{_H}|10){_H}{{4}}|[abfnrtv]|(?=[^A-Za-z0-9%\\]))"
    rf"|%{_H}{{2}}"
)
_SPLIT = re.compile(f"({_ESCAPE})")
# A character that undoing escapes leaves as its UTF-8 bytes or as a surrogate pair.
_SPLIT_WIDE = re.compile(
    "([\xc2-\xdf][\x80-\xbf]|[\xe0-\xef][\x80-\xbf]{2}|[\xf0-\xf4][\x80-\xbf]{3}"
    "|[\ud800-\udbff][\udc00-\udfff])"
)
_CRLF = re.compile(_CR_LF)
_AMBIGUOUS = re.compile(r"[\\%\r]|[^\x00-\x7f]")
# What an escape just before a value can swallow of it, and what a value can end with that the
# text after it makes an escape.
_SWALLOWED = re.compile(
    rf"x{_H}{{2}}|u{_H}{{4}}|U{_H}{{8}}|u{_H}{{3}}\Z|U{_H}{{3,7}}\Z|{_H}{{1,8}}|[abfnrtv]"
)
_CUT_SHORT = re.compile(rf"(?:\\(?:x{_H}?|u{_H}{{0,3}}|U{_H}{{0,7}})?|%{_H}?)\Z")
_NOT_CORE = re.compile(rf"{_ESCAPE}|[\\%\r\x80-\xff\ud800-\udfff]")
_NOT_CORE_OR_PLUS = re.compile(rf"{_NOT_CORE.pattern}|\+")


def _hex(code: int, digits: int) -> tuple[str, ...]:
    return tuple(d if d.isdigit() else d + d.upper() for d in f"{code:0{digits}x}")


def _byte(code: int) -> tuple:
    """One byte of a character's UTF-8, also after something has read it as Latin-1."""
    char = chr(code)
    again = tuple(
        ((_RUN, "x", *_hex(b, 2)), ("%", *_hex(b, 2))) for b in char.encode() if code > 0x7F
    )
    ways = (
        (char,),
        (_RUN, "x", *_hex(code, 2)),
        (_RUN, "u", *_hex(code, 4)),
        ("%", *_hex(code, 2)),
    )
    return (*ways, again) if again else ways


def _ways(char: str) -> tuple:
    if char == "\n":
        return ((_one(char),), (_one("\r"), _one(char)))
    return _one(char)


def _one(char: str) -> tuple:
    code = ord(char)
    ways: list[tuple] = [(" +" if char == " " else char,)]
    if char == "\\":
        ways += [(_RUN,), ("\\",) * 4]
    elif char in _LETTERS:
        ways += [(_RUN, _LETTERS[char]), (_RUN, char)]
    elif code < 0x80 and not char.isalnum():
        ways.append((_RUN, ways[0][0]))
    if code <= 0xFF:
        ways.append((_RUN, "x", *_hex(code, 2)))
    if code <= 0xFFFF:
        ways.append((_RUN, "u", *_hex(code, 4)))
    else:
        high, low = divmod(code - 0x10000, 0x400)
        ways.append((_RUN, "u", *_hex(0xD800 + high, 4), _RUN, "u", *_hex(0xDC00 + low, 4)))
        ways.append((_RUN, "U", *_hex(code, 8)))
    if code < 0x80:
        ways.append(("%", *_hex(code, 2)))
    else:
        ways.append(tuple(_byte(b) for b in char.encode("utf-8", "surrogatepass")))
    return tuple(ways)


def _length(item: object) -> int:
    """How long ``item`` can be in the text."""
    if item is _RUN:
        return 3
    if isinstance(item, str):
        return 1
    return max(sum(map(_length, way)) for way in item)  # type: ignore[attr-defined]


def _pattern(item: object) -> str:
    if item is _RUN:
        return r"\\{1,3}"
    if isinstance(item, str):
        return f"[{re.escape(item)}]"
    return f"(?:{'|'.join(''.join(map(_pattern, w)) for w in item)})"  # type: ignore[attr-defined]


_ITEMS: dict[str, tuple] = {chr(i): _ways(chr(i)) for i in range(0x80)}
_LENGTHS = {char: _length(item) for char, item in _ITEMS.items()}


def _longest(text: str) -> int:
    """How long ``text`` can get when it is written."""
    return sum(_LENGTHS.get(c) or _length(_ways(c)) for c in text)


class Value:
    """A value to look for. ``\\n`` in it is also found as ``\\r\\n``, so it is better without."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.spaced = " " in self.text
        # In the text a plus can be either.
        self.both = self.spaced and "+" in self.text
        self.wide = not text.isascii()
        self.needs_escape = "\\" in self.text or "%" in self.text
        self.plain = not _AMBIGUOUS.search(self.text)

    @cached_property
    def longest(self) -> int:
        return _longest(self.text)

    @cached_property
    def items(self) -> list[tuple]:
        return [_ITEMS.get(c) or _ways(c) for c in self.text]

    @cached_property
    def core(self) -> tuple[int, str]:
        """(position, text) of the longest part that undoing escapes leaves as it is."""
        text = _CUT_SHORT.sub("", self.text)
        swallowed = _SWALLOWED.match(text)
        gaps = _NOT_CORE_OR_PLUS if self.both else _NOT_CORE
        best, start = (0, ""), swallowed.end() if swallowed else 0
        for gap in [*gaps.finditer(text, start), None]:
            part = text[start : gap.start() if gap else len(text)]
            if len(part) > len(best[1]):
                best = start, part
            start = gap.end() if gap else 0
        return best

    @cached_property
    def around_core(self) -> Span:
        """How much text there can be before and after the start of ``core``."""
        at = self.core[0]
        return _longest(self.text[:at]) + 4, _longest(self.text[at:])

    def clear_ends(self, before: str) -> bool:
        """Whether the value, as it is, can't share a character with an escape next to it."""
        return not self._open_end and (
            not self._open_start or ("\\" not in before and "%" not in before)
        )

    @cached_property
    def _open_start(self) -> bool:
        return _SWALLOWED.match(self.text) is not None or self.text[0] in "\\%"

    @cached_property
    def _open_end(self) -> bool:
        return _CUT_SHORT.search(self.text) is not None

    @cached_property
    def period(self) -> int:
        """How far apart two occurrences are at least: they overlap if it ends as it begins."""
        text, ends = self.text, [0]
        for char in text[1:]:
            k = ends[-1]
            while k and text[k] != char:
                k = ends[k - 1]
            ends.append(k + (text[k] == char))
        return len(text) - ends[-1]

    @cached_property
    def begins(self) -> re.Pattern[str]:
        """Its first characters, for a value without a ``core``."""
        return re.compile("".join(map(_pattern, self.items[:3])))


class Bits:
    """Sets of positions in ``text``, each as the bits of an integer."""

    def __init__(self, text: str) -> None:
        self.size = len(text)
        self._text = text
        self._masks: dict[str, int] = {}

    @cached_property
    def _bytes(self) -> bytes:
        text = self._text
        try:
            data = text.encode("latin-1")
        except UnicodeEncodeError:
            data = re.sub(r"[^\x00-\xff]", "\0", text).encode("latin-1")
        return data[::-1]  # the first character is the lowest bit

    def _mask(self, chars: str) -> int:
        """Where one of ``chars`` is."""
        mask = self._masks.get(chars)
        if mask is None:
            if not self.size:
                mask = 0
            elif ord(chars[0]) > 0xFF:
                marked = re.sub(f"[^{re.escape(chars)}]", "0", self._text)
                mask = int(marked.replace(chars, "1")[::-1], 2)
            else:
                table = bytearray(b"0" * 256)
                for char in chars:
                    table[ord(char)] = ord("1")
                mask = int(self._bytes.translate(table), 2)
            self._masks[chars] = mask
        return mask

    def ahead(self, at: int, item: object) -> int:
        """Where ``item`` ends if it starts at one of ``at``."""
        if isinstance(item, str):
            return (at & self._mask(item)) << 1
        if item is _RUN:
            mask = self._mask("\\")
            one = (at & mask) << 1
            two = (one & mask) << 1
            return one | two | (two & mask) << 1
        out = 0
        for way in item:  # type: ignore[attr-defined]
            end = at
            for step in way:
                end = self.ahead(end, step)
                if not end:
                    break
            out |= end
        return out

    def back(self, at: int, item: object) -> int:
        """Where ``item`` starts if it ends at one of ``at``."""
        if isinstance(item, str):
            return (at >> 1) & self._mask(item)
        if item is _RUN:
            mask = self._mask("\\")
            one = (at >> 1) & mask
            two = (one >> 1) & mask
            return one | two | (two >> 1) & mask
        out = 0
        for way in item:  # type: ignore[attr-defined]
            start = at
            for step in reversed(way):
                start = self.back(start, step)
                if not start:
                    break
            out |= start
        return out

    def find(self, value: Value) -> Iterator[Span]:
        ends = (1 << self.size) - 1
        for item in value.items:
            ends = self.ahead(ends, item)
            if not ends:
                return
        starts = ends
        for item in reversed(value.items):
            starts = self.back(starts, item)
        first, last = _positions(starts), _positions(ends)
        shortest = len(value.text)
        # Occurrences may overlap. Each start is paired with the next end, and the other way round.
        for start in first:
            yield start, last[bisect_left(last, start + shortest)]
        for end in last:
            yield first[bisect_right(first, end - shortest) - 1], end


def _positions(bits: int) -> list[int]:
    return [m.start() for m in re.finditer("1", bin(bits)[:1:-1])]


class _Undone(dict[str, str]):
    """Escape -> the character it stands for ("" for backslashes that only quote the next one)."""

    def __missing__(self, escape: str) -> str:
        if escape[0] == "%" and len(escape) == 3:
            char = chr(int(escape[1:], 16))
        elif _CRLF.fullmatch(escape):
            char = "\n"
        else:
            rest = escape.lstrip("\\")
            char = chr(int(rest[1:], 16)) if len(rest) > 1 else _CONTROL.get(rest, "")
        self[escape] = char
        return char


class _UndoWide(dict[str, str]):
    def __missing__(self, written: str) -> str:
        data = written.encode("utf-16-le" if written[0] > "\xff" else "latin-1", "surrogatepass")
        char = data.decode("utf-16-le" if written[0] > "\xff" else "utf-8", "replace")
        self[written] = char = char if len(char) == 1 else written[0]
        return char


class _Flat:
    """``text`` with its escapes undone, and the way back."""

    def __init__(self, text: str, split: re.Pattern[str] | None, undo: dict[str, str]) -> None:
        # What stays and what is undone take turns.
        self._parts = split.split(text) if split else [text]
        self._undone = self._parts[:]
        self._undone[1::2] = map(undo.__getitem__, self._parts[1::2])
        self.changed = len(self._parts) > 1
        self.text = "".join(self._undone) if self.changed else text

    @cached_property
    def spaced(self) -> str:
        """The same with a space for each ``+``, except for one that was escaped."""
        if "+" not in self.text:
            return self.text
        parts = self._undone[:]
        parts[::2] = [p.replace("+", " ") for p in parts[::2]]
        return "".join(parts)

    @cached_property
    def _offsets(self) -> tuple[list[int], list[int]]:
        return (
            list(accumulate(map(len, self._undone), initial=0)),
            list(accumulate(map(len, self._parts), initial=0)),
        )

    def span(self, start: int, end: int) -> Span:
        """Where ``self.text[start:end]`` is in the original text."""
        if not self.changed:
            return start, end
        undone, original = self._offsets
        first = bisect_right(undone, start) - 1
        last = bisect_right(undone, end - 1) - 1
        begin = original[first]
        if first % 2 == 0:
            if start > undone[first]:
                begin += start - undone[first]
            elif first and not self._undone[first - 1]:  # the backslash before a quote
                begin = original[first - 1]
        stop = original[last + 1] if last % 2 else original[last] + end - undone[last]
        return begin, stop


class _Wide:
    """``flat`` with the characters put together that it has as bytes or as surrogates."""

    def __init__(self, flat: _Flat) -> None:
        undo = _UndoWide()
        self._layers = [flat]
        for _ in range(2):  # twice, for UTF-8 that was read as Latin-1
            self._layers.append(_Flat(self._layers[-1].text, _SPLIT_WIDE, undo))
        self.text = self._layers[-1].text

    @cached_property
    def spaced(self) -> str:
        text, undo = self._layers[0].spaced, _UndoWide()
        for _ in self._layers[1:]:
            text = _SPLIT_WIDE.sub(lambda m: undo[m[0]], text)
        return text

    def span(self, start: int, end: int) -> Span:
        for layer in reversed(self._layers):
            start, end = layer.span(start, end)
        return start, end


def _all(needle: str, text: str, step: int) -> Iterator[int]:
    at = text.find(needle)
    while at >= 0:
        yield at
        at = text.find(needle, at + step)


class Values:
    """Values to look for together."""

    def __init__(self, values: Iterable[Value]) -> None:
        found = {v.text: v for v in values}
        self._values = tuple(found.values())
        self._plain = tuple(v for v in self._values if v.plain)
        self._unclear = tuple(v for v in self._values if not v.plain)
        self._crlf = any("\n" in t for t in found)
        self.multiline = tuple(v for t, v in found.items() if "\n" in t.strip("\n"))
        self.longest = max((v.longest for v in self._values), default=0)
        self.longest_raw = max(map(len, found), default=0)

    def spans(self, text: str) -> list[Span]:
        """Where a value is in ``text``, in order. Overlapping ones are joined."""
        escaped = "\\" in text or "%" in text
        split = _SPLIT if escaped or (self._crlf and "\r\n" in text) else None
        flat = _Flat(text, split, _Undone())
        found: list[Span] = []
        for v in self._plain:
            undone = flat.spaced if v.spaced and not v.both else flat.text
            if v.text in undone:
                found += (flat.span(at, at + len(v.text)) for at in _all(v.text, undone, v.period))
            # The rest are those with an escape before them that swallowed a part.
            if (v.both and "+" in text) or (escaped and (v.core[0] or not v.core[1])):
                found += self._unclear_spans(v, flat, text)
        wide = None
        for v in self._unclear:
            if not v.wide:
                if escaped or not v.needs_escape:
                    found += self._unclear_spans(v, flat, text)
            elif not flat.text.isascii():
                wide = wide or _Wide(flat)
                found += self._unclear_spans(v, wide, text)
        found.sort()
        out: list[Span] = []
        for start, end in found:
            if out and start < out[-1][1]:
                out[-1] = out[-1][0], max(end, out[-1][1])
            else:
                out.append((start, end))
        return out

    @staticmethod
    def _unclear_spans(v: Value, flat: _Flat | _Wide, text: str) -> Iterator[Span]:
        at, core = v.core
        near: Iterable[Span]
        if core:
            undone = flat.spaced if v.spaced else flat.text
            if core not in undone:
                return
            near = []
            before, after = v.around_core
            last, rest = len(core) - 1, len(v.text) - at
            for i in _all(core, undone, len(core)):
                if v.plain and i >= at and flat.text.startswith(v.text, i - at):
                    continue  # found already
                start = flat.span(i, i + 1)[0]
                if (
                    start >= at
                    and text.startswith(v.text, start - at)
                    and (v.plain or v.clear_ends(text[max(0, start - at - 9) : start - at]))
                ):
                    yield start - at, start + rest
                    continue
                # The core may repeat itself: it can start anywhere in what was found.
                near.append((start - before, flat.span(i + last, i + last + 1)[1] + after))
        else:
            near = ((m.start() - v.longest, m.start() + v.longest)
                    for m in v.begins.finditer(text))  # fmt: skip
        for start, end in _joined(near, len(text)):
            for a, b in Bits(text[start:end]).find(v):
                yield start + a, start + b


def _joined(spans: Iterable[Span], size: int) -> Iterator[Span]:
    """``spans``, which come in order, joined where they overlap."""
    start = end = 0
    for a, b in spans:
        if a > end:
            if end:
                yield start, end
            start = a
        end = min(b, size)
    if end:
        yield max(0, start), end


class Beginning:
    """Follows a value with several lines through text that arrives a few whole lines at a time."""

    def __init__(self, value: Value) -> None:
        self._value = value
        self._blank = len(value.text) - len(value.text.lstrip())
        # Number of characters of the value that the text so far can end with -> where they start.
        self._open: dict[int, int] = {}

    def start(self) -> int | None:
        """Where the earliest part starts that may go on in the next line."""
        return min(self._open.values(), default=None)

    def move(self, by: int) -> None:
        """The text now starts ``by`` characters later; what started before is given up."""
        self._open = {k: at - by for k, at in self._open.items() if at >= by}

    def feed(self, bits: Bits, offset: int) -> None:
        """Take in more text, which starts at ``offset`` and ends with a line's end."""
        text, items, size = self._value.text, self._value.items, bits.size
        before, self._open = self._open, {}
        waiting = sorted(before, reverse=True)
        i, here = 0, (1 << size) - 1
        while True:
            if not here:
                while waiting and waiting[-1] < i:
                    waiting.pop()
                if not waiting:
                    return
                i = waiting[-1]
            if i in before:
                here |= 1
            here = bits.ahead(here, items[i])
            i += 1
            if i == len(items):
                here, i = 0, i + 1
            elif text[i - 1] == "\n" and here >> size and i > self._blank:
                self._open[i] = self._origin(bits, before, i - 1, offset)

    def _origin(self, bits: Bits, before: dict[int, int], i: int, offset: int) -> int:
        """Where the part that ends the text with character ``i`` starts."""
        out, here = [], 1 << bits.size
        for j in range(i, -1, -1):
            here = bits.back(here, self._value.items[j])
            if here & 1 and j in before:
                out.append(before[j])
            if not here:
                break
        else:
            out.append(offset + (here & -here).bit_length() - 1)
        return min(out)
