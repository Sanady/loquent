"""The MCP servers for mcp.spec.ts, on three ports from ``sys.argv[1]`` up.

- port: ``web``, whose ``book`` tool needs approval and asks two questions, then a third
- port + 1: a sign-in service that approves everyone at once (the fake of the MCP tests)
- port + 2: ``gh``, an MCP server that only accepts that service's tokens
"""

import asyncio
import json
import sys
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).parents[3] / "tests" / "mcp"))
from fake_as import FakeAS
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context
from mcp.types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitRequestURLParams,
    InputRequiredResult,
)
from servers import build

PORT = int(sys.argv[1])
FORM = {
    "type": "object",
    "properties": {
        "city": {"type": "string", "title": "City"},
        "at": {"type": "string", "title": "Arrival", "format": "date-time"},
        "size": {"type": "string", "title": "Room", "enum": ["s", "l"],
                 "enumNames": ["Small", "Large"]},
        "email": {"type": "string", "title": "Email", "format": "email"},
    },
    "required": ["city", "at"],
}  # fmt: skip


def web():
    server = build("web")

    async def book(ctx: Context, hotel_id: int) -> str | InputRequiredResult:
        given = {k: r.model_dump(exclude_none=True) for k, r in (ctx.input_responses or {}).items()}
        if ctx.request_state is None:
            ask = {
                "form": ElicitRequest(
                    params=ElicitRequestFormParams(
                        message="Where to?\n<b>Two lines.</b>", requested_schema=FORM
                    )
                ),
                "link": ElicitRequest(
                    params=ElicitRequestURLParams(
                        message="Read the terms.", url=f"http://127.0.0.1:{PORT}/terms"
                    )
                ),
            }
            return InputRequiredResult(input_requests=ask, request_state=json.dumps(given))
        if ctx.request_state == "{}":
            sure = ElicitRequestFormParams(
                message="Final price: 42", requested_schema={"type": "object", "properties": {}}
            )
            return InputRequiredResult(
                input_requests={"sure": ElicitRequest(params=sure)},
                request_state=json.dumps(given),
            )
        return f"Booked {hotel_id}: {ctx.request_state} {json.dumps(given)}"

    server.add_tool(book, name="book", structured_output=False)
    return server


async def main() -> None:
    fake = FakeAS(dcr=True, iss_param=True)
    auth = AuthSettings(
        issuer_url=f"http://127.0.0.1:{PORT + 1}",
        resource_server_url=f"http://127.0.0.1:{PORT + 2}/mcp",
        validate_token_resource=False,
    )
    apps = [
        web().streamable_http_app(),
        fake.app(f"http://127.0.0.1:{PORT + 1}"),
        build("gh", token_verifier=fake, auth=auth).streamable_http_app(),
    ]
    servers = [
        uvicorn.Server(uvicorn.Config(app, port=PORT + i, log_level="warning"))
        for i, app in enumerate(apps)
    ]
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
