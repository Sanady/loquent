"""Contract suite: written against the Store protocol only."""

import asyncio
import sys
from datetime import UTC, datetime, timedelta

import pytest

from loquent.store.base import Store
from loquent.store.models import FileMeta, Run, RunInProgress, StoredEvent


def ev(i: int, is_input: bool = False, kind: str = "TEXT_MESSAGE_CONTENT") -> StoredEvent:
    return StoredEvent(seq=i, event={"type": kind, "delta": f"d{i}"}, is_input=is_input)


async def test_ping(store: Store):
    assert await store.ping() is True


async def test_user_roundtrip_and_duplicate_username_rejected(store: Store):
    u = await store.create_user("alice", "hash")
    assert u.username == "alice" and u.password_hash == "hash"
    assert (await store.get_user(u.id)) == u
    assert (await store.get_user_by_username("alice")) == u
    assert await store.get_user("nope") is None
    assert await store.get_user_by_username("bob") is None
    with pytest.raises(ValueError):
        await store.create_user("alice", "other")


async def test_list_threads_owner_scoped_newest_first(store: Store):
    a = await store.create_user("a", "h")
    b = await store.create_user("b", "h")
    t1 = await store.create_thread(a.id, "one")
    t2 = await store.create_thread(a.id, "two")
    await store.create_thread(b.id, "other")
    assert [t.id for t in await store.list_threads(a.id)] == [t2.id, t1.id]
    await store.rename_thread(t1.id, "renamed")
    got = await store.list_threads(a.id)
    assert [t.id for t in got] == [t1.id, t2.id]
    assert got[0].title == "renamed"
    assert len(await store.list_threads(a.id, limit=1)) == 1
    assert (await store.get_thread(t1.id)).title == "renamed"
    assert await store.get_thread("nope") is None


async def _thread(store: Store):
    u = await store.create_user("u", "h")
    return await store.create_thread(u.id, "t")


async def test_create_run_rejects_second_running_run(store: Store):
    t = await _thread(store)
    run = await store.create_run(t.id)
    assert run.status == "running" and run.thread_id == t.id
    with pytest.raises(RunInProgress):
        await store.create_run(t.id)
    await store.finish_run(run.id, "succeeded")
    assert (await store.create_run(t.id)).status == "running"


async def test_create_run_allowed_when_previous_is_stale(store: Store):
    t = await _thread(store)
    first = await store.create_run(t.id)
    # -1 puts the cutoff strictly in the future, so staleness does not depend on clock resolution.
    second = await store.create_run(t.id, stale_after_s=-1)
    assert second.id != first.id
    assert [r.id for r in await store.list_runs(t.id)] == [first.id, second.id]


async def test_stale_run_is_deterministic_under_a_frozen_clock(store: Store, monkeypatch):
    # A coarse clock (Windows ~15.6 ms) makes "now" equal the heartbeat; freeze it to model that.
    frozen = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(sys.modules[type(store).__module__], "_now", lambda: frozen)
    t = await _thread(store)
    await store.create_run(t.id)
    with pytest.raises(RunInProgress):
        await store.create_run(t.id)
    if type(store).__module__.endswith("sqlite"):
        # sqlite treats heartbeat == cutoff as live (>=), which is why stale_after_s=0 flaked.
        with pytest.raises(RunInProgress):
            await store.create_run(t.id, stale_after_s=0)
    assert (await store.create_run(t.id, stale_after_s=-1)).status == "running"


async def test_list_threads_order_is_deterministic_under_a_frozen_clock(store: Store, monkeypatch):
    frozen = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(sys.modules[type(store).__module__], "_now", lambda: frozen)
    u = await store.create_user("a", "h")
    t1 = await store.create_thread(u.id, "one")
    t2 = await store.create_thread(u.id, "two")
    assert [t.id for t in await store.list_threads(u.id)] == [t2.id, t1.id]
    await store.rename_thread(t1.id, "renamed")
    assert [t.id for t in await store.list_threads(u.id)] == [t1.id, t2.id]
    await store.create_run(t2.id)
    assert [t.id for t in await store.list_threads(u.id)] == [t2.id, t1.id]


