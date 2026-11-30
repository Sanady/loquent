// Build a JSX plugin into one ES module for Loquent's plugins_dir:
//
//   npm i -D vite
//   npx vite build          -> dist/my-plugin.js; copy it into plugins_dir
//
// React is not bundled: every React import (and the JSX runtime) resolves to lq-react-shim.js,
// which hands out the app's own React from window.lq.
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

const SHIM = fileURLToPath(new URL("./lq-react-shim.js", import.meta.url));

export default defineConfig({
  // The automatic JSX runtime imports react/jsx-runtime, aliased below.
  oxc: { jsx: { runtime: "automatic" } },
  resolve: {
    // More specific names first: the first matching alias wins.
    alias: {
      "react/jsx-runtime": SHIM,
      "react/jsx-dev-runtime": SHIM,
      "react-dom": SHIM,
      "react": SHIM,
    },
  },
  build: {
    lib: {
      entry: fileURLToPath(new URL("./src/my-plugin.jsx", import.meta.url)),
      formats: ["es"],
      fileName: () => "my-plugin.js",
    },
    outDir: "dist",
    emptyOutDir: true,
  },
});
