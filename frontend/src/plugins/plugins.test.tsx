import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import * as React from "react";
import * as ReactDOM from "react-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { App, safeModeHref } from "../App";
import { Header } from "../components/Header";
import { MessageList } from "../components/MessageList";
import type { AppConfig } from "../api/client";
import { applyEvents, emptyView, setPluginWidgetTools, type Item } from "../state/reducer";
import { createAppStore } from "../state/store";
import { StoreProvider } from "../storeContext";
import { defaultConfig, fakeApi, readyStore, userMsg, view } from "../test/helpers";
import type { WidgetItem } from "../widgets/registry";
import { createLq, createPluginRegistry, PART_MODES, PLUGIN_ITEM_KEYS, PLUGIN_ITEM_STATES, PluginContext, SLOT_PARTS, type Lq, type PluginItem, type PluginRegistry, type WidgetProps } from "./api";
import { toPluginItem } from "./items";
import { loadPluginCss, loadPlugins, pluginUrl, type Importer } from "./loader";
import { onCaughtError, PluginBoundary, Slot } from "./Slot";

vi.mock("../fonts", () => ({ loadThemeFonts: vi.fn(async () => {}) }));

const h = React.createElement;
type Setup = (lq: Lq) => unknown;

/** An importer serving `plugins/<file>` from a table of setup functions (missing: a 404-like rejection). */
function importerFor(mods: Record<string, Setup | { default?: unknown }>): Importer & { mock: { calls: string[][] } } {
  return vi.fn(async (url: string) => {
    const file = decodeURIComponent(url.replace(/^.*\/plugins\//, ""));
    const m = mods[file];
    if (!m) throw new TypeError(`Failed to fetch dynamically imported module: ${url}`);
    return typeof m === "function" ? { default: m } : m;
  }) as never;
}

async function renderApp(mods: Record<string, Setup | { default?: unknown }>, config: Partial<AppConfig> = {}) {
  const files = Object.keys(mods).sort();
  const api = fakeApi(defaultConfig({ plugins: files, ...config }));
  const store = createAppStore(api, { pageQuery: () => ({}) });
  const registry = createPluginRegistry();
  const importer = importerFor(mods);
  const utils = render(<App store={store} api={api} plugins={{ registry, importer }} />, { onCaughtError });
  await screen.findByRole("form", { name: /message/i });
  if (files.length && !new URLSearchParams(window.location.search).has("safe")) await waitFor(() => expect(registry.loading()).toBe(false));
  return { ...utils, store, api, registry, importer };
}

let errorSpy: MockInstance<typeof console.error>;
let warnSpy: MockInstance<typeof console.warn>;
beforeEach(() => {
  errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
  warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
});
afterEach(() => {
  errorSpy.mockRestore();
  warnSpy.mockRestore();
  setPluginWidgetTools([]);
  delete (window as { lq?: Lq }).lq;
  document.querySelectorAll("[data-lq-plugin-css], base, #lq-user-css, link[href='branding/custom.css']").forEach((n) => n.remove());
  history.replaceState(null, "", "/");
});

const pluginErrors = () => errorSpy.mock.calls.filter((c) => typeof c[0] === "string" && c[0].startsWith("[loquent]"));

describe("plugin parts", () => {
  it("replace mode swaps the header", async () => {
    const { container } = await renderApp({
      "header.js": (lq) =>
        lq.registerPart("header", (p: { title: string; actions: React.ReactNode }) =>
          h("header", { "data-testid": "custom-header" }, h("span", null, `Custom: ${p.title}`), p.actions),
        ),
    });
    const custom = await screen.findByTestId("custom-header");
    expect(custom.textContent).toContain("Custom: Chat");
    expect(container.querySelector(".lq-header")).toBeNull();
    // The built-in Appearance action arrives as props.actions (Ruling Q37).
    expect(custom.querySelector('button[aria-label="Appearance"]')).not.toBeNull();
  });

  it("wrap mode receives Default", async () => {
    let gotDefault: unknown = null;
    await renderApp({
      "wrap.js": (lq) =>
        lq.registerPart(
          "header",
          ({ Default, ...props }: { Default: React.ComponentType<object> }) => {
            gotDefault = Default;
            return h("div", { "data-testid": "wrapper" }, h("p", null, "Notice"), h(Default, props));
          },
          { mode: "wrap" },
        ),
    });
    const wrapper = await screen.findByTestId("wrapper");
    expect(typeof gotDefault).toBe("function");
    const header = wrapper.querySelector('[data-lq-part~="header"]')!;
    expect(header).not.toBeNull();
    expect(header.querySelector('[data-lq-part~="header-actions"] button[aria-label="Appearance"]')).not.toBeNull();
  });

  it("replace mode does not pass Default; wrap mode does", () => {
    const registry = createPluginRegistry();
    const lq = createLq(readyStore(), registry);
    const seen: Record<string, unknown>[] = [];
    const Spy = (p: Record<string, unknown>) => (seen.push(p), null);
    const Default = () => null;
    const slot = () => (
      <PluginContext.Provider value={registry}>
        <Slot name="sidebar" props={{ a: 1 }} Default={Default} />
      </PluginContext.Provider>
    );
    lq.registerPart("sidebar", Spy);
    const r = render(slot());
    expect(seen[seen.length - 1]).toEqual({ a: 1 });
    lq.registerPart("sidebar", Spy, { mode: "wrap" });
    r.rerender(slot());
    const { Default: given, ...rest } = seen[seen.length - 1];
    expect(rest).toEqual({ a: 1 });
    // Default is the built-in part (guarded, so its own errors are not blamed on the plugin).
    expect(typeof given).toBe("function");
    expect((given as { displayName?: string }).displayName).toBe("Default");
  });

  it("wrap mode's Default renders the built-in part, the same component on every render", () => {
    const registry = createPluginRegistry();
    const lq = createLq(readyStore(), registry);
    const got: unknown[] = [];
    lq.registerPart(
      "composer",
      ({ Default, ...p }: { Default: React.ComponentType<{ a: number }>; a: number }) => (got.push(Default), h(Default, p)),
      { mode: "wrap" },
    );
    const Default = ({ a }: { a: number }) => h("p", { "data-testid": "built-in" }, `a=${a}`);
    const slot = (a: number) => (
      <PluginContext.Provider value={registry}>
        <Slot name="composer" props={{ a }} Default={Default} />
      </PluginContext.Provider>
    );
    const r = render(slot(1));
    expect(screen.getByTestId("built-in").textContent).toBe("a=1");
    r.rerender(slot(2));
    expect(screen.getByTestId("built-in").textContent).toBe("a=2");
    expect(got[0]).toBe(got[got.length - 1]);
  });

  it("in wrap mode a throwing built-in Default is not logged as a plugin failure", () => {
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerPart("composer", ({ Default }: { Default: React.ComponentType }) => h("div", null, h(Default)), {
      mode: "wrap",
    });
    const err = new Error("built-in boom");
    const Default = () => {
      throw err;
    };
    const caught: unknown[] = [];
    class Outer extends React.Component<{ children: React.ReactNode }, { failed: boolean }> {
      state = { failed: false };
      static getDerivedStateFromError() {
        return { failed: true };
      }
      componentDidCatch(e: unknown) {
        caught.push(e);
      }
      render() {
        return this.state.failed ? h("p", { "data-testid": "outer" }) : this.props.children;
      }
    }
    render(
      <Outer>
        <PluginContext.Provider value={registry}>
          <Slot name="composer" props={{}} Default={Default} />
        </PluginContext.Provider>
      </Outer>,
      { onCaughtError },
    );
    // The error goes on to the app's own boundary, as without the plugin, logged as React does.
    expect(screen.getByTestId("outer")).toBeTruthy();
    expect(caught).toEqual([err]);
    expect(pluginErrors()).toHaveLength(0);
    expect(errorSpy).toHaveBeenCalledTimes(1);
    expect(errorSpy.mock.calls[0][1]).toBe(err);
  });

  it("a wrapper that passes a throwing child into Default gets the plain built-in, logged once as the plugin's", async () => {
    const err = new Error("badge boom");
    const Badge = () => {
      throw err;
    };
    await renderApp({
      "badge.js": (lq) =>
        lq.registerPart(
          "header",
          ({ Default, actions, ...props }: { Default: React.ComponentType<{ actions: React.ReactNode }>; actions: React.ReactNode }) =>
            h(Default, { ...props, actions: h(React.Fragment, null, h(Badge), actions) }),
          { mode: "wrap" },
        ),
    });
    // The page survives with the built-in header and its buttons.
    const header = document.querySelector('[data-lq-part~="header"]')!;
    expect(header).not.toBeNull();
    expect(header.querySelector('button[aria-label="Appearance"]')).not.toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(errorSpy).toHaveBeenCalledTimes(1);
    expect(errorSpy).toHaveBeenCalledWith('[loquent] plugin part "header" failed', err);
  });

  it("re-registering a part gives it a fresh error boundary", () => {
    const registry = createPluginRegistry();
    const lq = createLq(readyStore(), registry);
    lq.registerPart("sidebar", () => {
      throw new Error("first");
    });
    const slot = () => (
      <PluginContext.Provider value={registry}>
        <Slot name="sidebar" props={{}} Default={() => h("p", { "data-testid": "default" })} />
      </PluginContext.Provider>
    );
    const r = render(slot(), { onCaughtError });
    expect(screen.getByTestId("default")).toBeTruthy();
    act(() => lq.registerPart("sidebar", () => h("p", { "data-testid": "fixed" })));
    r.rerender(slot());
    expect(screen.getByTestId("fixed")).toBeTruthy();
  });

  it("a message replacement that throws renders the built-in message instead, logging once", async () => {
    const registry = createPluginRegistry();
    const lq = createLq(readyStore(), registry);
    lq.registerPart("message", () => {
      throw new Error("render boom");
    });
    const store = readyStore({ view: view([userMsg("u1", "first"), userMsg("u2", "second")]) });
    render(
      <PluginContext.Provider value={registry}>
        <StoreProvider store={store}>
          <MessageList />
        </StoreProvider>
      </PluginContext.Provider>,
      { onCaughtError },
    );
    expect(screen.getByText("first")).toBeTruthy();
    expect(screen.getByText("second")).toBeTruthy();
    // Every console.error, not only [loquent] lines: React's own caught-error log is skipped
    // for plugin errors (main.tsx passes onCaughtError to createRoot).
    expect(errorSpy).toHaveBeenCalledTimes(1);
    expect(errorSpy.mock.calls[0][0]).toBe('[loquent] plugin part "message" failed');
  });

  it("onCaughtError logs every other caught error as React does", () => {
    const err = new Error("app boom");
    class AppBoundary extends React.Component<{ children: React.ReactNode }, { failed: boolean }> {
      state = { failed: false };
      static getDerivedStateFromError() {
        return { failed: true };
      }
      render() {
        return this.state.failed ? null : this.props.children;
      }
    }
    const Boom = () => {
      throw err;
    };
    render(<AppBoundary>{h(Boom)}</AppBoundary>, { onCaughtError });
    expect(errorSpy).toHaveBeenCalledTimes(1);
    expect(errorSpy.mock.calls[0][1]).toBe(err);
    // Named from the first frame of the component stack, as React does.
    expect(String(errorSpy.mock.calls[0][2])).toBe("The above error occurred in the <Boom> component.");
    expect(String(errorSpy.mock.calls[0][3])).toContain("AppBoundary");
    errorSpy.mockClear();
    onCaughtError(err, { componentStack: "" });
    expect(String(errorSpy.mock.calls[0][2])).toBe("The above error occurred in one of your React components.");
    // A PluginBoundary's catch is skipped: it logs the error itself, once.
    errorSpy.mockClear();
    onCaughtError(err, { errorBoundary: new PluginBoundary({ what: "x", source: {}, fallback: null, children: null }) });
    expect(errorSpy).not.toHaveBeenCalled();
  });

  it("registerPart with an unknown name throws a clear error", () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    expect(() => lq.registerPart("nope" as never, () => null)).toThrow(/unknown part "nope".*header/s);
    try {
      lq.registerPart("composer-send" as never, () => null);
    } catch (e) {
      for (const p of SLOT_PARTS) expect(String(e)).toContain(p);
    }
  });

  it("appearance-panel cannot be replaced", () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    expect(() => lq.registerPart("appearance-panel", () => null)).toThrow("appearance-panel cannot be replaced");
  });

  it("a string component is a custom element tag", () => {
    const registry = createPluginRegistry();
    const lq = createLq(readyStore(), registry);
    lq.registerPart("header", "my-header");
    lq.registerWidget("order_card", "order-card");
    expect(registry.part("header")!.C).toBe("my-header");
    expect(registry.widget("order_card")!.C).toBe("order-card");
  });

  it("a bad mode or component is refused", () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    expect(() => lq.registerPart("header", () => null, { mode: "around" as never })).toThrow(/mode/);
    expect(() => lq.registerPart("header", 42 as never)).toThrow(/component/);
  });

  it("registering the same part twice: the last wins, with a warning", async () => {
    await renderApp({
      "a.js": (lq) => lq.registerPart("header", () => h("header", { "data-testid": "first" })),
      "b.js": (lq) => lq.registerPart("header", () => h("header", { "data-testid": "second" })),
    });
    expect(await screen.findByTestId("second")).toBeTruthy();
    expect(screen.queryByTestId("first")).toBeNull();
    expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining('part "header" was registered twice'));
  });

  it("wrapping parts changes nothing without plugins (same data-lq-part output)", async () => {
    const { container } = await renderApp({});
    for (const p of ["app", "sidebar", "header", "header-title", "header-actions", "empty-state", "composer"]) {
      expect(container.querySelector(`[data-lq-part~="${p}"]`), p).not.toBeNull();
    }
  });

  it("every slot part can be replaced or wrapped", async () => {
    const mods: Record<string, Setup> = {
      "all.js": (lq) => {
        for (const p of ["sidebar", "header"] as const) lq.registerPart(p, () => h("div", { "data-testid": `x-${p}` }));
        // Wrap-only in 1.0.0: a wrapper that leaves out Default still takes the part's place.
        for (const p of ["empty-state", "composer"] as const) lq.registerPart(p, () => h("div", { "data-testid": `x-${p}` }), { mode: "wrap" });
      },
    };
    await renderApp(mods);
    for (const p of ["sidebar", "header", "empty-state", "composer"]) expect(await screen.findByTestId(`x-${p}`)).toBeTruthy();
  });

  it("the login part can be wrapped", async () => {
    const api = fakeApi(defaultConfig({ auth: "password", plugins: ["login.js"] }), {
      me: vi.fn(async () => {
        const { ApiError } = await import("../api/client");
        throw new ApiError(401, "unauthorized");
      }),
    });
    const store = createAppStore(api, { pageQuery: () => ({}) });
    const registry = createPluginRegistry();
    const importer = importerFor({ "login.js": (lq) => lq.registerPart("login", () => h("main", { "data-testid": "x-login" }), { mode: "wrap" }) });
    render(<App store={store} api={api} plugins={{ registry, importer }} />);
    expect(await screen.findByTestId("x-login")).toBeTruthy();
  });
});

