// lq-react-shim.js: `react`, `react-dom` and the JSX runtime, served by the app's own React.
//
// A plugin must never bundle a second React: hooks and context only work with the instance
// that renders them. vite.config.js aliases every React import to this file, which reads the
// app's instances from window.lq (set before any plugin is imported).
const lq = globalThis.window?.lq;
if (!lq) throw new Error("lq-react-shim: window.lq is missing. Load this plugin through Loquent's plugins_dir.");

const React = lq.React;
const ReactDOM = lq.ReactDOM;
export default React;

export const {
  Children,
  Component,
  Fragment,
  PureComponent,
  StrictMode,
  Suspense,
  cloneElement,
  createContext,
  createElement,
  createRef,
  forwardRef,
  isValidElement,
  lazy,
  memo,
  startTransition,
  use,
  useCallback,
  useContext,
  useDebugValue,
  useDeferredValue,
  useEffect,
  useId,
  useImperativeHandle,
  useInsertionEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  useSyncExternalStore,
  useTransition,
} = React;

// react-dom: the named exports plugins need (a default `react-dom` import gets React).
export const { createPortal, flushSync } = ReactDOM;

// react/jsx-runtime (the automatic JSX transform): props carry the children; the key comes
// separately. jsxs gets static children as an array, passed on as arguments so React does not
// ask for keys; jsx passes its one child (which may be a list that needs keys) as is.
function split(props, key) {
  const { children, ...rest } = props;
  if (key !== undefined) rest.key = key;
  return [rest, children];
}
export function jsx(type, props, key) {
  const [rest, children] = split(props, key);
  return children === undefined ? createElement(type, rest) : createElement(type, rest, children);
}
export function jsxs(type, props, key) {
  const [rest, children] = split(props, key);
  return createElement(type, rest, ...children);
}
export const jsxDEV = jsx;
