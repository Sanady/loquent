"""SQLite init() upgrades release-1 databases in place."""

import aiosqlite

from loquent.store.sqlite import SqliteStore

# The release-1 schema: everything before user_prefs existed.
_RELEASE_1 = """
CREATE TABLE users (
    id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE threads (
    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, title TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    ord INTEGER NOT NULL DEFAULT 0);
CREATE TABLE runs (
    id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, status TEXT NOT NULL,
    created_at TEXT NOT NULL, heartbeat_at TEXT NOT NULL, finished_at TEXT, error TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0, superseded INTEGER NOT NULL DEFAULT 0);
CREATE TABLE events (
    run_id TEXT NOT NULL, seq INTEGER NOT NULL, is_input INTEGER NOT NULL, json TEXT NOT NULL,
    PRIMARY KEY (run_id, seq));
CREATE TABLE files (
    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, name TEXT NOT NULL,
    content_type TEXT NOT NULL, size INTEGER NOT NULL, created_at TEXT NOT NULL);
INSERT INTO users VALUES ('u1','alice','h','2026-01-01T00:00:00+00:00');
INSERT INTO threads VALUES ('t1','u1','keep me','2026-01-01T00:00:00+00:00',
    '2026-01-01T00:00:00+00:00',1);
"""


async def test_sqlite_init_adds_user_prefs_to_existing_db(tmp_path):
    path = str(tmp_path / "release1.db")
    async with aiosqlite.connect(path) as db:
        await db.executescript(_RELEASE_1)
        await db.commit()
    store = SqliteStore(path)
    await store.init()
    try:
        tables = {
            r[0]
            for r in await (
                await store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            ).fetchall()
        }
        assert "user_prefs" in tables
        assert (await store.get_user("u1")).username == "alice"
        assert (await store.get_thread("t1")).title == "keep me"
        assert await store.get_user_prefs("u1") == {}
        await store.set_user_prefs("u1", {"theme": "dark"})
        assert await store.get_user_prefs("u1") == {"theme": "dark"}
    finally:
        await store.close()


async def test_sqlite_init_adds_mcp_secrets_to_existing_db(tmp_path):
    path = str(tmp_path / "release1.db")
    async with aiosqlite.connect(path) as db:
        await db.executescript(_RELEASE_1)
        await db.commit()
    store = SqliteStore(path)
    await store.init()
    try:
        tables = {
            r[0]
            for r in await (
                await store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            ).fetchall()
        }
        assert "mcp_secrets" in tables
        assert (await store.get_user("u1")).username == "alice"
        await store.set_mcp_secret("app", "s", "tokens", "v")
        assert await store.get_mcp_secret("app", "s", "tokens") == "v"
    finally:
        await store.close()
