import * as React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { readyStore } from "../test/helpers";
import { createLq, createPluginRegistry } from "./api";

// The JSX kit's shims (examples/plugins/jsx), checked against the real React and ReactDOM the
// app hands to plugins: every public export must be re-exported, with the same value.
const KIT = "../../../examples/plugins/jsx/";
// Outside the Vite root, so imported by its absolute path (vite.config.ts allows the folder).
const kit = (file: string) => import(/* @vite-ignore */ new URL(KIT + file, import.meta.url).pathname);
// Not public API: React's internals (`__*`), the CommonJS interop keys (`default`,
// `module.exports`) and react-dom's undocumented `browser` export.
const NOT_PUBLIC = new Set(["default", "module.exports", "browser"]);
const publicKeys = (o: object) => Object.keys(o).filter((k) => !k.startsWith("__") && !NOT_PUBLIC.has(k));

const lq = createLq(readyStore(), createPluginRegistry());
(window as { lq?: unknown }).lq = lq;
afterEach(() => vi.restoreAllMocks());

describe("the JSX kit shims", () => {
  it("lq-react-shim re-exports every public React export", async () => {
    const shim = await kit("lq-react-shim.js");
    // The default export is React (compared by members: the test runner wraps module defaults).
    expect(shim.default.createElement).toBe(lq.React.createElement);
    expect(shim.default.useState).toBe(lq.React.useState);
    const missing = publicKeys(lq.React).filter((k) => !(k in shim));
    expect(missing, "add these to examples/plugins/jsx/lq-react-shim.js").toEqual([]);
    for (const k of publicKeys(lq.React)) expect(shim[k], k).toBe((lq.React as unknown as Record<string, unknown>)[k]);
    for (const k of ["useActionState", "useOptimistic", "use"]) expect(typeof shim[k], k).toBe("function");
  });

  it("lq-react-dom-shim re-exports every public react-dom and react-dom/client export", async () => {
    const shim = await kit("lq-react-dom-shim.js");
    expect(shim.default.createPortal).toBe(lq.ReactDOM.createPortal);
    expect(shim.default.createRoot).toBe(lq.ReactDOM.createRoot);
    const missing = publicKeys(lq.ReactDOM).filter((k) => !(k in shim));
    expect(missing, "add these to examples/plugins/jsx/lq-react-dom-shim.js").toEqual([]);
    for (const k of publicKeys(lq.ReactDOM)) expect(shim[k], k).toBe((lq.ReactDOM as unknown as Record<string, unknown>)[k]);
    for (const k of ["createRoot", "hydrateRoot", "createPortal", "flushSync", "useFormStatus"]) expect(typeof shim[k], k).toBe("function");
  });

  it("jsx, jsxs and jsxDEV build elements; static children need no keys", async () => {
    const shim = await kit("lq-react-shim.js");
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const { renderToStaticMarkup } = await import("react-dom/server");
    const a = shim.jsxs("p", { id: "a", children: ["x", shim.jsx("b", { children: "y" }), "z"] });
    const b = shim.jsxDEV("p", { children: ["x", shim.jsxDEV("b", { children: "y" }, undefined, false), "z"] }, "k", true);
    const c = shim.jsx("ul", { children: ["1", "2"].map((n) => shim.jsx("li", { children: n }, n)) });
    expect(b.key).toBe("k");
    expect(renderToStaticMarkup(React.createElement(React.Fragment, null, a, b, c))).toBe('<p id="a">x<b>y</b>z</p><p>x<b>y</b>z</p><ul><li>1</li><li>2</li></ul>');
    expect(error).not.toHaveBeenCalled();
  });
});
