import asyncio
import base64
import logging

import pytest

import loquent.mcp.secrets as secrets_mod
import loquent.store.sqlite as sqlite_mod
from loquent.mcp.secrets import MCPSecrets, SecretBox, SecretError, _aad, _state_kind
from loquent.store.sqlite import SqliteStore

TOKEN = "example-token"
AAD = b"o\0s\0k"


@pytest.fixture
async def store():
    s = SqliteStore(":memory:")
    await s.init()
    yield s
    await s.close()


def test_seal_open_roundtrip():
    box = SecretBox("k1")
    blob = box.seal({"access_token": TOKEN}, aad=AAD)
    assert TOKEN not in blob
    assert box.open(blob, aad=AAD) == {"access_token": TOKEN}
    assert box.seal({"a": 1}, aad=AAD) != box.seal({"a": 1}, aad=AAD)  # fresh nonce


def test_tamper_raises():
    box = SecretBox("k1")
    blob = box.seal({"a": TOKEN}, aad=AAD)
    for bad in (
        blob[:-4] + ("AAAA" if blob[-4:] != "AAAA" else "BBBB"),
        "",
        "not base64!!",
        "AAAA",
    ):
        with pytest.raises(SecretError) as ei:
            box.open(bad, aad=AAD)
        assert TOKEN not in str(ei.value) and "k1" not in repr(ei.value)


def test_wrong_key_raises():
    blob = SecretBox("k1").seal({"a": TOKEN}, aad=AAD)
    with pytest.raises(SecretError) as ei:
        SecretBox("k2").open(blob, aad=AAD)
    assert TOKEN not in str(ei.value) and blob not in str(ei.value)


def test_box_repr_hides_key():
    assert "k1" not in repr(SecretBox("k1"))


async def test_stored_value_has_no_plaintext(store):
    sec = MCPSecrets(store, SecretBox("k1"))
    await sec.set_tokens("user:1", "gh", {"access_token": TOKEN})
    await sec.set_client("as:https://a", "gh", {"client_secret": TOKEN})
    await sec.put_state("st", {"verifier": TOKEN})
    rows = await (await store.db.execute("SELECT * FROM mcp_secrets")).fetchall()
    assert len(rows) == 3
    assert TOKEN not in repr([tuple(r) for r in rows])
    for r in rows:
        assert TOKEN.encode() not in base64.b64decode(r["value"])
    assert await sec.get_tokens("user:1", "gh") == {"access_token": TOKEN}
    assert await sec.get_client("as:https://a", "gh") == {"client_secret": TOKEN}
    await sec.delete_tokens("user:1", "gh")
    assert await sec.get_tokens("user:1", "gh") is None


async def test_take_state_is_single_use(store):
    sec = MCPSecrets(store, SecretBox("k1"))
    await sec.put_state("st", {"v": 1})
    got = await asyncio.gather(*[sec.take_state("st") for _ in range(10)])
    assert got.count({"v": 1}) == 1 and got.count(None) == 9
    assert await sec.take_state("st") is None
    assert await sec.take_state("never") is None


async def test_take_state_expired(store):
    sec = MCPSecrets(store, SecretBox("k1"))
    await sec.put_state("st", {"v": 1}, ttl_s=-1)
    assert await sec.take_state("st") is None


def test_wrong_aad_raises():
    box = SecretBox("k1")
    blob = box.seal({"a": TOKEN}, aad=AAD)
    with pytest.raises(SecretError):
        box.open(blob, aad=b"other")


@pytest.mark.parametrize(
    "dest", [("user:2", "gh", "tokens"), ("user:1", "other", "tokens"), ("user:1", "gh", "client")]
)
async def test_value_copied_to_another_row_is_missing(store, dest, caplog):
    sec = MCPSecrets(store, SecretBox("k1"))
    await sec.set_tokens("user:1", "gh", {"access_token": TOKEN})
    blob = await store.get_mcp_secret("user:1", "gh", "tokens")
    await store.set_mcp_secret(*dest, blob)
    with caplog.at_level(logging.WARNING):
        assert await sec._get(*dest) is None
        assert await sec._get(*dest) is None
    assert sum("unreadable" in r.message for r in caplog.records) == 1
    assert TOKEN not in caplog.text
    # the original still opens
    assert await sec.get_tokens("user:1", "gh") == {"access_token": TOKEN}


def test_seal_error_names_type_only():
    with pytest.raises(SecretError) as ei:
        SecretBox("k1").seal({"a": object()}, aad=AAD)
    assert "TypeError" in str(ei.value) and "object" not in str(ei.value)


async def test_rotated_key_reads_as_missing(store):
    await MCPSecrets(store, SecretBox("k1")).set_tokens("user:1", "gh", {"t": TOKEN})
    sec2 = MCPSecrets(store, SecretBox("k2"))
    assert await sec2.get_tokens("user:1", "gh") is None
    await MCPSecrets(store, SecretBox("k1")).put_state("st", {"v": 1})
    assert await sec2.take_state("st") is None


async def test_take_state_single_use_without_returning(store, monkeypatch):
    monkeypatch.setattr(sqlite_mod, "_HAS_RETURNING", lambda: False)
    sec = MCPSecrets(store, SecretBox("k1"))
    await sec.put_state("st", {"v": 1})
    got = await asyncio.gather(*[sec.take_state("st") for _ in range(10)])
    assert got.count({"v": 1}) == 1 and got.count(None) == 9
    await sec.put_state("old", {"v": 1}, ttl_s=-1)
    assert await sec.take_state("old") is None


async def test_naive_expires_at_rejected(store):
    from datetime import datetime

    with pytest.raises(ValueError):
        await store.set_mcp_secret("a", "b", "c", "v", expires_at=datetime(2999, 1, 1))


async def test_expired_rows_purged(store):
    sec = MCPSecrets(store, SecretBox("k1"))
    await sec.put_state("old", {"v": 1}, ttl_s=-5)
    await sec.put_state("new", {"v": 1})
    rows = await (await store.db.execute("SELECT kind FROM mcp_secrets")).fetchall()
    assert [r["kind"] for r in rows] == [_state_kind("new")]
    assert "new" not in rows[0]["kind"]


def test_aad_fields_are_unambiguous():
    assert _aad("a\0b", "c", "k") != _aad("a", "b\0c", "k")
    assert _aad("a", "", "k") != _aad("", "a", "k")


async def test_unreadable_state_warns_once_without_the_state_value(store, caplog):
    sec = MCPSecrets(store, SecretBox("k2"))
    with caplog.at_level(logging.WARNING):
        for i in range(5):
            await MCPSecrets(store, SecretBox("k1")).put_state(f"STATE-{i}", {"v": 1})
            assert await sec.take_state(f"STATE-{i}") is None
    assert len(caplog.records) == 1
    assert "STATE-" not in caplog.text and "STATE-" not in repr(sec._warned)


async def test_warned_keys_are_bounded(store, monkeypatch):
    monkeypatch.setattr(secrets_mod, "_MAX_WARNED", 5)
    sec = MCPSecrets(store, SecretBox("k2"))
    for i in range(12):
        await MCPSecrets(store, SecretBox("k1")).set_tokens(f"user:{i}", "gh", {"t": 1})
        assert await sec.get_tokens(f"user:{i}", "gh") is None
        assert len(sec._warned) <= 5
