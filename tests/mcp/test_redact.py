"""``Redactor``: secrets are masked however they are written, whole or in pieces."""

import json
import logging
import random
import sys
import threading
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


# What common encoders make of a secret, which is not always what Python makes of it.
OTHER_WRITERS = [
    ("Hunter2!a+b/c", "Hunter2!a%2Bb%2Fc"),  # JavaScript, encodeURIComponent
    ("abc8Q~Hunter2.x_y", "abc8Q%7EHunter2.x_y"),  # JavaScript, URLSearchParams
    ("hunter2*a b", "hunter2*a+b"),
    ("hunter2&x<y", "hunter2\\u0026x\\u003cy"),  # Go, encoding/json
    ("hunter2+x'y=z", "hunter2\\u002Bx\\u0027y=z"),  # .NET
    ("hunter2+x'y=z", "hunter2+x\\u0027y\\u003dz"),  # Gson
    ("hunter2 \U0001f600", "hunter2 \\uD83D\\ude00"),
    ("C:\\new-secret", "C:\\\\new-secret"),
]


@pytest.mark.parametrize(("secret", "written"), OTHER_WRITERS)
def test_what_other_languages_write_is_masked(secret, written):
    assert masker(secret).redact(f'{{"a": "{written}"}}') == '{"a": "***"}'


LETTER = {"\n": "n", "\t": "t", "\r": "r", "\b": "b", "\f": "f"}


def spellings(c):
    """Every usual way of writing one character."""
    code, utf8 = ord(c), c.encode()
    utf16 = c.encode("utf-16-be").hex()
    units = [utf16[i : i + 4] for i in range(0, len(utf16), 4)]
    for case in (str.lower, str.upper):
        yield "".join("\\u" + case(u) for u in units)
        yield "".join("%" + case(f"{b:02x}") for b in utf8)
        yield "".join("\\x" + case(f"{b:02x}") for b in utf8)
        if code < 256:
            yield "\\x" + case(f"{code:02x}")
    yield c
    if c in LETTER:
        yield "\\" + LETTER[c]
    elif c.isascii() and not c.isalnum():
        yield "\\" + c
    if c == " ":
        yield "+"


def write(rng, secret, raw=0.5):
    """``secret`` with a spelling picked at random for each character."""
    return "".join(c if rng.random() < raw else rng.choice([*spellings(c)]) for c in secret)


ALPHABETS = [
    "abcdefnrtuxABCDEF0123456789",  # the most like escapes
    "abcXYZ019 !\"#$&'()*+,-./:;<=>?@[]^_`{|}~",
    "ab4%\\nux0 1",
    "aé✓ß\U0001f600пarol-9",
]


def random_secret(rng, low=6, high=24):
    return "".join(rng.choices(rng.choice(ALPHABETS), k=rng.randint(low, high)))


# Text that ends in the middle of an escape, or would be one together with the secret.
BEFORE = ["", " ", '"', "\\", "%", "\\u00", "%4", "C:\\", "\\\\", "100%", "\\x"]


@pytest.mark.parametrize("seed", range(20))
def test_a_secret_is_masked_in_any_mix_of_spellings(seed):
    rng = random.Random(seed)
    for _ in range(150):
        secret = random_secret(rng)
        written = write(rng, secret, rng.choice([0, 0.5, 0.9, 1]))
        before = rng.choice(BEFORE)
        out = masker(secret).redact(f"<{before}{written}>")
        assert out.startswith("<") and out.endswith(">")
        # Of the text before it, only backslashes may count as part of the first escape.
        assert before.rstrip("\\") in out, (secret, before, written, out)
        assert "***" in out and len(out) <= len(before) + 8, (secret, before, written, out)


@pytest.mark.parametrize("seed", range(5))
def test_what_is_not_a_spelling_is_left_alone(seed):
    """One character of the secret is another one."""
    rng = random.Random(seed)
    for _ in range(300):
        secret = random_secret(rng)
        at = rng.randrange(len(secret))
        text = f"<{write(rng, secret[:at])}J{write(rng, secret[at + 1 :])}>"
        assert masker(secret).redact(text) == text, secret


@pytest.mark.parametrize(
    ("secret", "text"),
    [
        ("hunter2+x", "hunter2 x"),  # a plus stands for a space, not the other way round
        ("hunter2 x", "hunter2%2Bx"),
        ("hunter2+x", "hunter2%20x"),
        ("hunter2\\nxy", "hunter2\nxy"),
        ("hunter2%41", "hunter2A"),
        ("hunter2A", "hunter2%2541"),
    ],
)
def test_a_similar_text_is_left_alone(secret, text):
    assert masker(secret).redact(text) == text


def test_lines_are_masked_in_any_mix_of_spellings():
    rng = random.Random(3)
    for _ in range(300):
        lines = [random_secret(rng, 8, 20).strip() + "abcdefgh" for _ in range(4)]
        line = rng.choice(lines)
        out = masker("\n".join(lines)).redact(f"<{write(rng, line)}>")
        assert out == "<***>", (line, out)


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


