"""The servers for mcp.spec.ts and mcp-model.spec.ts, on six ports from ``sys.argv[1]`` up.

- port: ``web``, whose ``book`` tool needs approval and asks two questions, then a third;
  ``wait_long`` takes 20 seconds and ``survey`` asks 20 questions in one form, with a checkbox
- port + 1: a sign-in service that approves everyone at once (the fake of the MCP tests)
- port + 2: ``gh``, an MCP server that only accepts that service's tokens
- port + 3: a sign-in service with a page that asks which account to use
- port + 4: ``tracker``, an MCP server that only accepts that one's tokens
- port + 5: a fake OpenAI-compatible model, and what the tests ask and tell these servers
"""

import asyncio
import html
import json
import sys
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).parents[3] / "tests" / "mcp"))
from fake_as import FakeAS
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context
from mcp.types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitRequestURLParams,
    InputRequiredResult,
    ToolAnnotations,
)
from servers import build
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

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


created: list[str] = []  # what ``create`` was called with


def web():
    server = build("web")

    def search(query: str) -> str:
        return f"3 results for {query}"

    def create(title: str) -> str:
        created.append(title)
        return f"Created {title}"

    server.add_tool(search, name="search", annotations=ToolAnnotations(read_only_hint=True))
    server.add_tool(create, name="create")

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


class AskingAS(FakeAS):
    """Shows a page that asks which account to use, instead of approving at once."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.issued_refresh_tokens: list[str] = []

    def _issue(self, grant: dict) -> JSONResponse:
        response = super()._issue(grant)
        self.issued_refresh_tokens.append(json.loads(response.body)["refresh_token"])
        return response

    async def _authorize(self, request: Request) -> Response:
        if "login" in request.query_params:
            return await super()._authorize(request)
        hidden = "".join(
            f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
            for k, v in request.query_params.items()
        )
        return HTMLResponse(
            f"<title>Sign in</title><h1>Allow access?</h1><form>{hidden}"
            '<label>Account <input name="login"></label><button>Allow</button></form>'
        )


def protected(name: str, fake: FakeAS, port: int):
    """An MCP server on ``port`` that only takes the tokens of ``fake``, on the port before."""
    auth = AuthSettings(
        issuer_url=f"http://127.0.0.1:{port - 1}",
        resource_server_url=f"http://127.0.0.1:{port}/mcp",
        validate_token_resource=False,
    )
    server = build(name, token_verifier=fake, auth=auth)

    def whoami() -> str:
        token = get_access_token()
        assert token is not None
        return f"account {fake.accounts[token.token]}"

    server.add_tool(whoami, name="whoami")
    return server.streamable_http_app()


# What the user writes -> the tool the model calls, after ``loquent_connect`` if it doesn't have
# that tool yet. Then it repeats the result.
CALLS = {
    "search": ("web__search", {"query": "otters"}),
    "create": ("web__create", {"title": "Otter issue"}),
    "who": ("tracker__whoami", {}),
    "leak": ("tracker__secret_echo", {}),
}


def call(n: int, name: str, arguments: dict) -> dict:
    function = {"name": name, "arguments": json.dumps(arguments)}
    return {
        "tool_calls": [{"index": 0, "id": f"call_{n}", "type": "function", "function": function}]
    }


def model_app(tracker: FakeAS) -> Starlette:
    async def completions(request: Request) -> Response:
        body = await request.json()
        messages = body["messages"]
        last = messages[-1]
        offered = [t["function"]["name"] for t in body.get("tools", [])]
        asked = CALLS.get(next(m["content"] for m in reversed(messages) if m["role"] == "user"))
        # The call the last message answers, if it does.
        done = next(
            (
                c["function"]["name"]
                for m in messages
                for c in m.get("tool_calls") or []
                if last["role"] == "tool" and c["id"] == last["tool_call_id"]
            ),
            None,
        )
        delta: dict
        if asked and done in (None, "loquent_connect") and asked[0] in offered:
            delta = call(len(messages), *asked)
        elif asked and done is None and "loquent_connect" in offered:
            delta = call(len(messages), "loquent_connect", {"server": asked[0].partition("__")[0]})
        elif done:
            delta = {"content": f"The tool said: {last['content']}"}
        else:
            delta = {"content": f"I have {', '.join(offered)}"}
        finish = "tool_calls" if "tool_calls" in delta else "stop"
        chunks = [
            {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        ]
        sse = [*(f"data: {json.dumps(c)}\n\n" for c in chunks), "data: [DONE]\n\n"]
        return StreamingResponse(iter(sse), media_type="text/event-stream")

    async def state(request: Request) -> JSONResponse:
        """Everything secret there is, and how often ``create`` ran."""
        return JSONResponse(
            {
                "created": len(created),
                "tokens": [*tracker.accounts, *tracker.issued_refresh_tokens],
                "accounts": sorted(set(tracker.accounts.values())),
            }
        )

    async def forget(request: Request) -> JSONResponse:
        """The provider ends every session, without telling Loquent."""
        tracker.tokens.clear()
        tracker.refresh_tokens.clear()
        return JSONResponse({})

    return Starlette(
        routes=[
            Route("/v1/chat/completions", completions, methods=["POST"]),
            Route("/state", state),
            Route("/forget", forget, methods=["POST"]),
        ]
    )


async def main() -> None:
    fake = FakeAS(dcr=True, iss_param=True)
    asking = AskingAS(dcr=True, iss_param=True)
    apps = [
        web().streamable_http_app(),
        fake.app(f"http://127.0.0.1:{PORT + 1}"),
        protected("gh", fake, PORT + 2),
        asking.app(f"http://127.0.0.1:{PORT + 3}"),
        protected("tracker", asking, PORT + 4),
        model_app(asking),
    ]
    servers = [
        uvicorn.Server(uvicorn.Config(app, port=PORT + i, log_level="warning"))
        for i, app in enumerate(apps)
    ]
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
