"""The app for users.spec.ts: sign-in for two users, and an agent that answers at length.

- text containing "slow": streams "part1 ", "part2 ", ... for 20 seconds
- any other text: replies "Noted: <text>"
"""

import asyncio

import loquent
from loquent.auth import hash_password
from loquent.settings import Settings
from loquent.store.sqlite import SqliteStore


async def agent(messages, ctx):
    content = messages[-1].content
    message = (
        content if isinstance(content, str) else " ".join(getattr(p, "text", "") for p in content)
    )
    if "slow" in message:
        for i in range(1, 201):
            await asyncio.sleep(0.1)
            yield f"part{i} "
        return
    yield f"Noted: {message}"


async def add_users() -> None:
    store = SqliteStore(Settings().store_url.removeprefix("sqlite:///"))
    await store.init()
    for name in ("alice", "bob"):
        await store.create_user(name, hash_password(f"{name}-password"))
    await store.close()


if __name__ == "__main__":
    asyncio.run(add_users())
    loquent.serve(agent, auth="password")
