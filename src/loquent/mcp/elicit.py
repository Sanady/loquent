"""Questions an MCP server asks in the middle of a tool call (elicitation).

A result that asks for input ends the server's request. Loquent shows one card per question, all
at once, and when every one is answered it sends the same call again with the answers and the
server's ``requestState``. That state is the server's own and may hold secrets, so the cards
carry it encrypted, bound to the thread and the call. Everything needed to go on is in the cards,
so any replica with the same ``secret_key`` can.

What a server sends here is untrusted: a form is rebuilt from the parts the UI can show, and text
is escaped and cut. What can't be shown safely is declined on the user's behalf.
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from loquent.mcp.display import plain_text
from loquent.mcp.redact import MASK
from loquent.mcp.secrets import SecretBox, SecretError, _aad
from loquent.settings import is_loopback_url
from loquent.ui import FORMATS, InvalidAnswer, _check_field, _check_limits, _check_schema

if TYPE_CHECKING:
    from loquent.mcp.paused import HeldCall

MAX_QUESTIONS = 5  # per tool call
MAX_MESSAGE = 2000
MAX_LABEL = 200
MAX_DESCRIPTION = 500
MAX_FIELDS = 50
MAX_CHOICES = 200
MAX_URL = 4096
MAX_STATE = 64 * 1024
MAX_FORM = 64 * 1024
# What the manager keeps of each string in a question, and of all questions of a result. It has
# to be more than any of the limits above, which then say what is too long.
MAX_STRING = 5000
MAX_REQUESTS = 512 * 1024

_SCHEMA_KEYS = {"type", "properties", "required", "title", "description", "$schema",
                "additionalProperties"}  # fmt: skip
_FIELD_KEYS = {"type", "title", "description", "default"}
_LIMITS = {"string": ("minLength", "maxLength"), "number": ("minimum", "maximum")}
_LIMITS["integer"] = _LIMITS["number"]
MAX_HOST = 253
_NETLOC = re.compile(r"(?:([A-Za-z0-9.-]+)|\[([0-9A-Fa-f:.]+)\])(?::[0-9]{1,5})?")
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_NUMERIC = re.compile(r"[0-9]+|0[xX][0-9A-Fa-f]*")


class CantShow(ValueError):
    """A question can't be put to the user; the message says why, for the log."""


@dataclass
class Round:
    """How far a call has got with the server's questions: what the next request carries."""

    responses: dict[str, dict] | None = None
    state: str | None = None
    asked: int = 0  # questions so far, including those Loquent answered itself
    cancelled: bool = False  # the server was told that there will be no more answers

    @property
    def fresh(self) -> bool:
        return self.responses is None and self.state is None


@dataclass
class Progress:
    """What the answered cards of a call say."""

    round: Round
    fingerprint: Any  # the server and connection the questions came from


@dataclass
class Questions:
    cards: list[dict] = field(default_factory=list)  # to show; empty: send ``round`` at once
    round: Round = field(default_factory=Round)
    declined: list[str] = field(default_factory=list)  # why, for the log


def read_result(
    requests: list[dict], state: str | None, before: Round
) -> tuple[dict[str, dict], Questions]:
    """Sort out a result that asks for input: cards to show by request key, and the rest.

    Raises ``CantShow`` when it can't be answered at all.
    """
    if any(r.get("method") != "elicitation/create" for r in requests):
        raise CantShow("it asked for something other than an answer from the user")
    keys = [r["key"] for r in requests]
    size = len(state or "") + sum(map(len, keys))  # first, as there is no limit to them yet
    if size > MAX_STATE or len(json.dumps([state, keys])) > MAX_STATE:
        raise CantShow("its state is too large")
    out = Questions(round=Round({}, state, before.asked + max(1, len(requests))))
    if not requests:  # only state: the server wants the same call again
        out.round.responses = None
        return {}, out
    assert out.round.responses is not None
    if out.round.asked > MAX_QUESTIONS:
        out.round.responses = {r["key"]: {"action": "cancel"} for r in requests}
        out.round.cancelled = True
        return {}, out
    shown: dict[str, dict] = {}
    for request in requests:
        try:
            if "params" not in request:
                raise CantShow("it is too large")
            shown[request["key"]] = _question(request.get("params") or {})
        except Exception as exc:  # noqa: BLE001  (untrusted data: whatever it does, only decline)
            known = isinstance(exc, ValueError)
            why = str(exc) if known else f"it could not be read ({_place(exc)})"
            out.declined.append(plain_text(why, 300))
            out.round.responses[request["key"]] = {"action": "decline"}
    return shown, out


