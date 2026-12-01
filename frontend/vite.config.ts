/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

/** Our own stylesheets under src/ (never anything in node_modules). */
const OWN_CSS = /^(?!.*\/node_modules\/).*\/src\/(?:styles\/.+\.css|fonts\/.+\.css)/;

/** Fontsource wght.css, read (?raw) only by fonts-drift.test.ts to compare against src/fonts/*.css. */
const FONTSOURCE_CSS = /\/node_modules\/@fontsource-variable\/[^/]+\/wght\.css/;

export default defineConfig({
  base: "./",
  plugins: [react()],
  // assetsInlineLimit 0: the server CSP has no data: in font-src, so KaTeX fonts must be files.
  // manifest: .vite/manifest.json (never served: only index.html and assets/ are), which
  // scripts/bundle_budget.mjs reads to find the initial JS (the entry and its static imports).
  build: { outDir: "../src/loquent/server/static", emptyOutDir: true, assetsInlineLimit: 0, manifest: true },
  // fs.allow: this folder, plus the plugin JSX kit, which src/plugins/jsxkit.test.ts imports.
  server: {
    // The dev server proxies what the Python server serves: the API, branding and plugin files.
    proxy: { "/api": "http://127.0.0.1:8000", "/branding": "http://127.0.0.1:8000", "/plugins": "http://127.0.0.1:8000" },
    fs: { allow: [".", "../examples/plugins/jsx"] },
  },
  // css.include: theme tests read the real src/styles/**/*.css and src/fonts/*.css (?raw) to check
  // tokens and the component lint; vitest blanks any CSS not listed here. OWN_CSS is anchored to src/
  // and excludes node_modules (e.g. katex/dist/*.css) so only our CSS is processed.
  // include: keep Playwright specs in e2e/ out of vitest.
  test: { include: ["src/**/*.test.{ts,tsx}"], environment: "jsdom", globals: false, setupFiles: ["src/test/setup.ts"], css: { include: [OWN_CSS, FONTSOURCE_CSS] } },
});
