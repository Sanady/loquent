# Loquent

**Chat UI for any LLM or AI agent, in a few lines of Python.**

[![CI](https://github.com/Sanady/loquent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Sanady/loquent/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/loquent)](https://pypi.org/project/loquent/)
[![Python versions](https://img.shields.io/pypi/pyversions/loquent)](https://pypi.org/project/loquent/)
[![License](https://img.shields.io/github/license/Sanady/loquent)](https://github.com/Sanady/loquent/blob/main/LICENSE)

Loquent gives your LLM app or AI agent a polished, streaming chat interface: point it at a
Python function, an OpenAI-compatible API (OpenAI, Ollama, vLLM, LiteLLM) or any
[AG-UI](https://docs.ag-ui.com) endpoint, and `pip install loquent` is all the frontend you
need. It is an open-source alternative to Chainlit that speaks AG-UI, the open agent-to-UI
protocol, and lets the agent draw UI (approve/reject buttons, choices, forms) in the middle
of a conversation.

![Loquent chat UI in the light theme: a sidebar with the chat list, a streamed assistant reply, and an agent-drawn "Refund $42?" confirm widget with Approve and Reject buttons](https://raw.githubusercontent.com/Sanady/loquent/main/docs/assets/loquent-chat.png)

## Why Loquent

- **No lock-in.** Loquent talks to agents over AG-UI, the open protocol, so your agent code
  doesn't need to import Loquent (a plain function imports it only to draw widgets).
  Leaving costs nothing.
- **The agent can draw UI.** Mid-conversation it can ask the user to confirm, pick from a
  list or fill in a form, then continue with the validated answer.
- **Production defaults.** The server is stateless, so you can run several replicas behind a
  load balancer on a shared MongoDB. It refuses to serve the public without sign-in, keeps
  API keys on the server, and ships a strict Content Security Policy and CSRF protection.
- **No Node needed.** The wheel contains the prebuilt React UI. Threads, history, stop and
  regenerate, Markdown with code and math, four light and dark themes, optional password
  sign-in, and file uploads for agents written as Python functions all come with it.
- **Make it yours without forking.** Brand colors and custom CSS against a documented,
  versioned set of parts and tokens; an Appearance panel where users pick their own theme,
  accent and CSS; and plugins, written as React components or Web Components, that add
  buttons, wrap parts of the page and draw widgets for your agent's tools.

## Quickstart

```bash
pip install loquent
```

Python 3.11 or newer.

Pick whichever form fits what you already have. Each one serves the UI at
http://127.0.0.1:8000.

**A Python function.** An async generator of strings streams its reply; a plain
`async def` returning a string works too.

```python
# app.py
import loquent


async def agent(messages):
    yield "You said: "
    yield messages[-1].content


if __name__ == "__main__":
    loquent.serve(agent)
```

```bash
python app.py
# or use the CLI, which imports the function and serves it:
loquent serve app.py:agent
```

`messages` is the whole conversation as AG-UI message objects (each has `.role` and
`.content`). Add a second parameter, `ctx`, to get the [run context](#the-run-context).

**An OpenAI-compatible API.** Passing `--model` selects the OpenAI-compatible adapter,
which calls `<url>/chat/completions`:

```bash
export OPENAI_API_KEY=...
loquent serve https://api.openai.com/v1 --model gpt-4o --api-key-env OPENAI_API_KEY
```

`--api-key-env` takes the *name* of an environment variable, so the key never appears in
your shell history or process list. You can also set `LOQUENT_API_KEY` instead. The key
stays on the server and never reaches the browser. The same works for any compatible server
(vLLM, Ollama, LiteLLM, and so on).

**Any AG-UI endpoint.** A URL without `--model` is treated as an AG-UI agent and proxied as
is:

```bash
loquent serve http://localhost:9000/agent
```

`loquent serve TARGET` accepts a URL, `path/to/file.py:attr` or `package.module:attr`. Run
`loquent serve --help` for all flags.

## Coming from Chainlit?

Chainlit's repository was archived on 2026-10-15. If you are looking for a maintained
successor for a Chainlit app, most concepts map directly. Loquent is an independent project,
not affiliated with Chainlit.

| Chainlit | Loquent |
|---|---|
| `chainlit run app.py` | `loquent serve app.py:agent` |
| `@cl.on_message` handler | A plain function, `async def agent(messages, ctx)`, usually an async generator. It receives the whole conversation, not just the new message. |
| `cl.Message(...).send()`, `stream_token` | `yield "some text"` streams it; returning a string also works. |
| `cl.Step` | Yield AG-UI `StepStartedEvent` / `StepFinishedEvent` (shown as collapsible activity rows), or leave steps out. |
| `cl.AskUserMessage`, `cl.AskActionMessage` | `yield ui.ask(Confirm(...))`, `Select(...)` or `Form(...)`. The answer arrives in `ctx.answer` on the next call (see [the round trip](#interactive-widgets)). |
| Data layer (persisting threads) | Built in: SQLite by default, MongoDB with `LOQUENT_STORE_URL`, or your own `store=` object. |
| `@cl.password_auth_callback` | `loquent serve --auth password`, with users created by `loquent user add` (Argon2 hashes in the store). |
| Other auth callbacks (header auth, custom logic) | A custom `authenticator=` object (see [Extending Loquent](#extending-loquent)). |
| Files attached to a message | `ctx.files`, each with `name`, `content_type`, `size` and an async `read()`. |
| Theme and branding in the config file, `custom_css`, `public/theme.json` | Four built-in [themes](#themes), plus `app_name`, `logo_path`, `theme`, `custom_css_path` and `hide` (see [Moving a Chainlit theme](#moving-a-chainlit-theme)). |
| `@cl.on_mcp_connect` and `config.toml`'s `[features.mcp]`: users add servers in the chat, and your handler lists and calls the tools through the session | A [config file](#mcp-servers) of servers that you choose. Loquent offers their tools to the model, runs the calls, and asks the user before running a tool unless its server marks it read-only or you set it to run by itself. A Python function calls them with `ctx.mcp`. |
| Custom elements (JSX in `public/elements`) | [Plugins](#plugins): React components or Web Components in `plugins_dir`, with no build step. |

A step, as a plain function:

```python
from ag_ui.core import StepFinishedEvent, StepStartedEvent


async def agent(messages):
    yield StepStartedEvent(step_name="Looking up the order")
    order = await find_order(messages[-1].content)  # your code
    yield StepFinishedEvent(step_name="Looking up the order")
    yield f"Order {order.id} shipped on {order.shipped_on}."
```

Two differences to plan for:

- **An ask ends the run.** Chainlit's `await cl.AskActionMessage(...).send()` pauses your handler
  until the user answers. In Loquent, `yield ui.ask(...)` ends the run, and your function is
  called again with the answer. Keep side effects behind the `ctx.answer` check.
- **No session object.** There is no `cl.user_session`. Key any state you keep by
  `ctx.thread_id` or `ctx.user.id`.

What release 1 does not have yet, among others:

- lifecycle hooks such as `@cl.on_chat_start`, welcome messages and starters
- chat settings and chat profiles (`cl.ChatSettings`)
- message feedback
- audio
- rich elements such as `cl.Image`, `cl.Pdf` and `cl.Plotly`, and a file-request widget
  like `cl.AskFileMessage`
- OAuth/OIDC sign-in and Postgres storage
- built-in adapters for agent frameworks (LangGraph, Pydantic AI, OpenAI Agents SDK);
  frameworks that already expose an AG-UI endpoint work today through its URL
- an importer for threads stored by Chainlit

## Use with OpenAI, Ollama, vLLM and AG-UI agents

Agents behind a URL (the OpenAI-compatible and AG-UI adapters below) don't take file
attachments, so the UI hides the attach button for them. To accept uploads, write the agent
as a [plain Python function](#a-plain-python-function-any-sdk-or-framework) or a
[custom adapter](#a-custom-adapter) and read them from `ctx.files`.

### OpenAI or any OpenAI-compatible API

The [quickstart](#quickstart) shows the command line. From Python, the same settings are
keyword arguments:

```python
import os

import loquent

loquent.serve("https://api.openai.com/v1", model="gpt-4o", api_key=os.environ["OPENAI_API_KEY"])
```

Any server that implements `/chat/completions` with streaming works the same way: change the
base URL and the model name.

### Ollama (local LLMs)

Ollama serves an OpenAI-compatible API at `http://localhost:11434/v1` and needs no API key:

```bash
ollama pull llama3.2
loquent serve http://localhost:11434/v1 --model llama3.2
```

If the model you pull has no tool support, add `--no-widgets`
([why](#interactive-widgets)):

```bash
loquent serve http://localhost:11434/v1 --model llama3.2 --no-widgets
```

### vLLM

vLLM's OpenAI-compatible server is under `/v1`. Its default port, 8000, is also Loquent's,
so move one of them:

```bash
vllm serve Qwen/Qwen2.5-7B-Instruct --port 8001
loquent serve http://localhost:8001/v1 --model Qwen/Qwen2.5-7B-Instruct --no-widgets
```

vLLM rejects requests with tools unless it was started with `--enable-auto-tool-choice`
and a `--tool-call-parser` that fits the model ([why that matters](#interactive-widgets)).
Start it that way and drop `--no-widgets` to get the widgets. If you started vLLM with
`--api-key`, pass the key with `--api-key-env`.

### Any AG-UI agent (LangGraph, Pydantic AI and others)

Run your agent behind an AG-UI endpoint and point Loquent at the URL:

```bash
loquent serve http://localhost:9000/agent
```

LangGraph, Pydantic AI and other frameworks expose an AG-UI endpoint through their own
AG-UI adapters; follow their docs to serve one. Loquent proxies the events as they stream
and declares the widget tools as AG-UI frontend tools, so an agent that calls them gets
the user's answer back as a tool result.

### A plain Python function (any SDK or framework)

Anything you can call from Python works: wrap it in a function. Here with the OpenAI SDK
(`pip install openai`):

```python
# app.py
from openai import AsyncOpenAI

import loquent

client = AsyncOpenAI()  # reads OPENAI_API_KEY


async def agent(messages):
    history = [
        {"role": m.role, "content": m.content}
        for m in messages
        if m.role in ("user", "assistant") and isinstance(m.content, str)
    ]
    stream = await client.chat.completions.create(model="gpt-4o", messages=history, stream=True)
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content


if __name__ == "__main__":
    loquent.serve(agent)
```

Sync functions and sync generators work too; Loquent runs them in a worker thread so they
never block the server.

## Loquent vs Chainlit, Gradio and Open WebUI

How Loquent compares with other ways to put a chat UI on an LLM. Claims about other projects
are kept conservative; "—" means we haven't verified it.

| | Loquent | Chainlit | Gradio `ChatInterface` | Open WebUI |
|---|---|---|---|---|
| What it is | Python library: a chat UI for your agent or model | Python framework for chat apps | Chat component of the Gradio library | Self-hosted chat application |
| Install | `pip install loquent` | `pip install chainlit` | `pip install gradio` | `pip install open-webui` or Docker |
| Agent-drawn UI (confirm, select, form) | Yes | Ask messages (text, actions, files) | — | — |
| AG-UI protocol | Yes | — | — | — |
| Multiple replicas | Yes (shared MongoDB) | — | — | Yes (Postgres + Redis) |
| Self-hosted auth | Password, or your own authenticator | Password, OAuth and header callbacks | Basic username/password | Built-in user accounts |
| Maintenance status | Active (alpha) | Archived 2026-10-15 | — | — |

## Interactive widgets

Loquent declares its widget tools as frontend tools on every run: the three built-in ones,
`loquent_confirm`, `loquent_select` and `loquent_form`, plus any your plugins declare (see
[Widget tools](#widget-tools) and [Asking a plugin widget from a Python
agent](#asking-a-plugin-widget-from-a-python-agent)). Any agent that supports AG-UI frontend
tools, an OpenAI-compatible model included, can call them like ordinary tools. Plain functions
get a shortcut: yield `ui.ask(...)`.

Some backends reject tools outright (Ollama models without tool support, vLLM without auto
tool choice). Turn the widget tools off with `--no-widgets` (`LOQUENT_WIDGETS=false`,
`widgets=False`): no tools are sent and the UI is told widgets are off. Even with widgets
on, if an OpenAI-compatible endpoint answers HTTP 400 to a request that carried tools, the
adapter retries it once without tools and logs a warning on the `loquent.adapters` logger.

```python
from loquent import ui
from loquent.ui import Confirm, Form, Select


async def agent(messages, ctx):
    answer = ctx.answer
    if answer and answer.key == "refund":
        if answer.value == {"confirmed": True}:
            issue_refund(42)
            yield "Refunded."
        else:
            yield "OK, no refund."
        return

    if "refund" in messages[-1].content:
        yield "Let me check that order. "
        yield ui.ask(Confirm("Refund $42?", key="refund"))
        return

    yield "How can I help?"
```

The widgets:

| Widget | Example | `answer.value` |
|---|---|---|
| `Confirm(message, key=None, confirm_label="Approve", reject_label="Reject")` | `Confirm("Refund $42?", key="refund")` | `{"confirmed": True}` or `{"confirmed": False}` |
| `Select(message, options, multiple=False, key=None)` | `Select("Which plan?", ["basic", ("pro", "Pro plan")], key="plan")` | `{"value": "pro"}`, or `{"values": [...]}` with `multiple=True` |
| `Form(message, schema, key=None)` | `Form("Shipping address", {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}, key="addr")` | `{"values": {"city": "Lisbon"}}` |

`Select` takes 1 to 20 options; each is a string or a `(value, label)` pair, and values must
be unique. A `Form` schema is a flat JSON Schema object whose fields are `string`, `number`,
`integer`, `boolean`, or a non-empty `enum` of strings, and every name in `required` must be
one of its `properties`. Both raise `ValueError` when constructed with anything else, since
the UI couldn't display it. Loquent validates every answer against its widget before your
agent sees it.

How the round trip works:

1. `yield ui.ask(...)` sends the widget to the UI and **ends the run**. Your generator is
   closed at that point.
2. When the user answers, Loquent calls your function again with the full history, which now
   includes the answer.
3. `ctx.answer` returns the answer when the last message answers a widget, and `None`
   otherwise. It has `.key` (the `key` you passed), `.tool` (the widget tool name) and
   `.value`.

There is no replay or resume magic. Each call runs your function from the top, so code
before the `ask` runs once per call: in the example above, "Let me check that order." is
produced by the first call only, and `issue_refund` runs only in the second. Keep side
effects behind the `ctx.answer` check, as the example does.

### The run context

The optional second parameter, `ctx`, also carries:

- `ctx.thread_id` and `ctx.run_id`
- `ctx.user`: the user, as a `PublicUser` with `.id` and `.username` (never the password
  hash). With `auth=none` it is the single local user.
- `ctx.files`: attachments on the latest message, each with `name`, `content_type`, `size`
  and an async `read()`
- `ctx.mcp`: the [MCP servers](#mcp-tools-from-a-python-function), or `None`
- `ctx.forwarded_props`: `{"user": ..., "headers": ..., "query": ...}`. `query` is the page's
  URL query string, and `headers` holds the request headers listed in `forward_headers`.

## MCP servers

Give your agent the tools of [MCP](https://modelcontextprotocol.io) servers. Loquent connects to
the servers, offers their tools to the model and runs the calls on the server. It asks the user
before running a tool, unless its server marks it read-only or you've set it to run by itself. Models behind a URL (OpenAI-compatible or AG-UI) and custom
adapters are offered the tools as `<server>__<tool>`. A plain Python function calls them itself,
with [`ctx.mcp`](#mcp-tools-from-a-python-function).

```bash
pip install "loquent[mcp]"
```

A small server to try it with:

```python
# bookshop.py
from mcp.server import MCPServer
from mcp.types import ToolAnnotations

mcp = MCPServer("Bookshop", log_level="WARNING")


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def search_books(query: str) -> str:
    """Search the catalog by title."""
    return "\n".join(t for t in ("Dune", "Neuromancer") if query.lower() in t.lower())


@mcp.tool()
def order_book(title: str) -> str:
    """Order a book."""
    return f"Ordered {title}."


if __name__ == "__main__":
    mcp.run()
```

List it in a config file, `mcp.json`:

```json
{
  "mcpServers": {
    "shop": { "command": "python", "args": ["bookshop.py"] }
  }
}
```

Check it, then serve it:

```bash
loquent mcp check --mcp mcp.json
loquent serve https://api.openai.com/v1 --model gpt-4o --api-key-env OPENAI_API_KEY --mcp mcp.json
```

`loquent mcp check` connects to every server and lists its tools, each with its
[rule](#which-calls-need-approval):

```text
shop  ok, 2 tools
  auto  search_books  marked read-only by the server
  ask   order_book    not marked read-only by the server
```

If there is no `python` on your `PATH`, write `python3` or the full path of the interpreter as the
`command`.

The check sees only the config file and the `LOQUENT_*` variables, so run it with the app's
environment. It knows nothing of `mcp_servers=` or of settings passed to `App(...)`. Its exit code
is 0 when all is well, 1 when a server failed, and 2 when the configuration is wrong.
For servers that take each user's own account it only looks up the sign-in service.

### The config file

Pass the file with `--mcp PATH`, `mcp_config=` or `LOQUENT_MCP_CONFIG`. It is read at startup.
A server name is a lowercase letter followed by up to 31 lowercase letters, digits, `-` or `_`.
It can't contain `__`, which separates it from the tool's name in what the model sees. Keys that
Loquent doesn't know are refused, and so is `disabled`: to turn a server off, remove it.

| Key | Default | What it does |
|---|---|---|
| `command` | | Program to start; Loquent talks to it over stdin and stdout. Set this or `url`. |
| `type` | | Not needed, but accepted because other apps' files have it: `stdio` with `command`; `http` or `streamable-http` with `url`. `sse`, the older transport, is not supported. |
| `args` | `[]` | Its arguments. |
| `env` | `{}` | Its environment variables. It gets these and `PATH`, but nothing else of Loquent's own environment (on Windows, also a few system variables). |
| `url` | | Address of a Streamable HTTP server. `https` only, except on loopback. |
| `headers` | `{}` | Headers for every request. Not together with `auth`. |
| `auth` | none | How to sign in to a `url` server; see [below](#signing-in-to-a-server). |
| `approval` | unset | `auto`, `ask` or `deny`, for the tools no other rule decides on. |
| `tools` | `{}` | Lists of tool names under `deny`, `ask` and `allow`, with `*` and `?` as wildcards. Case counts. |
| `timeout_s` | `60` | Longest wait for connecting, and for a call, in seconds. |
| `max_result_kb` | `100` | Largest tool result given to the model; the rest is cut off. |

`${VAR}` takes a value from the environment, so that secrets stay out of the file. It works in
`env`, `url`, `headers`, `auth.headers`, `auth.client_id` and `auth.client_secret`, not in
`command` or `args`. A variable that isn't set stops the app from starting. For a literal
`${VAR}`, write `$${VAR}`.

In Python, pass the servers to `App`. Servers from the file and from `mcp_servers=` are used
together:

```python
import os
from collections import Counter

from loquent import App, HeaderAuth, MCPServer

calls: Counter[str] = Counter()


async def fifty_a_day(user, server, tool) -> bool:
    """At most 50 tool calls per user (in this process, until it restarts)."""
    who = user.id if user else ""
    calls[who] += 1
    return calls[who] <= 50


search = MCPServer(
    name="search",
    url="https://search.example.com/mcp",
    auth=HeaderAuth(headers={"Authorization": f"Bearer {os.environ['SEARCH_TOKEN']}"}),
    tools={"deny": ["delete_*"]},
)

app = App(agent, mcp_servers=[search], tool_limiter=fifty_a_day)
```

### Signing in to a server

**Fixed headers**, the same for every chat user:

```json
{
  "mcpServers": {
    "search": {
      "url": "https://search.example.com/mcp",
      "auth": {
        "type": "headers",
        "headers": { "Authorization": "Bearer ${SEARCH_TOKEN}" }
      }
    }
  }
}
```

**OAuth for the app:** one service account that all chat users share (client credentials).

```json
{
  "mcpServers": {
    "crm": {
      "url": "https://crm.example.com/mcp",
      "auth": {
        "type": "oauth",
        "for": "app",
        "client_id": "${CRM_CLIENT_ID}",
        "client_secret": "${CRM_CLIENT_SECRET}",
        "issuer": "https://login.example.com"
      }
    }
  }
}
```

`issuer` is optional here, but set it: the client secret then goes only to that sign-in service.
`scope` and `token_endpoint_auth_method` (`client_secret_basic`, the default, or
`client_secret_post`) are optional.

**OAuth for each user:** everyone connects their own account.

```json
{
  "mcpServers": {
    "tracker": {
      "url": "https://tracker.example.com/mcp",
      "auth": { "type": "oauth", "for": "user", "scope": "issues:read issues:write" }
    }
  }
}
```

This needs:

- `LOQUENT_PUBLIC_URL`, the address users open, such as `https://chat.example.com`. Sign-ins come
  back to `<public_url>/api/mcp/oauth/callback`; that is the redirect URL to give the provider if
  it asks for one.
- `LOQUENT_SECRET_KEY`, which encrypts the tokens (see [below](#mcp-and-secret_key)).
- no `insecure_no_auth` without a sign-in (`auth="none"`): every visitor would share one account.

Without a `client_id`, Loquent introduces itself to the provider, by a client metadata document
(when `public_url` is `https`) or by dynamic registration. If the provider supports neither,
register Loquent there and set `auth.client_id`, plus `auth.client_secret` if you get one.

**`auth.issuer`** names the sign-in service you trust, so that a server can't quietly send your
users or your client secret elsewhere. For servers with an account per user it is required:

- together with `auth.client_secret`
- when the provider doesn't advertise support for the `iss` parameter (RFC 9207), or when the
  sign-in service has a private IP address

You don't have to look it up: `loquent mcp check` prints the line to add in each of these cases. It
takes it from what the MCP server says, so make sure that it names the service you expect before you
add it. If the address holds a value from `${VAR}`, it is a secret, so the check describes what to
enter instead. For these servers, the check never sends the client secret anywhere.

**Anything else:** in Python, `auth=` also takes your own `httpx2.Auth` object (from `httpx2`, the
HTTP client of the MCP SDK, not from `httpx`).

### Which calls need approval

The first rule that fits decides:

1. The tool matches `tools.deny`: it is never offered.
2. It matches `tools.ask`: the user is asked.
3. There is a `tools.allow` list and the tool isn't on it: never offered.
4. The server has an `approval`: that applies.
5. The server marks the tool as read-only: it runs by itself.
6. Otherwise the user is asked.

**An allow list doesn't approve anything.** It only limits which tools are offered. To let tools
run by themselves, set `approval`:

```json
{
  "mcpServers": {
    "tracker": {
      "url": "https://tracker.example.com/mcp",
      "approval": "auto",
      "tools": {
        "allow": ["search_*", "get_*", "create_issue"],
        "ask": ["create_issue"]
      }
    }
  }
}
```

Here searching runs by itself, `create_issue` asks, and everything else is out of reach.

- The approval card shows the exact arguments. One approval covers that one call, on that server
  and with the account that was connected when the card was shown. There is no "always allow".
- Retry and Regenerate ask again.
- Arguments of more than 100,000 characters can't be approved, so the call fails.
- Rule 5 trusts what the server says about its own tools. Loquent keeps the list of tools for up
  to 5 minutes, so it can act on an old mark for that long. `ask` and `deny` in your
  configuration always apply.
- With [widgets](#interactive-widgets) off, nobody can be asked, so tools that need approval
  aren't offered.

### Connections

While a user hasn't connected their account, the model is offered a `loquent_connect` tool instead
of that server's tools. When it calls that, the chat shows a Connect card. The user signs in at the provider, comes back to the chat, and the reply goes on. The **Connections**
button in the header lists these servers, to connect or disconnect them at any time.
Disconnecting deletes the user's tokens from the store and asks the provider to revoke them.

### Questions from a server

A tool can ask the user for more (elicitation): a flat form, or an `https` page to open. The chat
shows the question as a card, and the call goes on with the answer. Loquent supports the way of
the MCP 2026-07-28 specification, where the question is the result of the call, and at most 5
questions per call. Sampling and roots are not supported.

### MCP tools from a Python function

A function gets the servers in `ctx.mcp` (`None` when there are none). It is for `async`
functions only.

```python
from loquent import NotConnected, ToolDeclined


async def agent(messages, ctx):
    try:
        found = await ctx.mcp.call("shop", "search_books", {"query": messages[-1].content})
        if found.is_error or not found.text:
            yield "I found nothing."
            return
        title = found.text.splitlines()[0]
        order = await ctx.mcp.call("shop", "order_book", {"title": title}, approve=True)
    except ToolDeclined:
        yield "Okay, I won't order it."
    except NotConnected as e:
        yield e.connect()  # shows the Connect card and ends the reply
    else:
        yield order.text
```

- `approve=True` shows the approval card when the call needs one. Without it, the call raises
  `ApprovalRequired`; `yield e.request` shows the card.
- **The function runs again from the top** after each card. Calls that were completed return their
  stored result and don't run twice. Text you yield before a call that pauses is shown again, so
  yield it after the call.
- A call is recognised by its server, tool and arguments. If the arguments differ on every run
  (a time, a random id), give the call a name with `key="log"`. In a loop, use a key per item,
  such as `key=f"mail-{address}"`. Under the same key, changed arguments are ignored until the
  user's next message.
- Calls run one at a time, also inside `asyncio.gather`.
- `await ctx.mcp.tools()` lists the tools. `resources(server)`, `read(server, uri)`,
  `prompts(server)` and `prompt(server, name, arguments)` give the rest; they are fetched anew
  every time the function runs.

### Limits and logs

- `max_tool_steps` limits the tool calls in one run (10 by default).
- `tool_limiter=` is your own limit: `async (user, server, tool) -> bool`, called before each
  call. After `False` the model is told that it is rate limited. If your function raises, the
  call is refused.
- Neither counts the resources and prompts a function reads through `ctx.mcp`.
- Each call is logged on the `loquent.mcp` logger with its server, tool, user, duration and
  outcome, but not its arguments. The level is `INFO`, so turn that on, for example with
  `logging.basicConfig(level=logging.INFO)`. What a `command` server writes to stderr is logged
  at `DEBUG`.

**A call can run twice in one case.** If Loquent crashes, or stalls for more than 30 seconds,
during a call, it can't know whether the call went through. The reply is marked as interrupted,
and Retry may make the same call again, after asking again if it needs approval.

### What is masked

Loquent replaces secrets with `***` in tool results, tool descriptions, errors and logs:

- every value that came from `${VAR}`
- `client_secret`, OAuth tokens and a password in `url`
- other headers, `env` values and `url` query values, but only if their name is `cookie` or
  contains `token`, `key`, `secret`, `password` or `auth`

That includes secrets that are escaped, as in JSON, a Python traceback or a URL, whichever
characters the program that wrote them escapes. In the log of a `command` server's stderr it also
includes secrets written in UTF-16, in the system's own encoding or in a common Windows code page.

Of a secret with several lines, each line of 8 characters or more is also masked by itself, in tool
results too. If the secret is a whole file, that can be ordinary text: with a Kubernetes config in
`${KUBECONFIG_DATA}`, every `apiVersion: v1` becomes `***`.

A line on a `command` server's stderr that could be the start of a secret with several lines is
held back. It appears in the log only when the next line arrives and doesn't go on with that
secret, or when the server exits.

Not masked:

- names of tools and what is in their input schemas, because calls need them as they are
- secrets in another encoding, such as base64 (only Basic credentials are) or HTML (`&amp;`)
- lines shorter than 8 characters of a secret with several lines, when they appear without the rest
- values shorter than 4 characters
- other values you write into the file or into Python code
- with your own `httpx2.Auth`, a secret it sends in the address or in another header than
  `Authorization`

### MCP and `secret_key`

`secret_key` encrypts the users' tokens in the store, and signs open approvals and questions. Use
a long random value, and the same one on every replica.

- **Without one**, servers with an account per user are refused at startup. For the others,
  approvals that are open when the app restarts ask again, and open questions expire.
- **When you change it**, everyone is disconnected and has to connect again. Open approvals ask
  again, and open questions expire.

### MCP security notes

- **Only add servers you trust.** A hostile server can send users to a sign-in page of its own,
  make Loquent look up internal host names, and put misleading text in its answers.
- **Tool output is untrusted input for the model.** A web page or an issue that a tool reads can
  contain instructions, and the model may follow them (prompt injection). Keep `ask` on tools
  that send, change or delete something, and be careful with `approval: "auto"`.
- **A `command` server is a program with the rights of Loquent.** It can read the same files.
- **Tokens stay on the server.** They are encrypted in the store (AES-256-GCM) and never sent to
  the browser.
- **CSS can cover the approval cards**, whether it is yours, a plugin's or a user's own, so it
  must come from a source you trust. The Approve, Connect and question cards take their style from
  tokens only; other CSS doesn't reach inside them.

## Mounting in FastAPI

`loquent.App` is an ASGI app, so you can mount it into an existing FastAPI or Starlette
application:

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI
from loquent import App

from my_project.agent import agent

chat = App(agent, app_name="Support")


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with chat.lifespan():  # mounted apps don't get lifespan events; run it here
        yield


api = FastAPI(lifespan=lifespan)
api.mount("/chat", chat)
```

The UI is then served at `/chat/`. The mount prefix is picked up automatically. `App`
accepts every [setting](#settings) as a keyword argument. Without the `lifespan` hook the
store still opens lazily on the first request; the hook adds a clean shutdown.

`loquent.serve` and `loquent serve` refuse to bind a public address with `auth=none`. When
you run `App` under your own server (uvicorn, gunicorn), `App` still protects itself: with
`auth=none` it answers `403 {"error": "forbidden"}` to every API request from a client that
is not on loopback (`127.0.0.0/8`, `::1`), unless you set `insecure_no_auth=True`. Starlette's
`TestClient` (host `testclient`) counts as local. Behind a reverse proxy this check is only
as good as the client address the proxy reports, so use `auth="password"` there (see
[Security defaults](#security-defaults)). With `auth="password"`, `App(...)` raises
`InsecureConfigError` unless `secret_key` is set, so every worker signs sessions with the same key.

## Storage

Threads, runs, events and users go to SQLite by default (`./loquent.db`), with no setup.
Uploaded files go to `./loquent-files`.

For production, or for more than one replica, use MongoDB:

```bash
pip install "loquent[mongo]"
export LOQUENT_STORE_URL="mongodb://user:pass@db.example.com:27017"
loquent serve app.py:agent
```

Loquent uses a database named `loquent` on that server and creates its indexes on startup.
You can also pass the URL with `--store URL`, or as `store_url=` in Python.

## Sign-in

By default there is no sign-in, which is allowed only on localhost: Loquent binds only to
localhost and serves only loopback clients. To require a username and password:

```bash
export LOQUENT_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
loquent user add alice          # prompts for the password twice
loquent serve app.py:agent --auth password
```

`loquent user add` writes to the store in `LOQUENT_STORE_URL` (or `--store URL`), so run it
against the same store as the server. Password mode refuses to start without
`LOQUENT_SECRET_KEY`, which signs the session cookies. Passwords are hashed with Argon2.

The session cookie is `SameSite=Lax`, so browsers don't send it to a Loquent embedded in an
iframe on another site. In release 1, password sign-in therefore doesn't work for
cross-site embeds; embed it on the same site, or put your own sign-in in front of it (see
[Extending Loquent](#extending-loquent)).

## Security defaults

- **No accidental public servers.** With `auth=none`, Loquent refuses to bind to anything
  but localhost, and answers `403 forbidden` to API requests from any client that is not on
  loopback (`127.0.0.0/8`, `::1`), unless you pass `--insecure-no-auth`
  (`insecure_no_auth=True`). **Behind a reverse proxy, use `--auth password`**, and don't
  rely on `auth=none` there. The loopback rule judges the client address the proxy reports, so it protects you only if the
  proxy sets or appends the real client IP in `X-Forwarded-For`. A proxy on the same host
  that sends no `X-Forwarded-For` (nginx `proxy_pass` adds none by default) makes every
  visitor look like `127.0.0.1`, and a trusted proxy that passes a client-supplied
  `X-Forwarded-For` through unmodified lets clients spoof their address, `127.0.0.1`
  included.
- **API keys stay on the server.** Backend URLs and keys are never sent to the browser.
- **Signed file URLs.** Uploads are never public. The UI fetches them through signed URLs
  that expire after 5 minutes.
- **Strict Content Security Policy.** Scripts load only from the app's own origin, and
  framing is denied unless you list origins in `frame_ancestors`.
- **CSRF protection.** In password mode every state-changing request must carry the
  session's CSRF token in the `X-Loquent-CSRF` header. In `auth=none` mode, every non-GET
  `/api` request must still send an `X-Loquent-CSRF` header, with any value. JSON bodies
  must be sent as `Content-Type: application/json` in both modes. The built-in UI does all
  of this. If you write your own client against the API, send the header too or you will
  get `403 csrf`.
- **Upload limits.** Size and type are limited by `max_upload_mb` and
  `allowed_upload_types`.
- **Behind a TLS proxy**, list the proxy's address with `--forwarded-allow-ips` (or
  `LOQUENT_FORWARDED_ALLOW_IPS`) so client addresses and the `https` scheme come from the
  `X-Forwarded-*` headers. Only `127.0.0.1` is trusted by default, so a proxy on the same
  host is trusted without configuration.

## Deployment

The server keeps no session state in memory: run events are written to the store as they
stream, and a client that reconnects, even to another replica, replays them and follows
the run to the end. To run several replicas:

- use a shared store (MongoDB); SQLite is a single-process file
- set the **same** `LOQUENT_SECRET_KEY` on every replica (and every worker, e.g. with
  `gunicorn -w N`). Without it each process signs sessions and file URLs with its own random
  key, so they fail on the other processes.
- point `LOQUENT_FILES_DIR` at storage every replica can read, such as a shared volume
- sign users in with `--auth password` or your own authenticator: replicas sit behind a
  load balancer, where `auth=none` is not safe (see [Security defaults](#security-defaults))

Also:

- **Health check:** `GET /healthz` returns `{"status": "ok"}`, or `503` when the store is
  unreachable. It lives under `root_path` (and under the mount prefix): with
  `--root-path /chat` it is `GET /chat/healthz`.
- **Sub-path hosting:** set `--root-path /chat` (`LOQUENT_ROOT_PATH`) to serve the app
  under a prefix, for example behind a proxy that forwards `/chat/` unchanged. When you
  mount `App` in FastAPI or Starlette, the mount prefix is picked up automatically.

<a id="theming-and-branding"></a>

## Themes

The chat UI ships four themes, and carries no Loquent branding. All four meet WCAG AA contrast,
load only their own self-hosted fonts, and share one structure, so your CSS works in each.

| Graphite (`graphite`, light, the default) | Graphite Dark (`graphite-dark`) |
|---|---|
| ![The Loquent chat UI in the Graphite theme: chalk-white page, warm grey sidebar and an indigo Approve button](https://raw.githubusercontent.com/Sanady/loquent/main/docs/assets/theme-graphite.png) | ![The Loquent chat UI in the Graphite Dark theme: charcoal surfaces with a periwinkle accent](https://raw.githubusercontent.com/Sanady/loquent/main/docs/assets/theme-graphite-dark.png) |
| **Editorial** (`editorial`, light) | **Midnight** (`midnight`, dark, the default dark theme) |
| ![The Loquent chat UI in the Editorial theme: warm paper, serif headings and a terracotta Approve button](https://raw.githubusercontent.com/Sanady/loquent/main/docs/assets/theme-editorial.png) | ![The Loquent chat UI in the Midnight theme: deep navy surfaces with an electric-teal accent](https://raw.githubusercontent.com/Sanady/loquent/main/docs/assets/theme-midnight.png) |

Pick which themes users may choose, and the one they start with:

```python
loquent.serve(agent, themes=["graphite", "midnight"], default_theme="system")
```

- **`themes`** lists the themes users may pick in the Appearance panel, in display order (all
  four by default).
- **`default_theme`** is the starting theme. The default, `system`, follows the device's
  light/dark setting within `themes` (`graphite` and `midnight` by default); with a
  `theme.background` it follows your background's scheme instead.
- **Previews:** open `/?theme=editorial` to see a theme without changing any setting. It works
  only for ids in `themes`, is never stored, and is meant for previews and screenshots.

The [design system](https://github.com/Sanady/loquent/blob/main/DESIGN.md) describes each theme,
with every color token by name, hex value and role.

### Branding: name, logo and colors

Make the UI your own:

```python
loquent.serve(
    agent,
    app_name="Acme Support",
    logo_path="static/acme.svg",
    theme={"accent": "#0a7d5a", "background": "#fbfaf7", "font": "Inter, system-ui, sans-serif"},
    custom_css_path="static/acme.css",
    hide=["thread_list"],
)
```

Or with environment variables. List and dict settings take JSON:

```bash
export LOQUENT_APP_NAME="Acme Support"
export LOQUENT_THEME='{"accent": "#0a7d5a", "radius": "6px"}'
export LOQUENT_HIDE='["thread_list"]'
```

- **`theme`** keys: `accent`, `background`, `surface`, `text`, `muted`, `radius` and `font`.
  They are a brand layer on top of the active theme, setting the CSS variables
  `--lq-accent`, `--lq-bg`, `--lq-surface`, `--lq-text`, `--lq-text-muted`, the
  `--lq-radius-*` scale and `--lq-font-body` / `--lq-font-display`. Text on the accent color
  is black or white, whichever contrasts more, and the focus ring follows the accent.
  `accent` applies in every theme. Your `custom_css_path` stylesheet beats the brand layer.
- **Dark themes:** your other colors carry into dark themes only when you set
  `background`. Then the palette is yours in every theme: any missing `text`, `muted` and
  `surface` are derived from the background for contrast. Without `background`, those
  colors adjust light themes only, and dark themes keep their own palette.
- **`logo_path`**: an image file shown with the app name at the top of the chat list
  sidebar, or in the header when the chat list is hidden (served at `branding/logo`).
- **`app_name`**: shown at the top of the chat list sidebar and in the browser tab. The header
  shows the open chat's title, and the app name only when no chat is open or the chat has no
  title yet. The default is `Chat`.
- **`hide`**: UI parts to hide. `thread_list` removes the chat list sidebar.

To keep your brand color when users personalise their look, lock it with
[`lock_tokens`](#locking-brand-tokens).

### Custom CSS for the chat UI

`custom_css_path` names a stylesheet that Loquent serves at `branding/custom.css` and loads after
its own styles. It is unlayered, so a plain selector beats every built-in style without
`!important`. Style the UI through its stable named parts, tokens and states (the
[styling contract](#styling-contract)), not through class names, which are internal.

Every part of the UI carries a `data-lq-part` token list. Select it with `~=`, because one
element can have several parts:

```css
/* static/acme.css */
[data-lq-part~="composer"] { border-radius: var(--lq-radius-xl); }
[data-lq-part~="activity"][data-lq-state="stopped"] { border-color: var(--lq-danger); }
[data-lq-theme="midnight"] { --lq-accent: #a78bfa; --lq-accent-text: #0b0618; }
```

Because of the Content Security Policy, fonts, images and stylesheets must come from the app's
own origin. A `font` naming a web font works only if `custom_css_path` loads it with
`@font-face` from a local file. `custom_css_path` set to a missing file is a 404, with a warning
at startup.

### Moving a Chainlit theme

A Chainlit app sets its colors in `public/theme.json` and can load a `custom_css` stylesheet.
Move the colors, radius and font to Loquent's `theme` keys:

| Chainlit `theme.json` | Loquent `theme` key |
|---|---|
| `--primary` | `accent` |
| `--background` | `background` |
| `--foreground` | `text` |
| `--muted-foreground` | `muted` (Chainlit's `--muted` is a fill, not text) |
| `--card` | `surface` |
| `--radius` | `radius` |
| `custom_fonts` / `--font-sans` | `font`, plus an `@font-face` from a local file in `custom_css_path` (the CSP blocks font CDNs) |

Loquent derives the rest (hover, soft and on-accent shades, borders, raised surfaces) and keeps
text readable.

- **Wrap each color.** `theme.json` writes bare HSL triplets such as `"222 47% 11%"`, which are
  not CSS colors. Write `"hsl(222 47% 11%)"`. Loquent ignores a color key it can't read as a
  color, with a console warning that names the key.
- **Light and dark.** Chainlit's separate `dark` set has no `theme` key: brand keys apply in
  every theme. For one palette everywhere, set `background` with the other keys (the page's
  scheme then follows your background). To keep both sets, leave `background` out of `theme`,
  so `text`, `muted` and `surface` adjust the light themes only. Then set the backgrounds, and
  the dark colors, per scheme in your `custom_css_path` stylesheet:

  ```css
  [data-lq-scheme="light"] { --lq-bg: hsl(0 0% 100%); }
  [data-lq-scheme="dark"] {
    --lq-bg: hsl(222 47% 11%);
    --lq-surface: hsl(217 33% 17%);
    --lq-text: hsl(210 40% 98%);
    --lq-text-muted: hsl(215 20% 65%);
    --lq-accent: hsl(217 91% 60%);
    --lq-accent-text: hsl(222 47% 11%);
  }
  ```

  `data-lq-scheme` follows the active theme only while `theme.background` is unset; with a
  brand background it follows that background, in every theme.

Then port what is left of the stylesheet to the `data-lq-part` selectors above: Loquent's
parts are a documented contract, so the CSS keeps working across minor releases.

<a id="users-own-appearance"></a>

## Let users personalise

Chat users can make the UI their own with the **Appearance** button in the header (a palette
icon). Everything they change applies to their own screen only and is saved to their account,
so it follows them to other devices (in `auth=none` it belongs to the one local user).

The panel offers:

- **Theme:** "System" (the light/dark pair among `themes`) and each allowed theme, shown as a
  small live preview. The thumbnails show the stock themes, without your `theme` brand keys;
  the page itself previews the chosen theme with your brand applied.
- **Accent:** six swatches or any custom color. Hidden when `accent` is in `lock_tokens`.
- **Text size** (small, medium, large) and **density** (comfortable, compact).
- **Custom CSS:** a stylesheet for their own screen only, up to `max_user_css_kb`, with a
  live byte count. Hidden when `allow_user_css` is off. It may not contain `@import`,
  `@layer` or `@property` (any of them could beat `lock_tokens`), `</style` or a NUL; the
  panel says so before saving, and the server refuses it too.
- **Reset appearance**, behind a confirm.

Changes preview live (custom CSS 300 ms after typing stops) and are kept only on **Save**;
closing the panel without saving goes back to the saved look (Escape or a click outside asks
first when there are unsaved changes).

The settings:

- **`allow_user_prefs`** (default on): with `allow_user_prefs=False` the button and panel are
  gone.
- **`allow_user_css`** (default on): whether the panel has the Custom CSS editor.
- **`max_user_css_kb`** (default 64, at most 512): the largest user stylesheet.
- **`lock_tokens`**: color tokens users may not change ([below](#locking-brand-tokens)).

User CSS comes after your `custom_css_path` stylesheet and your plugins' CSS, so on equal
specificity the user wins on their own screen.

### Locking brand tokens

`lock_tokens` names color tokens users may not change, such as `["accent"]` to keep the brand
color. Locking `accent` also locks `accent-hover`, `accent-soft`, `accent-text` and
`focus-ring`, and hides the accent picker. A locked token holds against any user CSS, though
user CSS can still restyle parts directly: locks bind the token, not the visuals (see
[DESIGN.md](https://github.com/Sanady/loquent/blob/main/DESIGN.md#user-css-and-what-locks-hold)).

### Safe mode and the reset shortcut

If personal CSS ever breaks the page:

- **Ctrl+Shift+.** (**Cmd+Shift+.** on a Mac) opens the panel at Reset from anywhere, even
  when the CSS hides the header. It uses the key's position, so it works on any keyboard
  layout. Opened this way, the panel pauses the user's CSS while it is open (and says so), so
  CSS that hides or blanks the page, or the panel itself, can't get in the way; the CSS comes
  back when the panel closes, or as soon as the user edits it. Pausing changes nothing stored.
- **`/?safe=1`** loads the page without the user's prefs and CSS, and without any plugins
  (your brand, locks and `custom_css_path` still apply), and shows a banner with **Reset
  appearance**. Nothing is cleared until the user resets.

### What user CSS can reach

The page's Content-Security-Policy allows no off-site requests, so a `url()` in user CSS can't
load or send anything to another origin. It can load same-origin URLs (a `GET` that carries the
user's own cookies; Loquent's `GET` routes never change anything) and `data:` images. It only
ever affects the user's own screen.

Stored CSS that later fails the server's checks is not served, but it is not deleted either:
lowering `max_user_css_kb`, or an upgrade that tightens the CSS rules, stops serving CSS that
no longer passes. It stays stored (a `PUT` that doesn't send CSS keeps it) until the user
saves new CSS or resets. CSS stored under older rules is checked again on every `GET` until
the user's next save rewrites it (a `GET` never writes); the check is bounded by
`max_user_css_kb` and runs off the event loop.

### The prefs API

The panel uses it; your own client can too.

| Method | Path | Does |
|---|---|---|
| `GET` | `/api/prefs` | The signed-in user's prefs, minus anything today's settings no longer allow. |
| `PUT` | `/api/prefs` | Replace them: `{"theme", "accent", "text", "density", "css"}`, every key optional, and a key left out is cleared. Stored keys the settings hide (a locked `accent`, a theme no longer in `themes`, `css` while `allow_user_css` is off or that is over today's `max_user_css_kb` or refused by today's rules) are kept until `DELETE`. Goes through `rate_limiter`, like runs and uploads. |
| `DELETE` | `/api/prefs` | Clear them (Reset). Never rate-limited, so recovery always works. |

`PUT` and `DELETE` need the `X-Loquent-CSRF` header, as every other write does. A refused
`PUT` is a `400 {"error": "invalid_prefs", "reason": ...}` with `reason` one of
`css_too_large`, `css_forbidden`, `theme_not_allowed`, `prefs_disabled`, `accent_invalid`,
`accent_locked` or `invalid`. Every answer names its owner in the `X-Loquent-User` header.

## Plugins

A plugin is a JavaScript module that changes the chat UI: it can add header buttons, replace
or wrap parts of the page (the header, sidebar and messages; the empty state, composer and
login can be wrapped), and draw its own widgets for tools the agent calls. Plugins are written
as React components or as Web Components, and neither needs Node or a build step. Point Loquent
at a folder of them:

```bash
loquent serve agent.py:agent --plugins-dir ./plugins
```

`loquent serve --plugins-dir` sets `plugins_dir`. Loquent reads the folder once at startup,
serves each `.js` or `.mjs` file at `/plugins/<file>`, and loads them in the browser after the
page renders, in name order. Beside a plugin `<name>.js`:

- `<name>.css` is linked too (unlayered, after `custom_css_path` and before the user's CSS);
- `<name>.tools.json` declares [widget tools](#widget-tools) the agent may call.

Each plugin default-exports `setup(lq)`. The `lq` object holds the app's own React
(`lq.React`, `lq.ReactDOM`), `registerPart`, `registerWidget`, `addHeaderAction`, read-only
hooks (`useThread`, `useConfig`, `useTheme`), `tokens()` and `version`, the plugin API
version (`"1.1.0"`). The full API is in
[DESIGN.md](https://github.com/Sanady/loquent/blob/main/DESIGN.md#plugins).

### React chat UI plugins

Use the app's React, `lq.React`, never a second copy. A widget for the `order_card` tool:

```js
// plugins/order-card.js
export default function setup(lq) {
  const h = lq.React.createElement;

  function OrderCard({ args, answer, interactive, submit }) {
    const decision = answer?.values?.decision;
    const choose = (value, label) =>
      h("button", { disabled: !interactive, onClick: () => submit({ values: { decision: value } }) }, label);
    return h("div", null,
      h("p", null, String(args.message ?? "")), // from the model: render it as text
      decision ? h("p", null, decision === "approve" ? "Approved" : "Rejected")
               : h("div", null, choose("approve", "Approve"), choose("reject", "Reject")));
  }

  lq.registerWidget("order_card", OrderCard);
}
```

A widget gets `args` (the tool call's arguments), `answer` (the stored answer, once there is
one), `interactive` (false while a run is going, once answered, and for every widget but the
latest unanswered one) and `submit(value)`. `submit` resolves `true` when the server accepted
the answer, which in 1.0 is once the run that answer starts has ended, and `false` when it was
refused; if the connection drops meanwhile, the stored thread decides. It never throws.

For JSX, the [JSX kit](https://github.com/Sanady/loquent/tree/main/examples/plugins/jsx) builds a
plugin with Vite's library mode and maps `react` to `lq.React`.

### Web Components

Register a custom element tag instead of a component, and the plugin works with any framework,
or none. Loquent renders the tag, sets `args`, `answer` and `interactive` as properties (not
attributes), and listens for an `lq-answer` event:

```js
// plugins/order-card.js
class OrderCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" }).innerHTML =
      `<div part="card"><p class="summary"></p><button value="approve">Approve</button><button value="reject">Reject</button></div>`;
    this.shadowRoot.addEventListener("click", (e) => {
      const decision = e.target.closest("button")?.value;
      if (decision) this.dispatchEvent(new CustomEvent("lq-answer", { detail: { values: { decision } }, bubbles: true, composed: true }));
    });
  }
  set args(v) { this.shadowRoot.querySelector(".summary").textContent = v?.message ?? ""; } // text, never innerHTML
  set interactive(v) { for (const b of this.shadowRoot.querySelectorAll("button")) b.disabled = !v; }
  set answer(v) { this.dataset.decision = v?.values?.decision ?? ""; }
}

export default function setup(lq) {
  if (!customElements.get("order-card")) customElements.define("order-card", OrderCard);
  lq.registerWidget("order_card", "order-card");
}
```

Render from the property setters: Loquent assigns them after the element is connected. Theme
tokens are CSS custom properties, which inherit into shadow DOM, so `var(--lq-accent)` and the
rest follow every theme and the user's accent; `part="card"` lets page CSS reach in with
`order-card::part(card)`.

The [example plugins](https://github.com/Sanady/loquent/tree/main/examples/plugins) are complete
versions of both flavours: `header-badge.js` (React: a header wrapper and a header button) and
`order-card.js` (a Web Component widget, with its `order-card.tools.json`).

### Widget tools

A widget only shows when the agent calls its tool, and the server only offers and accepts tools
it knows. Declare them in `<name>.tools.json` beside the plugin, a list of:

```json
[
  {
    "name": "order_card",
    "description": "Show an order to the user and ask them to approve or reject it.",
    "parameters": {
      "message": "A one-line summary of the order, such as \"2 x Widget, $18.00\".",
      "key": "An id for the order, returned with the answer.",
      "schema": {
        "type": "object",
        "properties": {
          "decision": { "type": "string", "title": "Decision", "enum": ["approve", "reject"] }
        },
        "required": ["decision"]
      }
    }
  }
]
```

- **`name`**: 1 to 64 letters, digits, `_` or `-`, starting with a letter or `_`. Names starting with `loquent_` (in any case)
  are reserved for the built-in widgets, and a name that matches another widget tool, ignoring
  case, is a collision. Give tools distinctive, prefixed names (`acme_order_card`) so they never
  clash with the agent's own tools.
- **`description`**: what the model reads to decide when to call the tool.
- **`parameters`**: `schema` (required) and optional `message` and `key`. `message` and `key`
  are description strings for the two arguments the model sends: `message` (required in every
  call) and `key` (optional, returned with the answer).
- **No other keys:** an entry may hold only `name`, `description` and `parameters`, and
  `parameters` only `schema`, `message` and `key`; anything else is refused.
- **`schema`** describes the **answer**, which arrives as `{"values": {...}}`, like the Form
  widget's. It is a strict flat subset of JSON Schema: at the top level only `type` (which must
  be `"object"`), `properties`, `required`, `title` and `description`; for each field (at most
  64) only `type` (`string`, `number`, `integer` or `boolean`), `title`, `description` and
  `enum`, a list of unique strings (an `enum` field is a string field). `properties` must not be
  empty, and field names follow the tool name rule (1 to 64 letters, digits, `_` or `-`,
  starting with a letter or `_`). `required` lists field names from `properties`, each once.
  Constraint keys such as `minimum` or `pattern` are refused:
  the server validates every answer against the schema, and a user could never tell why an
  answer the widget allowed was rejected.

Each file may be at most 16 KB of strict JSON: a duplicate key, `NaN` or `Infinity` makes it
invalid. Loquent reads these files once at startup and refuses to start, naming the file and
the problem, when one is invalid. A `<name>.tools.json` with no `<name>.js` or `<name>.mjs`
beside it is ignored, with a warning in the log. The tool names and descriptions, with the
`message` and `key` descriptions, are sent to the model as written; the answer schema stays on
the server.

### Asking a plugin widget from a Python agent

A plain function agent asks a plugin widget like a built-in one, with `ui.ask`:

```python
from loquent import ui
from loquent.ui import PluginWidget


async def agent(messages, ctx):
    answer = ctx.answer
    if answer and answer.tool == "order_card":
        decision = answer.value["values"]["decision"]  # validated against the schema
        yield "Order approved." if decision == "approve" else "Order rejected."
        return
    yield "Here is your order."
    yield ui.ask(PluginWidget("order_card", "2 x Widget, $18.00", key="ord-1"))
```

As with the [built-in widgets](#interactive-widgets), the ask ends the run, and the answer
arrives in `ctx.answer` on the next call, with `.tool`, `.key` and `.value`. A `PluginWidget`
for a tool no plugin declares fails the run with a clear error in the server log. Agents behind
a URL, and custom adapters, call the tool like any other: the run stops at its
`TOOL_CALL_END`, and the answer comes back as the tool result.

### Plugin security

Plugins are trusted code: they run with full access to the page, so they can read what the user
sees, block keyboard shortcuts or hide parts of the UI. Only install plugins you would ship in
Loquent itself.

**Never put secrets in plugins.** `plugins_dir` is served publicly: every file in a plugin,
and every value it holds, reaches every browser that opens the app, signed in or not. Keep API
keys on the server, in your agent.

What a plugin is given is untrusted, though. A widget's `args`, a message part's `props.item`
and `useThread().items` come from the model, so a prompt injection can put HTML in them.
Render them as text (React's escaping, or `textContent`), never with `innerHTML`; a plugin
that must render markup from them owns sanitising it. The page's Content-Security-Policy
(`default-src 'self'`, with `form-action 'self'` and `base-uri 'self'`) stops injected markup
from loading scripts, posting a form off-site or changing the page's base URL, but not from
being drawn. Plugins never need the CSP loosened: they load from the app's own origin.

If a plugin breaks the page, add `?safe=1` to the address to load it with no plugins.

### Limits of plugin API 1.0

- The composer, login and empty state can only be wrapped, not replaced.
- A header action (`lq.addHeaderAction`) has no pressed state: a toggle like the example's
  "Say hello" shows its state in what it changes, not on the button.
- `submit()` resolves when the run the answer started has ended, not when the answer is
  stored.

## Styling contract

Loquent's styling surface is a versioned contract, so custom CSS, user CSS and plugins keep
working across upgrades. It has five parts, each listed in full in the
[design system](https://github.com/Sanady/loquent/blob/main/DESIGN.md#6-styling-contract):

- **Parts:** every region of the UI carries a `data-lq-part` name, such as `sidebar`,
  `message-assistant`, `code-block`, `widget` or `composer`. Select them with
  `[data-lq-part~="<name>"]`.
- **Tokens:** `--lq-*` CSS custom properties for color (21 roles per theme), type, space,
  radius, shadow, motion and layout.
- **States:** `data-lq-state` (`streaming`, `running`, `done`, `error`, `stopped`),
  `data-lq-role` and `data-lq-active`.
- **Root attributes** on `<html>`: `data-lq-theme`, `data-lq-scheme` (`light` or `dark`),
  `data-lq-density` and `data-lq-text`.
- **The plugin API** (`lq.version`).

The contract follows semver: removing or renaming anything is a major release, adding is a
minor one. Variables starting with `--lqi-` and the `lq-*` class names are internal and may
change in any release: do not depend on them.

Loquent's own CSS lives in cascade layers, and your CSS is unlayered, so it beats Loquent's
styles without specificity battles. Strongest first: locked tokens (`lock_tokens`); then the
unlayered stylesheets, where at equal specificity the user's CSS beats plugin CSS, which beats
your `custom_css_path`; then the user's accent, your `theme` brand keys and the active theme.

### Upgrading from 0.1

The UI was redesigned around themes and the styling contract, so CSS written for 0.1 needs a
look:

- **Token names changed.** `--lq-background`, `--lq-muted`, `--lq-radius`, `--lq-font`,
  `--lq-on-accent` and `--lq-elevated` still *read* sensible values (deprecated aliases, to
  be removed in a future major release), but setting them does nothing. Set the new tokens
  instead (`--lq-bg`, `--lq-text-muted`, `--lq-radius-lg`, `--lq-font-body`,
  `--lq-accent-text`, `--lq-surface-raised`). The full map is in
  [DESIGN.md](https://github.com/Sanady/loquent/blob/main/DESIGN.md#upgrading-from-01).
- **Markup changed.** Target the `data-lq-part` parts and `data-lq-state` states, not
  `lq-*` class names, which are internal and may change.
- **The light/dark toggle is gone**, and with it the `lq-color-mode` browser setting:
  users pick a theme in the Appearance panel instead. `system` follows the device, or your
  `theme.background`.
- **A brand `background` no longer hides the toggle**: it keeps your palette in every theme.
- **`custom_css_path`** set to a missing file is a 404 (with a startup warning); unset, the
  stylesheet is empty.

## Settings

Every setting can be passed as a keyword argument to `loquent.serve` or `App`, or set as an
environment variable. Some also have a CLI flag. Precedence, highest first: CLI flag or
keyword argument, then environment variable, then default. List and dict values in
environment variables are JSON, for example `LOQUENT_CORS_ORIGINS='["https://app.example.com"]'`.

| Setting | Environment variable | CLI flag | Default | Description |
|---|---|---|---|---|
| `host` | `LOQUENT_HOST` | `--host` | `127.0.0.1` | Interface to bind. Anything other than localhost needs `auth=password` or `insecure_no_auth`. |
| `port` | `LOQUENT_PORT` | `--port` | `8000` | Port to listen on. |
| `root_path` | `LOQUENT_ROOT_PATH` | `--root-path` | `""` | Sub-path the app is served under, e.g. `/chat`. |
| `forwarded_allow_ips` | `LOQUENT_FORWARDED_ALLOW_IPS` | `--forwarded-allow-ips` (comma-separated) | `["127.0.0.1"]` | Proxies whose `X-Forwarded-*` headers are trusted. |
| `store_url` | `LOQUENT_STORE_URL` | `--store` | `sqlite:///./loquent.db` | `sqlite:///path.db` or `mongodb://…` (needs `loquent[mongo]`). |
| `files_dir` | `LOQUENT_FILES_DIR` |  | `./loquent-files` | Directory for uploaded files. |
| `auth` | `LOQUENT_AUTH` | `--auth` | `none` | `none` or `password`. |
| `insecure_no_auth` | `LOQUENT_INSECURE_NO_AUTH` | `--insecure-no-auth` | `false` | Allow `auth=none` on a non-localhost bind, and serve non-loopback clients. |
| `secret_key` | `LOQUENT_SECRET_KEY` |  | unset | Signs sessions and file URLs. Required for `auth=password` (also by `App`) and for multiple workers or replicas, and for MCP servers with an account per user, whose tokens it encrypts (see [MCP and `secret_key`](#mcp-and-secret_key)). Unset: a random key per process. |
| `cors_origins` | `LOQUENT_CORS_ORIGINS` |  | `[]` | Origins allowed to call the API cross-origin (with credentials). |
| `frame_ancestors` | `LOQUENT_FRAME_ANCESTORS` |  | `[]` | CSP `frame-ancestors` sources allowed to embed the UI in an iframe. Empty: `'none'`. |
| `max_upload_mb` | `LOQUENT_MAX_UPLOAD_MB` |  | `20` | Largest accepted upload, in MB. |
| `allowed_upload_types` | `LOQUENT_ALLOWED_UPLOAD_TYPES` |  | see below | Accepted upload content types. The UI refuses other files before uploading. |
| `app_name` | `LOQUENT_APP_NAME` |  | `Chat` | Name shown at the top of the chat list sidebar and in the browser tab, and in the header when no chat is open or the open chat has no title yet (the header otherwise shows the chat's title). |
| `logo_path` | `LOQUENT_LOGO_PATH` |  | unset | Image file shown as the logo, beside the app name in the sidebar, and in the header when the chat list is hidden. |
| `theme` | `LOQUENT_THEME` |  | `{}` | Brand colors, radius and font; see [Branding](#branding-name-logo-and-colors). |
| `custom_css_path` | `LOQUENT_CUSTOM_CSS_PATH` |  | unset | Stylesheet loaded after the built-in styles. |
| `hide` | `LOQUENT_HIDE` |  | `[]` | UI parts to hide. Supported: `thread_list`. |
| `default_theme` | `LOQUENT_DEFAULT_THEME` |  | `system` | Starting theme: `graphite`, `graphite-dark`, `editorial`, `midnight`, or `system` (follows the device's light/dark setting). Must be in `themes` unless `system`. |
| `themes` | `LOQUENT_THEMES` |  | all four | Themes users may pick, in display order. At least one. |
| `allow_user_css` | `LOQUENT_ALLOW_USER_CSS` |  | `true` | Let chat users add their own CSS in the Appearance panel. |
| `allow_user_prefs` | `LOQUENT_ALLOW_USER_PREFS` |  | `true` | Let chat users change their appearance (theme, accent, text size, density and, with `allow_user_css`, their own CSS). `false` hides the Appearance panel. |
| `lock_tokens` | `LOQUENT_LOCK_TOKENS` |  | `[]` | Color tokens users may not change, such as `["accent"]` (see [Locking brand tokens](#locking-brand-tokens)). |
| `max_user_css_kb` | `LOQUENT_MAX_USER_CSS_KB` |  | `64` | Largest user stylesheet, in KB (at most 512). |
| `plugins_dir` | `LOQUENT_PLUGINS_DIR` | `--plugins-dir` | unset | Folder of UI plugins (`.js`/`.mjs`, with optional `<name>.css` and `<name>.tools.json`), read at startup and served publicly at `/plugins/<file>`. Never put secrets in it. Widget tool names and descriptions in `.tools.json` are sent to the model as written, so treat plugin files as trusted code. See [Plugins](#plugins). |
| `mcp_config` | `LOQUENT_MCP_CONFIG` | `--mcp PATH` | unset | JSON file of MCP servers (the `mcpServers` shape). Needs the `loquent[mcp]` extra (`pip install "loquent[mcp]"`). See [MCP servers](#mcp-servers). |
| `public_url` | `LOQUENT_PUBLIC_URL` |  | unset | Public base URL without a trailing slash, such as `https://chat.example.com`; `https` only (`http` for loopback). Required for per-user MCP OAuth servers. |
| `max_tool_steps` | `LOQUENT_MAX_TOOL_STEPS` |  | `10` | Most MCP tool calls in one run, from 1 to 50. |
| `forward_headers` | `LOQUENT_FORWARD_HEADERS` |  | `[]` | Request headers passed to the agent in `ctx.forwarded_props["headers"]`. `Cookie`, `Authorization` and `X-Loquent-CSRF` are never forwarded. |
| `widgets` | `LOQUENT_WIDGETS` | `--no-widgets` | `true` | Offer the widget tools to the agent. Turn off for backends that reject tools. |
| `model` | `LOQUENT_MODEL` | `--model` | unset | With a URL target: the model name, which selects the OpenAI-compatible adapter. |
| `api_key` | `LOQUENT_API_KEY` | `--api-key-env NAME` | unset | API key sent to an OpenAI-compatible backend. Never reaches the browser. |

The default `allowed_upload_types` are `image/png`, `image/jpeg`, `image/gif`, `image/webp`,
`application/pdf`, `text/plain`, `text/markdown`, `text/csv` and `application/json`.

## Extending Loquent

### A custom adapter

Anything with a `run(input, ctx)` async generator and two flags is an adapter; pass it to
`loquent.serve` or `App` like a function or URL. `run` yields AG-UI *content* events (text
messages, tool calls, steps, custom events). Loquent emits `RUN_STARTED`, `RUN_FINISHED` and
`RUN_ERROR` itself and drops any your adapter yields. Raise `AgentError` to end the run with
a message the user sees as is; any other exception shows a generic error and is logged.

```python
from uuid import uuid4

from ag_ui.core import TextMessageContentEvent, TextMessageEndEvent, TextMessageStartEvent

import loquent
from loquent import AgentError, RunContext


class ShoutAdapter:
    supports_widgets = False  # no widget tools are offered to this backend
    supports_attachments = False  # messages with files are refused

    async def run(self, input, ctx: RunContext):
        text = ctx.messages[-1].content if ctx.messages else ""
        if len(text) > 500:
            raise AgentError("That is too long to shout.")  # shown to the user as is
        mid = str(uuid4())
        yield TextMessageStartEvent(message_id=mid, role="assistant")
        yield TextMessageContentEvent(message_id=mid, delta=text.upper())
        yield TextMessageEndEvent(message_id=mid)


loquent.serve(ShoutAdapter())
```

`input` is the AG-UI `RunAgentInput` (with `tools` holding the widget tools when
`supports_widgets` is true: the three built-in ones plus any your
[plugins declare](#widget-tools)), and `ctx` is the [run context](#the-run-context). A call to
a widget tool (`TOOL_CALL_START`/`ARGS`/`END`), built-in `loquent_*` or a plugin's, shows that
widget and ends the run.

### Your own store, file store, sign-in and rate limit

`App` also takes the layers underneath as keyword arguments:

```python
import time
from collections import defaultdict

from loquent import App
from loquent.auth import UNUSABLE_HASH
from loquent.files import LocalFileStore
from loquent.store.sqlite import SqliteStore


class ProxyUserAuth:
    """Trust the user name a reverse proxy sets. Only safe if the proxy is the sole way in."""

    mode = "proxy"  # anything but "password": no login form, CSRF by header presence

    async def current_user(self, request, store):
        name = request.headers.get("x-forwarded-user")
        if not name:
            return None  # answered 401
        user = await store.get_user_by_username(name)
        return user or await store.create_user(name, UNUSABLE_HASH)


_recent: dict[str, list[float]] = defaultdict(list)


async def ten_per_minute(request, user) -> bool:
    """At most 10 runs or uploads per user per minute (in this process)."""
    now = time.monotonic()
    _recent[user.id] = [t for t in _recent[user.id] if now - t < 60] + [now]
    return len(_recent[user.id]) <= 10


app = App(
    agent,
    store=SqliteStore("/var/lib/chat/chat.db"),
    file_store=LocalFileStore("/var/lib/chat/files"),
    authenticator=ProxyUserAuth(),
    rate_limiter=ten_per_minute,
)
```

- **`store=`**: any object implementing `loquent.store.Store` (users, threads, runs, events
  and file metadata). The built-in ones are `SqliteStore(path)` and
  `loquent.store.mongo.MongoStore(url, db_name="loquent")`. Without it, `store_url` decides.
- **`file_store=`**: any object with async `save(file_id, chunks, max_bytes) -> int`,
  `read(file_id) -> bytes` and `delete(file_id)` (`loquent.files.FileStore`). The default is
  `LocalFileStore(files_dir)`.
- **`authenticator=`**: an object with a `mode` string and
  `async current_user(request, store) -> User | None` (`loquent.auth.Authenticator`); `None`
  is answered `401`. The mode `"password"` is reserved for the built-in sign-in. The
  loopback-only rule of `auth=none` does not apply to your authenticator, and file URLs are
  still signed with `secret_key`.
- **`rate_limiter=`**: `async (request, user) -> bool`, called before every run start,
  upload and appearance save (`PUT /api/prefs`); `False` is answered
  `429 {"error": "rate_limited"}`.
- **`mcp_servers=`** and **`tool_limiter=`**: MCP servers and your own limit on tool calls (see
  [MCP servers](#the-config-file)).

A store of your own needs a few things for [MCP servers](#mcp-servers):

- `finish_run` takes a `heartbeat_at=` keyword: when it is given, end the run only if its
  heartbeat is still that one, checked in the same atomic step. A store written for 0.2 works
  without it, and Loquent logs a warning once. What remains is a rare race: a run that stalled
  and wakes up just as it is marked interrupted can go on, so that after Retry a tool call runs
  twice.
- For servers with an account per user: `get_mcp_secret`, `set_mcp_secret`, `delete_mcp_secret`,
  `pop_mcp_secret` (read and delete in one atomic step) and `list_mcp_secret_servers`. Their
  signatures are in `loquent.store.Store`; the values they get are already encrypted.

## FAQ

### How do I add a chat UI to my LangGraph agent?

Serve the graph behind an AG-UI endpoint with LangGraph's AG-UI integration, then run
`loquent serve http://localhost:9000/agent` with that URL. Loquent has no LangGraph-specific
adapter in release 1; it talks to the AG-UI endpoint. The same goes for Pydantic AI and
other frameworks with AG-UI support. If your framework has none, call it from a
[plain Python function](#a-plain-python-function-any-sdk-or-framework).

### Is Loquent a Chainlit replacement?

For many Chainlit apps, yes: streaming chat, threads and history, steps, ask-the-user
widgets, file uploads, password sign-in and a persistent data store all have a Loquent
counterpart. Some Chainlit features don't exist yet, among them OAuth sign-in, Postgres
storage, chat settings, message feedback, audio and rich elements. See
[Coming from Chainlit?](#coming-from-chainlit) for the mapping and the full list of gaps.

### Does Loquent work with Ollama or other local LLMs?

Yes. Ollama, vLLM, LiteLLM and other servers with an OpenAI-compatible
`/chat/completions` endpoint work with `--model`, for example
`loquent serve http://localhost:11434/v1 --model llama3.2`. See [Ollama](#ollama-local-llms)
for models without tool support.

### Can users upload files to the chatbot?

Yes, when the agent is a Python function or a custom adapter: it reads the files from
`ctx.files`. Agents behind a URL (OpenAI-compatible or AG-UI) don't take attachments, and
the UI hides the attach button for them. Size and type limits are `max_upload_mb` and
`allowed_upload_types`.

### Can I deploy Loquent with multiple replicas?

Yes. The server keeps no session state in memory, so replicas can sit behind any load
balancer. Use MongoDB as the shared store, the same `LOQUENT_SECRET_KEY` everywhere, and a
files directory every replica can read. See [Deployment](#deployment).

### How do I add login to my chatbot UI?

Set `LOQUENT_SECRET_KEY`, create users with `loquent user add`, and serve with
`--auth password`. To reuse the sign-in you already have (for example a reverse proxy that
sets the user name), pass your own `authenticator=`. See [Sign-in](#sign-in).

### Can I embed the chat UI in my FastAPI app?

Yes. `loquent.App` is an ASGI app: mount it with `api.mount("/chat", App(agent))`. See
[Mounting in FastAPI](#mounting-in-fastapi).

### How do I theme the chat UI or add custom CSS?

Pick from the four built-in [themes](#themes), set brand colors with `theme`, and load your own
stylesheet with `custom_css_path`. Write it against the `data-lq-part` parts and `--lq-*`
tokens of the [styling contract](#styling-contract), which stay stable across minor releases.
Users can also pick their own theme, accent and CSS ([Let users personalise](#let-users-personalise)).

### Can I add my own React components or Web Components?

Yes, as [plugins](#plugins): JavaScript modules in `plugins_dir` that wrap or replace parts of
the UI, add header buttons and draw widgets for your agent's tools. They use the app's own
React, or register a custom element, and need no build step.

### Can my agent use MCP servers?

Yes. List them in a JSON file and pass it with `--mcp`. Loquent offers their tools to the model,
asks the user before running a tool, unless its server marks it read-only or you've set it to run
by itself, and lets users connect their own accounts. See
[MCP servers](#mcp-servers).

### Do I need Node.js or React?

No. You need Node only to work on Loquent's frontend itself, or to bundle a plugin written in
JSX.

### Does my API key reach the browser?

No. Backend URLs and API keys stay on the server; the browser only talks to Loquent.

## Known limitations in v1

- **A run on a replica that dies is not resumed.** After 30 seconds without a heartbeat it is
  marked interrupted. The history up to that point is kept, and the user sees a Retry
  button. There is no job queue and no automatic re-run, because agents aren't guaranteed to
  be safe to restart.
- **Files are not deleted with their thread.** Deleting a thread removes its messages and
  runs. Uploaded files stay in `files_dir` and the store.
- **Not yet supported:** Postgres storage, OAuth/OIDC and trusted-header sign-in, built-in
  adapters for agent frameworks (LangGraph, Pydantic AI, OpenAI Agents SDK), and built-in
  `table`, `chart` and `file_request` widgets (a [plugin](#plugins) can draw your own widgets
  today). These are planned for release 2.
  Frameworks that already expose an AG-UI endpoint work today through its URL.
- **Also missing:** start-of-chat hooks, welcome messages and starters, chat settings and
  profiles, message feedback, audio, and rich media elements. See
  [Coming from Chainlit?](#coming-from-chainlit).
- **File uploads need a Python agent.** The OpenAI-compatible and AG-UI URL adapters don't
  take attachments.

## Development

```bash
uv sync                                   # Python deps; builds the UI once if it isn't built
npm --prefix frontend ci
npm --prefix frontend run build           # rebuild the UI into src/loquent/server/static/
uv run pytest -q
npm --prefix frontend test -- --run
npm --prefix frontend run e2e             # builds the UI, then runs Playwright
npm --prefix frontend run budget          # bundle sizes and budget (after a build)
npm --prefix frontend run screenshot      # retakes the README screenshots in docs/assets (after a build)
uv build                                  # sdist + wheel with the bundled UI (needs Node)
```

Set `LOQUENT_SKIP_UI_BUILD=1` to build or install without running npm, for Python-only work.
See [CONTRIBUTING.md](https://github.com/Sanady/loquent/blob/main/CONTRIBUTING.md) for the full workflow.

## License

Loquent is licensed under the [Apache License 2.0](https://github.com/Sanady/loquent/blob/main/LICENSE).