async def test_concurrent_create_run_exactly_one_wins(store: Store):
    t = await _thread(store)
    results = await asyncio.gather(
        store.create_run(t.id), store.create_run(t.id), return_exceptions=True
    )
    assert sum(isinstance(r, Run) for r in results) == 1
    assert sum(isinstance(r, RunInProgress) for r in results) == 1


async def test_finish_run_is_idempotent_on_terminal(store: Store):
    t = await _thread(store)
    run = await store.create_run(t.id)
    await store.finish_run(run.id, "failed", error="boom")
    await store.finish_run(run.id, "succeeded")
    got = await store.get_run(run.id)
    assert got.status == "failed" and got.error == "boom" and got.finished_at is not None
    assert await store.get_run("nope") is None


async def test_finish_run_only_if_the_heartbeat_has_not_moved(store: Store, monkeypatch):
    # Microseconds that Mongo can't store: what counts is the value the store handed out.
    clock = [datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=UTC)]
    module = sys.modules[type(store).__module__]
    truncate = getattr(module, "_ms", lambda dt: dt)
    monkeypatch.setattr(module, "_now", lambda: truncate(clock[0]))
    t = await _thread(store)
    run = await store.create_run(t.id)
    read = (await store.get_run(run.id)).heartbeat_at
    clock[0] += timedelta(seconds=40)
    await store.heartbeat(run.id)  # it woke up after ``read``
    await store.finish_run(run.id, "interrupted", heartbeat_at=read)
    got = await store.get_run(run.id)
    assert got.status == "running" and got.finished_at is None
    with pytest.raises(RunInProgress):
        await store.create_run(t.id)

    await store.finish_run(run.id, "interrupted", heartbeat_at=got.heartbeat_at)
    assert (await store.get_run(run.id)).status == "interrupted"
    await store.create_run(t.id)  # the thread is free again


async def test_heartbeat_advances(store: Store):
    t = await _thread(store)
    run = await store.create_run(t.id)
    await store.heartbeat(run.id)
    assert (await store.get_run(run.id)).heartbeat_at >= run.heartbeat_at


async def test_cancel_flag_roundtrip(store: Store):
    t = await _thread(store)
    run = await store.create_run(t.id)
    assert await store.is_cancel_requested(run.id) is False
    await store.request_cancel(run.id)
    assert await store.is_cancel_requested(run.id) is True
    assert (await store.get_run(run.id)).cancel_requested is True


async def test_is_cancel_requested_true_for_missing_run(store: Store):
    """A run whose row is gone (unknown id, or its thread was deleted) must stop."""
    assert await store.is_cancel_requested("no-such-run") is True
    t = await _thread(store)
    run = await store.create_run(t.id)
    assert await store.is_cancel_requested(run.id) is False
    await store.delete_thread(t.id)
    assert await store.is_cancel_requested(run.id) is True


async def test_events_append_and_list_after_seq(store: Store):
    t = await _thread(store)
    run = await store.create_run(t.id)
    await store.append_events(run.id, [ev(1), ev(2, is_input=True)])
    await store.append_events(run.id, [ev(3)])
    got = await store.list_events(run.id)
    assert [e.seq for e in got] == [1, 2, 3]
    assert got[1].is_input is True and got[0].event == ev(1).event
    assert [e.seq for e in await store.list_events(run.id, after_seq=1)] == [2, 3]
    assert await store.list_events(run.id, after_seq=3) == []


