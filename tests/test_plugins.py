"""Plugin loading: file listing, sidecar widget tools and the per-App widget registry."""

import json
import os

import pytest
from ag_ui.core import Tool

from loquent import ui
from loquent.plugins import MAX_TOOLS_JSON_BYTES, PluginError, PluginSet, load_plugins
from loquent.ui import REGISTRY, InvalidAnswer, WidgetRegistry

BUILTINS = ["loquent_confirm", "loquent_select", "loquent_form"]

ORDER_SCHEMA = {
    "type": "object",
    "properties": {
        "approved": {"type": "boolean"},
        "qty": {"type": "integer"},
        "size": {"enum": ["s", "m", "l"]},
        "note": {"type": "string"},
    },
    "required": ["approved"],
}


def tool_entry(name="order_card", schema=None, **params):
    return {
        "name": name,
        "description": f"Show the {name} widget.",
        "parameters": {"schema": schema or ORDER_SCHEMA, **params},
    }


STR = {"type": "string"}


def obj(props, **extra):
    return {"type": "object", "properties": props, **extra}


def write_plugin(d, stem, tools=None, *, ext=".js", css=False):
    (d / f"{stem}{ext}").write_text("export default function setup(lq) {}\n")
    if css:
        (d / f"{stem}.css").write_text("a { color: red }\n")
    if tools is not None:
        text = tools if isinstance(tools, str) else json.dumps(tools)
        (d / f"{stem}.tools.json").write_text(text)


def names(registry):
    return [t.name for t in registry.tools()]


# the registry


def test_registry_holds_the_builtins():
    assert names(REGISTRY) == BUILTINS
    assert [t.name for t in ui.WIDGET_TOOLS] == BUILTINS  # still importable, same tools
    assert ui.is_widget_tool("loquent_select") and not ui.is_widget_tool("order_card")


def test_registry_register_collision_message():
    reg = WidgetRegistry()
    tool = Tool(name="x", description="d", parameters={"type": "object"})
    reg.register(tool, lambda args, answer: None)
    with pytest.raises(ValueError, match="^widget tool name collision: x$"):
        reg.register(tool, lambda args, answer: None)


def test_global_registry_is_frozen():
    tool = Tool(name="sneaky", description="d", parameters={"type": "object"})
    with pytest.raises(RuntimeError):
        REGISTRY.register(tool, lambda args, answer: None)
    assert not REGISTRY.is_widget("sneaky")


def test_registry_validate_unknown_tool_and_non_object_answer():
    with pytest.raises(InvalidAnswer):
        REGISTRY.validate("order_card", {}, {"values": {}})
    with pytest.raises(InvalidAnswer):
        REGISTRY.validate("loquent_confirm", {}, ["confirmed"])


def test_registry_validate_turns_validator_bugs_into_invalid_answer():
    reg = WidgetRegistry()

    def broken(args, answer):
        raise KeyError("boom")

    reg.register(Tool(name="b", description="d", parameters={"type": "object"}), broken)
    with pytest.raises(InvalidAnswer):
        reg.validate("b", {}, {})


# loading


def test_no_plugins_dir_gives_builtins_only():
    ps = load_plugins(None)
    assert isinstance(ps, PluginSet)
    assert ps.files == [] and ps.css == []
    assert names(ps.registry) == BUILTINS
    assert ps.registry is not REGISTRY


def test_missing_plugins_dir_raises(tmp_path):
    with pytest.raises(PluginError, match="not a directory"):
        load_plugins(tmp_path / "nope")


def test_lists_js_and_mjs_sorted_and_ignores_the_rest(tmp_path):
    write_plugin(tmp_path, "zeta")
    write_plugin(tmp_path, "alpha", ext=".mjs")
    write_plugin(tmp_path, "Mid")
    (tmp_path / ".hidden.js").write_text("x")
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "data.json").write_text("{}")
    (tmp_path / "upper.JS").write_text("x")
    (tmp_path / "odd name.js").write_text("x")
    (tmp_path / "dir.js").mkdir()
    ps = load_plugins(tmp_path)
    assert ps.files == ["Mid.js", "alpha.mjs", "zeta.js"]


def test_css_listed_only_beside_a_plugin(tmp_path):
    write_plugin(tmp_path, "b", css=True)
    write_plugin(tmp_path, "a")
    (tmp_path / "orphan.css").write_text("a{}")
    (tmp_path / ".hidden.css").write_text("a{}")
    ps = load_plugins(tmp_path)
    assert ps.css == ["b.css"]
    assert set(ps.paths) == {"a.js", "b.js", "b.css"}  # .tools.json is never servable


