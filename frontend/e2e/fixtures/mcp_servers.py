"""The MCP servers for mcp.spec.ts, on three ports from ``sys.argv[1]`` up.

- port: ``web``, whose ``book`` tool needs approval and asks two questions, then a third;
  ``wait_long`` takes 20 seconds and ``survey`` asks 20 questions in one form, with a checkbox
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

LONG_FORM = {
    "type": "object",
    "properties": {
        f"q{i}": {"type": "string", "title": f"Question {i} " + "with a long title " * 8}
        for i in range(20)
    }
    | {"news": {"type": "boolean", "title": "Send me news"}},
}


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

    async def wait_long() -> str:
        await asyncio.sleep(20)
        return "Done after all"

    async def survey(ctx: Context) -> str | InputRequiredResult:
        if ctx.input_responses:
            return "Thanks"
        ask = ElicitRequestFormParams(message="A few questions.", requested_schema=LONG_FORM)
        return InputRequiredResult(
            input_requests={"form": ElicitRequest(params=ask)}, request_state="{}"
        )

    server.add_tool(book, name="book", structured_output=False)
    server.add_tool(wait_long, name="wait_long", structured_output=False)
    server.add_tool(survey, name="survey", structured_output=False)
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