describe("the app error screen", () => {
  it("an error nothing else caught shows a themed screen with Reload and safe mode, not a blank page", async () => {
    history.replaceState(null, "", "/chat?x=1#t=abc");
    const api = fakeApi(defaultConfig({ hide: 5 as never }));
    const store = createAppStore(api, { pageQuery: () => ({}) });
    const { container } = render(<App store={store} api={api} />, { onCaughtError });
    const alert = await screen.findByRole("alert");
    expect(alert.closest('[data-lq-part~="app"]')).not.toBeNull();
    expect(screen.getByRole("heading", { name: "Something went wrong." })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reload" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open in safe mode" }).getAttribute("href")).toBe("/chat?x=1&safe=1#t=abc");
    expect(container.querySelector(".lq-fatal")).not.toBeNull();
  });

  it("safeModeHref keeps the path, query and hash", () => {
    expect(safeModeHref({ pathname: "/", search: "", hash: "" })).toBe("/?safe=1");
    expect(safeModeHref({ pathname: "/a/", search: "?safe=0&t=x", hash: "#t=1" })).toBe("/a/?safe=1&t=x#t=1");
  });
});

describe("plugin loading", () => {
  it("throwing plugin is isolated and others still load", async () => {
    const err = new Error("setup exploded");
    const { registry } = await renderApp({
      "a.js": () => {
        throw err;
      },
      "b.js": (lq) => lq.addHeaderAction({ id: "b", label: "From B", onClick() {} }),
    });
    expect(await screen.findByRole("button", { name: "From B" })).toBeTruthy();
    expect(errorSpy).toHaveBeenCalledWith("[loquent] plugin a.js failed", err);
    expect(registry.loading()).toBe(false);
    // The app renders normally (Review Focus 3).
    expect(screen.getByRole("button", { name: "Appearance" })).toBeTruthy();
  });

  it("404 plugin import is isolated", async () => {
    await renderApp(
      { "b.js": (lq) => lq.addHeaderAction({ id: "b", label: "From B", onClick() {} }) },
      { plugins: ["a-missing.js", "b.js"] },
    );
    expect(await screen.findByRole("button", { name: "From B" })).toBeTruthy();
    expect(errorSpy).toHaveBeenCalledWith("[loquent] plugin a-missing.js failed", expect.any(TypeError));
  });

  it("loadPlugins reports what loaded and what failed; a missing default export is isolated", async () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    const importer = importerFor({
      "a.js": () => {
        throw new Error("nope");
      },
      "b.js": { default: "not a function" },
      "c.js": () => undefined,
    });
    const res = await loadPlugins(["c.js", "missing.js", "b.js", "a.js"], lq, importer);
    expect(res.loaded).toEqual(["c.js"]);
    expect(res.failed.map((f) => f.file)).toEqual(["a.js", "b.js", "missing.js"]);
    expect(res.failed[0].error).toContain("nope");
    for (const f of ["a.js", "b.js", "missing.js"]) expect(errorSpy).toHaveBeenCalledWith(`[loquent] plugin ${f} failed`, expect.anything());
  });

  it("loads sequentially in sorted order", async () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    const events: string[] = [];
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const importer: Importer = async (url) => {
      const file = url.replace(/^.*\/plugins\//, "");
      events.push(`import ${file}`);
      if (file === "a.js") await gate;
      return { default: () => void events.push(`setup ${file}`) };
    };
    const done = loadPlugins(["b.js", "a.js"], lq, importer);
    await new Promise((r) => setTimeout(r, 10));
    expect(events).toEqual(["import a.js"]);
    release();
    await done;
    expect(events).toEqual(["import a.js", "setup a.js", "import b.js", "setup b.js"]);
  });

  it("plugin URLs resolve against the document base (sub-path hosting)", async () => {
    const base = document.createElement("base");
    base.href = `${location.origin}/chat/`;
    document.head.prepend(base);
    expect(pluginUrl("my plugin.js")).toBe(`${location.origin}/chat/plugins/my%20plugin.js`);
    const importer = importerFor({ "a.js": () => undefined });
    await loadPlugins(["a.js"], createLq(readyStore(), createPluginRegistry()), importer);
    expect(importer).toHaveBeenCalledWith(`${location.origin}/chat/plugins/a.js`);
  });

  it("plugins load after the first render", async () => {
    let rendered: boolean | null = null;
    await renderApp({
      "a.js": () => {
        rendered = !!document.querySelector('[data-lq-part~="app"]');
      },
    });
    expect(rendered).toBe(true);
  });

  it("registration after load (async) still re-renders", async () => {
    let lqRef: Lq | null = null;
    await renderApp({ "late.js": (lq) => void (lqRef = lq) });
    expect(screen.queryByRole("button", { name: "Late" })).toBeNull();
    act(() => lqRef!.addHeaderAction({ id: "late", label: "Late", onClick() {} }));
    expect(await screen.findByRole("button", { name: "Late" })).toBeTruthy();
    act(() => lqRef!.registerPart("empty-state", () => h("div", { "data-testid": "late-empty" }), { mode: "wrap" }));
    expect(await screen.findByTestId("late-empty")).toBeTruthy();
  });

  it("exposes window.lq, the same object setup receives", async () => {
    let got: Lq | null = null;
    await renderApp({ "a.js": (lq) => void (got = lq) });
    expect(got).not.toBeNull();
    expect((window as { lq?: Lq }).lq).toBe(got);
  });

  it("plugins load once, even when the app re-initialises", async () => {
    const { store, importer } = await renderApp({ "a.js": () => undefined });
    await act(async () => {
      await store.getState().init();
    });
    expect(importer).toHaveBeenCalledTimes(1);
  });

  it("safe mode loads no plugin JS or CSS", async () => {
    history.replaceState(null, "", "/?safe=1");
    const { importer } = await renderApp({ "a.js": () => undefined }, { plugin_css: ["a.css"] });
    await new Promise((r) => setTimeout(r, 10));
    expect(importer).not.toHaveBeenCalled();
    expect(document.querySelector("[data-lq-plugin-css]")).toBeNull();
    expect((window as { lq?: Lq }).lq).toBeUndefined();
  });
});