def test_plugin_tools_join_a_registry_copy(tmp_path):
    write_plugin(tmp_path, "order", [tool_entry("order_card")])
    ps = load_plugins(tmp_path)
    assert names(ps.registry) == [*BUILTINS, "order_card"]
    assert names(REGISTRY) == BUILTINS  # the global is untouched
    assert not ui.is_widget_tool("order_card")
    tool = ps.registry.tools()[-1]
    assert tool.description == "Show the order_card widget."
    params = tool.parameters
    assert params["type"] == "object"
    assert params["required"] == ["message"]
    assert params["properties"]["message"]["type"] == "string"
    assert params["properties"]["key"]["type"] == "string"


def test_argument_descriptions_reach_the_agent(tmp_path):
    entry = tool_entry("order_card", message="Summarise the order.", key="Your own id.")
    write_plugin(tmp_path, "order", [entry])
    props = load_plugins(tmp_path).registry.tools()[-1].parameters["properties"]
    assert props["message"]["description"] == "Summarise the order."
    assert props["key"]["description"] == "Your own id."


def test_two_loads_do_not_share_tools(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    write_plugin(a, "one", [tool_entry("tool_a")])
    write_plugin(b, "two", [tool_entry("tool_b")])
    ra, rb = load_plugins(a).registry, load_plugins(b).registry
    assert ra.is_widget("tool_a") and not ra.is_widget("tool_b")
    assert rb.is_widget("tool_b") and not rb.is_widget("tool_a")


def test_plugin_registry_is_frozen(tmp_path):
    write_plugin(tmp_path, "order", [tool_entry()])
    reg = load_plugins(tmp_path).registry
    with pytest.raises(RuntimeError):
        reg.register(Tool(name="late", description="d", parameters={}), lambda a, b: None)


def test_collision_with_builtin_raises(tmp_path):
    write_plugin(tmp_path, "evil", [tool_entry("loquent_confirm")])
    with pytest.raises(PluginError, match="widget tool name collision: loquent_confirm") as e:
        load_plugins(tmp_path)
    assert "evil.tools.json" in str(e.value)


def test_collision_between_plugins_raises(tmp_path):
    write_plugin(tmp_path, "a", [tool_entry("order_card")])
    write_plugin(tmp_path, "b", [tool_entry("order_card")])
    with pytest.raises(PluginError, match="widget tool name collision: order_card") as e:
        load_plugins(tmp_path)
    assert "b.tools.json" in str(e.value)


def test_collision_within_one_file_raises(tmp_path):
    write_plugin(tmp_path, "a", [tool_entry("dup"), tool_entry("dup")])
    with pytest.raises(PluginError, match="widget tool name collision: dup"):
        load_plugins(tmp_path)


def test_tools_json_over_16kb_rejected(tmp_path):
    big = {
        "type": "object",
        "properties": {f"field_{i:05d}": {"type": "string"} for i in range(1000)},
    }
    entry = tool_entry("big", schema=big)
    assert len(json.dumps(entry)) > MAX_TOOLS_JSON_BYTES == 16 * 1024
    write_plugin(tmp_path, "big", [entry])
    with pytest.raises(PluginError, match="16 KB") as e:
        load_plugins(tmp_path)
    assert "big.tools.json" in str(e.value)


def test_tools_json_at_16kb_accepted(tmp_path):
    entry = tool_entry("fits")
    text = json.dumps([entry])
    text += " " * (MAX_TOOLS_JSON_BYTES - len(text.encode()))
    write_plugin(tmp_path, "fits", text)
    assert load_plugins(tmp_path).registry.is_widget("fits")


@pytest.mark.parametrize(
    ("tools", "message"),
    [
        ("{not json", "invalid JSON"),
        (b"\xff\xfe".decode("latin-1"), "invalid JSON"),
        ({"name": "x"}, "a list"),
        ([42], "an object"),
        ([{**tool_entry(), "extra": 1}], "unknown key"),
        ([{"description": "d", "parameters": {"schema": ORDER_SCHEMA}}], "name"),
        ([tool_entry("has space")], "name"),
        ([tool_entry("x" * 65)], "name"),
        ([tool_entry("")], "name"),
        ([{**tool_entry(), "description": 3}], "description"),
        ([{**tool_entry(), "parameters": []}], "parameters"),
        ([{"name": "x", "description": "d", "parameters": {}}], "schema"),
        ([tool_entry(message=7)], "message"),
        ([tool_entry(key=["k"])], "key"),
        ([tool_entry(other="?")], "unknown key"),
        ([tool_entry(schema={"type": "object", "properties": {}})], "properties"),
        ([tool_entry(schema=obj({"a": {"type": "array"}}))], "field 'a': 'type' must be"),
        ([tool_entry(schema=obj({"a": {"enum": [1]}}))], "field 'a': 'enum'"),
        ([tool_entry(schema={**obj({"a": STR}), "required": ["b"]})], "requires fields"),
    ],
)  # fmt: skip
def test_broken_tools_json_fails_startup_naming_the_file(tmp_path, tools, message):
    write_plugin(tmp_path, "broken", tools)
    with pytest.raises(PluginError, match=message) as e:
        load_plugins(tmp_path)
    assert "broken.tools.json" in str(e.value)


def test_tools_json_without_a_plugin_is_ignored(tmp_path):
    (tmp_path / "lonely.tools.json").write_text("{not even json")
    assert names(load_plugins(tmp_path).registry) == BUILTINS


def test_one_tools_json_for_js_and_mjs_of_the_same_stem(tmp_path):
    write_plugin(tmp_path, "both", [tool_entry("both_tool")])
    write_plugin(tmp_path, "both", ext=".mjs")
    ps = load_plugins(tmp_path)
    assert ps.files == ["both.js", "both.mjs"]
    assert names(ps.registry).count("both_tool") == 1


def test_plugin_validator_uses_form_values_rules(tmp_path):
    write_plugin(tmp_path, "order", [tool_entry("order_card")])
    reg = load_plugins(tmp_path).registry
    reg.validate("order_card", {"message": "ok?"}, {"values": {"approved": True}})
    reg.validate("order_card", {}, {"values": {"approved": False, "qty": 2, "size": "m"}})
    bad = [
        {},
        {"values": []},
        {"values": {}},  # missing required
        {"values": {"approved": None}},
        {"values": {"approved": "yes"}},
        {"values": {"approved": True, "qty": 1.5}},
        {"values": {"approved": True, "qty": True}},
        {"values": {"approved": True, "size": "xl"}},
        {"values": {"approved": True, "note": 3}},
        {"values": {"approved": True, "extra": "x"}},
        "approved",
    ]
    for answer in bad:
        with pytest.raises(InvalidAnswer):
            reg.validate("order_card", {"message": "ok?"}, answer)


def test_plugin_schema_comes_from_the_sidecar_not_the_call_args(tmp_path):
    """Agent-supplied args can't loosen the declared schema."""
    write_plugin(tmp_path, "order", [tool_entry("order_card")])
    reg = load_plugins(tmp_path).registry
    loose = {"schema": {"type": "object", "properties": {"anything": {"type": "string"}}}}
    with pytest.raises(InvalidAnswer):
        reg.validate("order_card", loose, {"values": {"anything": "x"}})


def _symlink(link, target, **kw):
    try:
        os.symlink(target, link, **kw)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")


def test_symlink_resolving_outside_is_rejected(tmp_path):
    root, outside = tmp_path / "plugins", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret.js").write_text("secret")
    _symlink(root / "evil.js", outside / "secret.js")
    with pytest.raises(PluginError, match="outside") as e:
        load_plugins(root)
    assert "evil.js" in str(e.value)


@pytest.mark.parametrize("name", ["a.css", "a.tools.json"])
def test_sibling_symlink_resolving_outside_is_rejected(tmp_path, name):
    root, outside = tmp_path / "plugins", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    write_plugin(root, "a")
    (outside / "x").write_text("[]")
    _symlink(root / name, outside / "x")
    with pytest.raises(PluginError, match="outside") as e:
        load_plugins(root)
    assert name in str(e.value)


def test_symlink_inside_the_dir_is_served_from_its_target(tmp_path):
    write_plugin(tmp_path, "real")
    _symlink(tmp_path / "alias.js", tmp_path / "real.js")
    ps = load_plugins(tmp_path)
    assert ps.files == ["alias.js", "real.js"]
    assert ps.paths["alias.js"] == (tmp_path / "real.js").resolve()


def test_symlinked_plugins_dir_itself_is_fine(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    write_plugin(real, "a")
    _symlink(tmp_path / "link", real, target_is_directory=True)
    assert load_plugins(tmp_path / "link").files == ["a.js"]


# fix round 1 (ruling Q40)


def test_deeply_nested_json_fails_startup_naming_the_file(tmp_path):
    write_plugin(tmp_path, "deep", "[" * 16000)
    with pytest.raises(PluginError, match="nested too deeply") as e:
        load_plugins(tmp_path)
    assert "deep.tools.json" in str(e.value)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[{"name": "a", "name": "b", "description": "d", "parameters": {}}]', "duplicate key"),
        ("[NaN]", "NaN is not allowed"),
        ("[Infinity]", "Infinity is not allowed"),
    ],
)
def test_json_oddities_fail_startup(tmp_path, text, message):
    write_plugin(tmp_path, "odd", text)
    with pytest.raises(PluginError, match=message) as e:
        load_plugins(tmp_path)
    assert "odd.tools.json" in str(e.value)


