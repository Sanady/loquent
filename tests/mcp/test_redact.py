"""``Redactor``: secrets are masked however they are written, whole or in pieces."""

import json
import logging
import random
import sys
import time
from urllib.parse import quote, quote_plus

import pytest

from loquent.mcp import redact
from loquent.mcp.redact import Redactor
from loquent.mcp.results import to_outcome

NASTY = "hunter2'very\"secret\\x"
ACCENT = "pässwörd-hunter2-✓"
PEM = "-----BEGIN KEY-----\nhunter2/abc+def==\n\nshort\nhunter2-second-line\n-----END KEY-----"
SPACED = "hunter2 & more/of+it=%41"


def masker(*secrets):
    return Redactor(secrets, logs=False, shapes=False)


WRITTEN = {
    "raw": lambda s: s,
    "json": json.dumps,
    "json, upper case hex": lambda s: "".join(
        f"\\u{ord(c):04X}" if ord(c) > 126 else json.dumps(c)[1:-1] for c in s
    ),
    "json, not ascii": lambda s: json.dumps(s, ensure_ascii=False),
    "json, escaped slash": lambda s: json.dumps(s).replace("/", "\\/"),
    "json in json": lambda s: json.dumps({"text": json.dumps({"a": s})}),
    "repr": repr,
    "repr, other quote": lambda s: repr(s + "'"),
    "repr, both quotes": lambda s: repr(s + "'\""),
    "ascii": ascii,
    "bytes": lambda s: repr(s.encode()),
    "repr of json": lambda s: repr(json.dumps({"a": s})),
    "url": lambda s: quote(s, safe=""),
    "url path": quote,
    "url, lower case hex": lambda s: "".join(
        quote(c, safe="").lower() if quote(c, safe="") != c else c for c in s
    ),
    "url form": quote_plus,
    "header": lambda s: s.encode().decode("latin-1"),
    "crlf": lambda s: s.replace("\n", "\r\n"),
}


@pytest.mark.parametrize("secret", [NASTY, ACCENT, PEM, SPACED])
@pytest.mark.parametrize("written", WRITTEN)
def test_a_secret_is_masked_however_it_is_written(secret, written):
    text = f"before {WRITTEN[written](secret)} after"
    out = masker(secret).redact(text)
    assert "hunter2" not in out and "***" in out
    assert out.startswith("before ") and out.endswith(" after")
    assert len(out) < 60, out  # as a whole, not in pieces


def test_the_lines_of_a_secret_are_masked_on_their_own():
    m = masker(PEM)
    assert m.redact("x hunter2/abc+def== y") == "x *** y"
    assert m.redact(json.dumps(["hunter2/abc+def=="]).replace("/", "\\/")) == '["***"]'
    assert m.redact("a short word") == "a short word"  # under 8 characters: too common


def test_forms_are_never_shorter_than_the_secret():
    """So a short literal is not masked because some longer secret can be written like it."""
    m = masker("a%41b", "x\\ny", "abc")
    assert m.redact("aAb x\ny abc xny") == "aAb x\ny abc xny"
    assert m.redact("a%41b x\\ny") == "*** ***"


def test_the_longest_match_goes_first():
    assert masker("hunter2", "hunter2-long").redact("hunter2-long hunter2") == "*** ***"


def test_an_escaped_secret_is_masked_in_a_tool_result():
    from mcp.types import CallToolResult, TextContent

    text = json.dumps({"x-key": NASTY, "x-name": ACCENT})
    result = CallToolResult(content=[TextContent(type="text", text=text)])
    out = to_outcome(result, max_bytes=10_000, redactor=masker(NASTY, ACCENT))
    assert out.text == '{"x-key": "***", "x-name": "***"}'


def test_a_secret_with_lone_surrogates_is_no_trouble():
    assert (
        masker("hunter2\udce4").redact("a hunter2\udce4 " + repr("hunter2\udce4")) == "a *** '***'"
    )


def test_rotating_values_are_masked_escaped_and_forgotten():
    m = Redactor(logs=False, shapes=False, keep=2)
    for v in ("tok/one+", "tok/two+", "tok/three+"):
        m.add_rotating(v)
    assert m.redact("tok%2Ftwo%2B tok\\/three+ tok/one+") == "*** *** tok/one+"
    m.add("tok/one+")
    assert m.redact("tok/one+") == "***"


# --- streams -------------------------------------------------------------------------------


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_stream_masks_a_secret_split_anywhere(newline):
    secret = "ab\nhunter2\n\nxyz"  # no line is long enough to be masked by itself
    whole = f"one{newline}key: {secret} end{newline}ab{newline}last ab".replace("\r\n", "\n")
    whole = whole.replace("\n", newline)
    rng = random.Random(1)
    for _ in range(300):
        cuts = sorted(rng.sample(range(len(whole)), 6))
        stream = masker(secret).stream()
        out = "".join(
            stream.feed(whole[a:b]) for a, b in zip([0, *cuts], [*cuts, None], strict=True)
        )
        out += stream.flush()
        assert out.replace("\r\n", "\n") == "one\nkey: *** end\nab\nlast ab", cuts


def test_a_stream_keeps_back_only_lines_that_may_begin_a_secret():
    stream = masker("ab\nhunter2").stream()
    assert stream.feed("ready\n") == "ready\n"
    assert stream.feed("x ab\n") == ""
    assert stream.feed("other\n") == "x ab\nother\n"
    assert stream.feed("x ab\nhunter2 y\nz") == "x *** y\n"
    assert stream.flush() == "z"


def test_a_stream_never_cuts_one_secret_for_the_start_of_another():
    stream = masker("ab\nhunter2\ncd\nxy", "cd\nxy\nlong").stream()
    assert "hunter2" not in stream.feed("ab\nhunter2\ncd\nxy\n") + stream.flush()


def test_a_child_s_stderr_is_masked_across_lines(caplog):
    from loquent.mcp.manager import _stderr_to_log, stderr_thread_name

    caplog.set_level(logging.DEBUG, logger="loquent.mcp")
    with _stderr_to_log("s", masker("ab\nhunter2\n\nxyz", NASTY)) as err:
        err.write(f"key: ab\nhunter2\n\nxyz end\n\n{NASTY!r}\nbye")
    import threading

    for t in threading.enumerate():
        if t.name == stderr_thread_name("s"):
            t.join(5)
    lines = [r.getMessage().partition("stderr: ")[2] for r in caplog.records]
    assert lines == ["key: *** end", "'***'", "bye"]


# --- speed ---------------------------------------------------------------------------------


def test_large_results_are_masked_quickly():
    rng = random.Random(2)
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789-_./+="
    m = Redactor([NASTY, ACCENT, PEM], logs=False)
    for _ in range(redact.MAX_ROTATING):
        m.add_rotating("".join(rng.choices(alphabet, k=40)))
    text = json.dumps(
        [{"path": f"C:\\x\\{i}", "url": f"https://a.example/%20{i}"} for i in range(16_000)]
    )
    assert len(text) > 900_000
    m.redact("")  # prepares the forms
    started = time.perf_counter()
    m.redact(text)
    assert time.perf_counter() - started < (3 if sys.gettrace() is None else 30)
