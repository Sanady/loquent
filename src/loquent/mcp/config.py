"""MCP server configuration: models, ``${VAR}`` resolution, and startup validation."""

from __future__ import annotations

import importlib.util
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from loquent.settings import is_loopback_url

if TYPE_CHECKING:
    from loquent.settings import Settings

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_VAR = re.compile(r"\$\{([^}]*)\}")
EXTRA_HINT = 'MCP servers need the mcp extra: pip install "loquent[mcp]"'


class MCPConfigError(ValueError):
    """A bad MCP server configuration; the message names the server."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class NoneAuth(_Model):
    type: Literal["none"] = "none"


class HeaderAuth(_Model):
    type: Literal["headers"] = "headers"
    headers: dict[str, str]


class OAuthApp(_Model):
    """OAuth client_credentials: one service account shared by every chat user."""

    type: Literal["oauth"] = "oauth"
    for_: Literal["app"] = Field("app", alias="for")
    client_id: str
    client_secret: str
    issuer: str | None = None
    scope: str | None = None
    token_endpoint_auth_method: Literal["client_secret_basic", "client_secret_post"] = (
        "client_secret_basic"
    )


class OAuthUser(_Model):
    """OAuth authorization_code + PKCE: each chat user connects their own account."""

    type: Literal["oauth"] = "oauth"
    for_: Literal["user"] = Field("user", alias="for")
    scope: str | None = None
    client_id: str | None = None
    client_secret: str | None = None


class CustomAuth:
    """Wraps the developer's own ``httpx.Auth``. Python only: it cannot appear in the file."""

    type = "custom"

    def __init__(self, auth: httpx.Auth) -> None:
        self.auth = auth

    def __repr__(self) -> str:
        return f"CustomAuth({type(self.auth).__name__})"


Auth = NoneAuth | HeaderAuth | OAuthApp | OAuthUser | CustomAuth


class ToolRules(_Model):
    allow: list[str] = []
    deny: list[str] = []
    ask: list[str] = []


class MCPServer(BaseModel):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    name: str
    command: str | None = None
    args: list[str] = []
    env: dict[str, str] = {}
    url: str | None = None
    headers: dict[str, str] = {}
    auth: Auth = Field(default_factory=NoneAuth)
    approval: Literal["auto", "ask", "deny"] | None = None
    tools: ToolRules = Field(default_factory=ToolRules)
    timeout_s: float = Field(60, gt=0)
    max_result_kb: int = Field(100, gt=0)

    @model_validator(mode="before")
    @classmethod
    def _pick_auth(cls, data: Any) -> Any:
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
        if (self.command is None) == (self.url is None):
            raise ValueError("set exactly one of 'command' or 'url'")
        if self.url is not None:
            if not self.url.startswith(("https://", "http://")):
                raise ValueError("url must be an absolute http(s) URL")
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


def _expand(value: Any, environ: Mapping[str, str], name: str) -> Any:
    if isinstance(value, str):

        def sub(m: re.Match[str]) -> str:
            var = m.group(1)
            if var not in environ:
                raise MCPConfigError(f"mcp server {name!r}: environment variable {var} is not set")
            return environ[var]

        return _VAR.sub(sub, value)
    if isinstance(value, dict):
        return {k: _expand(v, environ, name) for k, v in value.items()}
    return value


def _resolve_entry(name: str, raw: Any, environ: Mapping[str, str]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise MCPConfigError(f"mcp server {name!r}: expected an object")
    out = dict(raw)
    for key in ("env", "headers", "url"):
        if key in out:
            out[key] = _expand(out[key], environ, name)
    if isinstance(out.get("auth"), dict):
        auth = dict(out["auth"])
        for key in ("headers", "client_id", "client_secret"):
            if key in auth:
                auth[key] = _expand(auth[key], environ, name)
        out["auth"] = auth
    return out


def load_mcp_config(path: Path, environ: Mapping[str, str]) -> list[MCPServer]:
    """Read a ``{"mcpServers": {...}}`` file, resolving ``${VAR}`` references."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise MCPConfigError(f"cannot read MCP config {str(path)!r}: {e.strerror or e}") from e
    except json.JSONDecodeError as e:
        raise MCPConfigError(f"MCP config {str(path)!r} is not valid JSON: {e}") from e
    entries = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        raise MCPConfigError(f"MCP config {str(path)!r} needs a top-level 'mcpServers' object")
    servers = []
    for name, raw in entries.items():
        body = _resolve_entry(name, raw, environ)
        try:
            servers.append(MCPServer.model_validate({**body, "name": name}))
        except ValidationError as e:
            details = "; ".join(
                f"{'.'.join(str(x) for x in err['loc']) or 'config'}: {err['msg']}"
                for err in e.errors()
            )
            raise MCPConfigError(f"mcp server {name!r}: {details}") from e
    return servers


def require_mcp_extra() -> None:
    """Fail with an install hint when the optional ``mcp`` dependencies are missing."""
    if importlib.util.find_spec("mcp") is None or importlib.util.find_spec("cryptography") is None:
        raise MCPConfigError(EXTRA_HINT)


def validate_mcp(
    servers: list[MCPServer],
    settings: Settings,
    *,
    auth_kind: Literal["none", "password", "custom"],
    insecure_no_auth: bool,
) -> None:
    """Check the servers as a set, against the settings and the sign-in setup."""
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
        if insecure_no_auth:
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