@pytest.mark.parametrize(
    ("link", "target"),
    [
        ("alias.js", "x.tools.json"),
        ("envlink.js", ".env"),
        ("hidden.js", ".secret.js"),
        ("style.js", "real.css"),
        ("a.css", "real.js"),
        ("a.css", "x.tools.json"),
        ("a.css", ".env"),
        ("a.tools.json", "real.js"),
        ("nested.js", ".git/hook.js"),
    ],
)
def test_symlink_to_a_file_that_is_not_served_as_its_kind_is_rejected(tmp_path, link, target):
    write_plugin(tmp_path, "a")
    write_plugin(tmp_path, "real", css=True)
    (tmp_path / "x.tools.json").write_text("[]")
    (tmp_path / ".env").write_text("SECRET=1")
    (tmp_path / ".secret.js").write_text("secret")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "hook.js").write_text("secret")
    _symlink(tmp_path / link, tmp_path / target)
    with pytest.raises(PluginError, match="Loquent may serve") as e:
        load_plugins(tmp_path)
    assert link in str(e.value)


def test_symlinks_of_the_same_kind_are_fine(tmp_path):
    write_plugin(tmp_path, "real", [tool_entry("real_tool")], css=True)
    write_plugin(tmp_path, "a")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "b.mjs").write_text("export default () => {}")
    _symlink(tmp_path / "a.css", tmp_path / "real.css")
    _symlink(tmp_path / "b.js", tmp_path / "lib" / "b.mjs")
    _symlink(tmp_path / "a.tools.json", tmp_path / "real.tools.json")
    with pytest.raises(PluginError, match="collision: real_tool"):  # loaded twice, via the link
        load_plugins(tmp_path)
    (tmp_path / "a.tools.json").unlink()
    ps = load_plugins(tmp_path)
    assert ps.files == ["a.js", "b.js", "real.js"]
    assert ps.css == ["a.css", "real.css"]


