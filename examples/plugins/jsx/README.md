# JSX plugins

Plain JavaScript plugins need no build (see `../header-badge.js`). To write a plugin in JSX,
build it into one ES module with Vite's library mode:

```sh
cd examples/plugins/jsx
npm i -D vite@^8
npx vite build          # writes dist/my-plugin.js
cp dist/my-plugin.js /path/to/plugins_dir/
```

- `vite.config.js` builds `src/my-plugin.jsx` with the automatic JSX runtime. Its aliases are
  exact matches: `react`, `react/jsx-runtime` and `react/jsx-dev-runtime` go to
  `lq-react-shim.js`, and `react-dom` and `react-dom/client` to `lq-react-dom-shim.js`.
- The shims export the app's own React and ReactDOM (`window.lq.React`, `window.lq.ReactDOM`)
  and every public name of React 19, react-dom and react-dom/client (`createRoot`,
  `hydrateRoot`). A plugin must never bundle its own React: hooks only work with the instance
  that renders them.
- The shims read `window.lq`, which Loquent sets before importing any plugin, so the built
  file only works when Loquent loads it from `plugins_dir`.

This kit is not built in CI. The full plugin guide is in `DESIGN.md` ("Plugins").
