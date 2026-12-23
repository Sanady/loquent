"""A custom ``store=`` written for Loquent 0.2 keeps working."""

import logging
import runpy
import sys
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from loquent import App
from loquent.mcp.config import MCPConfigError, MCPServer, OAuthUser
from loquent.store.base import Store
from loquent.store.sqlite import SqliteStore


class V02Store:
    """Exactly the 0.2.0 protocol, method by method, with its signatures and nothing else."""

    def __init__(self):
        self._s = SqliteStore(":memory:")

    async def init(self):
        await self._s.init()

    async def close(self):
        await self._s.close()

    async def ping(self):
        return await self._s.ping()

    async def create_user(self, username, password_hash):
        return await self._s.create_user(username, password_hash)

    async def get_user(self, user_id):
        return await self._s.get_user(user_id)

    async def get_user_by_username(self, username):
        return await self._s.get_user_by_username(username)

    async def get_user_prefs(self, user_id):
        return await self._s.get_user_prefs(user_id)

    async def set_user_prefs(self, user_id, prefs):
        await self._s.set_user_prefs(user_id, prefs)

    async def create_thread(self, owner_id, title):
        return await self._s.create_thread(owner_id, title)

    async def get_thread(self, thread_id):
        return await self._s.get_thread(thread_id)

    async def list_threads(self, owner_id, limit=50):
        return await self._s.list_threads(owner_id, limit)

    async def rename_thread(self, thread_id, title):
        await self._s.rename_thread(thread_id, title)

    async def delete_thread(self, thread_id):
        await self._s.delete_thread(thread_id)

    async def create_run(self, thread_id, *, stale_after_s=30):
        return await self._s.create_run(thread_id, stale_after_s=stale_after_s)

    async def get_run(self, run_id):
        return await self._s.get_run(run_id)

    async def list_runs(self, thread_id):
        return await self._s.list_runs(thread_id)

    async def heartbeat(self, run_id):
        await self._s.heartbeat(run_id)

    async def finish_run(self, run_id, status, error=None):
        await self._s.finish_run(run_id, status, error)

    async def request_cancel(self, run_id):
        await self._s.request_cancel(run_id)

    async def is_cancel_requested(self, run_id):
        return await self._s.is_cancel_requested(run_id)

    async def mark_superseded(self, run_id):
        await self._s.mark_superseded(run_id)

    async def append_events(self, run_id, events):
        await self._s.append_events(run_id, events)

    async def list_events(self, run_id, after_seq=0):
        return await self._s.list_events(run_id, after_seq)

    async def thread_events(self, thread_id):
        return await self._s.thread_events(thread_id)

    async def save_file_meta(self, meta):
        await self._s.save_file_meta(meta)

    async def get_file_meta(self, file_id):
        return await self._s.get_file_meta(file_id)


class ForwardingStore(V02Store):
    """A wrapper around a 0.2 store that passes on whatever it is given."""

    async def finish_run(self, *args, **kwargs):
        await V02Store.finish_run(self, *args, **kwargs)


class DerivedStore(V02Store, Store):
    """Subclasses the protocol, so it inherits an empty body for each method added since."""


def client_for(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Loquent-CSRF": ""},
    )


async def make_stale(sqlite, run_id):
    old = (datetime.now(UTC) - timedelta(seconds=60)).isoformat()
    await sqlite.db.execute("UPDATE runs SET heartbeat_at=? WHERE id=?", (old, run_id))


def store_warnings(caplog):
    return [r for r in caplog.records if "heartbeat_at" in r.getMessage()]


