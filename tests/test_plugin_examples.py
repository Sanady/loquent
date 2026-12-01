"""The example plugins in examples/plugins: their e2e copies, the JSX kit and the sidecar."""

import re
from pathlib import Path

from loquent.plugins import load_plugins

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples" / "plugins"
FIXTURES = ROOT / "frontend" / "e2e" / "fixtures" / "plugins"
JSX = EXAMPLES / "jsx"


def _files(root: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(root.iterdir()) if p.is_file()}


def test_e2e_fixture_plugins_are_byte_equal_copies_of_the_examples():
    examples, fixtures = _files(EXAMPLES), _files(FIXTURES)
    assert examples, "examples/plugins has no files"
    assert sorted(fixtures) == sorted(examples), (
        "frontend/e2e/fixtures/plugins must hold exactly the files of examples/plugins "
        "(copies, not symlinks): cp examples/plugins/*.* frontend/e2e/fixtures/plugins/"
    )
    for name, data in examples.items():
        assert fixtures[name] == data, f"{name} differs: copy examples/plugins/{name} again"
    assert not any(p.is_symlink() for p in FIXTURES.iterdir())


def test_examples_load_as_a_plugins_dir():
    plugins = load_plugins(EXAMPLES)
    assert plugins.files == ["header-badge.js", "order-card.js"]
    assert plugins.css == ["header-badge.css"]
    assert plugins.registry.is_widget("order_card")


def test_order_card_answers_match_its_schema():
    plugins = load_plugins(EXAMPLES)
    plugins.registry.validate("order_card", {}, {"values": {"decision": "approve"}})
    plugins.registry.validate("order_card", {}, {"values": {"decision": "reject"}})
    source = (EXAMPLES / "order-card.js").read_text(encoding="utf-8")
    # The values the card sends are the schema's enum.
    assert '"approve"' in source and '"reject"' in source
    assert "lq-answer" in source and 'part="card"' in source


def test_jsx_kit_files_exist():
    for name in (
        "package.json",
        "vite.config.js",
        "lq-react-shim.js",
        "lq-react-dom-shim.js",
        "README.md",
    ):
        assert (JSX / name).is_file(), name


def test_jsx_kit_aliases_are_exact_and_point_at_the_shims():
    # The shims' exports are checked against the real React in frontend/src/plugins/jsxkit.test.ts.
    config = (JSX / "vite.config.js").read_text(encoding="utf-8")
    aliases = {
        find.replace("\\/", "/"): target
        for find, target in re.findall(r"find: /\^(.+?)\$/, replacement: (\w+)", config)
    }
    assert aliases == {
        "react": "REACT",
        "react/jsx-runtime": "REACT",
        "react/jsx-dev-runtime": "REACT",
        "react-dom": "REACT_DOM",
        "react-dom/client": "REACT_DOM",
    }
    assert re.search(r'const REACT = .*"\./lq-react-shim\.js"', config)
    assert re.search(r'const REACT_DOM = .*"\./lq-react-dom-shim\.js"', config)
    for shim in ("lq-react-shim.js", "lq-react-dom-shim.js"):
        source = (JSX / shim).read_text(encoding="utf-8")
        assert "window?.lq" in source and "export default" in source, shim


def test_jsx_kit_is_a_private_package_with_a_build_script():
    import json

    pkg = json.loads((JSX / "package.json").read_text(encoding="utf-8"))
    assert pkg["private"] is True and pkg["type"] == "module"
    assert pkg["scripts"]["build"] == "vite build"
    assert pkg["devDependencies"]["vite"].startswith("^8")
    assert set(pkg.get("dependencies", {})) == set(), "React comes from lq, never a dependency"
    readme = (JSX / "README.md").read_text(encoding="utf-8")
    assert "npm install" in readme and "npm run build" in readme