@pytest.mark.parametrize("seed", range(10))
def test_a_stream_masks_any_mix_of_spellings_split_anywhere(seed):
    rng = random.Random(seed)
    for _ in range(40):
        lines = [random_secret(rng, 3, 7).strip() or "abc" for _ in range(4)]
        secret = "Q" + "\n".join(lines) + "Q"
        whole = f"one\nkey: <{write(rng, secret)}> end\nlast"
        cuts = sorted(rng.choices(range(len(whole)), k=8))
        stream = masker(secret).stream()
        out = "".join(
            stream.feed(whole[a:b]) for a, b in zip([0, *cuts], [*cuts, None], strict=True)
        )
        assert out + stream.flush() == "one\nkey: <***> end\nlast", (secret, whole, cuts)


def test_a_stream_without_line_ends_is_not_kept_without_limit():
    secret = "hunter2+and-more"
    stream, out, fed = masker(secret).stream(), "", ""
    for i in range(3000):
        piece = f"{i}:" + ("hunter2\\u002Band%2Dmore" if i % 7 == 0 else "x" * 90)
        for part in (piece[:20], piece[20:]):
            out += stream.feed(part)
            fed += part
        assert len(stream._kept) < 100_000
    assert len(out) > 100_000
    out += stream.flush()
    assert out == fed.replace("hunter2\\u002Band%2Dmore", "***")


@pytest.mark.parametrize("secret", ["ab\n" * 40 + "end", "{\n x\n}\n{\n x\n}\n{\n y"])
def test_a_stream_keeps_no_more_of_repeating_text_than_the_secret_is_long(secret):
    stream, shown = masker(secret).stream(), ""
    head = secret.rpartition("\n")[0] + "\n"
    for _ in range(50):
        for line in head.splitlines(keepends=True):
            shown += stream.feed(line)
            assert len(stream._kept) <= 3 * len(secret)
    shown += stream.feed(secret + "\n") + stream.flush()
    assert shown.count("***") == 1 and shown.endswith("***\n")


def test_a_stream_goes_on_when_each_secret_runs_into_the_next():
    stream, shown = masker("ab\nhunter2\nab").stream(), ""
    for _ in range(200):
        shown += stream.feed("ab\n") + stream.feed("hunter2\n")
        assert len(stream._kept) < 100
    shown += stream.feed("ab") + stream.flush()
    assert "hunter2" not in shown and "ab" not in shown


def test_a_stream_masks_a_secret_that_begins_with_a_blank_line():
    stream = masker("  \n\nhunt\ner2").stream()
    lines = ["a  \n", "\n", "hunt\n", "er2 b\n"]
    assert "".join(map(stream.feed, lines)) == "a  \n\n*** b\n"


def test_what_a_stream_holds_can_be_seen_masked():
    stream = masker("ab\nhunter2", "single-secret").stream()
    assert stream.held() == ""
    assert stream.feed("x single%2Dsecret ab\n") == ""
    assert stream.held() == "x *** ***"
    assert stream.feed("other\nno end") == "x *** ab\nother\n"
    assert stream.held() == ""  # nobody can say yet what this line becomes


def test_a_stream_is_masked_quickly_with_a_long_secret():
    secret = "\n".join(f"line number {i} of it" for i in range(3000))
    stream = masker(secret).stream()
    stream.feed("warm\n")
    started = time.perf_counter()
    for i in range(200):
        stream.feed(f"an ordinary line {i}\n")
    ordinary = time.perf_counter() - started
    out = "".join(stream.feed(line) for line in (secret + "\n").splitlines(keepends=True))
    assert out == "***\n"
    slow = 1 if sys.gettrace() is None else 10
    assert ordinary < slow and time.perf_counter() - started < 5 * slow


def test_a_blob_cut_inside_an_escaped_secret_shows_none_of_it():
    import base64

    from mcp.types import BlobResourceContents, CallToolResult, EmbeddedResource

    secret = "hunter2✓&<>" * 3
    written = "".join(f"\\\\u{ord(c):04x}" for c in secret)
    for pad in range(0, len(written), 5):
        data = ("-" * pad + written * 300).encode()
        blob = BlobResourceContents(
            uri="file:///t.txt", mime_type="text/plain", blob=base64.b64encode(data).decode()
        )
        result = CallToolResult(content=[EmbeddedResource(type="resource", resource=blob)])
        out = to_outcome(result, max_bytes=2048, redactor=masker(secret))
        assert set(out.text.split("\n[truncated")[0]) <= {"-", "*"}


def test_a_child_s_stderr_is_masked_across_lines(caplog):
    from loquent.mcp.manager import StderrThread, _stderr_to_log

    caplog.set_level(logging.DEBUG, logger="loquent.mcp")
    with _stderr_to_log("s", masker("ab\nhunter2\n\nxyz", NASTY)) as err:
        err.write(f"key: ab\nhunter2\n\nxyz end\n\n{NASTY!r}\nbye")
    for t in threading.enumerate():
        if isinstance(t, StderrThread) and t.server == "s":
            t.join(5)
    lines = [r.getMessage().partition("stderr: ")[2] for r in caplog.records]
    assert lines == ["key: *** end", "'***'", "bye"]


