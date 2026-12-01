"""Developer UI plugins: the files served at ``/plugins/<file>`` and their widget tools.

Everything is read once, when the app is built. Requests are only ever matched against the
names recorded here, so no filesystem path is built from request input.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ag_ui.core import Tool

from loquent.ui import REGISTRY, RESERVED_PREFIX, InvalidAnswer, WidgetRegistry, check_form_values

log = logging.getLogger("loquent.plugins")

MAX_TOOLS_JSON_BYTES = 16 * 1024
SCRIPT_SUFFIXES = (".js", ".mjs")
TOOLS_SUFFIX = ".tools.json"
MEDIA_TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css"}

# Served names stay plain URL path segments: no hidden files, spaces, slashes or escapes.
_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# What OpenAI-compatible backends accept as a function name.
_TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_ENTRY_KEYS = {"name", "description", "parameters"}
_PARAM_KEYS = {"message", "key", "schema"}

# The plugin answer schema: exactly what the UI's Form widget renders (frontend
# widgets/Form.tsx: type, title, string enums) plus plain annotations. Constraint keys
# (minimum, maxLength, pattern, ...) and defaults are refused: the form neither shows nor
# enforces them, so a user could never tell why the server rejects an answer.
MAX_FIELDS = 64
_FIELD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_SCHEMA_KEYS = {"type", "properties", "required", "title", "description"}
_FIELD_KEYS = {"type", "title", "description", "enum"}
_FIELD_TYPES = ("string", "number", "integer", "boolean")


class PluginError(ValueError):
    """``plugins_dir`` holds something Loquent refuses to start with."""


@dataclass
class PluginSet:
    files: list[str]
    registry: WidgetRegistry
    css: list[str] = field(default_factory=list)
    # Served name -> the resolved path recorded at load time; the only files ever served.
    paths: dict[str, Path] = field(default_factory=dict)
    root: Path | None = None

    def media_type(self, name: str) -> str:
        return MEDIA_TYPES[Path(name).suffix]


_KINDS = {
    "script": (SCRIPT_SUFFIXES, "a .js or .mjs file"),
    "css": ((".css",), "a .css file"),
    "tools": ((TOOLS_SUFFIX,), "a .tools.json file"),
}


def _resolve_inside(path: Path, root: Path, kind: str) -> Path:
    """``path`` resolved; it, or what it links to, must be a file of the same ``kind``.

    So a link can never expose something that would not be served under its own name: a
    file outside plugins_dir, a hidden file, a .tools.json or a file of another type.
    """
    try:
        target = path.resolve(strict=True)
    except (OSError, RuntimeError) as e:  # dangling or looping symlink
        raise PluginError(f"{path}: cannot be resolved ({e})") from None
    if not target.is_relative_to(root):
        raise PluginError(f"{path}: resolves to {target}, outside plugins_dir {root}")
    suffixes, what = _KINDS[kind]
    name = target.name
    hidden = any(part.startswith(".") for part in target.relative_to(root).parts)
    is_tools = name.endswith(TOOLS_SUFFIX)
    if (
        hidden
        or not _FILE_NAME.fullmatch(name)
        or not name.endswith(suffixes)
        or (is_tools and kind != "tools")
    ):
        raise PluginError(f"{path}: links to {target}, which is not {what} Loquent may serve")
    return target


def _check_plugin_schema(where: str, schema: Any) -> None:
    """Raise PluginError unless ``schema`` is in the strict plugin subset (see above)."""
    if not isinstance(schema, dict):
        raise PluginError(f"{where}: 'schema' must be an object")
    unknown = sorted(set(schema) - _SCHEMA_KEYS)
    if unknown:
        raise PluginError(
            f"{where}: schema: unsupported key(s) {unknown}; allowed: {sorted(_SCHEMA_KEYS)}"
        )
    if schema.get("type") != "object":
        raise PluginError(f"{where}: schema: 'type' must be \"object\"")
    for key in ("title", "description"):
        if key in schema and not isinstance(schema[key], str):
            raise PluginError(f"{where}: schema: {key!r} must be a string")
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        raise PluginError(f"{where}: schema needs a non-empty 'properties' object")
    if len(props) > MAX_FIELDS:
        raise PluginError(f"{where}: schema has {len(props)} fields; at most {MAX_FIELDS}")
    for name, spec in props.items():
        field_where = f"{where}: field {name!r}"
        if not _FIELD_NAME.fullmatch(name):
            raise PluginError(f"{field_where}: names are 1-64 letters, digits, '_' or '-'")
        if not isinstance(spec, dict):
            raise PluginError(f"{field_where}: must be an object")
        unknown = sorted(set(spec) - _FIELD_KEYS)
        if unknown:
            raise PluginError(
                f"{field_where}: unsupported key(s) {unknown}; allowed: {sorted(_FIELD_KEYS)}"
            )
        for key in ("title", "description"):
            if key in spec and not isinstance(spec[key], str):
                raise PluginError(f"{field_where}: {key!r} must be a string")
        if "enum" in spec:
            enum = spec["enum"]
            if (
                not isinstance(enum, list)
                or not enum
                or not all(isinstance(e, str) for e in enum)
                or len(set(enum)) != len(enum)
            ):
                raise PluginError(
                    f"{field_where}: 'enum' must be a non-empty list of unique strings"
                )
            if spec.get("type", "string") != "string":
                raise PluginError(f"{field_where}: an 'enum' field has type \"string\"")
        elif spec.get("type") not in _FIELD_TYPES:
            raise PluginError(f"{field_where}: 'type' must be one of {list(_FIELD_TYPES)}")
    required = schema.get("required", [])
    if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
        raise PluginError(f"{where}: schema 'required' must be a list of field names")
    if len(set(required)) != len(required):
        raise PluginError(f"{where}: schema 'required' repeats a field")
    missing = [r for r in required if r not in props]
    if missing:
        raise PluginError(f"{where}: schema requires fields not in 'properties': {missing}")


def _tool(path: Path, i: int, entry: Any) -> tuple[Tool, dict]:
    where = f"{path}: tool {i}"
    if not isinstance(entry, dict):
        raise PluginError(f"{where}: must be an object with name, description and parameters")
    unknown = sorted(set(entry) - _ENTRY_KEYS)
    if unknown:
        raise PluginError(f"{where}: unknown key(s) {unknown}")
    name = entry.get("name")
    if not isinstance(name, str) or not _TOOL_NAME.fullmatch(name):
        raise PluginError(f"{where}: 'name' must be 1-64 letters, digits, '_' or '-'")
    where = f"{path}: tool {name!r}"
    description = entry.get("description")
    if not isinstance(description, str):
        raise PluginError(f"{where}: 'description' must be a string")
    params = entry.get("parameters")
    if not isinstance(params, dict):
        raise PluginError(f"{where}: 'parameters' must be an object with a 'schema'")
    unknown = sorted(set(params) - _PARAM_KEYS)
    if unknown:
        raise PluginError(f"{where}: unknown key(s) in parameters {unknown}")
    if "schema" not in params:
        raise PluginError(f"{where}: parameters need a 'schema' (the answer's form schema)")
    schema = params["schema"]
    _check_plugin_schema(where, schema)
    arg_props: dict[str, dict] = {}
    for arg in ("message", "key"):
        doc = params.get(arg)
        if doc is not None and not isinstance(doc, str):
            raise PluginError(f"{where}: parameters '{arg}' must be a description string")
        arg_props[arg] = {"type": "string"} | ({"description": doc} if doc else {})
    tool = Tool(
        name=name,
        description=description,
        parameters={"type": "object", "properties": arg_props, "required": ["message"]},
    )
    return tool, schema


def _form_validator(schema: dict):
    # The declared schema, never one from the call's arguments.
    def validate(args: dict, answer: Any) -> None:
        if not isinstance(answer, dict):
            raise InvalidAnswer("answer must be an object")
        check_form_values(schema, answer)

    return validate


def _no_constants(value: str) -> Any:
    raise ValueError(f"{value} is not allowed")


MAX_TOOLS_JSON_DEPTH = 32
"""Deepest array/object nesting a ``.tools.json`` may have (a real one is about 5 deep)."""


def _nesting_depth(text: str) -> int:
    """The deepest ``[``/``{`` nesting in JSON ``text``, ignoring brackets inside strings."""
    depth = deepest = 0
    in_string = escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif ch in "]}":
            depth -= 1
    return deepest


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict:
    out: dict = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def _load_tools(path: Path, target: Path, registry: WidgetRegistry) -> None:
    """Register the tools of ``path`` (read from its resolved ``target``)."""
    size = target.stat().st_size
    if size > MAX_TOOLS_JSON_BYTES:
        raise PluginError(f"{path}: {size} bytes is over the 16 KB limit for widget tools")
    try:
        text = target.read_bytes().decode("utf-8")
        if _nesting_depth(text) > MAX_TOOLS_JSON_DEPTH:
            # Checked up front: whether json.loads overflows the stack on deep input
            # differs between Python versions (3.14 rejects it as plain invalid JSON).
            raise RecursionError
        data = json.loads(
            text,
            parse_constant=_no_constants,  # NaN, Infinity, -Infinity
            object_pairs_hook=_no_duplicate_keys,
        )
    except RecursionError:
        raise PluginError(f"{path}: invalid JSON (nested too deeply)") from None
    except (UnicodeDecodeError, ValueError) as e:
        raise PluginError(f"{path}: invalid JSON ({e})") from None
    if not isinstance(data, list):
        raise PluginError(f"{path}: must be a list of widget tools")
    for i, entry in enumerate(data):
        tool, schema = _tool(path, i, entry)
        if registry.conflicts(tool.name):  # case-insensitive
            raise PluginError(f"{path}: widget tool name collision: {tool.name}")
        if tool.name.casefold().startswith(RESERVED_PREFIX):
            raise PluginError(
                f"{path}: tool {tool.name!r}: names starting with {RESERVED_PREFIX!r} "
                "(in any case) are reserved for Loquent's own widgets"
            )
        registry.register(tool, _form_validator(schema))


def load_plugins(plugins_dir: Path | None) -> PluginSet:
    """The plugin files and a registry of the built-in plus plugin widget tools.

    Raises PluginError, naming the file, for anything that must stop startup.
    """
    registry = REGISTRY.copy()
    if plugins_dir is None:
        return PluginSet(files=[], registry=registry.freeze())
    given = Path(plugins_dir)
    if not given.is_dir():
        raise PluginError(f"plugins_dir {given} is not a directory")
    root = given.resolve()

    entries = {p.name: p for p in given.iterdir() if _FILE_NAME.fullmatch(p.name)}
    paths: dict[str, Path] = {}
    files: list[str] = []
    for name in sorted(entries):
        if not name.endswith(SCRIPT_SUFFIXES):
            continue
        target = _resolve_inside(entries[name], root, "script")
        if not target.is_file():
            log.warning("ignoring plugin %s: not a regular file", entries[name])
            continue
        files.append(name)
        paths[name] = target

    css: list[str] = []
    for stem in sorted({Path(name).stem for name in files}):
        sheet = entries.get(f"{stem}.css")
        if sheet is not None:
            target = _resolve_inside(sheet, root, "css")
            if target.is_file():
                css.append(sheet.name)
                paths[sheet.name] = target
        tools = entries.get(f"{stem}{TOOLS_SUFFIX}")
        if tools is not None:
            target = _resolve_inside(tools, root, "tools")
            if target.is_file():
                _load_tools(tools, target, registry)  # read once, never served

    stems = {Path(f).stem for f in files}
    for name in sorted(entries):
        if name.endswith(TOOLS_SUFFIX) and name[: -len(TOOLS_SUFFIX)] not in stems:
            log.warning("ignoring %s: no plugin .js or .mjs beside it", entries[name])
    if files:
        log.info("plugins: %s", ", ".join(files))
    return PluginSet(files=files, registry=registry.freeze(), css=css, paths=paths, root=root)
