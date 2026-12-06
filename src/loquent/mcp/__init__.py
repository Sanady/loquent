"""MCP servers: config models and validation. Needs the ``mcp`` extra to connect."""

from loquent.mcp.config import (
    CustomAuth,
    HeaderAuth,
    MCPConfigError,
    MCPServer,
    NoneAuth,
    OAuthApp,
    OAuthUser,
    ToolRules,
    load_mcp_config,
    require_mcp_extra,
    validate_mcp,
)

__all__ = [
    "CustomAuth",
    "HeaderAuth",
    "MCPConfigError",
    "MCPServer",
    "NoneAuth",
    "OAuthApp",
    "OAuthUser",
    "ToolRules",
    "load_mcp_config",
    "require_mcp_extra",
    "validate_mcp",
]