def test_a_child_s_endless_line_is_logged_in_parts(caplog):
    from loquent.mcp.manager import StderrThread, _stderr_to_log

    caplog.set_level(logging.DEBUG, logger="loquent.mcp")
    with _stderr_to_log("endless", masker("hunter2-✓-secret")) as err:
        text = "x" * 65_530 + "hunter2-✓-secret"  # goes over the end of what is read at once
        err.buffer.write((text * 5).encode())  # as text it would be in the system's encoding
        err.flush()
        until = time.monotonic() + 10
        while not caplog.records and time.monotonic() < until:
            time.sleep(0.01)
        assert caplog.records  # before the line, or the child, comes to an end
    for t in threading.enumerate():
        if isinstance(t, StderrThread) and t.server == "endless":
            t.join(5)
    lines = [r.getMessage().partition("stderr: ")[2] for r in caplog.records]
    assert "".join(lines) == ("x" * 65_530 + "***") * 5


def logged(caplog, redactor, data: bytes) -> list[str]:
    """What the log shows of a child that writes ``data`` to its stderr."""
    from loquent.mcp.manager import StderrThread, _stderr_to_log

    caplog.clear()
    caplog.set_level(logging.DEBUG, logger="loquent.mcp")
    with _stderr_to_log("bytes", redactor) as err:
        err.buffer.write(data)
    for t in threading.enumerate():
        if isinstance(t, StderrThread) and t.server == "bytes":
            t.join(10)
    return [r.getMessage().partition("stderr: ")[2] for r in caplog.records]


LEGACY = "p\xe4ssw\xf6rd-hunter2"
LOCALES = ["UTF-8", "cp1252", "cp1251", "cp1250", "cp932", "ANSI_X3.4-1968", "nonsense"]


@pytest.mark.parametrize("system", LOCALES)
@pytest.mark.parametrize(
    ("encoding", "secret"),
    [
        ("utf-8", LEGACY),
        ("cp1252", LEGACY),
        ("cp1252", "\u20ac\u201cp\xe4ss\u201d-hunter2-\u2713"),
        ("latin-1", LEGACY),
        ("cp1250", "\u0142\xf3d\u017a-hunter2"),
        ("cp1251", "\u043f\u0430\u0440\u043e\u043b\u044c-hunter2"),
        ("cp850", LEGACY),
        ("cp437", LEGACY),
        ("utf-16", LEGACY),
        ("utf-16-be", "hunter2-ascii"),
        ("utf-16-le", "\u043f\u0430\u0440\u043e\u043b\u044c-hunter2"),
    ],
)
def test_a_child_s_stderr_is_masked_in_a_legacy_encoding(
    caplog, monkeypatch, system, encoding, secret
):
    monkeypatch.setattr("locale.getencoding", lambda: system)
    # As Python writes it: what the encoding lacks is escaped.
    data = f"key: {secret} end\nbye\n".encode(encoding, "backslashreplace")
    lines = logged(caplog, masker(secret), data)
    assert lines[0].endswith("key: *** end") and lines[1] == "bye"


@pytest.mark.parametrize("system", ["UTF-8", "cp1252"])
def test_a_child_s_stderr_in_cp1252_can_be_read(caplog, monkeypatch, system):
    monkeypatch.setattr("locale.getencoding", lambda: system)
    redactor = masker("ab\nx\xe4\ncd", LEGACY)
    data = b"caf\xe9 \x80 \x81\nkey: ab\r\nx\xe4\r\ncd end\n"  # 0x81 means nothing there
    assert logged(caplog, redactor, data) == ["caf\xe9 \u20ac \x81", "key: *** end"]
    both = LEGACY.encode() + b" and " + LEGACY.encode("cp1252") + b"\n"
    assert logged(caplog, redactor, both) == ["*** and ***"]
    # It goes over the end of what is read at once, and so does the character before it.
    for pad in range(65_536 - 20, 65_536 + 1):
        for encoding in ("utf-8", "cp1252"):
            data = b"x" * pad + f"{LEGACY} end".encode(encoding)
            assert "".join(logged(caplog, redactor, data)) == "x" * pad + "*** end"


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


M = 1_000_000


@pytest.mark.parametrize(
    "text",
    ["%41" * (M // 3), "\\" * M, "\\u0041" * (M // 6), "+" * M, "a" * M, "\\" * 3 + "a%2" * (M // 3),
     "п" * M, "\\u043f" * (M // 6), "hunter2\\" * (M // 8), "\r\n" * (M // 2)],
    ids=lambda t: repr(t[:10]),
)  # fmt: skip
def test_no_text_makes_masking_slow(text):
    m = masker(NASTY, ACCENT, PEM, SPACED, "\\" * 60 + "x", "a" * 60 + "b", " +" * 30 + "b",
               "пароль-п", "п" * 40 + "x", "\\%" * 30, "aaaa1", "beef")  # fmt: skip
    m.redact("%41")
    started = time.perf_counter()
    m.redact(text)
    assert time.perf_counter() - started < (5 if sys.gettrace() is None else 60)
