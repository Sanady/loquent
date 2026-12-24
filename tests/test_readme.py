"""The README's commands, settings, snippets, sections and badges, checked against the code."""

import ast
import importlib
import json
import os
import re
import sys
from pathlib import Path

import pytest

from loquent import App, runner
from loquent.cli import main
from loquent.mcp.config import MCPServer, OAuthUser, load_mcp_config, validate_mcp
from loquent.settings import Settings
from loquent.store.sqlite import SqliteStore

sys.path.insert(0, str(Path(__file__).parent / "server"))
from srv import new_client, run_message, sse_events, started

README = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
# `--lq-*` and `--lqi-*` are CSS variables, not flags.
FLAG = re.compile(r"(?<![\w-])--(?!lqi?-)[a-z][a-z-]*")
# Flags of other tools' command lines that the README shows. Each belongs to the named tool.
FOREIGN_FLAGS = {
    "--enable-auto-tool-choice",  # vllm serve
    "--tool-call-parser",  # vllm serve
    "--api-key",  # vllm serve
    "--prefix",  # npm --prefix frontend
    "--run",  # npm test -- --run (vitest)
    # CSS variables of Chainlit's public/theme.json, in the "Moving a Chainlit theme" table.
    "--primary",
    "--background",
    "--foreground",
    "--muted-foreground",
    "--muted",
    "--card",
    "--radius",
    "--font-sans",
}
RAW_ASSETS = "https://raw.githubusercontent.com/Sanady/loquent/main/docs/assets/"
RAW_SCREENSHOT = RAW_ASSETS + "loquent-chat.png"
ASSETS = Path(__file__).resolve().parent.parent / "docs" / "assets"
THEMES = ["graphite", "graphite-dark", "editorial", "midnight"]


def _help(capsys, *argv: str) -> str:
    assert main([*argv, "--help"]) == 0
    return capsys.readouterr().out


def _mcp_guide() -> str:
    return README[README.index("\n## MCP servers\n") : README.index("\n## Mounting in FastAPI\n")]


def _mcp_blocks(language: str) -> list[str]:
    return re.findall(rf"^```{language}\n(.*?)^```", _mcp_guide(), re.DOTALL | re.MULTILINE)


def _python_blocks() -> list[str]:
    return re.findall(r"^```python\n(.*?)^```", README, flags=re.DOTALL | re.MULTILINE)


def test_every_documented_cli_flag_exists(capsys):
    helps = {
        "loquent serve": _help(capsys, "serve"),
        "loquent user add": _help(capsys, "user", "add"),
        "loquent mcp check": _help(capsys, "mcp", "check"),
    }
    checked = 0
    for line in README.splitlines():
        mentions = sorted(
            (m.start(), command) for command in helps for m in re.finditer(command, line)
        )
        if not mentions:
            continue
        for flag in FLAG.finditer(line):
            # A flag belongs to the closest command mentioned before it on the line; a flag
            # before every mention must belong to one of the commands on the line.
            before = [command for pos, command in mentions if pos < flag.start()]
            owners = before[-1:] or [command for _, command in mentions]
            assert any(
                re.search(rf"(?<![\w-]){flag.group()}(?![\w-])", helps[c]) for c in owners
            ), f"{flag.group()} (README line {line!r}) is not a flag of {owners}"
            checked += 1
    assert checked >= 5

    # Every flag anywhere in the README is a Loquent flag or a known flag of another tool.
    ours = "\n".join(helps.values())
    for flag in set(FLAG.findall(README)):
        assert flag in FOREIGN_FLAGS or re.search(rf"(?<![\w-]){flag}(?![\w-])", ours), (
            f"{flag} is neither a loquent flag nor in FOREIGN_FLAGS"
        )

    # The settings table's "CLI flag" column names `loquent serve` flags too.
    rows = [line for line in README.splitlines() if re.match(r"\| `\w+` \| `LOQUENT_", line)]
    assert rows
    for row in rows:
        cli_column = row.split("|")[3]
        for flag in FLAG.findall(cli_column):
            assert re.search(rf"(?<![\w-]){flag}(?![\w-])", helps["loquent serve"]), row


def test_every_documented_env_var_is_a_setting():
    known = {f"LOQUENT_{name.upper()}" for name in Settings.model_fields}
    known |= {"LOQUENT_SKIP_UI_BUILD", "LOQUENT_TEST_MONGO_URL"}
    documented = set(re.findall(r"LOQUENT_[A-Z0-9_]+", README))
    assert documented
    assert documented <= known, f"not settings: {sorted(documented - known)}"


def test_python_snippets_compile():
    blocks = _python_blocks()
    assert len(blocks) >= 5
    for src in blocks:
        compile(src, "README", "exec")


