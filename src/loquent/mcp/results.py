"""Turn an MCP ``CallToolResult`` into the text a model sees: joined, summarised, capped.

Duck-typed over the SDK's content models, so this module never imports the SDK.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from typing import Any

SUMMARY_CHARS = 120
_TEXTUAL = ("application/json", "application/xml", "application/yaml", "application/javascript")


@dataclass
class ToolOutcome:
    """What one MCP tool call produced, ready for the model and the event log.

    ``bytes`` is the size of the full result text before capping. ``input_required`` and
    ``request_state`` are set when the server asked for user input (MRTR) instead of
    answering; ``text`` is then empty.
    """

    text: str
    is_error: bool
    summary: str
    bytes: int
    input_required: list[dict] | None = None
    request_state: str | None = None


def size_label(n: int) -> str:
    return f"{n} B" if n < 1024 else f"{round(n / 1024)} KB"


def _b64_len(data: str) -> int:
    data = data.strip()
    return max(0, len(data) * 3 // 4 - data[-2:].count("="))


def _is_textual(mime: str | None) -> bool:
    mime = (mime or "").split(";")[0].strip().lower()
    return mime.startswith("text/") or mime in _TEXTUAL or mime.endswith(("+json", "+xml"))


def _resource(res: Any) -> str:
    text = getattr(res, "text", None)
    if isinstance(text, str):
        return text
    blob = getattr(res, "blob", None) or ""
    mime = getattr(res, "mime_type", None)
    if _is_textual(mime):
        try:
            return base64.b64decode(blob).decode("utf-8", errors="replace")
        except (binascii.Error, ValueError):
            pass
    return f"[{mime or 'application/octet-stream'}, {size_label(_b64_len(blob))}]"


def _part(block: Any) -> str:
    kind = getattr(block, "type", None)
    if kind == "text":
        return str(getattr(block, "text", ""))
    if kind in ("image", "audio"):
        mime = getattr(block, "mime_type", None) or kind
        return f"[{mime}, {size_label(_b64_len(getattr(block, 'data', '') or ''))}]"
    if kind == "resource":
        return _resource(getattr(block, "resource", None))
    if kind == "resource_link":
        return f"[resource: {getattr(block, 'uri', '')}]"
    return f"[{kind or 'unknown'} content]"


def summarize(text: str) -> str:
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if not line:
        return "(empty result)"
    return line if len(line) <= SUMMARY_CHARS else line[: SUMMARY_CHARS - 1] + "…"


def cap(text: str, max_bytes: int) -> tuple[str, int]:
    """UTF-8-safe cap of ``text`` to ``max_bytes``; returns (text, full size in bytes)."""
    raw = text.encode("utf-8", errors="replace")  # lone surrogates become "?"
    total = len(raw)
    if total <= max_bytes:
        return raw.decode("utf-8"), total
    shown = raw[:max_bytes].decode("utf-8", errors="ignore")  # drop a split last character
    note = f"\n[truncated: {max_bytes // 1024} KB of {round(total / 1024)} KB shown]"
    return shown + note, total


def to_outcome(call_result: Any, *, max_bytes: int) -> ToolOutcome:
    parts = [_part(b) for b in (getattr(call_result, "content", None) or [])]
    structured = getattr(call_result, "structured_content", None)
    if not parts and structured is not None:
        parts = [json.dumps(structured, ensure_ascii=False, default=str)]
    text, total = cap("\n".join(parts), max_bytes)
    return ToolOutcome(
        text=text,
        is_error=bool(getattr(call_result, "is_error", False)),
        summary=summarize(text),
        bytes=total,
    )


def error_outcome(text: str) -> ToolOutcome:
    return ToolOutcome(text=text, is_error=True, summary=summarize(text), bytes=len(text.encode()))


__all__ = ["ToolOutcome", "cap", "error_outcome", "summarize", "to_outcome"]