describe("plugin CSS", () => {
  it("links come after the theme and developer stylesheets and before the user CSS", async () => {
    const appCss = document.createElement("link");
    appCss.rel = "stylesheet";
    appCss.href = "assets/index.css";
    document.head.append(appCss);
    const custom = document.createElement("link");
    custom.rel = "stylesheet";
    custom.setAttribute("href", "branding/custom.css");
    document.body.append(custom);
    const user = document.createElement("style");
    user.id = "lq-user-css";
    document.body.append(user);

    loadPluginCss(["a.css", "b.css"]);
    const links = Array.from(document.querySelectorAll<HTMLLinkElement>("link[data-lq-plugin-css]"));
    expect(links.map((l) => l.getAttribute("data-lq-plugin-css"))).toEqual(["a.css", "b.css"]);
    expect(links[0].rel).toBe("stylesheet");
    expect(links[0].href).toMatch(/\/plugins\/a\.css$/);
    const before = (x: Node, y: Node) => !!(x.compareDocumentPosition(y) & Node.DOCUMENT_POSITION_FOLLOWING);
    expect(before(appCss, links[0])).toBe(true);
    expect(before(custom, links[0])).toBe(true);
    expect(before(links[0], links[1])).toBe(true);
    expect(before(links[1], user)).toBe(true);
    expect(document.body.lastElementChild).toBe(user);
    // Idempotent.
    loadPluginCss(["a.css", "b.css"]);
    expect(document.querySelectorAll("link[data-lq-plugin-css]")).toHaveLength(2);
    appCss.remove();
  });

  it("the app inserts the configured plugin CSS", async () => {
    await renderApp({ "a.js": () => undefined }, { plugin_css: ["a.css"] });
    expect(document.querySelector('link[data-lq-plugin-css="a.css"]')).not.toBeNull();
  });
});

