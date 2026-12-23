"""Adapter for any OpenAI-compatible /chat/completions endpoint."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from ag_ui.core import (
    AssistantMessage,
    BaseEvent,
    RunAgentInput,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
    ToolMessage,
)

from loquent.adapters.base import AgentError
from loquent.context import RunContext
from loquent.protocol import new_id

log = logging.getLogger("loquent.adapters")

_INVALID = "Upstream model returned an invalid response"
_CUT_OFF = "The model's answer was cut off before its tool call was complete"
_TEXT_ROLES = ("user", "system", "developer")


def _is_object(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except (ValueError, RecursionError):
        return False


def _text(content: Any) -> str:
    """Flatten AG-UI message content (a string or a list of parts) into plain text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for part in content:
        t = part.get("text") if isinstance(part, dict) else getattr(part, "text", None)
        if isinstance(t, str):
            parts.append(t)
    return "".join(parts)


def _to_openai_messages(messages: list[Any]) -> list[dict[str, Any]]:
    """Convert AG-UI history to OpenAI messages.

    OpenAI rejects tool calls that have no tool result, so unanswered calls (and tool
    results with no matching call) are dropped, as are assistant messages left empty. The
    results must also follow directly, so one turn stored as several assistant messages (a
    message per call, or text after a call) is sent as one.
    """
    result_positions: dict[str, int] = {}
    for i, m in enumerate(messages):
        if isinstance(m, ToolMessage):
            result_positions.setdefault(m.tool_call_id, i)

    out: list[dict[str, Any]] = []
    kept_ids: set[str] = set()
    for i, m in enumerate(messages):
        role = getattr(m, "role", None)
        if role in _TEXT_ROLES:
            out.append({"role": role, "content": _text(m.content)})
        elif isinstance(m, AssistantMessage):
            calls = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.function.name, "arguments": c.function.arguments},
                }
                for c in (m.tool_calls or [])
                if result_positions.get(c.id, -1) > i
            ]
            content = _text(m.content)
            if not content and not calls:
                continue
            kept_ids.update(c["id"] for c in calls)
            last = out[-1] if out else {}
            if last.get("role") == "assistant" and last.get("tool_calls"):
                last["tool_calls"].extend(calls)
                last["content"] = "\n\n".join(t for t in (last["content"], content) if t) or None
                continue
            msg: dict[str, Any] = {"role": "assistant", "content": content or None}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
        elif isinstance(m, ToolMessage) and m.tool_call_id in kept_ids:
            out.append(
                {"role": "tool", "tool_call_id": m.tool_call_id, "content": _text(m.content)}
            )
    return out


def _to_openai_tools(tools: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            },
        }
        for t in tools
    ]


class OpenAICompatAdapter:
    supports_widgets = True
    supports_attachments = False
    answers_unknown_calls = True

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._api_key = api_key
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10))

    @asynccontextmanager
    async def _open(self, body: dict[str, Any], headers: dict[str, str]):
        """POST the request. A 400 to a request that carried tools is retried once without
        them: some backends (Ollama models without tool support, vLLM without auto tool
        choice) reject tools outright."""
        async with self._client.stream("POST", self._url, json=body, headers=headers) as resp:
            if not (resp.status_code == 400 and "tools" in body):
                yield resp
                return
        log.warning(
            "model endpoint answered HTTP 400 to a request with tools for model %r; retrying "
            "without tools (widgets and MCP tools are unavailable; without MCP servers, pass "
            "--no-widgets or LOQUENT_WIDGETS=false to skip this)",
            self._model,
        )
        plain = {k: v for k, v in body.items() if k != "tools"}
        async with self._client.stream("POST", self._url, json=plain, headers=headers) as resp:
            yield resp

    async def run(self, input: RunAgentInput, ctx: RunContext) -> AsyncIterator[BaseEvent]:
        body: dict[str, Any] = {
            "model": self._model,
            "stream": True,
            "messages": _to_openai_messages(ctx.messages),
        }
        if input.tools:
            body["tools"] = _to_openai_tools(input.tools)
        headers = {"Accept": "text/event-stream"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        text_id: str | None = None
        text_open = False
        calls: dict[int, dict[str, str]] = {}
        finished = False
        truncated = False  # the model was stopped before it was done
        error: str | None = None
        try:
            async with self._open(body, headers) as resp:
                if resp.status_code >= 400:
                    raise AgentError(f"Upstream model returned HTTP {resp.status_code}")
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue  # blank lines, ": ping" keepalives, other SSE fields
                    data = line[5:].strip()
                    if data == "[DONE]":
                        finished = True
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        raise AgentError(_INVALID) from None
                    if not isinstance(chunk, dict):
                        raise AgentError(_INVALID)
                    if chunk.get("error"):
                        raise AgentError("Upstream model reported an error")
                    choices = chunk.get("choices") or []
                    if not isinstance(choices, list):
                        raise AgentError(_INVALID)
                    for choice in choices:
                        if not isinstance(choice, dict):
                            raise AgentError(_INVALID)
                        if choice.get("finish_reason"):
                            finished = True
                            if choice["finish_reason"] in ("length", "content_filter"):
                                truncated = True
                        d = choice.get("delta") or {}
                        if not isinstance(d, dict):
                            raise AgentError(_INVALID)
                        content = d.get("content")
                        if isinstance(content, str) and content:
                            if not text_open:
                                text_id = new_id()
                                text_open = True
                                yield TextMessageStartEvent(message_id=text_id, role="assistant")
                            yield TextMessageContentEvent(message_id=text_id, delta=content)
                        tcs = d.get("tool_calls") or []
                        if not isinstance(tcs, list):
                            raise AgentError(_INVALID)
                        for tc in tcs:
                            if not isinstance(tc, dict):
                                raise AgentError(_INVALID)
                            fn = tc.get("function") or {}
                            if not isinstance(fn, dict):
                                raise AgentError(_INVALID)
                            slot = calls.setdefault(
                                tc.get("index", 0), {"id": "", "name": "", "args": ""}
                            )
                            slot["id"] = tc.get("id") or slot["id"]
                            slot["name"] += fn.get("name") or ""
                            slot["args"] += fn.get("arguments") or ""
                if not (finished or text_open or calls):
                    raise AgentError(_INVALID)
                names = [c["name"] for c in calls.values() if c["name"]]
                if (
                    ctx.runs_tools
                    and not finished
                    and not all(map(ctx.widget_registry.is_widget, names))
                ):
                    # Cut off: the arguments may be incomplete, so nothing may be run on them.
                    raise AgentError(_INVALID)
                # A prefix of an object is never an object, so whatever parses is complete. No
                # arguments at all may mean that they, or part of the name, never arrived.
                if (
                    ctx.runs_tools
                    and truncated
                    and not all(_is_object(c["args"]) for c in calls.values())
                ):
                    raise AgentError(_CUT_OFF)
        except AgentError as e:
            error = str(e)
        except (httpx.HTTPError, httpx.InvalidURL):
            error = "Could not reach the model endpoint"

        if text_open:
            yield TextMessageEndEvent(message_id=text_id)
        if error is not None:
            raise AgentError(error)
        for _, call in sorted(calls.items()):
            if not call["name"]:
                continue
            call_id = call["id"] or new_id()
            yield ToolCallStartEvent(
                tool_call_id=call_id, tool_call_name=call["name"], parent_message_id=text_id
            )
            yield ToolCallArgsEvent(tool_call_id=call_id, delta=call["args"] or "{}")
            yield ToolCallEndEvent(tool_call_id=call_id)
