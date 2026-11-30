// Build a JSX plugin into one ES module for Loquent's plugins_dir:
//
//   npm i -D vite@^8
//   npx vite build          -> dist/my-plugin.js; copy it into plugins_dir
//
// React is not bundled: React imports and the JSX runtime resolve to the shims, which hand out
// the app's own React and ReactDOM from window.lq.
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

const REACT = fileURLToPath(new URL("./lq-react-shim.js", import.meta.url));
const REACT_DOM = fileURLToPath(new URL("./lq-react-dom-shim.js", import.meta.url));

export default defineConfig({
  // The automatic JSX runtime imports react/jsx-runtime, aliased below.
  oxc: { jsx: { runtime: "automatic" } },
  resolve: {
    // Exact matches only, so another subpath (react-dom/server) is never mapped to a shim by mistake.
    alias: [
      { find: /^react$/, replacement: REACT },
      { find: /^react\/jsx-runtime$/, replacement: REACT },
      { find: /^react\/jsx-dev-runtime$/, replacement: REACT },
      { find: /^react-dom$/, replacement: REACT_DOM },
      { find: /^react-dom\/client$/, replacement: REACT_DOM },
    ],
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