describe("header actions", () => {
  it("header action appears and fires", async () => {
    const onClick = vi.fn();
    await renderApp({ "act.js": (lq) => lq.addHeaderAction({ id: "help", label: "Help", icon: h("svg", { "data-testid": "icon" }), onClick }) });
    const btn = await screen.findByRole("button", { name: "Help" });
    expect(btn.closest('[data-lq-part~="header-actions"]')).not.toBeNull();
    expect(errorSpy).not.toHaveBeenCalled();
    expect(btn.querySelector('[data-testid="icon"]')).not.toBeNull();
    fireEvent.click(btn);
    expect(onClick).toHaveBeenCalledTimes(1);
    // Plugin actions sit before the built-in Appearance action.
    const labels = Array.from(btn.parentElement!.querySelectorAll("button")).map((b) => b.getAttribute("aria-label"));
    expect(labels.indexOf("Help")).toBeLessThan(labels.indexOf("Appearance"));
  });

  it("an action whose onClick throws is logged, not fatal", async () => {
    const err = new Error("click boom");
    await renderApp({ "act.js": (lq) => lq.addHeaderAction({ id: "x", label: "X", onClick: () => { throw err; } }) });
    fireEvent.click(await screen.findByRole("button", { name: "X" }));
    expect(errorSpy).toHaveBeenCalledWith('[loquent] header action "x" failed', err);
    expect(screen.getByRole("button", { name: "Appearance" })).toBeTruthy();
  });

  it("a header replacement that ignores props.actions drops the buttons, but the reset shortcut still opens the panel", async () => {
    await renderApp({ "h.js": (lq) => lq.registerPart("header", () => h("header", { "data-testid": "bare" })) });
    await screen.findByTestId("bare");
    expect(screen.queryByRole("button", { name: "Appearance" })).toBeNull();
    fireEvent.keyDown(window, { code: "Period", key: ">", shiftKey: true, ctrlKey: true });
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });

  it("re-registering an action gives it a fresh error boundary", async () => {
    let lqRef: Lq | null = null;
    const Boom = () => {
      throw new Error("icon boom");
    };
    await renderApp({ "act.js": (lq) => ((lqRef = lq), lq.addHeaderAction({ id: "x", label: "X", icon: h(Boom), onClick() {} })) });
    expect(screen.queryByRole("button", { name: "X" })).toBeNull();
    expect(pluginErrors()).toHaveLength(1);
    act(() => lqRef!.addHeaderAction({ id: "x", label: "X", onClick() {} }));
    expect(await screen.findByRole("button", { name: "X" })).toBeTruthy();
  });

  it("a duplicate action id replaces the earlier one, with a warning", () => {
    const registry = createPluginRegistry();
    const lq = createLq(readyStore(), registry);
    lq.addHeaderAction({ id: "a", label: "One", onClick() {} });
    lq.addHeaderAction({ id: "a", label: "Two", onClick() {} });
    expect(registry.actions().map((a) => a.label)).toEqual(["Two"]);
    expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining('header action "a" was registered twice'));
    expect(() => lq.addHeaderAction({ id: "", label: "x", onClick() {} })).toThrow();
    expect(() => lq.addHeaderAction({ id: "b", label: "x" } as never)).toThrow();
  });
});

