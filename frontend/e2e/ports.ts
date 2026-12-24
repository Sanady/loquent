/** Ports of the e2e servers started by playwright.config.ts (e2e/screenshot.mjs uses 8766). */
export const PORT = 8765;
/** The screenshot agent's server, used by themes.spec.ts. */
export const SHOT_PORT = 8767;
/** The plugin agent's server (--plugins-dir e2e/fixtures/plugins), used by plugins.spec.ts. */
export const PLUGIN_PORT = 8768;
/** The app with MCP servers (e2e/fixtures/mcp_agent.py), used by mcp.spec.ts. */
export const MCP_PORT = 8769;
/** The MCP servers it talks to (e2e/fixtures/mcp_servers.py): this port and the five after it. */
export const MCP_SERVERS_PORT = 8770;
/** The app with sign-in, a model and MCP servers (mcp_model_app.py), used by mcp-model.spec.ts. */
export const MCP_MODEL_PORT = 8776;
/** The app with sign-in and no MCP (users_app.py), used by users.spec.ts. */
export const USERS_PORT = 8777;
