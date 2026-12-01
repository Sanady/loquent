// lq-react-shim.js: `react` and the JSX runtime (`react/jsx-runtime`, `react/jsx-dev-runtime`),
// served by the app's own React.
//
// A plugin must never bundle a second React: hooks and context only work with the instance
// that renders them. vite.config.js aliases these imports to this file, which reads the app's
// instance from window.lq (set before any plugin is imported). `react-dom` has its own shim,
// lq-react-dom-shim.js.
const lq = globalThis.window?.lq;
if (!lq) throw new Error("lq-react-shim: window.lq is missing. Load this plugin through Loquent's plugins_dir.");

const React = lq.React;
export default React;

// Every public export of React 19 (a name the app's build lacks, such as a development-only
// one, is undefined).
export const {
  Activity,
  Children,
  Component,
  Fragment,
  Profiler,
  PureComponent,
  StrictMode,
  Suspense,
  ViewTransition,
  act,
  addTransitionType,
  cache,
  cacheSignal,
  captureOwnerStack,
  cloneElement,
  createContext,
  createElement,
  createRef,
  forwardRef,
  isValidElement,
  lazy,
  memo,
  startTransition,
  unstable_useCacheRefresh,
  use,
  useActionState,
  useCallback,
  useContext,
  useDebugValue,
  useDeferredValue,
  useEffect,
  useEffectEvent,
  useId,
  useImperativeHandle,
  useInsertionEffect,
  useLayoutEffect,
  useMemo,
  useOptimistic,
  useReducer,
  useRef,
  useState,
  useSyncExternalStore,
  useTransition,
  version,
} = React;

// The automatic JSX runtime: props carry the children and the key comes separately. Static
// children (jsxs, or jsxDEV's isStaticChildren) arrive as an array and are passed on as
// arguments, so React does not ask for keys; a single child (which may be a list that needs
// keys) is passed as is.
function element(type, props, key, isStatic) {
  const { children, ...rest } = props;
  if (key !== undefined) rest.key = key;
  if (children === undefined) return createElement(type, rest);
  return isStatic && Array.isArray(children) ? createElement(type, rest, ...children) : createElement(type, rest, children);
}
export function jsx(type, props, key) {
  return element(type, props, key, false);
}
export function jsxs(type, props, key) {
  return element(type, props, key, true);
}
export function jsxDEV(type, props, key, isStaticChildren) {
  return element(type, props, key, isStaticChildren === true);
}
