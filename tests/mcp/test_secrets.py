import asyncio

import pytest

from loquent.mcp.secrets import MCPSecrets, SecretBox, SecretError
from loquent.store.sqlite import SqliteStore

TOKEN = "example-token"


@pytest.fixture
async def store():
    s = SqliteStore(":memory:")
    await s.init()
    yield s
    await s.close()


def test_seal_open_roundtrip():
    box = SecretBox("k1")
    blob = box.seal({"access_token": TOKEN})
    assert TOKEN not in blob
    assert box.open(blob) == {"access_token": TOKEN}
    assert box.seal({"a": 1}) != box.seal({"a": 1})  # fresh nonce


def test_tamper_raises():
    box = SecretBox("k1")
    blob = box.seal({"a": TOKEN})
    for bad in (
        blob[:-4] + ("AAAA" if blob[-4:] != "AAAA" else "BBBB"),
        "",
        "not base64!!",
        "AAAA",
    ):
        with pytest.raises(SecretError) as ei:
            box.open(bad)
        assert TOKEN not in str(ei.value) and "k1" not in repr(ei.value)


def test_wrong_key_raises():
    blob = SecretBox("k1").seal({"a": TOKEN})
    with pytest.raises(SecretError) as ei:
        SecretBox("k2").open(blob)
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
