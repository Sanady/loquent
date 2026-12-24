"""The app for mcp-model.spec.ts: a model that calls MCP tools, for two users with a password.

The model and the MCP servers are in mcp_servers.py. The other settings come from LOQUENT_*.
"""

import asyncio
import os
from pathlib import Path

import loquent
from loquent.auth import hash_password
from loquent.settings import Settings
from loquent.store.sqlite import SqliteStore


async def add_users() -> None:
    store = SqliteStore(Settings().store_url.removeprefix("sqlite:///"))
    await store.init()
    for name in ("alice", "bob"):
        await store.create_user(name, hash_password(f"{name}-password"))
    await store.close()


if __name__ == "__main__":
    # Known to mcp-model.spec.ts, which looks for them in all that the browser gets.
    os.environ["E2E_WEB_TOKEN"] = "e2e-web-header-token"
    asyncio.run(add_users())
    loquent.serve(
        os.environ["E2E_MODEL_URL"],
        model="fake",
        api_key="e2e-model-api-key",
        auth="password",
        mcp_config=Path(__file__).with_name("mcp_model.json"),
    )