def _place(exc: Exception) -> str:
    """What was raised where. Not its message, which can quote what the server sent."""
    frame, line = list(traceback.walk_tb(exc.__traceback__))[-1]
    return f"{type(exc).__name__} at {Path(frame.f_code.co_filename).name}:{line}"


def _question(params: dict) -> dict:
    message = plain_text(str(params.get("message") or ""), MAX_MESSAGE, lines=True)
    if params.get("mode") == "url":
        url = params.get("url")
        return {"mode": "url", "message": message, "url": url, "host": _host(url)}
    schema = _form(params.get("requestedSchema"))
    if schema is None:
        return {"mode": "confirm", "message": message}
    return {"mode": "form", "message": message, "schema": schema}


def _host(url: Any) -> str:
    """The host (and port) a link leads to. Raises unless it is one we let the user open.

    Strict about the characters, so that a browser can't read another host out of it.
    """
    if not isinstance(url, str) or len(url) > MAX_URL or not re.fullmatch(r"[!-~]+", url):
        raise CantShow("the link is too long or has characters a URL can't have")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018  (raises when it is not a valid port)
    except ValueError:
        raise CantShow("the link is not a valid URL") from None
    if "\\" in url or not _plain_host(parts.netloc):
        raise CantShow("the link has no plain host name")
    if parts.scheme != "https" and not (parts.scheme == "http" and is_loopback_url(url)):
        raise CantShow("the link is not https")
    if MASK in url:
        raise CantShow("the link contains a secret of this server")
    return parts.netloc.lower()


def _plain_host(netloc: str) -> bool:
    """Whether this is a host name or address that says where it leads, maybe with a port."""
    match = _NETLOC.fullmatch(netloc)  # also refuses user:password@
    if match is None:
        return False
    name, v6 = match.groups()
    try:
        if v6 is not None:
            ipaddress.IPv6Address(v6)
            return True
        labels = name.split(".")
        if _NUMERIC.fullmatch(labels[-1]):  # browsers read these as an address, in any notation
            ipaddress.IPv4Address(name)
            return True
    except ValueError:
        return False
    return len(name) <= MAX_HOST and all(_LABEL.fullmatch(label) for label in labels)


def _form(schema: Any) -> dict | None:
    """``schema`` rebuilt for the Form widget; None when it has no fields to fill in."""
    if not isinstance(schema, dict):
        raise CantShow("the form is not an object")
    if schema.get("type") != "object" or not schema.keys() <= _SCHEMA_KEYS:
        raise CantShow(f"the form uses more than a flat object: {sorted(schema)}")
    props = schema.get("properties") or {}
    required = schema.get("required") or []
    if not props and not required:
        return None
    if not isinstance(props, dict) or len(props) > MAX_FIELDS:
        raise CantShow("the form has too many fields")
    out = {
        "type": "object",
        "properties": {name: _field(name, spec) for name, spec in props.items()},
        "required": required,
    }
    _check_schema(out)
    if len(json.dumps(out)) > MAX_FORM:
        raise CantShow("the form is too large")
    return out