describe("the lq object", () => {
  it("lq.React is the app React", () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    expect(lq.React).toBe(React);
    // The app's react-dom, plus createRoot and hydrateRoot from react-dom/client.
    expect(lq.ReactDOM.createPortal).toBe(ReactDOM.createPortal);
    expect(lq.ReactDOM.flushSync).toBe(ReactDOM.flushSync);
    expect(typeof lq.ReactDOM.createRoot).toBe("function");
    expect(typeof lq.ReactDOM.hydrateRoot).toBe("function");
    expect(Object.isFrozen(lq.ReactDOM)).toBe(true);
    expect(lq.version).toBe("1.1.0");
    expect(Object.isFrozen(lq)).toBe(true);
  });

  it("a plugin written for 1.0 still loads and works under 1.1", async () => {
    setPluginWidgetTools(["order_card"]);
    const registry = createPluginRegistry();
    const store = readyStore({
      view: view([
        userMsg("u1", "hello"),
        { kind: "tool", id: "c1", name: "search", status: "done", args: "{}", result: "{}" },
        { kind: "widget", id: "w1", widget: "plugin", tool: "order_card", args: { message: "m" }, argsComplete: true },
      ]),
    });
    const seen: unknown[] = [];
    const plugin = (lq: ReturnType<typeof createLq>) => {
      if (!/^1\./.test(lq.version)) throw new Error("needs 1.x");
      const h = lq.React.createElement;
      lq.registerWidget("order_card", ({ args }: { args: Record<string, unknown> }) => h("p", null, `order ${String(args.message)}`));
      lq.registerPart("header", (p: { title?: string }) => {
        seen.push(lq.useThread().items[1]);
        return h("b", null, `mine ${p.title}`);
      });
    };
    await loadPlugins(["old.js"], createLq(store, registry), async () => ({ default: plugin }));
    render(
      <PluginContext.Provider value={registry}>
        <StoreProvider store={store}>
          <Header navId="n" navOpen={false} onToggleNav={() => {}} onAppearance={() => {}} />
          <MessageList />
        </StoreProvider>
      </PluginContext.Provider>,
    );
    expect(screen.getByText(/^mine /)).toBeTruthy();
    expect(screen.getByText("order m")).toBeTruthy();
    expect(seen[0]).toEqual({ id: "c1", kind: "activity", tool: "search", args: {}, state: "done" }); // as in 1.0
    setPluginWidgetTools([]);
  });

  it("a PluginItem names the MCP server, and keeps the full tool name", () => {
    const tool = (name: string, origin?: { server: string; tool: string }) => toPluginItem({ kind: "tool", id: name, name, args: "{}", status: "done", ...(origin ? { origin } : {}) }, 0);
    expect(tool("web__do")).toMatchObject({ server: "web", tool: "web__do" });
    expect(tool("a__b__look", { server: "a__b", tool: "look" })).toMatchObject({ server: "a__b", tool: "a__b__look" });
    expect("server" in tool("search")).toBe(false);
  });

  it("tokens() reads the computed --lq-* values for the contract token names", () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    document.documentElement.style.setProperty("--lq-accent", "#123456");
    document.documentElement.style.setProperty("--lq-space-4", "16px");
    const t = lq.tokens();
    expect(t.accent).toBe("#123456");
    expect(t["space-4"]).toBe("16px");
    expect(Object.keys(t)).toContain("font-body");
  });

  it("useTheme returns the resolved theme id, scheme and tokens, and follows the panel", async () => {
    const seen: { id: string; scheme: string; tokens: Record<string, string> }[] = [];
    await renderApp({
      "t.js": (lq) =>
        lq.registerPart("empty-state", () => {
          const t = lq.useTheme();
          seen.push(t);
          return h("div", { "data-testid": "theme" }, `${t.id}/${t.scheme}`);
        }, { mode: "wrap" }),
    });
    expect((await screen.findByTestId("theme")).textContent).toBe("graphite/light");
    expect(typeof seen[seen.length - 1].tokens).toBe("object");
    fireEvent.click(screen.getByRole("button", { name: "Appearance" }));
    fireEvent.click(await screen.findByRole("radio", { name: /Midnight/ }));
    await waitFor(() => expect(screen.getByTestId("theme").textContent).toBe("midnight/dark"));
  });

  it("useConfig and useThread are read-only views of the app state", async () => {
    const store = readyStore({ user: undefined, view: view([userMsg("u1", "hello")]), currentThreadId: "t1", threads: [{ id: "t1", title: "My chat", updated_at: "" }] });
    const lq = createLq(store, createPluginRegistry());
    let cfg: ReturnType<Lq["useConfig"]> | null = null;
    let thread: ReturnType<Lq["useThread"]> | null = null;
    function Probe() {
      cfg = lq.useConfig();
      thread = lq.useThread();
      return null;
    }
    render(<Probe />);
    expect(cfg!.config?.app_name).toBe("Chat");
    expect(cfg!.user).toBeUndefined();
    expect(Object.isFrozen(cfg)).toBe(true);
    expect(thread!.id).toBe("t1");
    expect(thread!.title).toBe("My chat");
    expect(thread!.items).toHaveLength(1);
    expect(thread!.busy).toBe(false);
    expect(Object.isFrozen(thread)).toBe(true);
    act(() => store.setState({ user: { id: "u" }, busy: true }));
    expect(cfg!.user).toEqual({ id: "u" });
    expect(thread!.busy).toBe(true);
    // Nothing that mutates the store is reachable from the lq object.
    for (const k of ["store", "send", "answer", "getState", "setState"]) expect(k in lq).toBe(false);
  });

  it("items and config are deep-frozen in development builds", () => {
    expect(import.meta.env.DEV).toBe(true);
    const store = readyStore({ view: view([userMsg("u1", "hello")]) });
    const lq = createLq(store, createPluginRegistry());
    let cfg: ReturnType<Lq["useConfig"]> | null = null;
    let thread: ReturnType<Lq["useThread"]> | null = null;
    function Probe() {
      cfg = lq.useConfig();
      thread = lq.useThread();
      return null;
    }
    render(<Probe />);
    expect(Object.isFrozen(thread!.items)).toBe(true);
    expect(Object.isFrozen(thread!.items[0])).toBe(true);
    expect(Object.isFrozen(cfg!.config)).toBe(true);
    expect(Object.isFrozen(cfg!.config!.themes)).toBe(true);
    expect(() => {
      (thread!.items as Item[]).push(userMsg("u2", "x"));
    }).toThrow(TypeError);
    // The app keeps working on its own (immutable) updates.
    act(() => store.setState({ view: view([...store.getState().view.items, userMsg("u2", "more")]) }));
    expect(thread!.items).toHaveLength(2);
  });

  it("useTheme().tokens follow stylesheets that load later and the end of plugin loading", async () => {
    let lqRef: Lq | null = null;
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const files = ["t.js"];
    const api = fakeApi(defaultConfig({ plugins: files }));
    const store = createAppStore(api, { pageQuery: () => ({}) });
    const registry = createPluginRegistry();
    const importer: Importer = async () => {
      await gate;
      return {
        default: (lq: Lq) => {
          lqRef = lq;
          lq.registerPart("empty-state", () => h("div", { "data-testid": "accent" }, lq.useTheme().tokens.accent), { mode: "wrap" });
        },
      };
    };
    render(<App store={store} api={api} plugins={{ registry, importer }} />, { onCaughtError });
    await screen.findByRole("form", { name: /message/i });
    // A plugin's setup changes a token while plugins load: re-read once loading ends.
    document.documentElement.style.setProperty("--lq-accent", "#111111");
    await act(async () => {
      release();
      await gate;
    });
    await waitFor(() => expect(registry.loading()).toBe(false));
    expect(lqRef).not.toBeNull();
    expect((await screen.findByTestId("accent")).textContent).toBe("#111111");
    // A stylesheet link (custom.css, plugin CSS) firing load re-reads them too.
    document.documentElement.style.setProperty("--lq-accent", "#222222");
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.setAttribute("data-lq-plugin-css", "late.css");
    document.body.append(link);
    act(() => void link.dispatchEvent(new Event("load")));
    await waitFor(() => expect(screen.getByTestId("accent").textContent).toBe("#222222"));
    // Other loads (an image) do not count.
    document.documentElement.style.setProperty("--lq-accent", "#333333");
    const img = document.createElement("img");
    document.body.append(img);
    act(() => void img.dispatchEvent(new Event("load")));
    expect(screen.getByTestId("accent").textContent).toBe("#222222");
    img.remove();
  });
});