@pytest.mark.parametrize(
    "name", ["loquent_order", "LOQUENT_order", "Loquent_Anything", "LOQUENT_CONFIRM"]
)
def test_loquent_prefix_is_reserved_in_any_case(tmp_path, name):
    write_plugin(tmp_path, "p", [tool_entry(name)])
    with pytest.raises(PluginError, match="reserved|collision") as e:
        load_plugins(tmp_path)
    assert "p.tools.json" in str(e.value)


def test_reserved_prefix_message(tmp_path):
    write_plugin(tmp_path, "p", [tool_entry("Loquent_Thing")])
    with pytest.raises(PluginError, match="reserved for Loquent"):
        load_plugins(tmp_path)


@pytest.mark.parametrize("name", ["LOQUENT_CONFIRM", "Loquent_Form"])
def test_collision_with_builtin_ignores_case(tmp_path, name):
    write_plugin(tmp_path, "p", [tool_entry(name)])
    with pytest.raises(PluginError, match=f"widget tool name collision: {name}"):
        load_plugins(tmp_path)


def test_collision_between_plugins_ignores_case(tmp_path):
    write_plugin(tmp_path, "a", [tool_entry("order_card")])
    write_plugin(tmp_path, "b", [tool_entry("Order_Card")])
    with pytest.raises(PluginError, match="widget tool name collision: Order_Card") as e:
        load_plugins(tmp_path)
    assert "b.tools.json" in str(e.value)


def test_builtins_keep_their_names():
    assert [t.name for t in REGISTRY.tools()] == BUILTINS


