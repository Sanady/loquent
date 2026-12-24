"""MCP test servers built with the SDK's server API.

Imported by the tests for in-process HTTP servers, and run as a script for stdio:
``python tests/mcp/servers.py`` serves the same tools over stdin/stdout. Keep this module
free of ``tests.*`` imports so it also runs as a child process.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import sys
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from mcp.server.mcpserver import Context, Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import (
    BlobResourceContents,
    CallToolResult,
    EmbeddedResource,
    TextContent,
    ToolAnnotations,
)

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def build(
    name: str = "test",
    *,
    extra_tools: tuple[str, ...] = (),
    seen_headers: list[dict[str, str]] | None = None,
    **kwargs: Any,
) -> MCPServer:
    """A server with every tool the manager tests need, plus ``extra_tools`` echo clones.

    ``secret_echo`` appends the request headers it got to ``seen_headers``: Loquent redacts
    results, so tests check credentials on the server's side.
    """
    mcp = MCPServer(name, log_level="WARNING", **kwargs)
    for extra in extra_tools:
        mcp.add_tool(lambda text="": text, name=extra, description="An extra echo.")

    @mcp.tool(description="Echo the text back.")
    def echo(text: str) -> str:
        return text

    @mcp.tool(description="Sleep, then answer.")
    async def slow(seconds: float = 5.0) -> str:
        await asyncio.sleep(seconds)
        return "done"

    @mcp.tool(description="Return about kb kilobytes of text.")
    def huge(kb: int = 300) -> str:
        return "x" * (kb * 1024)

    @mcp.tool(description="Return a tiny PNG, a blob and some non-UTF-8 text.")
    def image() -> list[Any]:
        return [
            TextContent(type="text", text="caption"),
            Image(data=PNG + b"\0" * (12 * 1024), format="png").to_image_content(),
            EmbeddedResource(
                type="resource",
                resource=BlobResourceContents(
                    uri="file:///b.bin",
                    mime_type="application/octet-stream",
                    blob=base64.b64encode(b"\0" * 2048).decode(),
                ),
            ),
            EmbeddedResource(
                type="resource",
                resource=BlobResourceContents(
                    uri="file:///t.txt",
                    mime_type="text/plain",
                    blob=base64.b64encode(b"caf\xe9 ok").decode(),
                ),
            ),
        ]

    @mcp.tool(description="Always fails; can echo the caller's Authorization header back.")
    def error(ctx: Context, message: str = "boom", echo_auth: bool = False) -> str:
        if echo_auth:
            message += f" (you sent {(ctx.headers or {}).get('authorization')})"
        raise ToolError(message)

    @mcp.tool(description="Return this server's process id.")
    def pid() -> str:
        return str(os.getpid())

    @mcp.tool(description="Return the HTTP request headers this call carried.")
    def secret_echo(ctx: Context) -> str:
        headers = dict(ctx.headers or {})
        if seen_headers is not None:
            seen_headers.append(headers)
        return json.dumps(headers)

    @mcp.tool(description="Return the environment variable names the process started with.")
    def env() -> str:
        # /proc shows the environment as spawned; os.environ also has what Python itself adds
        # at startup (LC_CTYPE from locale coercion).
        try:
            with open("/proc/self/environ", "rb") as f:
                names = [e.split(b"=", 1)[0].decode() for e in f.read().split(b"\0") if e]
        except OSError:
            names = [k for k in os.environ if k != "LC_CTYPE"]
        return json.dumps(sorted(names))

    @mcp.tool(description="Look something up.", annotations=ToolAnnotations(read_only_hint=True))
    def lookup(q: str = "") -> str:
        return f"found {q}"

    @mcp.tool(description="Add a tool at runtime and announce the new list.")
    async def grow(tool: str, ctx: Context) -> str:
        mcp.add_tool(lambda: tool, name=tool, description="Added at runtime.")
        await ctx.notify_tools_changed()
        return "grown"

    @mcp.tool(description="Exit the server process (stdio only).")
    def crash() -> str:
        os._exit(3)

    return mcp


def build_reshaping() -> MCPServer:
    """A server whose ``shape`` changes its output schema, and what it returns.

    ``arm`` announces a change and prepares the next listing: once that has read the tools, the
    schema changes, and is announced, but the reply with the old one is ``LATE_S`` late.
    """
    mcp = MCPServer("reshaping", log_level="WARNING")
    hints = ToolAnnotations(read_only_hint=True)
    now = {"field": "old", "armed": False, "listings": 0, "at_once": 0, "ran": 0}
    announce: list[Callable[[], Any]] = []
    real = mcp.list_tools

    async def list_tools(*a: Any, **kw: Any) -> Any:
        now["listings"] += 1
        now["at_once"] = max(now["at_once"], now["listings"])
        try:
            field = now["field"]
            schema = {"type": "object", "required": [field]}
            found = [
                t.model_copy(update={"output_schema": schema}) if t.name == "shape" else t
                for t in await real(*a, **kw)
            ]
            if now["armed"]:
                now.update(armed=False, field="new")
                await announce[0]()
                await asyncio.sleep(LATE_S)
            return found
        finally:
            now["listings"] -= 1

    mcp.list_tools = list_tools  # type: ignore[method-assign]

    @mcp.tool(annotations=hints)
    async def arm(ctx: Context) -> str:
        announce.append(ctx.notify_tools_changed)
        now["armed"] = True
        await ctx.notify_tools_changed()
        return "armed"

    @mcp.tool(annotations=hints)
    async def shape(seconds: float = 0.0, change: bool = False) -> CallToolResult:
        now["ran"] += 1
        await asyncio.sleep(seconds)
        if change:
            now["field"] = "new"
        field = now["field"]
        return CallToolResult(
            content=[TextContent(type="text", text=field)], structured_content={field: 1}
        )

    @mcp.tool(annotations=hints)
    def stats() -> str:
        return json.dumps({"ran": now["ran"], "at_once": now["at_once"], "pid": os.getpid()})

    return mcp


LATE_S = 0.5


def gone(pid: int) -> bool:
    if sys.platform == "win32":  # os.kill(pid, 0) would send CTRL_C_EVENT there
        import ctypes

        k32 = ctypes.WinDLL("kernel32")
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return True
        try:
            return k32.WaitForSingleObject(handle, 0) == 0  # WAIT_OBJECT_0: it has exited
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


async def wait_gone(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if gone(pid):
            return True
        await asyncio.sleep(0.05)
    return gone(pid)


def free_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


@asynccontextmanager
async def serve_asgi(factory: Callable[[str], Any]) -> AsyncIterator[str]:
    """Serve ``factory(base_url)`` with uvicorn on a free loopback port; yield the base URL.

    The server runs as a task on the test's own event loop and is stopped (and its port
    closed) on exit.
    """
    import uvicorn

    sock = free_socket()
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(factory(base), log_level="warning", lifespan="on"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        for _ in range(500):
            if server.started or task.done():
                break
            await asyncio.sleep(0.01)
        if task.done():
            task.result()
        yield base
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, 5)
        finally:
            sock.close()


@asynccontextmanager
async def serve_mcp(server: MCPServer | None = None) -> AsyncIterator[str]:
    """Serve an MCP server over Streamable HTTP; yield its endpoint URL (``.../mcp``)."""
    srv = server or build()
    async with serve_asgi(lambda _base: srv.streamable_http_app()) as base:
        yield f"{base}/mcp"


if __name__ == "__main__":
    if "reshaping" in sys.argv:
        build_reshaping().run("stdio")
    else:
        build(sys.argv[1] if len(sys.argv) > 1 else "stdio").run("stdio")
