"""Turn an MCP ``CallToolResult`` into the text a model sees: joined, redacted, capped.

Redaction always comes before capping, so a secret that straddles the cut never leaks in part.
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

if TYPE_CHECKING:
    from loquent.mcp.redact import Redactor

SUMMARY_CHARS = 120
_TEXTUAL = ("application/json", "application/xml", "application/yaml", "application/javascript")


@dataclass
class ToolOutcome:
    """What one MCP tool call produced, ready for the model and the event log.

    ``bytes`` is the size of the full (redacted) result text before capping. ``input_required`` and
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


def _blob_text(blob: str, max_bytes: int, redactor: Redactor | None) -> tuple[str, int]:
    """Decode a base64 text blob; returns (text, bytes left out).

    A large blob is decoded only as far as the cap can show. The cut may split a secret, which
    redaction then can't recognise, so the last ``longest`` characters are dropped as well.
    """
    size = _b64_len(blob)
    longest = redactor.longest if redactor else 0
    limit = max_bytes + 4 * longest  # a character is at most 4 bytes
    if size <= limit:
        return base64.b64decode(blob).decode("utf-8", errors="replace"), 0
    head = "".join(blob[: limit // 3 * 4 + 4].split())
    raw = base64.b64decode(head[: len(head) // 4 * 4])
    text = codecs.getincrementaldecoder("utf-8")("replace").decode(raw)
    if redactor:
        text = redactor.redact(text)
        text = text[: max(0, len(text) - longest)]
    return text, max(1, size - len(text.encode()))


def _resource(res: Any, max_bytes: int, redactor: Redactor | None) -> tuple[str, int]:
    text = getattr(res, "text", None)
    if isinstance(text, str):
        return text, 0
    blob = getattr(res, "blob", None) or ""
    mime = getattr(res, "mime_type", None)
    if _is_textual(mime):
        try:
            return _blob_text(blob, max_bytes, redactor)
        except (binascii.Error, ValueError):
            pass
    return f"[{mime or 'application/octet-stream'}, {size_label(_b64_len(blob))}]", 0


def _part(block: Any, max_bytes: int, redactor: Redactor | None) -> tuple[str, int]:
    """One content block as (text, bytes left out)."""
    if getattr(block, "type", None) == "resource":
        return _resource(getattr(block, "resource", None), max_bytes, redactor)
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
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if not line:
        return "(empty result)"
    return line if len(line) <= SUMMARY_CHARS else line[: SUMMARY_CHARS - 1] + "…"


def cap(text: str, max_bytes: int, *, omitted: int = 0) -> tuple[str, int]:
    """UTF-8-safe cap of ``text`` to ``max_bytes``; returns (text, full size in bytes).

    ``omitted`` counts bytes that were already left out after ``text``.
    """
    raw = text.encode("utf-8", errors="replace")  # lone surrogates become "?"
    total = len(raw) + omitted
    if total <= max_bytes and not omitted:
        return raw.decode("utf-8"), total
    shown = raw[:max_bytes].decode("utf-8", errors="ignore")  # drop a split last character
    note = f"\n[truncated: {max_bytes // 1024} KB of {math.ceil(total / 1024)} KB shown]"
    return shown + note, total


def to_outcome(
    call_result: Any, *, max_bytes: int, redactor: Redactor | None = None
) -> ToolOutcome:
    parts: list[str] = []
    omitted = 0
    for block in getattr(call_result, "content", None) or []:
        text, cut = _part(block, max_bytes, redactor)
        if omitted:  # past a cut blob nothing more is shown, only counted
            omitted += 1 + len(text.encode("utf-8", errors="replace")) + cut
        else:
            parts.append(text)
            omitted = cut
    structured = getattr(call_result, "structured_content", None)
    if not parts and structured is not None:
        if redactor:  # first: escaping would hide a secret that has a quote or a backslash
            structured = redactor.redact_value(structured, keys=True)
        parts = [json.dumps(structured, ensure_ascii=False, default=str)]
    text = "\n".join(parts)
    if redactor:
        text = redactor.redact(text)
    text, total = cap(text, max_bytes, omitted=omitted)
    return ToolOutcome(
        text=text,
        is_error=bool(getattr(call_result, "is_error", False)),
        summary=summarize(text),
        bytes=total,
    )


def error_outcome(text: str) -> ToolOutcome:
    return ToolOutcome(text=text, is_error=True, summary=summarize(text), bytes=len(text.encode()))


def read_outcome(result: Any, *, max_bytes: int, redactor: Redactor) -> ToolOutcome:
    """A ``ReadResourceResult`` under the rules for resources embedded in tool results."""
    blocks = [SimpleNamespace(type="resource", resource=r) for r in result.contents]
    return to_outcome(SimpleNamespace(content=blocks), max_bytes=max_bytes, redactor=redactor)


def prompt_messages(result: Any, *, max_bytes: int, redactor: Redactor) -> list[dict]:
    """A ``GetPromptResult`` as chat messages with plain text, together within the cap."""
    out = []
    for message in result.messages:
        content = SimpleNamespace(content=[message.content])
        outcome = to_outcome(content, max_bytes=max(0, max_bytes), redactor=redactor)
        out.append({"role": str(message.role), "content": outcome.text})
        max_bytes -= outcome.bytes
        if max_bytes < 0:
            break  # the last one ends with a note that it was cut
    return out


__all__ = ["ToolOutcome", "cap", "error_outcome", "summarize", "to_outcome"]