def test_python_imports_resolve():
    # Ruling P1: only imports of loquent itself are executed; illustrative imports of the
    # reader's own modules (my_project.agent, ...) are skipped.
    def ours(module: str) -> bool:
        return module == "loquent" or module.startswith("loquent.")

    ran = 0
    for src in _python_blocks():
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.ImportFrom) and ours(node.module or ""):
                module = importlib.import_module(node.module)
                for alias in node.names:  # `from m import x`: an attribute or a submodule
                    if not hasattr(module, alias.name):
                        importlib.import_module(f"{node.module}.{alias.name}")
                ran += 1
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if ours(alias.name):
                        importlib.import_module(alias.name)
                        ran += 1
    assert ran >= 5


@pytest.mark.parametrize(
    "heading",
    [
        "## Quickstart",
        "## Coming from Chainlit?",
        "## Use with OpenAI, Ollama, vLLM and AG-UI agents",
        "## Loquent vs Chainlit, Gradio and Open WebUI",
        "## MCP servers",
        "## FAQ",
        "## Themes",
        "## Let users personalise",
        "## Plugins",
        "## Styling contract",
    ],
)
def test_required_sections_present(heading):
    assert re.search(rf"^{re.escape(heading)}", README, flags=re.MULTILINE), heading


def test_badges_and_screenshot():
    assert "actions/workflows/ci.yml/badge.svg" in README
    assert "img.shields.io/pypi/v/loquent" in README
    assert "img.shields.io/pypi/pyversions/loquent" in README
    assert "img.shields.io/github/license/Sanady/loquent" in README
    assert re.search(rf"!\[[^\]]{{20,}}\]\({re.escape(RAW_SCREENSHOT)}\)", README)
    shot = Path(__file__).resolve().parent.parent / "docs" / "assets" / "loquent-chat.png"
    assert shot.is_file()
    assert shot.stat().st_size < 400 * 1024


def test_links_are_absolute_or_anchors():
    # PyPI renders the README too, and it resolves no relative links or images.
    prose = re.sub(r"^```.*?^```", "", README, flags=re.DOTALL | re.MULTILINE)
    targets = re.findall(r"\]\(([^)\s]*)", prose)
    assert len(targets) >= 10
    bad = [t for t in targets if not t.startswith(("http://", "https://", "#"))]
    assert not bad, f"relative link targets: {bad}"


def test_in_page_anchors_resolve():
    def slug(heading: str) -> str:  # GitHub's heading anchors
        return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")

    prose = re.sub(r"^```.*?^```", "", README, flags=re.DOTALL | re.MULTILINE)
    anchors = {slug(h) for h in re.findall(r"^#{1,6} (.+)$", prose, flags=re.MULTILINE)}
    for target in re.findall(r"\]\(#([^)\s]*)", prose):
        assert target in anchors, f"#{target} matches no heading"


def test_settings_table_documents_every_setting():
    rows = set(re.findall(r"^\| `(\w+)` \| `LOQUENT_", README, flags=re.MULTILINE))
    assert rows == set(Settings.model_fields)
    # The theming, appearance and plugin settings and flag, each also explained in its guide.
    for name in (
        "plugins_dir",
        "allow_user_css",
        "allow_user_prefs",
        "lock_tokens",
        "max_user_css_kb",
    ):
        assert len(re.findall(rf"`{name}`", README)) >= 2, name
    assert "loquent serve agent.py:agent --plugins-dir ./plugins" in README


def test_theme_screenshot_grid():
    for theme in THEMES:
        url = f"{RAW_ASSETS}theme-{theme}.png"
        assert re.search(rf"!\[[^\]]{{20,}}\]\({re.escape(url)}\)", README), theme
        shot = ASSETS / f"theme-{theme}.png"
        assert shot.is_file(), shot
        assert shot.stat().st_size < 80 * 1024, shot
    assert sum((ASSETS / f"theme-{t}.png").stat().st_size for t in THEMES) < 260 * 1024


def test_plugin_guide_states_the_rules():
    section = README[README.index("## Plugins") : README.index("## Styling contract")]
    plugins = " ".join(section.split())
    for text in ("Never put secrets in plugins", "16 KB", "`loquent_`", "ignoring case"):
        assert text in plugins, text
    assert "ui.ask(PluginWidget(" in plugins


# --- the MCP guide ---------------------------------------------------------------------


