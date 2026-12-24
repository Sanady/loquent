"""Agent for mcp.spec.ts: "book" calls ``web.book`` (approval, then questions), "wait_long" and
"survey" those tools, anything else ``gh.echo`` (the user has to connect first)."""

from loquent import NotConnected, ToolDeclined

HOTEL = 9007199254740993  # more than JavaScript can count


async def agent(messages, ctx):
    text = next(m.content for m in reversed(messages) if m.role == "user")
    try:
        if "book" in text:
            result = await ctx.mcp.call("web", "book", {"hotel_id": HOTEL}, approve=True)
        elif text in ("wait_long", "survey"):
            result = await ctx.mcp.call("web", text, {}, approve=True)
        else:
            result = await ctx.mcp.call("gh", "echo", {"text": "Hello from GitHub"})
    except ToolDeclined:
        yield "Okay, I won't."
    except NotConnected as e:
        yield e.connect()
    else:
        yield f"Result: `{result.text}`"
