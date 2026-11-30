# JSX plugins

Plain JavaScript plugins need no build (see `../header-badge.js`). To write a plugin in JSX,
build it into one ES module with Vite's library mode:

```sh
cd examples/plugins/jsx
npm i -D vite
npx vite build          # writes dist/my-plugin.js
cp dist/my-plugin.js /path/to/plugins_dir/
```

- `vite.config.js` builds `src/my-plugin.jsx` with the automatic JSX runtime and aliases
  `react`, `react-dom`, `react/jsx-runtime` and `react/jsx-dev-runtime` to `lq-react-shim.js`.
- `lq-react-shim.js` exports the app's own React (`window.lq.React`) and the `react-dom`
  names plugins use (`createPortal`, `flushSync`). A plugin must never bundle its own React:
  hooks only work with the instance that renders them.
- The shim reads `window.lq`, which Loquent sets before importing any plugin, so the built
  file only works when Loquent loads it from `plugins_dir`.

This kit is not built in CI. The full plugin guide is in `DESIGN.md` ("Plugins").