describe("plugin widgets", () => {
  const pluginItem = (over: Partial<WidgetItem> = {}): WidgetItem => ({
    kind: "widget",
    id: "call-1",
    widget: "plugin",
    tool: "order_card",
    args: { message: "2 x widget", key: "ord", total: 9 },
    argsComplete: true,
    ...over,
  });

  function renderWidgets(registry: PluginRegistry, items: Item[], state: Parameters<typeof readyStore>[0] = {}) {
    const store = readyStore({ view: view(items), ...state });
    const answer = vi.fn(async (_id: string, _v: unknown) => true);
    store.setState({ answer });
    const utils = render(
      <PluginContext.Provider value={registry}>
        <StoreProvider store={store}>
          <MessageList />
        </StoreProvider>
      </PluginContext.Provider>,
      { onCaughtError },
    );
    return { store, answer, ...utils };
  }

  it("a plugin widget tool call becomes a widget item", () => {
    setPluginWidgetTools(["order_card"]);
    const v = applyEvents(emptyView(), [
      { type: "TOOL_CALL_START", toolCallId: "c1", toolCallName: "order_card" },
      { type: "TOOL_CALL_ARGS", toolCallId: "c1", delta: '{"message":"hi"}' },
      { type: "TOOL_CALL_END", toolCallId: "c1" },
      { type: "TOOL_CALL_RESULT", toolCallId: "c1", content: '{"values":{"ok":true}}' } as never,
    ]);
    expect(v.items[0]).toEqual({ kind: "widget", id: "c1", widget: "plugin", tool: "order_card", args: { message: "hi" }, argsComplete: true, answer: { values: { ok: true } } });
    setPluginWidgetTools([]);
    const plain = applyEvents(emptyView(), [{ type: "TOOL_CALL_START", toolCallId: "c2", toolCallName: "order_card" }]);
    expect(plain.items[0].kind).toBe("tool");
  });

  it("plugin widget renders for its tool and submit calls store.answer", async () => {
    const registry = createPluginRegistry();
    const lq = createLq(readyStore(), registry);
    let props: WidgetProps | null = null;
    lq.registerWidget("order_card", (p: WidgetProps) => {
      props = p;
      return h("div", { "data-testid": "card" }, String(p.args.message));
    });
    const { answer } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem()]);
    const card = screen.getByTestId("card");
    expect(card.textContent).toBe("2 x widget");
    expect(card.closest('[data-lq-part~="widget"]')!.getAttribute("data-widget")).toBe("order_card");
    expect(props!.args).toEqual({ message: "2 x widget", key: "ord", total: 9 });
    expect(props!.interactive).toBe(true);
    expect(props!.answer).toBeUndefined();
    let ok: boolean | undefined;
    await act(async () => {
      ok = await props!.submit({ values: { qty: 2 } });
    });
    expect(answer).toHaveBeenCalledWith("call-1", { values: { qty: 2 } });
    expect(ok).toBe(true);
  });

  it("a plugin can take over a built-in widget tool by name", () => {
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerWidget("loquent_confirm", () => h("div", { "data-testid": "my-confirm" }));
    renderWidgets(registry, [userMsg("u1", "q"), { kind: "widget", id: "w", widget: "confirm", args: { message: "Sure?" }, argsComplete: true }]);
    expect(screen.getByTestId("my-confirm")).toBeTruthy();
  });

  it("interactive is false while busy and once answered; submit resolves false when refused", async () => {
    const registry = createPluginRegistry();
    const seen: WidgetProps[] = [];
    createLq(readyStore(), registry).registerWidget("order_card", (p: WidgetProps) => (seen.push(p), null));
    const { answer, store } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem()], { busy: true });
    expect(seen[seen.length - 1].interactive).toBe(false);
    expect(await seen[seen.length - 1].submit({ values: {} })).toBe(false);
    expect(answer).not.toHaveBeenCalled();
    act(() => store.setState({ busy: false, view: view([userMsg("u1", "order"), pluginItem({ answer: { values: {} } })]) }));
    expect(seen[seen.length - 1].interactive).toBe(false);
    expect(seen[seen.length - 1].answer).toEqual({ values: {} });
  });

  it("submit resolves false on a refused answer (server 400) and never throws", async () => {
    const registry = createPluginRegistry();
    let props: WidgetProps | null = null;
    createLq(readyStore(), registry).registerWidget("order_card", (p: WidgetProps) => ((props = p), null));
    const { store } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem()]);
    store.setState({ answer: vi.fn(async () => false) });
    let ok: boolean | undefined;
    await act(async () => {
      ok = await props!.submit({ values: { bad: 1 } });
    });
    expect(ok).toBe(false);
    store.setState({ answer: vi.fn(async () => Promise.reject(new Error("network"))) });
    await act(async () => {
      ok = await props!.submit({ values: {} });
    });
    expect(ok).toBe(false);
  });

  it("a plugin widget that throws while rendering falls back to the built-in Fallback", () => {
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerWidget("order_card", () => {
      throw new Error("widget boom");
    });
    const { container } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem()]);
    expect(container.querySelector(".lq-widget-fallback")!.textContent).toContain("2 x widget");
    expect(errorSpy).toHaveBeenCalledTimes(1);
    expect(errorSpy.mock.calls[0][0]).toBe('[loquent] plugin widget "order_card" failed');
  });

  it("re-registering a widget gives it a fresh error boundary", () => {
    const registry = createPluginRegistry();
    const lq = createLq(readyStore(), registry);
    lq.registerWidget("order_card", () => {
      throw new Error("widget boom");
    });
    const { container } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem()]);
    expect(container.querySelector(".lq-widget-fallback")).not.toBeNull();
    act(() => lq.registerWidget("order_card", () => h("div", { "data-testid": "card" })));
    expect(screen.getByTestId("card")).toBeTruthy();
    expect(container.querySelector(".lq-widget-fallback")).toBeNull();
  });

  it("the plugin widget wrapper has the lq-widget class", () => {
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerWidget("order_card", () => h("div", { "data-testid": "card" }));
    renderWidgets(registry, [userMsg("u1", "order"), pluginItem()]);
    const wrapper = screen.getByTestId("card").parentElement!;
    expect(wrapper.classList.contains("lq-widget")).toBe(true);
    expect(wrapper.getAttribute("data-lq-part")).toBe("widget");
  });

  it("registerWidget for a tool the server does not offer warns once", () => {
    setPluginWidgetTools(["order_card"]);
    const lq = createLq(readyStore(), createPluginRegistry());
    const unknown = () => warnSpy.mock.calls.filter((c) => String(c[0]).includes("offers no widget tool"));
    lq.registerWidget("order_card", () => null);
    lq.registerWidget("loquent_confirm", () => null);
    expect(unknown()).toHaveLength(0);
    lq.registerWidget("odrer_card", () => null);
    lq.registerWidget("odrer_card", () => null);
    expect(unknown()).toHaveLength(1);
    expect(String(unknown()[0][0])).toContain('lq.registerWidget("odrer_card")');
    expect(String(unknown()[0][0])).toContain(".tools.json");
  });

  it("an unregistered plugin widget shows Pending while plugins load, then Fallback", () => {
    const registry = createPluginRegistry();
    registry.setLoading(true);
    const { container } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem()]);
    expect(container.querySelector(".lq-widget-pending")!.textContent).toContain("Preparing");
    act(() => registry.setLoading(false));
    expect(container.querySelector(".lq-widget-fallback")).not.toBeNull();
    // Outside safe mode the plain fallback copy.
    expect(container.querySelector(".lq-widget-fallback")!.textContent).toContain("can't be displayed");
  });

  it("safe mode renders plugin widget tool calls as the built-in Fallback", async () => {
    history.replaceState(null, "", "/?safe=1");
    const widgetThread = vi.fn(async (id: string) => ({
      thread: { id, title: "Order", updated_at: "" },
      events: [
        { type: "TEXT_MESSAGE_START", messageId: "m1", role: "user" },
        { type: "TEXT_MESSAGE_CONTENT", messageId: "m1", delta: "order" },
        { type: "TEXT_MESSAGE_END", messageId: "m1" },
        { type: "TOOL_CALL_START", toolCallId: "c1", toolCallName: "order_card" },
        { type: "TOOL_CALL_ARGS", toolCallId: "c1", delta: '{"message":"2 x widget"}' },
        { type: "TOOL_CALL_END", toolCallId: "c1" },
      ],
      last_run: null,
    }));
    const api = fakeApi(defaultConfig({ plugins: ["order.js"], plugin_widgets: ["order_card"], widgets: true }), { thread: widgetThread });
    const store = createAppStore(api, { pageQuery: () => ({}) });
    const importer = importerFor({ "order.js": (lq) => lq.registerWidget("order_card", () => h("div", { "data-testid": "card" })) });
    const { container } = render(<App store={store} api={api} plugins={{ registry: createPluginRegistry(), importer }} />);
    await screen.findByRole("form", { name: /message/i });
    await act(async () => {
      await store.getState().openThread("t1");
    });
    await waitFor(() => expect(container.querySelector(".lq-widget-fallback")).not.toBeNull());
    expect(container.querySelector(".lq-widget-fallback")!.textContent).toContain("2 x widget");
    expect(container.querySelector(".lq-widget-fallback")!.textContent).toContain("This plugin widget is off in safe mode.");
    expect(container.querySelector(".lq-widget-fallback")!.textContent).not.toContain("can't be displayed");
    expect(screen.queryByTestId("card")).toBeNull();
    expect(importer).not.toHaveBeenCalled();
  });
});

