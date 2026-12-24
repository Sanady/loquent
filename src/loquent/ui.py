"""Interactive widgets the agent can ask the end user, plus answer validation."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from ag_ui.core import Tool

CONFIRM_TOOL = "loquent_confirm"
SELECT_TOOL = "loquent_select"
FORM_TOOL = "loquent_form"
# Loquent's own cards for MCP tools. The runner opens them; only ``loquent_connect`` is ever
# offered to a model, and only by ``loquent.mcp.loop`` when there is something to connect.
APPROVE_TOOL = "loquent_approve"
CONNECT_TOOL = "loquent_connect"
ELICIT_TOOL = "loquent_elicit"

MAX_OPTIONS = 20
_FIELD_TYPES = {"string", "number", "integer", "boolean"}


class InvalidAnswer(ValueError):
    """A widget answer does not match the widget it answers."""


@dataclass
class Confirm:
    message: str
    key: str | None = None
    confirm_label: str = "Approve"
    reject_label: str = "Reject"

    tool_name = CONFIRM_TOOL

    def args(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "message": self.message,
            "confirmLabel": self.confirm_label,
            "rejectLabel": self.reject_label,
        }
        if self.key is not None:
            out["key"] = self.key
        return out


@dataclass
class Select:
    message: str
    options: list[str | tuple[str, str] | list[str]]
    multiple: bool = False
    key: str | None = None

    tool_name = SELECT_TOOL

    def __post_init__(self) -> None:
        if not 1 <= len(self.options) <= MAX_OPTIONS:
            raise ValueError(f"Select needs between 1 and {MAX_OPTIONS} options")
        values = []
        for o in self.options:
            if isinstance(o, str):
                values.append(o)
            elif (
                isinstance(o, (tuple, list))
                and len(o) == 2
                and isinstance(o[0], str)
                and isinstance(o[1], str)
            ):
                values.append(o[0])
            else:
                raise ValueError(f"Select option must be a string or (value, label): {o!r}")
        if len(set(values)) != len(values):
            raise ValueError("Select option values must be unique")

    def args(self) -> dict[str, Any]:
        opts = [
            {"value": o, "label": o} if isinstance(o, str) else {"value": o[0], "label": o[1]}
            for o in self.options
        ]
        out: dict[str, Any] = {
            "message": self.message,
            "options": opts,
            "multiple": self.multiple,
        }
        if self.key is not None:
            out["key"] = self.key
        return out


@dataclass
class Form:
    message: str
    schema: dict[str, Any]
    key: str | None = None

    tool_name = FORM_TOOL

    def __post_init__(self) -> None:
        _check_schema(self.schema)

    def args(self) -> dict[str, Any]:
        out: dict[str, Any] = {"message": self.message, "schema": self.schema}
        if self.key is not None:
            out["key"] = self.key
        return out


def _check_schema(schema: Any) -> None:
    """Raise ValueError unless the UI can display ``schema`` (a flat JSON Schema object)."""
    if not isinstance(schema, dict):
        raise ValueError("Form schema must be a dict")  # noqa: TRY004 - documented as ValueError
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        raise ValueError("Form schema needs a non-empty 'properties' object")
    for name, spec in props.items():
        if not isinstance(spec, dict):
            raise ValueError(f"Form field {name!r} must be a dict")  # noqa: TRY004
        if "enum" in spec:
            enum = spec["enum"]
            if not isinstance(enum, list) or not enum or not all(isinstance(e, str) for e in enum):
                raise ValueError(f"Form field {name!r}: 'enum' must be a non-empty list of strings")
        elif spec.get("type") not in _FIELD_TYPES:
            raise ValueError(
                f"Form field {name!r}: type must be one of {sorted(_FIELD_TYPES)} (or an enum)"
            )
    required = schema.get("required", [])
    if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
        raise ValueError("Form schema 'required' must be a list of field names")
    missing = [r for r in required if r not in props]
    if missing:
        raise ValueError(f"Form schema requires fields not in 'properties': {missing}")


# Tool names reserved for Loquent's own widgets (plugins may not use them, in any case).
RESERVED_PREFIX = "loquent_"


@dataclass
class PluginWidget:
    """A widget drawn by a UI plugin, for a tool declared in a ``<name>.tools.json``.

    ``tool`` must be a widget tool of the app serving the run (a plugin in ``plugins_dir``
    declares it); the function adapter checks that when the request is yielded. The plugin's
    widget gets ``{"message": ..., "key": ...}`` as its ``args``, and the answer arrives in
    ``ctx.answer`` as ``{"values": {...}}``, validated against the tool's declared schema.
    """

    tool: str
    message: str
    key: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.tool, str) or not self.tool:
            raise ValueError("PluginWidget needs the plugin tool's name")
        if self.tool.casefold().startswith(RESERVED_PREFIX):
            raise ValueError(
                f"{self.tool!r} is a built-in widget tool name; use Confirm, Select or Form"
            )
        if not isinstance(self.message, str):
            raise ValueError("PluginWidget message must be a string")  # noqa: TRY004
        if self.key is not None and not isinstance(self.key, str):
            raise ValueError("PluginWidget key must be a string")

    @property
    def tool_name(self) -> str:
        return self.tool

    def args(self) -> dict[str, Any]:
        out: dict[str, Any] = {"message": self.message}
        if self.key is not None:
            out["key"] = self.key
        return out


Widget = Confirm | Select | Form | PluginWidget


@dataclass
class WidgetRequest:
    widget: Widget

    @property
    def tool_name(self) -> str:
        return self.widget.tool_name

    def args_json(self) -> str:
        return json.dumps(self.widget.args(), separators=(",", ":"))


def ask(widget: Widget | WidgetRequest) -> WidgetRequest:
    """Yield the result to ask the user. A ready-made request (``ctx.mcp``) stays as it is."""
    return widget if isinstance(widget, WidgetRequest) else WidgetRequest(widget)


_KEY = {"type": "string"}
_CONFIRM, _SELECT, _FORM = [
    Tool(
        name=CONFIRM_TOOL,
        description="Ask the user to approve or reject something.",
        parameters={
            "type": "object",
            "properties": {
                "message": {"type": "string"},
                "confirmLabel": {"type": "string"},
                "rejectLabel": {"type": "string"},
                "key": _KEY,
            },
            "required": ["message"],
        },
    ),
    Tool(
        name=SELECT_TOOL,
        description="Ask the user to choose from a list of options.",
        parameters={
            "type": "object",
            "properties": {
                "message": {"type": "string"},
                "options": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_OPTIONS,
                    "items": {
                        "type": "object",
                        "properties": {"value": {"type": "string"}, "label": {"type": "string"}},
                        "required": ["value", "label"],
                    },
                },
                "multiple": {"type": "boolean"},
                "key": _KEY,
            },
            "required": ["message", "options"],
        },
    ),
    Tool(
        name=FORM_TOOL,
        description="Ask the user to fill in a small form described by a flat JSON Schema.",
        parameters={
            "type": "object",
            "properties": {
                "message": {"type": "string"},
                "schema": {
                    "type": "object",
                    "properties": {
                        "type": {"const": "object"},
                        "properties": {"type": "object"},
                        "required": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["type", "properties"],
                },
                "key": _KEY,
            },
            "required": ["message", "schema"],
        },
    ),
]


def _option_values(options: Any) -> list[str]:
    if not isinstance(options, (list, tuple)):
        raise InvalidAnswer("widget options are malformed")
    values: list[str] = []
    for o in options:
        if isinstance(o, str):
            values.append(o)
        elif isinstance(o, dict) and isinstance(o.get("value"), str):
            values.append(o["value"])
        elif isinstance(o, (list, tuple)) and len(o) == 2 and all(isinstance(x, str) for x in o):
            values.append(o[0])
        else:
            raise InvalidAnswer("widget options are malformed")
    return values


def _check_field(name: str, spec: Any, value: Any) -> None:
    if not isinstance(spec, dict):
        raise InvalidAnswer(f"field {name!r} has a malformed schema")
    enum = spec.get("enum")
    if enum is not None:
        if not isinstance(enum, list):
            raise InvalidAnswer(f"field {name!r} has a malformed enum")
        if not isinstance(value, str) or value not in enum:
            raise InvalidAnswer(f"field {name!r} must be one of {enum}")
        return
    t = spec.get("type")
    if t == "string":
        ok = isinstance(value, str)
    elif t == "boolean":
        ok = isinstance(value, bool)
    elif t == "integer":
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif t == "number":
        ok = (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and (isinstance(value, int) or math.isfinite(value))
        )
    else:
        raise InvalidAnswer(f"field {name!r} has unsupported type {t!r}")
    if not ok:
        raise InvalidAnswer(f"field {name!r} must be of type {t}")


# As browsers check <input type="email">.
_EMAIL = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
)
_URI = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*:(?:[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=-]|%[0-9A-Fa-f]{2})+"
)
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME = re.compile(r"T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})")


def _parses(parse: Callable[[str], Any], value: str) -> bool:
    try:
        parse(value)
    except ValueError:
        return False
    return True


def _is_date(value: str) -> bool:
    return bool(_DATE.fullmatch(value)) and _parses(date.fromisoformat, value)


def _is_date_time(value: str) -> bool:
    """RFC 3339, so with seconds and an offset."""
    value = value.upper()
    return bool(_DATE.fullmatch(value[:10]) and _TIME.fullmatch(value[10:])) and _parses(
        datetime.fromisoformat, value
    )


# The string formats of MCP forms. Others are never put on a card.
FORMATS: dict[str, Callable[[str], bool]] = {
    "email": lambda v: len(v) <= 254 and bool(_EMAIL.fullmatch(v)),
    "uri": lambda v: bool(_URI.fullmatch(v)) and _parses(urlsplit, v),
    "date": _is_date,
    "date-time": _is_date_time,
}


def _check_limits(name: str, spec: dict, value: Any) -> None:
    """The size limits and formats an MCP server's form may have besides the types."""
    size = len(value) if isinstance(value, str) else value
    low, high = ("minLength", "maxLength") if isinstance(value, str) else ("minimum", "maximum")
    if low in spec and size < spec[low]:
        raise InvalidAnswer(f"field {name!r} is below its {low}")
    if high in spec and size > spec[high]:
        raise InvalidAnswer(f"field {name!r} is above its {high}")
    if "format" in spec and not FORMATS[spec["format"]](value):
        raise InvalidAnswer(f"field {name!r} is not a valid {spec['format']}")