def _field(name: str, spec: Any) -> dict:
    if not isinstance(spec, dict) or len(name) > MAX_LABEL:
        raise CantShow("a field is malformed")
    kind = spec.get("type")
    if not isinstance(kind, str):  # a list, such as ["string", "null"], is not allowed in MCP
        raise CantShow(f"field {name!r} has no single type")
    title = spec.get("title")
    out: dict[str, Any] = {
        "type": kind,
        "title": plain_text(title if isinstance(title, str) and title else name, MAX_LABEL),
    }
    if isinstance(spec.get("description"), str):
        out["description"] = plain_text(spec["description"], MAX_DESCRIPTION)
    allowed = set(_FIELD_KEYS)
    if "enum" in spec or "oneOf" in spec:
        allowed |= {"enum", "enumNames"} if "enum" in spec else {"oneOf"}
        if kind != "string":
            raise CantShow(f"field {name!r} is not a choice between strings")
        out["enum"], out["enumNames"] = _choices(name, spec)
    elif kind in _LIMITS:
        allowed.add("format")
        fmt = spec.get("format")
        if kind == "string" and isinstance(fmt, str) and fmt in FORMATS:
            out["format"] = fmt
        for key in _LIMITS[kind]:
            allowed.add(key)
            if (limit := spec.get(key)) is not None:
                if isinstance(limit, bool) or not isinstance(limit, (int, float)):
                    raise CantShow(f"field {name!r}: {key} is not a number")
                if not math.isfinite(limit):
                    raise CantShow(f"field {name!r}: {key} is not a number")
                out[key] = limit
    if not spec.keys() <= allowed:
        extra = sorted(spec.keys() - allowed)
        raise CantShow(f"field {name!r} uses more than the form can show: {extra}")
    default = spec.get("default")
    if default is not None and (
        not isinstance(default, str) or plain_text(default, MAX_MESSAGE) == default
    ):
        try:
            _check_field(name, out, default)
            _check_limits(name, out, default)
            out["default"] = default
        except InvalidAnswer:
            pass  # a default that is no valid answer is of no use
    return out


def _choices(name: str, spec: dict) -> tuple[list[str], list[str]]:
    """The values, which go back to the server as they are, and a label to show for each."""
    if "enum" in spec:
        values, labels = spec["enum"], spec.get("enumNames")
    else:
        options = spec["oneOf"]
        if not isinstance(options, list) or not all(
            isinstance(o, dict) and o.keys() <= {"const", "title", "description"} for o in options
        ):
            raise CantShow(f"field {name!r} has choices the form can't show")
        values, labels = [o.get("const") for o in options], [o.get("title") for o in options]
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_CHOICES:
        raise CantShow(f"field {name!r} has no choices, or too many")
    if not all(isinstance(v, str) and len(v) <= MAX_LABEL for v in values):
        raise CantShow(f"field {name!r} has choices that are not short strings")
    if not isinstance(labels, list) or len(labels) != len(values):
        labels = [None] * len(values)
    names = [label if isinstance(label, str) and label else value
             for value, label in zip(values, labels, strict=True)]  # fmt: skip
    return values, [plain_text(n, MAX_LABEL) for n in names]


def seal(
    box: SecretBox, thread_id: str, call_id: str, key: str, waiting: Round, fingerprint: str
) -> str:
    """What a card carries for the server: its state, and the key its answer goes under."""
    return box.seal(
        {
            "key": key,
            "responses": waiting.responses,
            "state": waiting.state,
            "asked": waiting.asked,
            "fingerprint": fingerprint,
        },
        aad=_aad(thread_id, call_id, "elicit"),
    )


def open_answers(box: SecretBox, thread_id: str, call: HeldCall) -> Progress | None:
    """The next request for ``call``, from its answered cards; None when one can't be opened."""
    responses: dict[str, dict] = {}
    opened: dict = {}
    for card, answer in call.questions or []:
        try:
            opened = box.open(card.get("sealed_state", ""), aad=_aad(thread_id, call.id, "elicit"))
        except (SecretError, AttributeError):
            return None
        responses |= opened["responses"]
        response = {"action": answer.get("action")}
        if response["action"] == "accept" and card.get("mode") == "form":
            response["content"] = answer.get("values")
        responses[opened["key"]] = response
    return Progress(Round(responses, opened["state"], opened["asked"]), opened["fingerprint"])


__all__ = ["CantShow", "Progress", "Questions", "Round", "open_answers", "read_result", "seal"]