@pytest.fixture
def bookshop(tmp_path, monkeypatch) -> Path:
    """The guide's first example, as the reader would have it: bookshop.py and mcp.json."""
    (tmp_path / "bookshop.py").write_text(_mcp_blocks("python")[0], encoding="utf-8")
    (tmp_path / "mcp.json").write_text(_mcp_blocks("json")[0], encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    return tmp_path / "mcp.json"


def test_every_mcp_config_example_is_valid(tmp_path):
    blocks = _mcp_blocks("json")
    assert len(blocks) >= 4
    path = tmp_path / "mcp.json"
    settings = Settings(public_url="https://chat.example.com", secret_key="k" * 40)
    for block in blocks:
        variables = {name: f"value of {name}" for name in re.findall(r"\$\{(\w+)\}", block)}
        path.write_text(block, encoding="utf-8")
        servers = load_mcp_config(path, variables)
        assert servers
        validate_mcp(servers, settings, auth_kind="password", insecure_no_auth=False)
    kinds = {json.dumps(s["auth"].get("for", s["auth"]["type"])) for b in blocks
             for s in json.loads(b)["mcpServers"].values() if "auth" in s}  # fmt: skip
    assert kinds == {'"headers"', '"app"', '"user"'}


def test_the_first_mcp_example_and_its_check(bookshop, capsys):
    assert main(["mcp", "check", "--mcp", "mcp.json"]) == 0
    out = capsys.readouterr().out
    shown = re.search(r"^```text\n(.*?)^```", _mcp_guide(), re.DOTALL | re.MULTILINE)
    assert shown is not None and out == shown.group(1)


async def test_the_ctx_mcp_example_runs(bookshop, monkeypatch):
    monkeypatch.setattr(runner, "CANCEL_POLL_S", 0.01)
    source = next(b for b in _mcp_blocks("python") if "ctx.mcp" in b)
    scope: dict = {}
    exec(compile(source, "README", "exec"), scope)  # noqa: S102  (our own README)
    app = App(scope["agent"], mcp_config=bookshop, store=SqliteStore(":memory:"))
    async with app.lifespan(), new_client(app) as c:
        c.headers["X-Loquent-CSRF"] = ""

        def said(events):
            return "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")

        for approved, reply in ((True, "Ordered"), (False, "Okay, I won't order it.")):
            events = sse_events(await run_message(c, "dune"))
            (card,) = events[-1]["outcome"]["pendingToolCallIds"]
            assert said(events) == "dune"
            answer = {"type": "tool_result", "tool_call_id": card, "answer": {"approved": approved}}
            body = {"thread_id": started(events)["threadId"], "input": answer}
            events = sse_events(await c.post("/api/runs", json=body))
            assert reply in said(events), events


async def test_the_python_setup_example_runs(monkeypatch):
    monkeypatch.setenv("SEARCH_TOKEN", "a-token")
    source = next(b for b in _mcp_blocks("python") if "tool_limiter=" in b)
    scope: dict = {"agent": lambda messages: "hi"}
    exec(compile(source, "README", "exec"), scope)  # noqa: S102  (our own README)
    assert [s.name for s in scope["app"].mcp_servers] == ["search"]
    allowed = [await scope["fifty_a_day"](None, "search", "web_search") for _ in range(51)]
    assert allowed == [True] * 50 + [False]


def test_what_the_guide_says_about_masking():
    import base64

    from loquent.mcp.redact import MIN_LINE_LEN, MIN_SECRET_LEN, Redactor

    guide = _mcp_guide()
    text = " ".join(guide[guide.index("### What is masked") :].split("\n### ")[0].split())
    assert f"each line of {MIN_LINE_LEN} characters or more is also masked by itself" in text
    assert f"values shorter than {MIN_SECRET_LEN} characters" in text
    config = "apiVersion: v1\nkind: X\ntoken: a&b-hunter2"
    masker = Redactor([config], logs=False)
    assert "every `apiVersion: v1` becomes `***`" in text
    assert masker.redact("apiVersion: v1") == "***"
    for shown in ("kind: X", base64.b64encode(config.encode()).decode(), "a&amp;b-hunter2"):
        assert masker.redact(shown) == shown
    assert "only when the next line arrives" in text and "or when the server exits" in text
    stream = masker.stream()
    assert stream.feed("apiVersion: v1\n") == "" and stream.feed("other\n") == "***\nother\n"
    assert stream.feed("apiVersion: v1\n") == "" and stream.flush() == "***\n"


def test_the_mcp_guide_names_real_things():
    guide = _mcp_guide()
    keys = set(re.findall(r"^\| `(\w+)` \|", guide, re.MULTILINE))
    assert keys == set(MCPServer.model_fields) - {"name"} | {"type"}  # which is only checked
    for name in ("issuer", "client_secret"):
        assert name in OAuthUser.model_fields and f"`auth.{name}`" in guide
    from loquent.store import Store

    for method in set(re.findall(r"`(\w*mcp_secret\w*)`", README)) | {"finish_run"}:
        assert hasattr(Store, method), method
        assert f"`{method}`" in README