async def test_thread_events_hides_superseded_output_keeps_input(store: Store):
    t = await _thread(store)
    r1 = await store.create_run(t.id)
    await store.append_events(r1.id, [ev(1, True, "RUN_STARTED"), ev(2)])
    await store.finish_run(r1.id, "succeeded")
    await store.mark_superseded(r1.id)
    r2 = await store.create_run(t.id)
    await store.append_events(r2.id, [ev(1, True, "RUN_STARTED"), ev(2)])
    events = await store.thread_events(t.id)
    assert events == [
        ev(1, True, "RUN_STARTED").event,
        ev(1, True, "RUN_STARTED").event,
        ev(2).event,
    ]
    assert (await store.get_run(r1.id)).superseded is True


async def test_delete_thread_cascades(store: Store):
    u = await store.create_user("u", "h")
    t = await store.create_thread(u.id, "t")
    other = await store.create_thread(u.id, "keep")
    run = await store.create_run(t.id)
    await store.append_events(run.id, [ev(1)])
    keep_run = await store.create_run(other.id)
    await store.append_events(keep_run.id, [ev(1)])
    await store.delete_thread(t.id)
    assert await store.get_thread(t.id) is None
    assert await store.get_run(run.id) is None
    assert await store.list_events(run.id) == []
    assert await store.thread_events(t.id) == []
    assert await store.get_thread(other.id) is not None
    assert len(await store.list_events(keep_run.id)) == 1


async def test_file_meta_roundtrip(store: Store):
    u = await store.create_user("u", "h")
    from datetime import datetime

    meta = FileMeta(
        id="f1",
        owner_id=u.id,
        name="a.txt",
        content_type="text/plain",
        size=3,
        created_at=datetime.now(UTC),
    )
    await store.save_file_meta(meta)
    assert await store.get_file_meta("f1") == meta
    assert await store.get_file_meta("nope") is None


async def test_sqlite_init_migrates_threads_without_ord(tmp_path):
    import aiosqlite

    from loquent.store.sqlite import SqliteStore

    path = str(tmp_path / "old.db")
    async with aiosqlite.connect(path) as db:
        await db.executescript(
            "CREATE TABLE threads (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, "
            "title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);"
            "INSERT INTO threads VALUES ('t','o','old','2026-01-01T00:00:00+00:00',"
            "'2026-01-01T00:00:00+00:00');"
        )
        await db.commit()
    store = SqliteStore(path)
    await store.init()
    try:
        cols = [
            r[1] for r in await (await store.db.execute("PRAGMA table_info(threads)")).fetchall()
        ]
        assert "ord" in cols
        assert [t.id for t in await store.list_threads("o")] == ["t"]
        await store.rename_thread("t", "new")
        assert (await store.get_thread("t")).title == "new"
    finally:
        await store.close()


async def test_user_prefs_default_empty(store: Store):
    assert await store.get_user_prefs("nobody") == {}


async def test_user_prefs_roundtrip(store: Store):
    prefs = {"theme": "dark", "brand": "#112233", "nested": {"a": [1, 2]}}
    await store.set_user_prefs("u1", prefs)
    assert await store.get_user_prefs("u1") == prefs


async def test_user_prefs_replace_not_merge(store: Store):
    await store.set_user_prefs("u1", {"theme": "dark", "density": "compact"})
    await store.set_user_prefs("u1", {"theme": "light"})
    assert await store.get_user_prefs("u1") == {"theme": "light"}


async def test_user_prefs_isolated_between_users(store: Store):
    await store.set_user_prefs("u1", {"theme": "dark"})
    await store.set_user_prefs("u2", {"theme": "light"})
    assert await store.get_user_prefs("u1") == {"theme": "dark"}
    assert await store.get_user_prefs("u2") == {"theme": "light"}


