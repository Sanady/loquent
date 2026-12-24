import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig, devices } from "@playwright/test";
import { MCP_MODEL_PORT, MCP_PORT, MCP_SERVERS_PORT, PLUGIN_PORT, PORT, SHOT_PORT, USERS_PORT } from "./e2e/ports";

// The server runs the built UI from src/loquent/server/static: use `npm run e2e`, which
// builds first. Each run gets a fresh store and files dir under the OS temp dir (override
// with LOQUENT_E2E_DIR). Playwright workers re-read this file, so only the main process
// creates the directory; workers never start the server.
const dir = process.env.LOQUENT_E2E_DIR ?? (process.env.TEST_WORKER_INDEX === undefined ? mkdtempSync(join(tmpdir(), "loquent-e2e-")) : tmpdir());

export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: "list",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: "retain-on-failure",
    // Greyscale text antialiasing: no coloured fringes in screenshots.
    launchOptions: { args: ["--disable-lcd-text"] },
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: `uv run loquent serve e2e/fixtures/agent.py:agent --port ${PORT} --store sqlite:///${join(dir, "e2e.db")}`,
      env: { LOQUENT_FILES_DIR: join(dir, "files") },
      url: `http://127.0.0.1:${PORT}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
      stdout: "ignore",
      stderr: "pipe",
    },
    {
      // The screenshot agent (tool steps, markdown, a widget, code, a failed run) for the
      // per-theme shots in themes.spec.ts, on its own port and store. Its stderr is ignored:
      // the failed run logs an expected traceback.
      command: `uv run loquent serve e2e/fixtures/shot_agent.py:agent --port ${SHOT_PORT} --store sqlite:///${join(dir, "shot.db")}`,
      env: { LOQUENT_FILES_DIR: join(dir, "shot-files"), LOQUENT_APP_NAME: "Support" },
      url: `http://127.0.0.1:${SHOT_PORT}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
      stdout: "ignore",
      stderr: "ignore",
    },
    {
      // The example plugins (copies of examples/plugins) and an agent that asks their
      // order_card widget, for plugins.spec.ts, on its own port and store.
      command: `uv run loquent serve e2e/fixtures/plugin_agent.py:agent --port ${PLUGIN_PORT} --plugins-dir e2e/fixtures/plugins --store sqlite:///${join(dir, "plugins.db")}`,
      env: { LOQUENT_FILES_DIR: join(dir, "plugin-files") },
      url: `http://127.0.0.1:${PLUGIN_PORT}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
      stdout: "ignore",
      stderr: "pipe",
    },
    {
      // The MCP servers and the fake model for mcp.spec.ts and mcp-model.spec.ts.
      command: `uv run python e2e/fixtures/mcp_servers.py ${MCP_SERVERS_PORT}`,
      url: `http://127.0.0.1:${MCP_SERVERS_PORT + 1}/.well-known/oauth-authorization-server`,
      reuseExistingServer: false,
      timeout: 60_000,
      stdout: "ignore",
      stderr: "pipe",
    },
    {
      // An app that uses them.
      command: `uv run loquent serve e2e/fixtures/mcp_agent.py:agent --port ${MCP_PORT} --mcp e2e/fixtures/mcp.json --store sqlite:///${join(dir, "mcp.db")}`,
      env: {
        LOQUENT_FILES_DIR: join(dir, "mcp-files"),
        LOQUENT_PUBLIC_URL: `http://127.0.0.1:${MCP_PORT}`,
        LOQUENT_SECRET_KEY: "e2e-only-not-a-secret-0123456789abcdef",
        E2E_WEB_URL: `http://127.0.0.1:${MCP_SERVERS_PORT}/mcp`,
        E2E_GH_URL: `http://127.0.0.1:${MCP_SERVERS_PORT + 2}/mcp`,
      },
      url: `http://127.0.0.1:${MCP_PORT}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
      stdout: "ignore",
      stderr: "pipe",
    },
    {
      // An app with sign-in and an OpenAI-compatible model that calls them.
      command: "uv run python e2e/fixtures/mcp_model_app.py",
      env: {
        LOQUENT_PORT: `${MCP_MODEL_PORT}`,
        LOQUENT_STORE_URL: `sqlite:///${join(dir, "mcp-model.db")}`,
        LOQUENT_FILES_DIR: join(dir, "mcp-model-files"),
        LOQUENT_PUBLIC_URL: `http://127.0.0.1:${MCP_MODEL_PORT}`,
        LOQUENT_SECRET_KEY: "e2e-only-not-a-secret-fedcba9876543210",
        E2E_WEB_URL: `http://127.0.0.1:${MCP_SERVERS_PORT}/mcp`,
        E2E_TRACKER_URL: `http://127.0.0.1:${MCP_SERVERS_PORT + 4}/mcp`,
        E2E_MODEL_URL: `http://127.0.0.1:${MCP_SERVERS_PORT + 5}/v1`,
      },
      url: `http://127.0.0.1:${MCP_MODEL_PORT}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
      stdout: "ignore",
      stderr: "pipe",
    },
    {
      // An app with sign-in, for users.spec.ts.
      command: "uv run python e2e/fixtures/users_app.py",
      env: {
        LOQUENT_PORT: `${USERS_PORT}`,
        LOQUENT_STORE_URL: `sqlite:///${join(dir, "users.db")}`,
        LOQUENT_FILES_DIR: join(dir, "users-files"),
        LOQUENT_SECRET_KEY: "e2e-only-not-a-secret-9876543210fedcba",
      },
      url: `http://127.0.0.1:${USERS_PORT}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
      stdout: "ignore",
      stderr: "pipe",
    },
  ],
});
