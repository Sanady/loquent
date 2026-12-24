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

Searching a large text still takes a while. ``Values.search`` is therefore a generator that stops
every few milliseconds at most, so that an event loop can do something else in between
(``in_slices``).
"""

from __future__ import annotations

import asyncio
import re
import time
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Generator, Iterable, Iterator
from functools import cached_property
from itertools import accumulate
from typing import TypeVar
from weakref import WeakKeyDictionary

Span = tuple[int, int]
T = TypeVar("T")
# Work in steps: it yields wherever it can be interrupted, and returns its result.
Steps = Generator[None, None, T]

# A text is searched in windows of this many characters, or of the longest value's length.
WINDOW = 65_536
# How long to work on the event loop before others get a turn.
SLICE_S = 0.005
# So many occurrences in a window are told apart exactly if they can overlap.
_MAX_EXACT = 1000


def at_once(steps: Steps[T]) -> T:
    while True:
        try:
            next(steps)
        except StopIteration as done:
            return done.value


class _Turns:
    """Who may work on an event loop: one at a time, in the order in which they asked."""

    def __init__(self) -> None:
        self._taken = False
        self._waiting: deque[asyncio.Future[None]] = deque()

    async def take(self) -> None:
        if not self._taken:
            self._taken = True
            return
        turn = asyncio.get_running_loop().create_future()
        self._waiting.append(turn)
        try:
            await turn
        except asyncio.CancelledError:
            if not turn.cancelled():  # it came at the same moment
                self.give()
            raise

    def give(self) -> None:
        """Pass the turn on to the next one who still waits."""
        while self._waiting:
            turn = self._waiting.popleft()
            if not turn.done():
                turn.set_result(None)
                return
        self._taken = False


# Not one for all: a process can have several event loops, also at the same time.
_turns: WeakKeyDictionary[asyncio.AbstractEventLoop, _Turns] = WeakKeyDictionary()


async def in_slices(steps: Steps[T]) -> T:
    """Run ``steps`` on the event loop without holding it up. It can be cancelled.

    However many run at once, only one of them works in each pass of the loop, and they take turns.
    """
    loop = asyncio.get_running_loop()
    turns = _turns.setdefault(loop, _Turns())
    while True:
        await turns.take()
        until = time.perf_counter() + SLICE_S
        try:
            while time.perf_counter() < until:
                next(steps)
        except StopIteration as done:
            return done.value
        finally:
            loop.call_soon(turns.give)  # in the next pass, so that nobody else works in this one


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
_ESCAPED_LF = re.compile(r"\\(?:n|x0[aA]|u000[aA])|%0[aA]")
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
    def shifts(self) -> list[int]:
        """How far apart two occurrences can be that overlap: the value ends as it begins."""
        # The same plus in the text can be a plus in one occurrence and a space in the next, and
        # one backslash can be two.
        text = self.text.replace("+", " ") if self.both else self.text
        if self.needs_escape:
            text = re.sub(r"\\+", r"\\", text)
        ends = [0]
        for char in text[1:]:
            k = ends[-1]
            while k and text[k] != char:
                k = ends[k - 1]
            ends.append(k + (text[k] == char))
        out, k = [], ends[-1]
        while k:
            out.append(len(text) - k)
            k = ends[k - 1]
        return out

    @cached_property
    def period(self) -> int:
        """How far apart two occurrences are at least."""
        return self.shifts[0] if self.shifts else len(self.text)

    def runs_on(self, at: int, spaced: str) -> bool:
        """Whether one may overlap that at ``at`` that is only found by reading a plus otherwise."""
        if not self.both or not self.shifts:
            return False
        text = self.text.replace("+", " ")
        end = at + len(text)
        return any(spaced[at + d : end + d].replace("+", " ") == text for d in self.shifts)

    @cached_property
    def simple(self) -> bool:
        """Whether an occurrence, as it is, is all there is to find in its place."""
        return not self.shifts and not ("%" in self.text and "2" in self.text)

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

    def find(self, value: Value, found: list[Span], offset: int = 0) -> Steps[None]:
        """Add where ``value`` is to ``found``, moved by ``offset``."""
        ends = (1 << self.size) - 1
        for item in value.items:
            yield
            ends = self.ahead(ends, item)
            if not ends:
                return
        starts = ends
        for item in reversed(value.items):
            yield
            starts = self.back(starts, item)
        first, last = _positions(starts), _positions(ends)
        yield
        shortest = len(value.text)
        exact = len(first) <= _MAX_EXACT
        # A backslash at the end of one can belong to an escape at the start of the next.
        if value.simple and not (value.needs_escape and exact):
            for i, start in enumerate(first):
                if i % 1000 == 0:
                    yield
                # The last end before the next one starts: a character can end in several places.
                after = first[i + 1] if i + 1 < len(first) else self.size
                near = bisect_right(last, min(after, start + value.longest)) - 1
                if near < 0 or last[near] < start + shortest:  # it can start in several places, too
                    near = bisect_left(last, start + shortest)
                found.append((offset + start, offset + last[near]))
            return
        for start in first:
            yield
            stop = min(self.size, start + value.longest)
            if exact:
                stop = start + Bits(self._text[start:stop])._end(value)
            else:  # as far as it can reach: this may mask what is between two of them
                stop = last[bisect_right(last, stop) - 1]
            found.append((offset + start, offset + stop))

    def _end(self, value: Value) -> int:
        """Where ``value``, which starts with this text, ends at the latest."""
        at = 1
        for item in value.items:
            at = self.ahead(at, item)
        return at.bit_length() - 1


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

    def __init__(self, text: str, parts: list[str], undo: dict[str, str]) -> None:
        self._parts = parts  # what stays and what is undone take turns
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

    def __init__(self, layers: list[_Flat]) -> None:
        self._layers = layers
        self.text = layers[-1].text

    @classmethod
    def of(cls, flat: _Flat) -> Steps[_Wide]:
        undo, layers = _UndoWide(), [flat]
        for _ in range(2):  # twice, for UTF-8 that was read as Latin-1
            parts = yield from _split(_SPLIT_WIDE, layers[-1].text)
            layers.append(_Flat(layers[-1].text, parts, undo))
            yield
        return cls(layers)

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


def _split(pattern: re.Pattern[str], text: str) -> Steps[list[str]]:
    out: list[str] = [text]
    while True:
        more = pattern.split(out.pop(), maxsplit=20_000)
        out += more
        yield
        if len(more) <= 40_000:
            return out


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
        self.wide = tuple(t for t in found if not t.isascii())
        self.longest = max((v.longest for v in self._values), default=0)
        self.longest_raw = max(map(len, found), default=0)

    def spans(self, text: str) -> list[Span]:
        """Where a value is in ``text``, in order. Overlapping ones are joined."""
        return at_once(self.search(text))

    def search(self, text: str) -> Steps[list[Span]]:
        """``spans``, in steps."""
        out: list[Span] = []
        size = max(WINDOW, self.longest)
        for start in range(0, len(text), size):
            # What starts in this part is whole in the window; the rest is the next one's.
            here: list[Span] = []
            whole = start == 0 and len(text) <= size
            window = text if whole else text[start : start + size + self.longest]
            yield from self._search(window, here)
            yield
            here.sort()
            for a, b in here:
                if a >= size:
                    break
                if out and start + a < out[-1][1]:
                    out[-1] = out[-1][0], max(start + b, out[-1][1])
                else:
                    out.append((start + a, start + b))
            yield
        return out

    def _search(self, text: str, found: list[Span]) -> Steps[None]:
        escaped = "\\" in text or "%" in text
        parts = [text]
        if escaped or (self._crlf and "\r\n" in text):
            parts = yield from _split(_SPLIT, text)
        flat = _Flat(text, parts, _Undone())
        yield
        for v in self._plain:
            yield
            undone = flat.spaced if v.spaced and not v.both else flat.text
            if v.text in undone:
                for n, at in enumerate(_all(v.text, undone, v.period)):
                    if n % 1000 == 0:
                        yield
                    found.append(flat.span(at, at + len(v.text)))
            # The rest are those with an escape before them that swallowed a part.
            if (v.both and "+" in text) or (escaped and (v.core[0] or not v.core[1])):
                yield from self._search_unclear(v, flat, text, found)
        wide = None
        for v in self._unclear:
            yield
            if not v.wide:
                if escaped or not v.needs_escape:
                    yield from self._search_unclear(v, flat, text, found)
            elif not flat.text.isascii():
                wide = wide or (yield from _Wide.of(flat))
                yield from self._search_unclear(v, wide, text, found)

    @staticmethod
    def _search_unclear(v: Value, flat: _Flat | _Wide, text: str, found: list[Span]) -> Steps[None]:
        at, core = v.core
        near: list[Span] = []
        if core:
            undone = flat.spaced if v.spaced else flat.text
            if core not in undone:
                return
            before, after = v.around_core
            last, rest = len(core) - 1, len(v.text) - at
            for n, i in enumerate(_all(core, undone, len(core))):
                if n % 1000 == 0:
                    yield
                start = flat.span(i, i + 1)[0]
                if v.plain and i >= at and flat.text.startswith(v.text, i - at):
                    if not v.runs_on(i - at, undone):
                        continue  # found already
                elif (
                    v.simple
                    and start >= at
                    and text.startswith(v.text, start - at)
                    and (v.plain or v.clear_ends(text[max(0, start - at - 9) : start - at]))
                ):
                    found.append((start - at, start + rest))
                    continue
                # The core may repeat itself: it can start anywhere in what was found.
                near.append((start - before, flat.span(i + last, i + last + 1)[1] + after))
        else:
            for n, m in enumerate(v.begins.finditer(text)):
                if n % 1000 == 0:
                    yield
                near.append((m.start() - v.longest, m.start() + v.longest))
        for start, end in _joined(near, len(text)):
            yield
            yield from Bits(text[start:end]).find(v, found, start)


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
        # The value line by line. Lines that are the same share their number and are looked at once.
        numbers: dict[str, int] = {}
        self._lines: list[int] = []
        self._items: list[list[tuple]] = []
        at = 0
        for line in re.findall(r"[^\n]*\n|[^\n]+", value.text):
            if line not in numbers:
                numbers[line] = len(self._items)
                self._items.append(value.items[at : at + len(line)])
            self._lines.append(numbers[line])
            at += len(line)
        self._blank = value.text[: len(value.text) - len(value.text.lstrip())].count("\n")
        # How many lines of the value the text so far can end with -> where they start.
        self._open: dict[int, int] = {}

    def start(self) -> int | None:
        """Where the earliest part starts that may go on in the next line."""
        return min(self._open.values(), default=None)

    def move(self, by: int) -> None:
        """The text now starts ``by`` characters later; what started before is given up."""
        if by:
            self._open = {n: at - by for n, at in self._open.items() if at >= by}

    def feed(self, text: str, offset: int) -> None:
        """Take in more text, which starts at ``offset`` and ends with a line's end."""
        for line in re.findall(r"[^\n]*\n", text):
            self._feed(line, offset)
            offset += len(line)

    def _feed(self, text: str, offset: int) -> None:
        bits, seen = Bits(text), {}
        end = 1 << bits.size

        def ahead(line: int, here: int) -> int:
            """Where line number ``line`` of the value ends if it starts at one of ``here``."""
            if (line, here) not in seen:
                at = here
                for item in self._items[line]:
                    at = bits.ahead(at, item)
                    if not at:
                        break
                seen[line, here] = at
            return seen[line, here]

        lines, last = self._lines, len(self._lines) - 1
        fresh = ahead(lines[0], end - 1)
        if not _ESCAPED_LF.search(text):
            # This line can only be one line of the value.
            opened = {
                n + 1: at for n, at in self._open.items() if n < last and ahead(lines[n], 1) & end
            }
            if fresh & end and self._blank < 1 <= last:
                here = end
                for item in reversed(self._items[lines[0]]):
                    here = bits.back(here, item)
                opened.setdefault(1, offset + (here & -here).bit_length() - 1)
            self._open = opened
            return
        # It can be several. Then where they start is only known roughly: a little too early.
        before, self._open = self._open, {}
        waiting = sorted(before, reverse=True)
        n, here, start = 1, fresh, offset
        while n <= last:
            if not here:
                while waiting and waiting[-1] < n:
                    waiting.pop()
                if not waiting:
                    return
                n, start = waiting[-1], offset
            if here & end and n > self._blank:
                self._open[n] = max(start, offset + bits.size - self._value.longest)
            if n in before:
                here, start = here | 1, min(start, before[n])
            here = ahead(lines[n], here)
            n += 1
