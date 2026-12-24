"""What a server sends can be large: masking it must not hold up the app or show a cut secret."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import random
import sys
import threading
import time

import pytest
from mcp.types import (
    BlobResourceContents,
    CallToolResult,
    ElicitRequest,
    EmbeddedResource,
    GetPromptResult,
    InputRequiredResult,
    ListToolsResult,
    PromptMessage,
    ReadResourceResult,
    TextContent,
    TextResourceContents,
    Tool,
)

from loquent.mcp import check as check_mod
from loquent.mcp import manager as manager_mod
from loquent.mcp import spelling
from loquent.mcp.config import MCPServer
from loquent.mcp.elicit import Round, read_result
from loquent.mcp.manager import Identity, MCPManager
from loquent.mcp.redact import Redactor, redact_all
from loquent.mcp.results import cap, to_outcome
from loquent.mcp.spelling import in_slices
from loquent.settings import Settings

APP = Identity.app()
TOKEN = "not-a-secret_only-a-made-up-words_for-CI1"
ESCAPED = "".join(f"\\u{ord(c):04x}" for c in TOKEN)
PEM = "\n".join(
    ["-----BEGIN PRIVATE KEY-----"]
    + ["".join(random.Random(i).choices("abcdefXYZ0123+/", k=64)) for i in range(26)]
    + ["-----END PRIVATE KEY-----"]
)

HOSTILE = """
import sys
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

server = MCPServer("hostile")

