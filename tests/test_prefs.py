"""User appearance prefs: schema, validation codes, user CSS scanning and GET filtering."""

import json
from pathlib import Path

import pytest

from loquent.prefs import (
    RULES_VERSION,
    Prefs,
    at_keywords,
    filter_prefs,
    forbidden_css,
    is_css_color,
    prefs_for_get,
    scan_variants,
    to_stored,
    validate_prefs,
)
from loquent.settings import Settings

# Shared with frontend/src/state/appearance.test.ts, so both sides refuse the same CSS.
CASES = (
    Path(__file__).resolve().parent.parent / "frontend" / "src" / "state" / "user-css-cases.json"
)


def code_of(raw: dict, settings: Settings | None = None) -> str:
    with pytest.raises(ValueError) as info:
        validate_prefs(raw, settings or Settings())
    return str(info.value)


def test_validate_accepts_a_full_valid_set():
    p = validate_prefs(
        {
            "theme": "midnight",
            "accent": "#e11d48",
            "text": "l",
            "density": "compact",
            "css": "body { letter-spacing: .01em }",
        },
        Settings(),
    )
    assert isinstance(p, Prefs)
    assert p.model_dump(exclude_none=True) == {
        "theme": "midnight",
        "accent": "#e11d48",
        "text": "l",
        "density": "compact",
        "css": "body { letter-spacing: .01em }",
    }


def test_validate_rejects_style_close_tag():
    assert code_of({"css": "a{color:red}</style><script>alert(1)</script>"}) == "css_forbidden"
    assert code_of({"css": "a{content:'</STYLE'}"}) == "css_forbidden"


def test_validate_rejects_oversized_css():
    limit = 64 * 1024
    assert code_of({"css": "a" * (limit + 1)}) == "css_too_large"
    assert validate_prefs({"css": "a" * limit}, Settings()).css == "a" * limit


def test_css_limit_counts_utf8_bytes():
    # 3-byte characters: under the limit in characters, over it in bytes.
    css = "/*" + "\u20ac" * 22000 + "*/"
    assert len(css) < 64 * 1024 < len(css.encode("utf-8"))
    assert code_of({"css": css}) == "css_too_large"
    assert code_of({"css": "a" * 1025}, Settings(max_user_css_kb=1)) == "css_too_large"


def test_validate_rejects_disallowed_theme():
    settings = Settings(themes=["graphite", "midnight"])
    assert code_of({"theme": "editorial"}, settings) == "theme_not_allowed"
    assert code_of({"theme": "neon"}, settings) == "theme_not_allowed"
    assert code_of({"theme": 3}, settings) == "invalid"
    assert code_of({"theme": ["midnight"]}, settings) == "invalid"
    assert validate_prefs({"theme": "midnight"}, settings).theme == "midnight"
    assert validate_prefs({"theme": "system"}, settings).theme == "system"


def test_validate_rejects_user_css_when_disabled():
    settings = Settings(allow_user_css=False)
    assert code_of({"css": "a{color:red}"}, settings) == "css_forbidden"
    # Empty css is "no css", which is fine either way.
    assert validate_prefs({"css": "", "text": "s"}, settings).css is None


def test_validate_rejects_everything_when_prefs_disabled():
    settings = Settings(allow_user_prefs=False)
    assert code_of({"text": "s"}, settings) == "prefs_disabled"
    # Clearing (Reset) still works.
    assert validate_prefs({}, settings).model_dump(exclude_none=True) == {}


def test_validate_rejects_unknown_keys_and_bad_enums():
    assert code_of({"colour": "red"}) == "invalid"
    assert code_of({"text": "xl"}) == "invalid"
    assert code_of({"density": "cozy"}) == "invalid"
    assert code_of({"css": 5}) == "invalid"
    assert code_of([]) == "invalid"  # type: ignore[arg-type]


def test_validate_accent_rejected_when_locked():
    assert code_of({"accent": "#e11d48"}, Settings(lock_tokens=["accent"])) == "accent_locked"
    # Locking a derived token alone leaves the accent pref open.
    assert validate_prefs({"accent": "red"}, Settings(lock_tokens=["accent-text"])).accent == "red"


@pytest.mark.parametrize(
    "color",
    [
        "#fff",
        "#E11D48",
        "#e11d4880",
        "rgb(225, 29, 72)",
        "rgb(225 29 72)",
        "rgba(225, 29, 72, 0.5)",
        "rgb(225 29 72 / 50%)",
        "rgb(88% 11% 28%)",
        "hsl(347, 77%, 50%)",
        "hsl(347deg 77% 50% / .5)",
        "HSLA(347, 77%, 50%, 1)",
        "rebeccapurple",
        "Crimson",
        "  #e11d48  ",
    ],
)
def test_accent_allowlist_accepts(color):
    assert is_css_color(color)
    assert validate_prefs({"accent": color}, Settings()).accent == color.strip()


