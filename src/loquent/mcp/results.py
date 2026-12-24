"""Turn an MCP ``CallToolResult`` into the text a model sees: joined, redacted, capped.

A server decides how much it sends, so only what can be shown is masked: the first ``max_bytes``
and as much after it as a secret can be long. One that goes over the cut is thus still recognised
and never leaks in part. The functions that end in ``_steps`` do the work in steps, so that the
event loop can run them in slices (``spelling.in_slices``).

Duck-typed over the SDK's content models, so this module never imports the SDK.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import json
import math
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from loquent.mcp.spelling import Steps, at_once

if TYPE_CHECKING:
    from loquent.mcp.redact import Redactor

SUMMARY_CHARS = 120
_PIECE = 65_536  # characters to escape or to count at once
_TEXTUAL = ("application/json", "application/xml", "application/yaml", "application/javascript")


@dataclass
class ToolOutcome:
    """What one MCP tool call produced, ready for the model and the event log.

    ``bytes`` is the size of the result's text, of what was cut as the server sent it; of large
    structured content only that of the part that was looked at. ``input_required`` and
    ``request_state`` are set when the server asked for user input (MRTR) instead of
    answering; ``text`` is then empty.
    """

    text: str
    is_error: bool
    summary: str
    bytes: int
    input_required: list[dict] | None = None
    request_state: str | None = None
    connection: str | None = None  # per-user servers: the connection ``input_required`` came over
    moved: bool = False  # not run: the user's connection is not the one that was approved


class NoConnection(Exception):
    """A per-user server this user has not connected, or has to connect again."""


class ServerFailed(RuntimeError):
    """A request other than a tool call failed; the message is already redacted."""


def size_label(n: int) -> str:
    return f"{n} B" if n < 1024 else f"{round(n / 1024)} KB"


def _b64_len(data: str) -> int:
    data = data.strip()
    return max(0, len(data) * 3 // 4 - data[-2:].count("="))


def _is_textual(mime: str | None) -> bool:
    mime = (mime or "").split(";")[0].strip().lower()
    return mime.startswith("text/") or mime in _TEXTUAL or mime.endswith(("+json", "+xml"))


def _blob_text(blob: str, room: int) -> tuple[str, int]:
    """Decode a base64 text blob, a large one only up to about ``room`` bytes.

    Returns (text, bytes left out).
    """
    size = _b64_len(blob)
    if size <= room:
        return base64.b64decode(blob).decode("utf-8", errors="replace"), 0
    head = "".join(blob[: room // 3 * 4 + 4].split())
    raw = base64.b64decode(head[: len(head) // 4 * 4])
    text = codecs.getincrementaldecoder("utf-8")("replace").decode(raw)
    return text, max(1, size - len(text.encode()))


def _resource(res: Any, room: int) -> tuple[str, int]:
    text = getattr(res, "text", None)
    if isinstance(text, str):
        return text, 0
    blob = getattr(res, "blob", None) or ""
    mime = getattr(res, "mime_type", None) or ""
    if _is_textual(mime):
        try:
            return _blob_text(blob, room)
        except (binascii.Error, ValueError):
            pass
    return f"[{mime or 'application/octet-stream'}, {size_label(_b64_len(blob))}]", 0


def _part(block: Any, room: int) -> tuple[str, int]:
    """One content block as (text, bytes left out)."""
    if getattr(block, "type", None) == "resource":
        return _resource(getattr(block, "resource", None), room)
    return _simple_part(block), 0


def _simple_part(block: Any) -> str:
    kind = getattr(block, "type", None)
    if kind == "text":
        return str(getattr(block, "text", ""))
    if kind in ("image", "audio"):
        mime = getattr(block, "mime_type", None) or kind
        return f"[{mime}, {size_label(_b64_len(getattr(block, 'data', '') or ''))}]"
    if kind == "resource_link":
        return f"[resource: {getattr(block, 'uri', '')}]"
    return f"[{kind or 'unknown'} content]"


def summarize(text: str) -> str:
    text = text.lstrip()[: 10 * SUMMARY_CHARS]
    if not text:
        return "(empty result)"
    line = text.splitlines()[0].rstrip()
    return line if len(line) <= SUMMARY_CHARS else line[: SUMMARY_CHARS - 1] + "…"


def cap(text: str, max_bytes: int, *, omitted: int | None = 0) -> tuple[str, int]:
    """UTF-8-safe cap of ``text`` to ``max_bytes``; returns (text, full size in bytes).

    ``omitted`` counts bytes that were already left out after ``text``; None if nobody knows.
    """
    raw = text.encode("utf-8", errors="replace")  # lone surrogates become "?"
    total = len(raw) + (omitted or 0)
    if total <= max_bytes and omitted == 0:
        return raw.decode("utf-8"), total
    shown = raw[:max_bytes].decode("utf-8", errors="ignore")  # drop a split last character
    # Masks and split characters can make this much less than ``max_bytes``.
    size, whole = len(shown.encode()), math.ceil(total / 1024)
    if omitted is None:
        note = f"\n[truncated: only the first {size_label(size)} shown]"
    else:
        if size >= 1024:  # rounded up, it could seem to be all
            size = min(size, (whole - 1) * 1024)
        note = f"\n[truncated: {size_label(size)} of {whole} KB shown]"
    return shown + note, total


def _bytes(text: str) -> Steps[int]:
    size = 0
    for i in range(0, len(text), _PIECE):
        yield
        size += len(text[i : i + _PIECE].encode("utf-8", errors="replace"))
    return size


def _content(blocks: Any, room: int, decode: int) -> Steps[tuple[str | None, int]]:
    """The blocks' text up to ``room`` characters, and the size of all of it in bytes.

    None if there are no blocks. Of a blob, at most ``decode`` bytes are decoded.
    """
    parts: list[str] = []
    size = total = 0
    more = True
    for i, block in enumerate(blocks):
        yield
        # Past the cut nothing more is shown, only counted.
        text, left_out = _part(block, decode if more else 0)
        total += (i > 0) + left_out + (yield from _bytes(text))
        if more:
            parts.append(text[: max(0, room - size)])
            size += len(text) + 1
            more = size <= room and not left_out
    return "\n".join(parts) if parts else None, total


def _structured(value: Any, room: int, redactor: Redactor | None) -> Steps[tuple[str, bool]]:
    """``value`` as JSON up to about ``room`` characters, and whether that is all of it.

    Its strings are masked first: escaping would hide a secret that has a quote or a backslash.
    """
    out: list[str] = []
    size, cut, end = 0, False, object()

    def string(text: str) -> Steps[str]:
        nonlocal cut
        # What there is no room for is not looked at. ``room`` counts what is shown at least.
        limit = max(0, room - size)
        cut = cut or len(text) > limit
        if redactor:
            shown = yield from redactor.redacting(text, limit if len(text) > limit else None)
        else:
            shown = text[:limit]
        pieces = []
        for i in range(0, len(shown), _PIECE):
            yield
            pieces.append(json.dumps(shown[i : i + _PIECE], ensure_ascii=False)[1:-1])
        return f'"{"".join(pieces)}"'

    waiting: list[tuple[str, Any]] = [("", iter((value,)))]
    first = True
    while waiting:
        yield
        if cut or size >= room:
            return "".join(out), False
        close, items = waiting[-1]
        item = next(items, end)
        if item is end:
            waiting.pop()
            text, first = close, False
        else:
            text = "" if first else ", "
            if close == "}":
                key, item = item
                text += (yield from string(str(key))) + ": "
            first = False
            if isinstance(item, str):
                before = size
                size += len(text)
                text += yield from string(item)
                size = before
            elif isinstance(item, dict):
                waiting.append(("}", iter(item.items())))
                text, first = text + "{", True
            elif isinstance(item, list):
                waiting.append(("]", iter(item)))
                text, first = text + "[", True
            else:
                text += json.dumps(item, ensure_ascii=False, default=str)
        out.append(text)
        size += len(text)
    return "".join(out), True


def to_outcome(
    call_result: Any, *, max_bytes: int, redactor: Redactor | None = None
) -> ToolOutcome:
    return at_once(outcome_steps(call_result, max_bytes=max_bytes, redactor=redactor))


def outcome_steps(
    call_result: Any, *, max_bytes: int, redactor: Redactor | None = None
) -> Steps[ToolOutcome]:
    """``to_outcome`` in steps."""
    longest = redactor.longest if redactor else 0
    # In characters. If there is more, what is after ``max_bytes`` only helps to recognise a
    # secret that starts before. A character of a blob takes up to 4 bytes.
    room = max_bytes + longest
    text, total = yield from _content(
        getattr(call_result, "content", None) or [], room, max_bytes + 4 * longest
    )
    size = yield from _bytes(text or "")
    omitted: int | None = total - size
    structured = getattr(call_result, "structured_content", None)
    if text is None:
        text = ""
        if structured is not None:
            text, complete = yield from _structured(structured, room, redactor)
            omitted = 0 if complete else None
    shown = None if omitted == 0 else max(0, min(max_bytes, len(text) - longest))
    if redactor:
        text = yield from redactor.redacting(text, shown)
    elif shown is not None:
        text = text[:shown]
    if omitted:
        omitted = max(1, total - (yield from _bytes(text)))
    text, total = cap(text, max_bytes, omitted=omitted)
    return ToolOutcome(
        text=text,
        is_error=bool(getattr(call_result, "is_error", False)),
        summary=summarize(text),
        bytes=total,
    )


def error_outcome(text: str) -> ToolOutcome:
    return ToolOutcome(text=text, is_error=True, summary=summarize(text), bytes=len(text.encode()))


def read_steps(result: Any, *, max_bytes: int, redactor: Redactor) -> Steps[ToolOutcome]:
    """A ``ReadResourceResult`` under the rules for resources embedded in tool results."""
    blocks = [SimpleNamespace(type="resource", resource=r) for r in result.contents]
    result = SimpleNamespace(content=blocks)
    return (yield from outcome_steps(result, max_bytes=max_bytes, redactor=redactor))


def prompt_steps(result: Any, *, max_bytes: int, redactor: Redactor) -> Steps[list[dict]]:
    """A ``GetPromptResult`` as chat messages with plain text, together within the cap."""
    out = []
    for message in result.messages:
        content = SimpleNamespace(content=[message.content])
        outcome = yield from outcome_steps(content, max_bytes=max(0, max_bytes), redactor=redactor)
        out.append({"role": str(message.role), "content": outcome.text})
        max_bytes -= outcome.bytes
        if max_bytes < 0:
            break  # the last one ends with a note that it was cut
    return out


__all__ = ["ToolOutcome", "cap", "error_outcome", "summarize", "to_outcome"]