describe("PluginItem: the stable projection plugins see (Ruling Q47)", () => {
  const items: Item[] = [
    userMsg("u1", "hello", { attachments: [{ id: "f1", name: "a.txt", content_type: "text/plain", size: 1 }] }),
    { kind: "message", id: "a1", role: "assistant", text: "partial", attachments: [], streaming: true },
    { kind: "step", name: "Thinking", status: "done" },
    { kind: "tool", id: "t1", name: "search", args: '{"q":"x"}', result: "ok", status: "done" },
    { kind: "tool", id: "t2", name: "search", args: '{"q":', status: "running" },
    { kind: "widget", id: "w1", widget: "plugin", tool: "order_card", args: { message: "2 x widget" }, answer: { values: { decision: "approve" } }, argsComplete: true },
    { kind: "widget", id: "w2", widget: "confirm", args: '{"mess', argsComplete: false },
    { kind: "widget", id: "w3", widget: "select", args: { message: "Pick" }, argsComplete: true },
    { kind: "error", message: "boom", code: "x" },
  ];

  it("useThread().items are PluginItems, never the reducer's items", () => {
    const lq = createLq(readyStore({ view: view(items) }), createPluginRegistry());
    let got: readonly PluginItem[] = [];
    function Probe() {
      got = lq.useThread().items;
      return null;
    }
    render(<Probe />);
    expect(got).toEqual([
      { id: "u1", kind: "message", role: "user", text: "hello", state: "done" },
      { id: "a1", kind: "message", role: "assistant", text: "partial", state: "streaming" },
      { id: "step-2", kind: "activity", text: "Thinking", state: "done" },
      { id: "t1", kind: "activity", tool: "search", args: { q: "x" }, state: "done" },
      { id: "t2", kind: "activity", tool: "search", args: null, state: "running" },
      { id: "w1", kind: "widget", tool: "order_card", args: { message: "2 x widget" }, answer: { values: { decision: "approve" } }, state: "answered" },
      { id: "w2", kind: "widget", tool: "loquent_confirm", args: null, state: "streaming" },
      { id: "w3", kind: "widget", tool: "loquent_select", args: { message: "Pick" }, state: "pending" },
      { id: "error-8", kind: "error", text: "boom" },
    ]);
    for (const it of got) {
      for (const k of Object.keys(it)) expect(PLUGIN_ITEM_KEYS, k).toContain(k);
      expect(Object.isFrozen(it)).toBe(true);
    }
    expect(Object.isFrozen(got)).toBe(true);
  });

  it("an unchanged item keeps its PluginItem across updates", () => {
    const store = readyStore({ view: view(items.slice(0, 2)) });
    const lq = createLq(store, createPluginRegistry());
    let got: readonly PluginItem[] = [];
    function Probe() {
      got = lq.useThread().items;
      return null;
    }
    render(<Probe />);
    const first = got[0];
    act(() => store.setState({ view: view([...store.getState().view.items, userMsg("u2", "more")]) }));
    expect(got).toHaveLength(3);
    expect(got[0]).toBe(first);
  });

  it("the message part gets props.item as a PluginItem", async () => {
    const seen: unknown[] = [];
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerPart("message", ({ item }: { item: PluginItem }) => (seen.push(item), h("p", { "data-testid": "msg" }, item.text)));
    const store = readyStore({ view: view([userMsg("u1", "first", { attachments: [{ id: "f1", name: "a.txt", content_type: "text/plain", size: 1 }] })]) });
    render(
      <PluginContext.Provider value={registry}>
        <StoreProvider store={store}>
          <MessageList />
        </StoreProvider>
      </PluginContext.Provider>,
    );
    expect(screen.getByTestId("msg").textContent).toBe("first");
    expect(seen[0]).toEqual({ id: "u1", kind: "message", role: "user", text: "first", state: "done" });
  });

  it("a message wrapper may pass a changed copy of props.item into Default", () => {
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerPart(
      "message",
      ({ Default, item, ...rest }: { Default: React.ComponentType<{ item: PluginItem }>; item: PluginItem }) =>
        h("div", { "data-testid": "wrap" }, h(Default, { ...rest, item: { ...item, text: item.text!.toUpperCase() } })),
      { mode: "wrap" },
    );
    const store = readyStore({ view: view([userMsg("u1", "first", { attachments: [{ id: "f1", name: "a.txt", content_type: "text/plain", size: 1 }] })]) });
    render(
      <PluginContext.Provider value={registry}>
        <StoreProvider store={store}>
          <MessageList />
        </StoreProvider>
      </PluginContext.Provider>,
    );
    const wrap = screen.getByTestId("wrap");
    expect(wrap.textContent).toContain("FIRST");
    // The built-in message still has what the projection leaves out (the attachment).
    expect(wrap.textContent).toContain("a.txt");
  });
});

