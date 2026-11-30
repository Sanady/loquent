// lq-react-dom-shim.js: `react-dom` and `react-dom/client`, served by the app's own ReactDOM.
// vite.config.js aliases both here. `lq.ReactDOM` is react-dom plus createRoot and hydrateRoot
// (for a plugin that renders React into its own element's shadow root).
const lq = globalThis.window?.lq;
if (!lq) throw new Error("lq-react-dom-shim: window.lq is missing. Load this plugin through Loquent's plugins_dir.");

const ReactDOM = lq.ReactDOM;
export default ReactDOM;

// Every public export of react-dom 19 and react-dom/client.
export const {
  createPortal,
  createRoot,
  flushSync,
  hydrateRoot,
  preconnect,
  prefetchDNS,
  preinit,
  preinitModule,
  preload,
  preloadModule,
  requestFormReset,
  unstable_batchedUpdates,
  useFormState,
  useFormStatus,
  version,
} = ReactDOM;
