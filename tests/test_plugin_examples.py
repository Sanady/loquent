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
    for name in ("vite.config.js", "lq-react-shim.js", "README.md"):
        assert (JSX / name).is_file(), name


def test_jsx_shim_exports_what_the_config_aliases():
    config = (JSX / "vite.config.js").read_text(encoding="utf-8")
    shim = (JSX / "lq-react-shim.js").read_text(encoding="utf-8")
    block = re.search(r"alias:\s*\{(.*?)\}", config, flags=re.DOTALL)
    assert block, "vite.config.js has no resolve.alias object"
    aliases = dict(re.findall(r'"([\w/-]+)":\s*(\w+)', block.group(1)))
    assert {"react", "react-dom", "react/jsx-runtime"} <= set(aliases), aliases
    assert set(aliases.values()) == {"SHIM"}, aliases
    assert re.search(r'const SHIM = .*"\./lq-react-shim\.js"', config)
    # The shim reads the app's own React from window.lq and exports what JSX needs.
    assert "window.lq" in shim
    exported = set(re.findall(r"export (?:const|function) (\w+)", shim))
    # `export const { a, b } = React;` and `export { a as b };`
    exported |= {
        n.strip().split(" as ")[-1]
        for names in re.findall(r"export (?:const )?\{([^}]*)\}", shim)
        for n in names.split(",")
        if n.strip()
    }
    assert {"jsx", "jsxs", "Fragment", "createElement", "useState", "createPortal"} <= exported
    assert "export default" in shim
