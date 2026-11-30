# JSX plugins

Plain JavaScript plugins need no build (see `../header-badge.js`). To write a plugin in JSX,
build it into one ES module with Vite's library mode:

```sh
cd examples/plugins/jsx
npm install             # vite only (package.json); React comes from Loquent at runtime
npm run build           # writes dist/my-plugin.js
cp dist/my-plugin.js /path/to/plugins_dir/
```

- `package.json` is private (never published) and has one dev dependency, Vite 8; `.npmrc`
  turns off the lockfile. `node_modules/` and `dist/` are ignored by git.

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
