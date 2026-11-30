/** Ports of the e2e servers started by playwright.config.ts (e2e/screenshot.mjs uses 8766). */
export const PORT = 8765;
/** The screenshot agent's server, used by themes.spec.ts. */
export const SHOT_PORT = 8767;
/** The plugin agent's server (--plugins-dir e2e/fixtures/plugins), used by plugins.spec.ts. */
export const PLUGIN_PORT = 8768;
