"""MCP server configuration: models, ``${VAR}`` resolution, and startup validation."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from loquent.settings import is_loopback_url

if TYPE_CHECKING:
    import httpx2

    from loquent.settings import Settings

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# "${VAR}" is a reference; "$${VAR}" is an escape that yields a literal "${VAR}".
_VAR = re.compile(r"\$(\$?)\{([^}]*)\}")
CALLBACK_PATH = "/api/mcp/oauth/callback"
CLIENT_DOCUMENT_PATH = "/.well-known/loquent-mcp-client.json"
EXTRA_HINT = 'MCP servers need the mcp extra: pip install "loquent[mcp]"'


class MCPConfigError(ValueError):
    """A bad MCP server configuration; the message names the server."""


def oauth_redirect_uri(public_url: str) -> str:
    """The OAuth redirect URI: always from ``public_url``, never from a request's headers."""
    return f"{public_url}{CALLBACK_PATH}"


def client_document_url(public_url: str) -> str:
    """Where the Client ID Metadata Document is served; this URL is also the ``client_id``."""
    return f"{public_url}{CLIENT_DOCUMENT_PATH}"


class _Model(BaseModel):
    # Inputs hold resolved secrets: a validation error must not quote them.
    model_config = ConfigDict(extra="forbid", populate_by_name=True, hide_input_in_errors=True)


class NoneAuth(_Model):
    type: Literal["none"] = "none"


class HeaderAuth(_Model):
    type: Literal["headers"] = "headers"
    headers: dict[str, str] = Field(repr=False)


class OAuthApp(_Model):
    """OAuth client_credentials: one service account shared by every chat user."""

    type: Literal["oauth"] = "oauth"
    for_: Literal["app"] = Field("app", alias="for")
    client_id: str
    client_secret: str = Field(repr=False)
    issuer: str | None = None
    scope: str | None = None
    token_endpoint_auth_method: Literal["client_secret_basic", "client_secret_post"] = (
        "client_secret_basic"
    )


class OAuthUser(_Model):
    """OAuth authorization_code + PKCE: each chat user connects their own account.

    ``issuer`` names the authorization server to trust, exactly as its metadata spells it.
    Without it, the one the MCP server names is used, but only if it supports the ``iss``
    parameter (RFC 9207), which lets Loquent check whose answer it got, and has no literal
    private address. Otherwise connecting fails with an error that gives the line to add.
    Required with ``client_secret``, so that a compromised MCP server cannot have the secret
    sent to a server of its own.
    """

    type: Literal["oauth"] = "oauth"
    for_: Literal["user"] = Field("user", alias="for")
    scope: str | None = None
    client_id: str | None = None
    client_secret: str | None = Field(None, repr=False)
    issuer: str | None = None

    @field_validator("issuer")
    @classmethod
    def _issuer_shape(cls, v: str | None) -> str | None:
        if v is None:
            return v
        parts = urlsplit(v)
        https = parts.scheme == "https" or (parts.scheme == "http" and is_loopback_url(v))
        if not https or not parts.hostname or "?" in v or "#" in v or "@" in parts.netloc:
            raise ValueError("issuer must be an https URL without credentials, query or fragment")
        return v


def _is_httpx2_auth(obj: Any) -> bool:
    # Only an object built from httpx2 can be an httpx2.Auth, so when the module was never
    # imported the answer is no, and the base install never imports it here.
    httpx2 = sys.modules.get("httpx2")
    return httpx2 is not None and isinstance(obj, httpx2.Auth)


def _is_httpx_auth(obj: Any) -> bool:
    httpx = sys.modules.get("httpx")
    return httpx is not None and isinstance(obj, httpx.Auth)


_HTTPX_HINT = (
    "custom auth must be an httpx2.Auth (the MCP SDK's HTTP client), not an httpx.Auth: "
    "subclass httpx2.Auth instead; its auth_flow API is the same"
)