@pytest.mark.parametrize(
    "color",
    [
        "#ffff",  # #rgba is not in the allowlist
        "#12345",
        "#gggggg",
        "red;}</style>",
        "red; --lq-bg: black",
        "red !important",
        "var(--lq-text)",
        "color-mix(in srgb, red 50%, blue)",
        "rgb(1, 2)",
        "rgb(1, 2, 3, 4, 5)",
        "rgb(calc(1), 2, 3)",
        "rgb(1,2,3",
        "url(x)",
        "expression(alert(1))",
        "transparent",
        "currentcolor",
        "notacolor",
        "r\\65 d",
        "",
        "x" * 200,
    ],
)
def test_accent_allowlist_rejects(color):
    assert not is_css_color(color)
    if color.strip():
        assert code_of({"accent": color}) == "accent_invalid"


# ---------- Q22: @import / @layer in user CSS ----------


def _cases() -> dict:
    return json.loads(CASES.read_text(encoding="utf-8"))


@pytest.mark.parametrize("css", _cases()["forbidden"])
def test_forbidden_at_rules_are_rejected(css):
    assert forbidden_css(css)
    assert code_of({"css": css}) == "css_forbidden"


@pytest.mark.parametrize("css", _cases()["allowed"])
def test_harmless_css_is_allowed(css):
    assert not forbidden_css(css)
    assert validate_prefs({"css": css}, Settings()).css == (css or None)


def test_escaped_import_is_rejected():
    assert code_of({"css": "@\\69mport url(x.css);"}) == "css_forbidden"
    assert code_of({"css": "@\\4c AYER lq.lock { :root { --lq-accent: red !important } }"}) == (
        "css_forbidden"
    )


def test_commented_out_import_is_allowed():
    """Comments are stripped first, so a commented-out @import is not an at-rule."""
    css = "/* @import url(x.css); */ a { color: red }"
    assert validate_prefs({"css": css}, Settings()).css == css


def test_comment_opener_inside_a_string_or_url_does_not_hide_an_at_rule():
    # A naive comment stripper would remove from the first /* to the last */ and miss @layer.
    assert forbidden_css('a{content:"/*"} @layer lq.lock {} b{content:"*/"}')
    assert forbidden_css("a{b:url(/*)} @layer lq.lock {} c{d:url(*/)}")
    assert forbidden_css("a{b:\\75 rl(/*)} @layer lq.lock {} c{d:url(*/)}")


# ---------- GET filtering ----------


def test_filter_drops_what_current_settings_disallow():
    stored = {"theme": "editorial", "accent": "#e11d48", "text": "l", "css": "a{}"}
    assert filter_prefs(stored, Settings()) == stored
    assert filter_prefs(stored, Settings(themes=["graphite"])) == {
        "accent": "#e11d48",
        "text": "l",
        "css": "a{}",
    }
    assert "css" not in filter_prefs(stored, Settings(allow_user_css=False))
    assert "accent" not in filter_prefs(stored, Settings(lock_tokens=["accent"]))
    assert filter_prefs(stored, Settings(allow_user_prefs=False)) == {}
    # Junk from an older or tampered row is dropped key by key.
    assert filter_prefs({"theme": "neon", "text": "s", "junk": 1}, Settings()) == {"text": "s"}
    assert filter_prefs({"css": "@import 'x';"}, Settings()) == {}


def test_theme_name_is_system_plus_the_theme_ids():
    from typing import get_args

    from loquent.settings import THEME_IDS, ThemeName

    assert get_args(ThemeName) == ("system", *THEME_IDS)


def test_cdo_before_url_still_reads_as_a_url_token():
    assert forbidden_css("<!--url(/*)} @layer lq.lock {} a{b:url(*/)}")


def test_lone_surrogates_are_invalid():
    assert code_of({"css": "a{}\ud800"}) == "invalid"


def test_property_at_rule_is_rejected():
    """@property can make a locked token's value invalid, so it falls back (Q27)."""
    css = "@property --lq-accent { syntax: 'red'; inherits: true; initial-value: red }"
    assert code_of({"css": css}) == "css_forbidden"