@pytest.mark.parametrize("cls", [V02Store, ForwardingStore, DerivedStore])
async def test_stale_runs_are_found_without_mcp(cls, tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    store = cls()
    app = App(lambda messages: "hello", store=store, files_dir=str(tmp_path))
    async with app.lifespan(), client_for(app) as c:
        message = {"input": {"type": "message", "content": "hi"}}
        assert "RUN_FINISHED" in (await c.post("/api/runs", json=message)).text
        (thread,) = (await c.get("/api/threads")).json()
        for _ in range(2):
            stale = await store.create_run(thread["id"])
            await make_stale(store._s, stale.id)
            r = await c.get(f"/api/runs/{stale.id}/events")
            assert r.status_code == 200 and r.json()["status"] == "interrupted"
        retry = {"thread_id": thread["id"], "input": {"type": "regenerate"}}
        r = await c.post("/api/runs", json=retry)
        assert r.status_code == 200 and "RUN_FINISHED" in r.text
        assert (await c.get("/api/mcp/connections")).status_code < 500
    (warning,) = store_warnings(caplog)
    assert cls.__name__ in warning.getMessage()


# Names imported only under TYPE_CHECKING, and no ``from __future__ import annotations``: fine
# on Python 3.14, where nothing evaluates an annotation until somebody asks for it.
LAZY_STORE = """
class LazyStore(V02Store):
    async def finish_run(
        self, run_id: str, status: RunStatus, error: models.Text | None = None{extra}
    ) -> Nothing:
        seen.append({seen})
        await self._s.finish_run(run_id, status, error)
"""


@pytest.mark.skipif(
    sys.version_info < (3, 14), reason="annotations are evaluated lazily from Python 3.14 on"
)
@pytest.mark.parametrize("new", [False, True], ids=["old-style", "new-style"])
async def test_annotations_that_cannot_be_evaluated(new, tmp_path, caplog):
    seen = []
    scope = {"V02Store": V02Store, "seen": seen}
    source = LAZY_STORE.format(
        extra=", *, heartbeat_at: datetime | None = None" if new else "",
        seen="heartbeat_at" if new else "None",
    )
    path = tmp_path / "lazy_store.py"
    path.write_text(source)
    store = runpy.run_path(str(path), init_globals=scope)["LazyStore"]()
    app = App(lambda messages: "hello", store=store, files_dir=str(tmp_path))
    async with app.lifespan(), client_for(app) as c:
        await c.post("/api/runs", json={"input": {"type": "message", "content": "hi"}})
        (thread,) = (await c.get("/api/threads")).json()
        stale = await store.create_run(thread["id"])
        await make_stale(store._s, stale.id)
        read = (await store.get_run(stale.id)).heartbeat_at
        assert (await c.get(f"/api/runs/{stale.id}/events")).json()["status"] == "interrupted"
    assert seen == [None, read if new else None]
    assert len(store_warnings(caplog)) == (0 if new else 1)


async def test_a_failed_startup_check_fails_every_time(tmp_path):
    """A mounted app has no startup: every request must report it, not just the first."""

    class Unfinished(V02Store):
        finish_run = property(lambda self: getattr(self, "missing_method"))  # noqa: B009
        open = 0

        async def init(self):
            await super().init()
            self.open += 1

        async def close(self):
            await super().close()
            self.open -= 1

    store = Unfinished()
    app = App(lambda messages: "hello", store=store, files_dir=str(tmp_path))
    async with client_for(app) as c:
        for _ in range(3):
            with pytest.raises(AttributeError, match="missing_method"):
                await c.get("/healthz")
    with pytest.raises(AttributeError, match="missing_method"):
        async with app.lifespan():
            pass
    assert store.open == 0  # nothing is left open behind the error


async def test_todays_store_gets_the_heartbeat_and_no_warning(tmp_path, caplog):
    store, seen = SqliteStore(":memory:"), []
    finish = store.finish_run

    async def finish_run(run_id, status, error=None, *, heartbeat_at=None):
        seen.append((status, heartbeat_at))
        await finish(run_id, status, error, heartbeat_at=heartbeat_at)

    store.finish_run = finish_run
    app = App(lambda messages: "hello", store=store, files_dir=str(tmp_path))
    async with app.lifespan(), client_for(app) as c:
        await c.post("/api/runs", json={"input": {"type": "message", "content": "hi"}})
        (thread,) = (await c.get("/api/threads")).json()
        stale = await store.create_run(thread["id"])
        await make_stale(store, stale.id)
        read = (await store.get_run(stale.id)).heartbeat_at
        assert (await c.get(f"/api/runs/{stale.id}/events")).json()["status"] == "interrupted"
    assert seen == [("succeeded", None), ("interrupted", read)]
    assert not store_warnings(caplog)


async def test_an_error_inside_finish_run_is_not_mistaken_for_an_old_store(tmp_path):
    store, calls = SqliteStore(":memory:"), []

    async def finish_run(run_id, status, error=None, *, heartbeat_at=None):
        calls.append(status)
        raise TypeError("a bug in the store")

    app = App(lambda messages: "hello", store=store, files_dir=str(tmp_path))
    async with app.lifespan():
        store.finish_run = finish_run
        with pytest.raises(TypeError, match="a bug in the store"):
            await app._store.finish_run("r", "interrupted", heartbeat_at=datetime.now(UTC))
    assert calls == ["interrupted"]


NEW = [
    "get_mcp_secret",
    "set_mcp_secret",
    "delete_mcp_secret",
    "pop_mcp_secret",
    "list_mcp_secret_servers",
]


@pytest.mark.parametrize("cls", [V02Store, DerivedStore])
def test_a_per_user_server_needs_the_new_store_methods_at_startup(cls):
    server = MCPServer(name="gh", url="https://mcp.example.com/mcp", auth=OAuthUser())
    kw = {"public_url": "https://chat.example.com", "secret_key": "k" * 40}
    with pytest.raises(MCPConfigError) as e:
        App(lambda messages: "x", store=cls(), mcp_servers=[server], **kw)
    for name in ["'gh'", cls.__name__, *NEW]:
        assert name in str(e.value)
    App(lambda messages: "x", store=SqliteStore(":memory:"), mcp_servers=[server], **kw)


def test_other_servers_work_with_a_v02_store():
    server = MCPServer(name="web", url="https://mcp.example.com/mcp")
    assert App(lambda messages: "x", store=V02Store(), mcp_servers=[server]).mcp is not None