def _validate_confirm(args: dict, answer: dict) -> None:
    if not isinstance(answer.get("confirmed"), bool):
        raise InvalidAnswer("confirm answer needs boolean 'confirmed'")


def _validate_select(args: dict, answer: dict) -> None:
    allowed = _option_values(args.get("options"))
    if args.get("multiple") is True:  # exactly as the UI decides it
        values = answer.get("values")
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise InvalidAnswer("select answer needs a list 'values'")
        if len(values) != len(set(values)):
            raise InvalidAnswer("duplicate selections")
        if len(values) > len(set(allowed)):
            raise InvalidAnswer("too many selections")
        bad = [v for v in values if v not in allowed]
        if bad:
            raise InvalidAnswer(f"unknown option(s): {bad}")
    else:
        value = answer.get("value")
        if not isinstance(value, str):
            raise InvalidAnswer("select answer needs string 'value'")
        if value not in allowed:
            raise InvalidAnswer(f"unknown option: {value!r}")


def check_form_values(schema: Any, answer: dict) -> None:
    """The Form rules: ``answer["values"]`` must match the flat ``schema``."""
    values = answer.get("values")
    if not isinstance(values, dict):
        raise InvalidAnswer("form answer needs object 'values'")
    if not isinstance(schema, dict):
        raise InvalidAnswer("form schema is malformed")
    props = schema.get("properties") or {}
    required = schema.get("required") or []
    if not isinstance(props, dict) or not isinstance(required, list):
        raise InvalidAnswer("form schema is malformed")
    for name in required:
        if not isinstance(name, str):
            raise InvalidAnswer("form schema is malformed")
        if name not in values or values[name] is None:
            raise InvalidAnswer(f"missing required field {name!r}")
    for name, value in values.items():
        if name not in props:
            raise InvalidAnswer(f"unknown field {name!r}")
        _check_field(name, props[name], value)