describe("part modes (Ruling Q47)", () => {
  it("composer, login and empty-state are wrap-only in 1.0.0", () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    for (const p of ["composer", "login", "empty-state"] as const) {
      expect(() => lq.registerPart(p, () => null)).toThrow(new RegExp(`"${p}" can only be wrapped.*mode: "wrap"`));
      expect(() => lq.registerPart(p, () => null, { mode: "replace" })).toThrow(/can only be wrapped/);
      expect(() => lq.registerPart(p, "my-el", { mode: "replace" })).toThrow(/can only be wrapped/);
      expect(() => lq.registerPart(p, () => null, { mode: "wrap" })).not.toThrow();
    }
    for (const p of ["header", "sidebar", "message"] as const) {
      expect(() => lq.registerPart(p, () => null)).not.toThrow();
      expect(PART_MODES[p]).toEqual(["replace", "wrap"]);
    }
  });
});

describe("PluginItem copies and states (Ruling Q49)", () => {
  const project = (items: Item[]) => {
    const lq = createLq(readyStore({ view: view(items) }), createPluginRegistry());
    let got: readonly PluginItem[] = [];
    function Probe() {
      got = lq.useThread().items;
      return null;
    }
    render(<Probe />);
    return got;
  };
  const end = (args: string): Item => applyEvents(emptyView(), [
    { type: "TOOL_CALL_START", toolCallId: "w", toolCallName: "loquent_confirm" },
    ...(args ? [{ type: "TOOL_CALL_ARGS", toolCallId: "w", delta: args }] : []),
    { type: "TOOL_CALL_END", toolCallId: "w" },
  ]).items[0];

  it("a widget's args and answer are copies, never the reducer's objects", () => {
    const args = { message: "m", nested: { a: 1 } };
    const answer = { values: { decision: "approve" } };
    const item: Item = { kind: "widget", id: "w1", widget: "plugin", tool: "order_card", args, answer, argsComplete: true };
    const [p] = project([item]);
    expect(p.args).toEqual(args);
    expect(p.args).not.toBe(args);
    expect((p.args as { nested: object }).nested).not.toBe(args.nested);
    expect(p.answer).toEqual(answer);
    expect(p.answer).not.toBe(answer);
    // The reducer's objects stay unfrozen: the app owns them.
    expect(Object.isFrozen(args)).toBe(false);
    expect(Object.isFrozen(answer)).toBe(false);
  });

  it("malformed widget args are null; empty or {} args are {}", () => {
    expect(project([end('{"message":')])[0].args).toBeNull();
    expect(project([end('"a string"')])[0].args).toBeNull();
    expect(project([end("[1]")])[0].args).toBeNull();
    expect(project([end("{}")])[0].args).toEqual({});
    expect(project([end("")])[0].args).toEqual({});
    expect(project([end('{"message":"ok"}')])[0].args).toEqual({ message: "ok" });
  });

  it("every state the projection emits is in PLUGIN_ITEM_STATES for its kind", () => {
    const items: Item[] = [
      userMsg("u1", "hi"),
      { kind: "message", id: "a1", role: "assistant", text: "", attachments: [], streaming: true },
      { kind: "step", name: "s", status: "running" },
      { kind: "step", name: "s", status: "done" },
      { kind: "tool", id: "t1", name: "x", args: "", status: "running" },
      { kind: "widget", id: "w1", widget: "form", args: "", argsComplete: false },
      { kind: "widget", id: "w2", widget: "form", args: {}, argsComplete: true },
      { kind: "widget", id: "w3", widget: "form", args: {}, answer: 1, argsComplete: true },
      { kind: "error", message: "e" },
    ];
    for (const p of project(items)) {
      const allowed: readonly string[] = PLUGIN_ITEM_STATES[p.kind];
      if (allowed.length === 0) expect("state" in p, p.id).toBe(false);
      else expect(allowed, p.id).toContain(p.state);
    }
    expect(Object.keys(PLUGIN_ITEM_STATES)).toEqual(["message", "activity", "widget", "error"]);
  });
});