def test_strict_schema_accepts_what_the_form_renders(tmp_path):
    schema = {
        "type": "object",
        "title": "Order",
        "description": "Approve the order.",
        "properties": {
            "approved": {"type": "boolean", "title": "Approve?", "description": "Yes or no"},
            "qty": {"type": "integer"},
            "price": {"type": "number"},
            "size": {"enum": ["s", "m"], "title": "Size"},
            "colour": {"type": "string", "enum": ["red", "blue"]},
            "Note-2": {"type": "string"},
        },
        "required": ["approved", "size"],
    }
    write_plugin(tmp_path, "p", [tool_entry("ok", schema=schema)])
    reg = load_plugins(tmp_path).registry
    reg.validate("ok", {}, {"values": {"approved": True, "size": "m", "colour": "red"}})
    with pytest.raises(InvalidAnswer):
        reg.validate("ok", {}, {"values": {"approved": True, "size": "m", "colour": "green"}})


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        (["x"], "'schema' must be an object"),
        ({"properties": {"a": STR}}, "'type' must be \"object\""),
        ({"type": "array", "properties": {"a": STR}}, "'type' must be \"object\""),
        (obj({"a": STR}, **{"$ref": "#/x"}), r"unsupported key\(s\) \['\$ref'\]"),
        (obj({"a": STR}, additionalProperties=True), "unsupported key"),
        (obj({"a": STR}, title=3), "'title' must be a string"),
        (obj({"a": {"type": "string", "pattern": "^a"}}), "field 'a': unsupported key"),
        (obj({"a": {"type": "string", "$ref": "#"}}), "field 'a': unsupported key"),
        (obj({"a": {"type": "string", "default": "x"}}), "field 'a': unsupported key"),
        (obj({"a": {"type": "number", "minimum": 0}}), "field 'a': unsupported key"),
        (obj({"a": {"type": "number", "maximum": 9}}), "field 'a': unsupported key"),
        (obj({"a": {"type": "string", "minLength": 1}}), "field 'a': unsupported key"),
        (obj({"a": {"type": "string", "maxLength": 9}}), "field 'a': unsupported key"),
        (obj({"a": {"type": "string", "format": "email"}}), "field 'a': unsupported key"),
        (obj({"a": {"type": "object", "properties": {}}}), "field 'a': unsupported key"),
        (obj({"a": {"type": "object"}}), "field 'a': 'type' must be"),
        (obj({"a": {"type": "array"}}), "field 'a': 'type' must be"),
        (obj({"a": {"type": ["string", "null"]}}), "field 'a': 'type' must be"),
        (obj({"a": {}}), "field 'a': 'type' must be"),
        (obj({"a": "string"}), "field 'a': must be an object"),
        (obj({"a": {"type": "string", "title": 1}}), "field 'a': 'title' must be"),
        (obj({"a": {"type": "string", "description": None}}), "field 'a': 'description'"),
        (obj({"a": {"enum": []}}), "field 'a': 'enum'"),
        (obj({"a": {"enum": [1, 2]}}), "field 'a': 'enum'"),
        (obj({"a": {"enum": ["x", "x"]}}), "field 'a': 'enum'"),
        (obj({"a": {"enum": "x"}}), "field 'a': 'enum'"),
        (obj({"a": {"type": "number", "enum": ["1"]}}), "field 'a': an 'enum' field"),
        (obj({"": STR}), "field '': names are"),
        (obj({"has space": STR}), "field 'has space': names are"),
        (obj({"1st": STR}), "field '1st': names are"),
        (obj({"x" * 65: STR}), "names are"),
        (obj({f"f{i}": STR for i in range(65)}), "65 fields; at most 64"),
        (obj({"a": STR}, required="a"), "'required' must be a list"),
        (obj({"a": STR}, required=["a", "a"]), "repeats"),
        (obj({"a": STR}, required=["b"]), "requires fields"),
    ],
)
def test_strict_schema_rejects_the_rest_naming_file_and_field(tmp_path, schema, message):
    write_plugin(tmp_path, "strict", [tool_entry("t", schema=schema)])
    with pytest.raises(PluginError, match=message) as e:
        load_plugins(tmp_path)
    assert "strict.tools.json" in str(e.value)
    assert "tool 't'" in str(e.value)


def test_sixty_four_fields_is_the_limit(tmp_path):
    schema = obj({f"f{i}": STR for i in range(64)})
    write_plugin(tmp_path, "p", [tool_entry("t", schema=schema)])
    assert load_plugins(tmp_path).registry.is_widget("t")