class CustomAuth:
    """Wraps the developer's own ``httpx2.Auth``. Python only: it cannot appear in the file.

    The MCP SDK talks HTTP through ``httpx2``, a separate package from ``httpx``, so the object
    must subclass ``httpx2.Auth`` (its ``auth_flow`` API matches ``httpx.Auth``). It becomes
    the ``auth`` of the SDK's ``httpx2.AsyncClient`` for that server, so it sees every MCP
    request. ``MCPServer(auth=MyAuth())`` wraps a bare ``httpx2.Auth`` in this for you.

    Loquent masks the credential this puts in the ``Authorization`` header in that server's
    results, and in logs. A credential put anywhere else (another header, a cookie, the URL or
    the body) is **not** masked, because Loquent cannot tell that it is one.
    """

    type = "custom"

    def __init__(self, auth: httpx2.Auth) -> None:
        if not _is_httpx2_auth(auth):
            raise TypeError(_HTTPX_HINT)
        self.auth = auth

    def __repr__(self) -> str:
        return f"CustomAuth({type(self.auth).__name__})"


def _check_foreign_keys(data: dict[str, Any]) -> dict[str, Any]:
    """``data`` without ``type``, which other MCP clients' files have; it says nothing new."""
    if "disabled" in data:
        raise ValueError(
            "'disabled' is not supported: remove the server from the configuration to turn it "
            "off, or only this key to keep it"
        )
    if "type" not in data:
        return data
    kind = data["type"]
    if kind == "sse":
        raise ValueError(
            "type 'sse' (the old HTTP+SSE transport) is not supported: use the server's "
            "Streamable HTTP address, with type 'http'"
        )
    if kind not in ("stdio", "http", "streamable-http"):
        raise ValueError("type must be one of: stdio, http, streamable-http")
    right, wrong = ("command", "url") if kind == "stdio" else ("url", "command")
    if data.get(right) is None and data.get(wrong) is not None:
        raise ValueError(f"type {kind!r} goes with {right!r}, not with {wrong!r}")
    return {k: v for k, v in data.items() if k != "type"}


Auth = NoneAuth | HeaderAuth | OAuthApp | OAuthUser | CustomAuth


class ToolRules(_Model):
    """Glob lists over tool names. ``allow`` limits which tools are offered; it approves none."""

    allow: list[str] = []
    deny: list[str] = []
    ask: list[str] = []