def _validate_form(args: dict, answer: dict) -> None:
    check_form_values(args.get("schema"), answer)


def _validate_flag(field: str) -> Callable[[dict, Any], None]:
    def validate(args: dict, answer: dict) -> None:
        if not isinstance(answer.get(field), bool):
            raise InvalidAnswer(f"answer needs boolean {field!r}")

    return validate


def _validate_elicit(args: dict, answer: dict) -> None:
    mode, action = args.get("mode"), answer.get("action")
    if mode not in ("form", "url", "confirm"):
        raise InvalidAnswer("the question is malformed")
    allowed = ("accept", "cancel") if mode == "url" else ("accept", "decline", "cancel")
    if action not in allowed:
        raise InvalidAnswer(f"answer needs 'action': one of {allowed}")
    if mode == "form" and action == "accept":
        check_form_values(args.get("schema"), answer)
        for name, value in answer["values"].items():
            _check_limits(name, args["schema"]["properties"][name], value)
    elif "values" in answer:
        raise InvalidAnswer("'values' only go with an accepted form")


Validator = Callable[[dict, Any], None]


class WidgetRegistry:
    """Widget tools by name, each with the validator for its answers.

    ``REGISTRY`` holds the built-ins and is frozen; each app works on its own ``copy()``
    with its plugin tools added, so apps in one process never share plugin tools.

    Tools registered with ``offered=False`` are internal: their answers are validated like any
    widget's, but ``tools()`` leaves them out and an agent calling one opens nothing.
    """

    def __init__(self) -> None:
        self._entries: dict[str, tuple[Tool, Validator, bool]] = {}
        self._frozen = False

    def register(self, tool: Tool, validator: Validator, *, offered: bool = True) -> None:
        if self._frozen:
            raise RuntimeError("this widget registry is frozen; register on a copy()")
        if self.conflicts(tool.name):
            raise ValueError(f"widget tool name collision: {tool.name}")
        self._entries[tool.name] = (tool, validator, offered)

    def conflicts(self, name: str) -> bool:
        """Whether ``name`` matches a registered tool, ignoring case."""
        folded = name.casefold()
        return any(n.casefold() == folded for n in self._entries)

    def freeze(self) -> WidgetRegistry:
        self._frozen = True
        return self

    def copy(self) -> WidgetRegistry:
        """An unfrozen registry with the same tools."""
        out = WidgetRegistry()
        out._entries = dict(self._entries)
        return out

    def is_widget(self, name: Any) -> bool:
        return isinstance(name, str) and name in self._entries

    def is_internal(self, name: Any) -> bool:
        """Whether ``name`` is a widget tool that only Loquent itself may open."""
        return self.is_widget(name) and not self._entries[name][2]

    def tools(self) -> list[Tool]:
        """The widget tools to offer to every agent."""
        return [tool for tool, _, offered in self._entries.values() if offered]

    def validate(self, name: str, args: Any, answer: Any) -> None:
        """Raise InvalidAnswer (and only InvalidAnswer) unless `answer` is valid for the call."""
        if not isinstance(answer, dict):
            raise InvalidAnswer("answer must be an object")
        if not isinstance(args, dict):
            raise InvalidAnswer("widget arguments are malformed")
        entry = self._entries.get(name) if isinstance(name, str) else None
        if entry is None:
            raise InvalidAnswer(f"not a widget tool: {name!r}")
        try:
            entry[1](args, answer)
        except InvalidAnswer:
            raise
        except Exception as e:  # a validator bug must never let an answer through
            raise InvalidAnswer("answer could not be validated") from e