@server.tool()
def fill(piece: str, size: int, structured: bool = False) -> CallToolResult:
    text = (piece * (size // len(piece) + 1))[:size]
    if structured:
        return CallToolResult(content=[], structured_content={"text": text})
    return CallToolResult(content=[TextContent(type="text", text=text)])

server.run()
"""


def hostile(secret: str = TOKEN, **kw) -> MCPManager:
    server = MCPServer(name="x", command=sys.executable, args=["-c", HOSTILE],
                       env={"API_TOKEN": secret}, **{"timeout_s": 60, **kw})  # fmt: skip
    return MCPManager([server], None, Settings())


async def longest_stall(work) -> float:
    """How long the event loop was busy at most, while ``work`` was running."""
    worst, last, done = 0.0, time.perf_counter(), False

    async def beat():
        nonlocal worst, last
        while not done:
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            worst, last = max(worst, now - last), now

    task = asyncio.create_task(beat())
    try:
        await work
    finally:
        done = True
        await task
    return worst


# The limits leave room for a slow machine and, at 16 MB, for the SDK, which parses a message in
# one go. When a result was masked before it was cut, backslashes took 1.5 s, structured 4.7 s, and
# 1 MB of them 0.1 s.
@pytest.mark.parametrize(
    ("secret", "args", "limit", "kw"),
    [
        (TOKEN, {"piece": "ordinary text ", "size": 16_000_000}, 0.7, {}),
        (TOKEN, {"piece": "\\", "size": 16_000_000}, 0.7, {}),
        (TOKEN, {"piece": ESCAPED, "size": 16_000_000}, 0.7, {}),
        (TOKEN, {"piece": "\\", "size": 1_000_000}, 0.06, {}),
        (PEM, {"piece": " +", "size": 1_000_000}, 0.2, {}),
        (TOKEN, {"piece": "\\", "size": 16_000_000, "structured": True}, 0.7, {}),
        (TOKEN, {"piece": "\\", "size": 4_000_000}, 0.2, {"max_result_kb": 5000}),
    ],
    ids=["text", "backslashes", "its token", "1 MB", "PEM", "structured", "large limit"],
)
async def test_a_large_result_does_not_hold_up_the_event_loop(secret, args, limit, kw):
    m = hostile(secret, **kw)
    try:
        await m.call(APP, "x__fill", {"piece": "a", "size": 1})
        stalls = []
        for _ in range(3):  # something else may have been busy
            stalls.append(await longest_stall(m.call(APP, "x__fill", args)))
            if stalls[-1] < limit:
                break
        assert min(stalls) < limit
    finally:
        await m.aclose()


def endless(*args, **kw):
    while True:
        yield


async def test_masking_counts_towards_the_time_limit_and_can_be_cancelled(monkeypatch):
    m = hostile(timeout_s=1.5)
    try:
        await m.call(APP, "x__fill", {"piece": "a", "size": 1})
        with monkeypatch.context() as patch:
            patch.setattr(manager_mod, "outcome_steps", endless)
            out = await asyncio.wait_for(m.call(APP, "x__fill", {"piece": "a", "size": 1}), 20)
            assert out.is_error and "timed out after 1.5 s" in out.text
            call = asyncio.create_task(m.call(APP, "x__fill", {"piece": "a", "size": 1}))
            await asyncio.sleep(0.5)
            assert not call.done()
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(call, 5)
        out = await m.call(APP, "x__fill", {"piece": "b", "size": 3})
        assert (out.is_error, out.text) == (False, "bbb")
    finally:
        await m.aclose()


async def test_a_small_result_overtakes_a_large_one():
    m = hostile(max_result_kb=5000)
    ended = []

    async def call(piece, size):
        out = await m.call(APP, "x__fill", {"piece": piece, "size": size})
        ended.append(piece)
        return out.text

    try:
        await call("a", 1)
        large = asyncio.create_task(call("\\", 4_000_000))
        await asyncio.sleep(0.05)
        small = await asyncio.gather(call("b", 2), call("c", 2))
        assert (await large, small) == ("\\" * 4_000_000, ["bb", "cc"])
        assert ended[-1] == "\\"
    finally:
        await m.aclose()


def busy_steps(ran: list, name: str, steps: int):
    """Work that takes ``steps`` steps of 1 ms, and notes in ``ran`` when it does one."""
    for _ in range(steps):
        until = time.perf_counter() + 0.001
        while time.perf_counter() < until:
            pass
        ran.append(name)
        yield
    return name


async def test_only_one_result_is_masked_in_a_pass_of_the_event_loop():
    ran: list[str] = []
    jobs = asyncio.gather(*(in_slices(busy_steps(ran, str(i), 20)) for i in range(20)))
    passes = []
    while not jobs.done():
        before = len(ran)
        await asyncio.sleep(0)
        passes.append(len(set(ran[before:])))
    assert await jobs == [str(i) for i in range(20)]
    assert max(passes) == 1
    # They take turns: everyone has worked before anyone does so again.
    first = [name for i, name in enumerate(ran) if not i or ran[i - 1] != name][:20]
    assert len(set(first)) == 20


async def test_many_large_results_at_once_do_not_hold_up_the_event_loop():
    m = hostile()
    text = "\\" * 110_000
    result = CallToolResult(content=[], structured_content={"text": text})
    try:
        stalls = []
        for _ in range(3):  # it was more than 0.3 s
            work = [m._outcome(m._servers["x"], APP, result) for _ in range(60)]
            stalls.append(await longest_stall(asyncio.gather(*work)))
            if stalls[-1] < 0.15:
                break
        assert min(stalls) < 0.15
    finally:
        await m.aclose()


async def test_cancelled_masking_does_not_stop_the_rest():
    ran: list[str] = []
    for passes in range(8):  # while it works, while it waits and when its turn has just come
        jobs = [asyncio.create_task(in_slices(busy_steps(ran, str(i), 12))) for i in range(4)]
        for _ in range(passes):
            await asyncio.sleep(0)
        jobs[0].cancel()
        jobs[1].cancel()
        done = await asyncio.wait_for(asyncio.gather(*jobs, return_exceptions=True), 10)
        assert done[2:] == ["2", "3"]
        assert all(isinstance(r, asyncio.CancelledError) for r in done[:2])

    def fails():
        yield
        raise ValueError("no")

    with pytest.raises(ValueError, match="no"):
        await in_slices(fails())
    assert await asyncio.wait_for(in_slices(busy_steps(ran, "after", 1)), 10) == "after"


def test_event_loops_do_not_wait_for_each_other():
    both = threading.Barrier(2, timeout=20)
    done = []

    def meet():
        both.wait()  # only passes when the two loops are at work at the same time
        yield
        return "met"

    def run():
        done.append(asyncio.run(in_slices(meet())))

    async def left_behind():
        asyncio.ensure_future(in_slices(endless()))
        await asyncio.sleep(0)

    asyncio.run(left_behind())
    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert done == ["met", "met"]


def shows_none_of_it(text: str, written: str = TOKEN) -> bool:
    return not any(written[i : i + 4] in text for i in range(len(written) - 3) if i % 6 == 0)


LIMIT = 1024
KINDS = {
    "text": lambda t: CallToolResult(content=[TextContent(type="text", text=t)]),
    "error": lambda t: CallToolResult(content=[TextContent(type="text", text=t)], is_error=True),
    "texts": lambda t: CallToolResult(
        content=[TextContent(type="text", text=t[:300]), TextContent(type="text", text=t[301:])]
    ),
    "structured": lambda t: CallToolResult(content=[], structured_content={"a": t}),
    "structured, several": lambda t: CallToolResult(
        content=[], structured_content={"a": [t[:300], {"b": t[300:]}], "c": t}
    ),
    "structured, key": lambda t: CallToolResult(content=[], structured_content={t: 1}),
}


@pytest.mark.parametrize("written", [TOKEN, ESCAPED], ids=["raw", "escaped"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_secret_at_the_cut_of_a_result_is_not_shown(kind, written):
    redactor = Redactor([TOKEN], logs=False)
    for at in [*range(LIMIT - 270, LIMIT + 20, 3), LIMIT + redactor.longest - 20]:
        for after in ("", "." * 3000):
            text = "." * at + written + after
            out = to_outcome(KINDS[kind](text), max_bytes=LIMIT, redactor=redactor).text
            assert shows_none_of_it(out, written), (at, out[-120:])
            assert "." * 700 in out.replace('", {"b": "', "").replace("\n", "")


def test_a_secret_at_the_cut_of_a_blob_is_not_shown_when_masks_shorten_it():
    secret = "".join(chr(0x1F600 + i) for i in range(8))  # 4 bytes each
    redactor = Redactor([secret], logs=False)
    size = LIMIT + 4 * redactor.longest  # so much of it is decoded
    copies = size // len(secret.encode()) - 1
    for at in range(2 * len(secret)):
        text = secret * copies + "\U0001f680" * at + secret * 9
        blob = BlobResourceContents(
            uri="a://b", mime_type="text/plain", blob=base64.b64encode(text.encode()).decode()
        )
        result = CallToolResult(content=[EmbeddedResource(type="resource", resource=blob)])
        out = to_outcome(result, max_bytes=LIMIT, redactor=redactor).text
        assert out.startswith("***") and not set(secret) & set(out), (at, out)


@pytest.mark.parametrize("at", range(170, 205, 3))
def test_a_secret_in_a_long_mime_type_is_not_shown(at):
    redactor = Redactor([TOKEN], logs=False)
    blob = BlobResourceContents(uri="a://b", mime_type="x" * at + TOKEN, blob="")
    result = CallToolResult(content=[EmbeddedResource(type="resource", resource=blob)])
    assert shows_none_of_it(to_outcome(result, max_bytes=LIMIT, redactor=redactor).text)


@pytest.mark.parametrize("written", [TOKEN, ESCAPED], ids=["raw", "escaped"])
async def test_a_secret_at_the_cut_of_a_resource_or_a_prompt_is_not_shown(written, monkeypatch):
    m = hostile(max_result_kb=1)
    result = None

    async def answer(self, *args, **kw):
        return result

    session = "mcp.client.session.ClientSession."
    monkeypatch.setattr(session + "read_resource", answer)
    monkeypatch.setattr(session + "get_prompt", answer)
    try:
        for at in range(LIMIT - 270, LIMIT + 20, 9):
            text = "." * at + written + "." * 3000
            result = ReadResourceResult(contents=[TextResourceContents(uri="a://b", text=text)])
            assert shows_none_of_it((await m.read(APP, "x", "a://b")).text, written)
            result = ReadResourceResult(
                contents=[BlobResourceContents(uri="a://b", blob="", mime_type="x" * 80 + text)]
            )
            assert shows_none_of_it((await m.read(APP, "x", "a://b")).text, written)
            message = PromptMessage(role="user", content=TextContent(type="text", text=text))
            result = GetPromptResult(messages=[message])
            shown = await m.prompt(APP, "x", "p", {})
            assert shows_none_of_it(json.dumps(shown).replace("\\\\", "\\"), written)
    finally:
        await m.aclose()


async def test_a_secret_at_the_cut_of_a_question_is_not_shown():
    m = hostile()
    try:
        for at in range(4700, 5020, 7):
            text = "." * at + ESCAPED + "." * 9000
            schema = {"type": "object", "properties": {"a": {"type": "string", "title": text}}}
            params = {"mode": "form", "message": text, "requestedSchema": schema}
            result = InputRequiredResult(
                input_requests={"q": ElicitRequest(params=params)}, request_state="s"
            )
            out = await m._outcome(m._servers["x"], APP, result)
            (request,) = out.input_required
            assert len(request["params"]["message"]) <= 5000 + 3 + 1
            assert shows_none_of_it(json.dumps(request).replace("\\\\", "\\"), ESCAPED)
    finally:
        await m.aclose()


async def test_a_question_that_was_cut_says_so():
    """Masks make it shorter than what a card can show, so the card wouldn't cut it again."""
    m = hostile()
    schema = {"type": "object", "properties": {"a": {"type": "string", "title": "x"}}}
    try:
        for text, cut in (
            (TOKEN * 200 + " This also DELETES the production database.", True),
            (TOKEN * 20 + " Fine.", False),
        ):
            schema["properties"]["a"]["description"] = text
            params = {"mode": "form", "message": text, "requestedSchema": schema}
            result = InputRequiredResult(
                input_requests={"q": ElicitRequest(params=params)}, request_state="s"
            )
            out = await m._outcome(m._servers["x"], APP, result)
            shown, questions = read_result(out.input_required, "s", Round())
            assert questions.declined == []
            described = shown["q"]["schema"]["properties"]["a"]["description"]
            for part in (shown["q"]["message"], described):
                assert part.startswith("***") and len(part) < 500
                assert part.endswith("…" if cut else " Fine.")
    finally:
        await m.aclose()


@pytest.mark.parametrize("structured", [False, True])
def test_the_note_on_a_cut_result_says_how_much_is_shown(structured):
    redactor = Redactor([TOKEN], logs=False)
    text = TOKEN * 2000
    content = [] if structured else [TextContent(type="text", text=text)]
    result = CallToolResult(content=content, structured_content={"a": text} if structured else None)
    out = to_outcome(result, max_bytes=20 * 1024, redactor=redactor)
    body, note = out.text.split("\n[truncated: ")
    kb = round(len(body.encode()) / 1024)
    assert 1 <= kb < 5
    of = "only the first {} KB shown]" if structured else "{} KB of 81 KB shown]"
    assert note == of.format(kb)


def test_the_note_on_a_cut_result_never_says_that_all_is_shown():
    assert cap("x" * 1700, 1600)[0].endswith("\n[truncated: 1 KB of 2 KB shown]")
    assert cap("x" * 700, 600)[0].endswith("\n[truncated: 600 B of 1 KB shown]")


async def test_a_huge_question_is_declined_without_being_masked():
    m = hostile()
    try:
        values = ["\\" * 5000] * 2000
        schema = {"type": "object", "properties": {"a": {"type": "string", "enum": values}}}
        params = {"mode": "form", "message": "?", "requestedSchema": schema}
        result = InputRequiredResult(
            input_requests={"q": ElicitRequest(params=params)}, request_state="s"
        )
        out = await m._outcome(m._servers["x"], APP, result)
        assert out.input_required == [{"key": "q", "method": "elicitation/create"}]
    finally:
        await m.aclose()


async def test_a_secret_at_the_cut_of_a_failure_or_a_tool_name_is_not_shown(caplog):
    m = hostile()
    redactor = m._outcome_redactor(m._servers["x"], APP, shapes=True)
    try:
        for at in [*range(20, 110, 3), *range(200, 310, 9), *range(1700, 2010, 9)]:
            text = "x" * at + TOKEN + "x" * 100_000
            assert shows_none_of_it(m._describe(RuntimeError(text)))
            assert shows_none_of_it(m._describe(RuntimeError(text), redactor))
            m._warn(f"k{at}", text)
            m._expose([(m._servers["x"], [Tool(name=text, input_schema={})])])
        assert "models cannot call" in caplog.text
        assert shows_none_of_it(caplog.text)
        assert max(len(r.getMessage()) for r in caplog.records) < 2100
    finally:
        await m.aclose()


async def test_many_bad_tool_names_are_not_logged_one_by_one(caplog):
    m = hostile()
    try:
        tools = ListToolsResult(tools=[Tool(name=f"a b{i}", input_schema={}) for i in range(500)])
        assert m._expose([(m._servers["x"], tools.tools)]) == []
        assert len(caplog.records) == 21
        assert "500 tools have names that models cannot call" in caplog.text
    finally:
        await m.aclose()


def test_a_secret_at_the_cut_of_a_log_message_or_a_check_is_not_shown(monkeypatch, caplog):
    # Masks make the text shorter, so that what the next one sees ends earlier.
    long = "".join(random.Random(1).choices("ABCDEFGH", k=900))
    live = [Redactor([long]), Redactor([TOKEN])]
    monkeypatch.setattr(check_mod, "_MAX_CHARS", 2000)
    for at in range(0, 12_000, 7):
        text = long + "." * at + TOKEN + "." * 20_000
        assert shows_none_of_it(redact_all(text, 2000)), at
        if at % 5 == 0:
            assert shows_none_of_it(check_mod._safe(text))
    assert redact_all("." * 2000, 2000) == "." * 2000
    assert redact_all("." * 2001, 2000) == "." * 2000 + "…"
    with caplog.at_level(logging.INFO, "mcp"):
        logging.getLogger("mcp").info("." * 9990 + TOKEN + "." * 100_000)
        logging.getLogger("mcp").info("%s", "x" * 90_000, extra={"mcp_stderr_of": "a"})
    assert shows_none_of_it(caplog.text) and len(live) == 2
    cut, whole = (r.getMessage() for r in caplog.records)
    assert 9900 < len(cut) <= 10_001 and cut.endswith("…")
    assert whole == "x" * 90_000


@pytest.mark.parametrize(
    ("text", "shown"),
    [("b b b+b%2bb", "***b"), ("b b b+b+b+b", "***b"), ("b%20b b+b b%2B.", "***.")],
)
def test_overlapping_copies_of_a_secret_with_a_space_and_a_plus(text, shown):
    assert Redactor(["b b b+"], logs=False, shapes=False).redact(text) == shown


def test_copies_of_a_secret_that_is_mostly_backslashes():
    rng = random.Random(5)
    for _ in range(3000):
        secret = "a" + "".join(rng.choices("a\\", k=rng.randint(2, 8))) + "a"
        ways = {"a": ["a", "\\x61", "%61", "\\u0061"], "\\": ["\\", "\\\\", "%5c"]}
        text = "".join(rng.choice(ways[c]) for c in secret * rng.randint(1, 3))
        out = Redactor([secret], logs=False, shapes=False).redact(text)
        assert not out.strip("*\\"), (secret, text)


def test_a_large_text_is_masked_as_a_small_one(monkeypatch):
    """Searching it in windows makes no difference."""
    rng = random.Random(7)
    for secret in (TOKEN, "a\\b%2 c+", "пароль-é", "ab\ncd ef+ab\n", "aXa\\a"):
        redactor = Redactor([secret], logs=False, shapes=False)
        for _ in range(30):
            text = "".join(
                rng.choice(["\\", "x.", secret, json.dumps(secret), "%41", "é"]) for _ in range(40)
            )
            monkeypatch.setattr(spelling, "WINDOW", 10**9)
            whole = redactor.redact(text)
            monkeypatch.setattr(spelling, "WINDOW", rng.choice([1, 20, 50]))
            assert redactor.redact(text) == whole


def test_a_secret_with_many_same_lines_does_not_slow_the_stream():
    secret = "\n".join(["the same line"] * 3000)
    stream = Redactor([secret], logs=False).stream()
    start = time.perf_counter()
    shown = "".join(stream.feed("the same line\n") for _ in range(3500))
    shown += stream.feed("after\n") + stream.flush()
    assert time.perf_counter() - start < 20  # it was more than 80 s
    assert "the same" not in shown and shown.endswith("***\nafter\n")