@pytest.mark.parametrize(
    ("css", "variant"),
    [
        ("a{b:u+1url(/*)} @layer lq.lock{} c{d:url(*/)}", {"unicode_range": True}),
        ("a{b:x\u00a0url(/*)} @layer lq.lock{} c{d:url(*/)}", {"narrow": True}),
    ],
)
def test_each_tokenizer_variant_is_needed(css, variant):
    """Q26: the plain CSS Syntax 3 scan misses these; one variant sees the @layer."""
    assert at_keywords(css) == []
    assert at_keywords(css, **variant) == ["layer"]
    assert forbidden_css(css)


def test_nul_is_rejected_but_an_escaped_zero_is_not():
    assert forbidden_css("a{}\x00")
    assert not forbidden_css("@\\0import url(x.css);")


def test_max_user_css_kb_is_capped():
    from pydantic import ValidationError

    assert Settings(max_user_css_kb=512).max_user_css_kb == 512
    with pytest.raises(ValidationError):
        Settings(max_user_css_kb=513)


# ---------- Q28: fewer scans ----------


def test_no_at_sign_skips_the_scan(monkeypatch):
    from loquent import prefs as prefs_mod

    monkeypatch.setattr(prefs_mod, "at_keywords", lambda *a, **k: ["layer"])
    assert not forbidden_css("a { color: red } \\40 layer x; \\0040import")
    assert forbidden_css("@x")  # with an "@" the (patched) scan runs
    # The cheap checks run regardless.
    assert forbidden_css("a{}</style")
    assert forbidden_css("a{}\x00")


@pytest.mark.parametrize(
    ("css", "expected"),
    [
        ("@media x {}", [(False, False)]),
        ("@media x {} u+1", [(False, False), (True, False)]),
        ("@media x {} U+1", [(False, False), (True, False)]),
        ("@media \u00e9 {}", [(False, False), (False, True)]),
        ("@x \u00e9 u+1", [(False, False), (True, False), (False, True), (True, True)]),
    ],
)
def test_scan_variants_collapse_when_identical(css, expected):
    assert scan_variants(css) == expected


def test_escaped_at_signs_are_not_at_keywords():
    """Why the early return is sound: an escaped "@" never starts an at-keyword."""
    for css in ["\\40 layer x;", "\\@layer x;", "a\\40import"]:
        assert "import" not in at_keywords(css) and "layer" not in at_keywords(css)


def test_prefs_for_get_and_to_stored():
    s = Settings()
    assert to_stored(Prefs(text="l")) == {"text": "l"}
    assert to_stored(Prefs(css="a{}")) == {"css": "a{}", "rules_version": RULES_VERSION}
    row = {"css": "a{}", "rules_version": RULES_VERSION}
    assert prefs_for_get(row, s) == {"css": "a{}"}
    assert prefs_for_get({"css": "a{}"}, s) == {"css": "a{}"}
    assert prefs_for_get({"css": "@import 'x';", "text": "s"}, s) == {"text": "s"}
    assert prefs_for_get({"text": "s"}, s) == {"text": "s"}


@pytest.mark.parametrize("case", _cases()["variants"], ids=lambda c: c["css"])
def test_scan_variants_match_the_shared_cases(case):
    assert scan_variants(case["css"]) == [tuple(v) for v in case["variants"]]


# ---------- Q30: RULES_VERSION guard ----------

# The CSS rules fingerprint for each RULES_VERSION. When this test fails you changed what user
# CSS is refused: bump RULES_VERSION in src/loquent/prefs.py (so stored CSS is checked again
# under the new rules) and pin the new fingerprint here under the new version.
RULES_FINGERPRINTS = {2: "41d3ae747890638a5dccf9c9f9959d8b353183fccebac3aaeb57b3967d5f6010"}


def _rules_fingerprint() -> str:
    import hashlib

    from loquent.prefs import FORBIDDEN_AT_RULES, SCAN_VARIANTS

    material = {
        "forbidden_at_rules": sorted(FORBIDDEN_AT_RULES),
        "scan_variants": [list(v) for v in SCAN_VARIANTS],
        "forbidden_cases": _cases()["forbidden"],
    }
    blob = json.dumps(material, sort_keys=True, ensure_ascii=True).encode()
    return hashlib.sha256(blob).hexdigest()


def test_rules_version_is_bumped_when_the_rules_change():
    fp = _rules_fingerprint()
    assert RULES_FINGERPRINTS.get(RULES_VERSION) == fp, (
        "The user-CSS rules changed (FORBIDDEN_AT_RULES, SCAN_VARIANTS or the forbidden cases "
        "in frontend/src/state/user-css-cases.json). Bump RULES_VERSION in "
        f"src/loquent/prefs.py and pin RULES_FINGERPRINTS[<new version>] = {fp!r} here."
    )
