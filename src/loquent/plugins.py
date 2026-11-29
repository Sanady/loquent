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

from loquent.ui import REGISTRY, InvalidAnswer, WidgetRegistry, _check_schema, check_form_values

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


def _resolve_inside(path: Path, root: Path) -> Path:
    try:
        target = path.resolve(strict=True)
    except (OSError, RuntimeError) as e:  # dangling or looping symlink
        raise PluginError(f"{path}: cannot be resolved ({e})") from None
    if not target.is_relative_to(root):
        raise PluginError(f"{path}: resolves to {target}, outside plugins_dir {root}")
    return target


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
    try:
        _check_schema(schema)
    except ValueError as e:
        raise PluginError(f"{where}: {e}") from None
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


def _load_tools(path: Path, target: Path, registry: WidgetRegistry) -> None:
    """Register the tools of ``path`` (read from its resolved ``target``)."""
    size = target.stat().st_size
    if size > MAX_TOOLS_JSON_BYTES:
        raise PluginError(f"{path}: {size} bytes is over the 16 KB limit for widget tools")
    try:
        data = json.loads(target.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise PluginError(f"{path}: invalid JSON ({e})") from None
    if not isinstance(data, list):
        raise PluginError(f"{path}: must be a list of widget tools")
    for i, entry in enumerate(data):
        tool, schema = _tool(path, i, entry)
        try:
            registry.register(tool, _form_validator(schema))
        except ValueError as e:
            raise PluginError(f"{path}: {e}") from None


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
        target = _resolve_inside(entries[name], root)
        if not target.is_file():
            log.warning("ignoring plugin %s: not a regular file", entries[name])
            continue
        files.append(name)
        paths[name] = target

    css: list[str] = []
    for stem in sorted({Path(name).stem for name in files}):
        sheet = entries.get(f"{stem}.css")
        if sheet is not None:
            target = _resolve_inside(sheet, root)
            if target.is_file():
                css.append(sheet.name)
                paths[sheet.name] = target
        tools = entries.get(f"{stem}{TOOLS_SUFFIX}")
        if tools is not None:
            target = _resolve_inside(tools, root)
            if target.is_file():
                _load_tools(tools, target, registry)  # read once, never served

    stems = {Path(f).stem for f in files}
    for name in sorted(entries):
        if name.endswith(TOOLS_SUFFIX) and name[: -len(TOOLS_SUFFIX)] not in stems:
            log.warning("ignoring %s: no plugin .js or .mjs beside it", entries[name])
    if files:
        log.info("plugins: %s", ", ".join(files))
    return PluginSet(files=files, registry=registry.freeze(), css=css, paths=paths, root=root)