REGISTRY = WidgetRegistry()
REGISTRY.register(_CONFIRM, _validate_confirm)
REGISTRY.register(_SELECT, _validate_select)
REGISTRY.register(_FORM, _validate_form)
REGISTRY.register(
    Tool(name=APPROVE_TOOL, description="Approve an MCP tool call.", parameters={}),
    _validate_flag("approved"),
    offered=False,
)
REGISTRY.register(
    Tool(name=CONNECT_TOOL, description="Connect an account.", parameters={}),
    _validate_flag("connected"),
    offered=False,
)
REGISTRY.register(
    Tool(name=ELICIT_TOOL, description="Answer an MCP server's question.", parameters={}),
    _validate_elicit,
    offered=False,
)
REGISTRY.freeze()

# Kept for compatibility: the built-in tools, as before.
WIDGET_TOOLS: list[Tool] = REGISTRY.tools()


def is_widget_tool(name: str) -> bool:
    """Whether ``name`` is a built-in widget tool (apps with plugins use their own registry)."""
    return REGISTRY.is_widget(name)


def validate_answer(tool_name: str, args: dict, answer: Any) -> None:
    """Raise InvalidAnswer (and only InvalidAnswer) unless `answer` is valid for the call."""
    REGISTRY.validate(tool_name, args, answer)