class MCPServer(BaseModel):
    """One MCP server: ``command`` (stdio) or ``url`` (Streamable HTTP), and how to use it.

    Loquent masks secrets in tool results, errors and logs. It always masks ``client_secret``,
    OAuth tokens, the password in ``url`` (or the username, when there is no password), and every
    value ``load_mcp_config`` substituted from ``${VAR}``. Any other header, ``env`` or URL query value is masked only when its key looks
    secret: ``cookie``, or a name containing ``token``, ``key``, ``secret``, ``password`` or
    ``auth``. A server built in Python has no substitutions, so only the key names count: put
    a credential under a name like those. With a custom ``httpx2.Auth``, only what it puts in the
    ``Authorization`` header is masked, nothing it sends elsewhere (see ``CustomAuth``). Values
    under 4 characters are never masked. ``loquent.mcp.redact`` says in which spellings a value is
    found.
    """

    model_config = ConfigDict(
        extra="forbid", arbitrary_types_allowed=True, hide_input_in_errors=True
    )

    name: str
    command: str | None = None
    args: list[str] = []
    env: dict[str, str] = Field({}, repr=False)
    url: str | None = Field(None, repr=False)
    headers: dict[str, str] = Field({}, repr=False)
    auth: Auth = Field(default_factory=NoneAuth)
    approval: Literal["auto", "ask", "deny"] | None = None
    tools: ToolRules = Field(default_factory=ToolRules)
    timeout_s: float = Field(60, gt=0)
    max_result_kb: int = Field(100, gt=0)
    # What ``${VAR}`` references were replaced with: always secret, wherever it landed.
    # Private, so it is in no repr, dump or validation error.
    _substituted: frozenset[str] = PrivateAttr(default=frozenset())

    @model_validator(mode="before")
    @classmethod
    def _pick_auth(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = _check_foreign_keys(data)
        if isinstance(data, dict) and _is_httpx2_auth(data.get("auth")):
            data = {**data, "auth": CustomAuth(data["auth"])}
        elif isinstance(data, dict) and _is_httpx_auth(data.get("auth")):
            raise ValueError(_HTTPX_HINT)
        # Auth models are a union keyed by "type" and "for"; pick the member by hand so the
        # error for a bad key names that member instead of listing every union branch.
        if isinstance(data, dict) and isinstance(data.get("auth"), dict):
            raw = data["auth"]
            kind = raw.get("type")
            if kind == "headers":
                model: type[_Model] = HeaderAuth
            elif kind == "none":
                model = NoneAuth
            elif kind == "oauth":
                if raw.get("for") == "app":
                    model = OAuthApp
                elif raw.get("for") == "user":
                    model = OAuthUser
                else:
                    raise ValueError("auth.for must be 'app' or 'user'")
            else:
                raise ValueError("auth.type must be one of: none, headers, oauth")
            data = {**data, "auth": model.model_validate(raw)}
        return data

    @model_validator(mode="after")
    def _check(self) -> MCPServer:
        if not NAME_RE.fullmatch(self.name):
            raise ValueError(f"name {self.name!r} must match {NAME_RE.pattern}")
        if "__" in self.name:
            raise ValueError(
                f"name {self.name!r} must not contain '__', which separates a server's name from "
                "a tool's"
            )
        if (self.command is None) == (self.url is None):
            raise ValueError("set exactly one of 'command' or 'url'")
        if self.url is not None:
            if not self.url.startswith(("https://", "http://")):
                raise ValueError("url must be an absolute http(s) URL")
            try:
                urlsplit(self.url).port  # noqa: B018  (raises when it is not a valid port)
            except ValueError:  # its message can quote the password in the URL
                raise ValueError("url is malformed") from None
            if self.url.startswith("http://") and not is_loopback_url(self.url):
                raise ValueError("url must use https (http is allowed only for loopback)")
        elif self.headers or not isinstance(self.auth, NoneAuth):
            raise ValueError("headers and auth apply to url servers only")
        if self.headers:
            if not isinstance(self.auth, NoneAuth):
                raise ValueError("use either 'headers' or 'auth', not both")
            self.auth = HeaderAuth(headers=dict(self.headers))
        elif isinstance(self.auth, HeaderAuth):
            self.headers = dict(self.auth.headers)
        return self

    @property
    def transport(self) -> Literal["stdio", "http"]:
        return "stdio" if self.command is not None else "http"

    @property
    def per_user(self) -> bool:
        return isinstance(self.auth, OAuthUser)


def _expand(value: Any, environ: Mapping[str, str], name: str, used: set[str]) -> Any:
    """Resolve ``${VAR}`` references, adding each value put in to ``used``."""
    if isinstance(value, str):

        def sub(m: re.Match[str]) -> str:
            escaped, var = m.group(1), m.group(2)
            if escaped:
                return "${" + var + "}"
            if not var.strip():
                raise MCPConfigError(f"mcp server {name!r}: empty environment variable reference")
            if var not in environ:
                raise MCPConfigError(f"mcp server {name!r}: environment variable {var} is not set")
            used.add(environ[var])
            return environ[var]

        return _VAR.sub(sub, value)
    if isinstance(value, dict):
        return {k: _expand(v, environ, name, used) for k, v in value.items()}
    return value


def _resolve_entry(
    name: str, raw: Any, environ: Mapping[str, str], used: set[str]
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise MCPConfigError(f"mcp server {name!r}: expected an object")
    out = dict(raw)
    for key in ("env", "headers", "url"):
        if key in out:
            out[key] = _expand(out[key], environ, name, used)
    if isinstance(out.get("auth"), dict):
        auth = dict(out["auth"])
        for key in ("headers", "client_id", "client_secret"):
            if key in auth:
                auth[key] = _expand(auth[key], environ, name, used)
        out["auth"] = auth
    return out


def load_mcp_config(path: Path, environ: Mapping[str, str]) -> list[MCPServer]:
    """Read a ``{"mcpServers": {...}}`` file, resolving ``${VAR}`` references."""

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                raise MCPConfigError(f"MCP config {str(path)!r}: duplicate key {key!r}")
            out[key] = value
        return out

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)
    except OSError as e:
        raise MCPConfigError(f"cannot read MCP config {str(path)!r}: {e.strerror or e}") from e
    except json.JSONDecodeError as e:
        raise MCPConfigError(f"MCP config {str(path)!r} is not valid JSON: {e}") from e
    except RecursionError:
        raise MCPConfigError(f"MCP config {str(path)!r} is nested too deeply") from None
    entries = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        raise MCPConfigError(f"MCP config {str(path)!r} needs a top-level 'mcpServers' object")
    servers = []
    for name, raw in entries.items():
        used: set[str] = set()
        try:
            body = _resolve_entry(name, raw, environ, used)
            server = MCPServer.model_validate({**body, "name": name})
        except ValidationError as e:
            details = "; ".join(
                f"{'.'.join(str(x) for x in err['loc']) or 'config'}: {err['msg']}"
                for err in e.errors()
            )
            raise MCPConfigError(f"mcp server {name!r}: {details}") from None
        except RecursionError:
            raise MCPConfigError(f"MCP config {str(path)!r} is nested too deeply") from None
        server._substituted = frozenset(used)
        servers.append(server)
    return servers


def require_mcp_extra() -> None:
    """Fail with an install hint when the optional ``mcp`` dependencies are missing."""
    if importlib.util.find_spec("mcp") is None or importlib.util.find_spec("cryptography") is None:
        raise MCPConfigError(EXTRA_HINT)


def lacks_issuer(server: MCPServer) -> bool:
    """Whether ``server`` has a client secret for each user's sign-in, but not whose it is."""
    auth = server.auth
    return isinstance(auth, OAuthUser) and bool(auth.client_secret) and not auth.issuer


def validate_mcp(
    servers: list[MCPServer],
    settings: Settings,
    *,
    auth_kind: Literal["none", "password", "custom"],
    insecure_no_auth: bool,
    find_issuer: bool = False,
) -> None:
    """Check the servers as a set, against the settings and the sign-in setup.

    ``find_issuer``: let servers pass that lack ``auth.issuer``, for ``loquent mcp check``, which
    looks it up.
    """
    seen: set[str] = set()
    has_key = bool(settings.secret_key and settings.secret_key.get_secret_value())
    for s in servers:

        def fail(reason: str, name: str = s.name) -> MCPConfigError:
            return MCPConfigError(f"mcp server {name!r}: {reason}")

        if s.name in seen:
            raise fail("duplicate name (names must be unique across the file and mcp_servers)")
        seen.add(s.name)
        if not s.per_user:
            continue
        if s.transport != "http":
            raise fail("per-user OAuth (auth.for 'user') needs an HTTP server, not stdio")
        # With another sign-in the flag only allows a public address: users stay apart.
        if insecure_no_auth and auth_kind == "none":
            raise fail(
                "per-user OAuth (auth.for 'user') is refused with insecure_no_auth=True: "
                "every visitor would share one set of tokens"
            )
        if not settings.public_url:
            raise fail("per-user OAuth (auth.for 'user') needs public_url to be set")
        if not has_key:
            raise fail(
                "per-user OAuth (auth.for 'user') needs a stable secret_key (LOQUENT_SECRET_KEY)"
            )
        if lacks_issuer(s) and not find_issuer:
            raise fail(
                "auth.client_secret needs auth.issuer, the authorization server it belongs to, "
                "so that the secret is never sent anywhere else; `loquent mcp check` finds the "
                "line to add"
            )