# mcp secrets
async def test_mcp_secret_roundtrip(store: Store):
    assert await store.get_mcp_secret("user:1", "gh", "tokens") is None
    await store.set_mcp_secret("user:1", "gh", "tokens", "blob1")
    assert await store.get_mcp_secret("user:1", "gh", "tokens") == "blob1"
    await store.set_mcp_secret("user:1", "gh", "tokens", "blob2")
    assert await store.get_mcp_secret("user:1", "gh", "tokens") == "blob2"
    await store.delete_mcp_secret("user:1", "gh", "tokens")
    assert await store.get_mcp_secret("user:1", "gh", "tokens") is None
    await store.delete_mcp_secret("user:1", "gh", "tokens")  # idempotent


async def test_mcp_secret_expired_is_none(store: Store):
    past = datetime(2020, 1, 1, tzinfo=UTC)
    future = datetime(2999, 1, 1, tzinfo=UTC)
    await store.set_mcp_secret("app", "s", "k", "old", expires_at=past)
    await store.set_mcp_secret("app", "t", "k", "new", expires_at=future)
    await store.set_mcp_secret("app", "u", "k", "forever")
    assert await store.get_mcp_secret("app", "s", "k") is None
    assert await store.get_mcp_secret("app", "t", "k") == "new"
    assert await store.get_mcp_secret("app", "u", "k") == "forever"
    assert await store.pop_mcp_secret("app", "s", "k") is None
    assert await store.list_mcp_secret_servers("app", "k") == ["t", "u"]


async def test_mcp_secret_isolated_by_owner(store: Store):
    await store.set_mcp_secret("user:1", "gh", "tokens", "a")
    await store.set_mcp_secret("user:2", "gh", "tokens", "b")
    await store.set_mcp_secret("app", "gh", "tokens", "c")
    assert await store.get_mcp_secret("user:1", "gh", "tokens") == "a"
    assert await store.get_mcp_secret("user:2", "gh", "tokens") == "b"
    assert await store.get_mcp_secret("app", "gh", "tokens") == "c"
    await store.delete_mcp_secret("user:1", "gh", "tokens")
    assert await store.get_mcp_secret("user:2", "gh", "tokens") == "b"


async def test_mcp_secret_fields_cannot_collide(store: Store):
    await store.set_mcp_secret("as:https://a|b", "c", "client", "1")
    await store.set_mcp_secret("as:https://a", "b|c", "client", "2")
    assert await store.get_mcp_secret("as:https://a|b", "c", "client") == "1"
    assert await store.get_mcp_secret("as:https://a", "b|c", "client") == "2"


async def test_list_mcp_secret_servers(store: Store):
    await store.set_mcp_secret("user:1", "b", "tokens", "x")
    await store.set_mcp_secret("user:1", "a", "tokens", "x")
    await store.set_mcp_secret("user:1", "c", "client", "x")
    await store.set_mcp_secret("user:2", "z", "tokens", "x")
    assert await store.list_mcp_secret_servers("user:1", "tokens") == ["a", "b"]
    assert await store.list_mcp_secret_servers("user:1", "client") == ["c"]
    assert await store.list_mcp_secret_servers("nobody", "tokens") == []


async def test_pop_mcp_secret_is_single_use_under_concurrency(store: Store):
    await store.set_mcp_secret("state", "", "state:x", "v")
    got = await asyncio.gather(*[store.pop_mcp_secret("state", "", "state:x") for _ in range(20)])
    assert got.count("v") == 1 and got.count(None) == 19
    assert await store.get_mcp_secret("state", "", "state:x") is None


async def test_mcp_secret_naive_expires_at_rejected(store: Store):
    with pytest.raises(ValueError):
        await store.set_mcp_secret("a", "b", "c", "v", expires_at=datetime(2999, 1, 1))


async def test_pop_mcp_secret_single_use_without_returning(store: Store, monkeypatch):
    import loquent.store.sqlite as sq

    monkeypatch.setattr(sq, "_HAS_RETURNING", lambda: False)
    await store.set_mcp_secret("state", "", "state:y", "v")
    got = await asyncio.gather(*[store.pop_mcp_secret("state", "", "state:y") for _ in range(20)])
    assert got.count("v") == 1 and got.count(None) == 19
