import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as React from "react";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { App } from "../App";
import { MessageList } from "../components/MessageList";
import { applyEvent, setPluginWidgetTools, type Item } from "../state/reducer";
import { createAppStore } from "../state/store";
import { StoreProvider } from "../storeContext";
import { defaultConfig, fakeApi, readyStore, userMsg, view } from "../test/helpers";
import type { WidgetItem } from "../widgets/registry";
import { createLq, createPluginRegistry, isCustomElementName, PluginContext, type HeaderAction, type Lq, type PluginRegistry } from "./api";
import type { Importer } from "./loader";
import { CustomElement, onCaughtError, Slot } from "./Slot";

vi.mock("../fonts", () => ({ loadThemeFonts: vi.fn(async () => {}) }));

const h = React.createElement;

/** Each test defines its own tags: custom element definitions last for the whole file. */
let n = 0;
const nextTag = (base: string) => `${base}-${++n}`;

type Probe = HTMLElement & { args?: unknown; answer?: unknown; interactive?: boolean; props?: Record<string, unknown>; actions?: readonly HeaderAction[]; sets: string[] };

/** A custom element recording which properties were set (through accessors, as a real element would). */
function defineProbe(tag: string, opts: { throwOn?: string } = {}) {
  class P extends HTMLElement {
    sets: string[] = [];
    v: Record<string, unknown> = {};
    constructor() {
      super();
      this.attachShadow({ mode: "open" }).innerHTML = `<div part="card"><slot></slot></div>`;
    }
  }
  for (const k of ["args", "answer", "interactive", "props", "actions"]) {
    Object.defineProperty(P.prototype, k, {
      get(this: P) {
        return this.v[k];
      },
      set(this: P, v: unknown) {
        if (opts.throwOn === k) throw new Error(`setter ${k} boom`);
        this.sets.push(k);
        this.v[k] = v;
      },
    });
  }
  customElements.define(tag, P);
}

const pluginItem = (over: Partial<WidgetItem> = {}): WidgetItem => ({
  kind: "widget",
  id: "call-1",
  widget: "plugin",
  tool: "order_card",
  args: { message: "2 x widget", key: "ord" },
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

async function renderApp(setup: (lq: Lq) => unknown) {
  const api = fakeApi(defaultConfig({ plugins: ["p.js"] }));
  const store = createAppStore(api, { pageQuery: () => ({}) });
  const registry = createPluginRegistry();
  const importer: Importer = async () => ({ default: setup });
  const utils = render(<App store={store} api={api} plugins={{ registry, importer }} />, { onCaughtError });
  await screen.findByRole("form", { name: /message/i });
  await waitFor(() => expect(registry.loading()).toBe(false));
  return { ...utils, store, registry };
}

let errorSpy: MockInstance<typeof console.error>;
let warnSpy: MockInstance<typeof console.warn>;
beforeEach(() => {
  errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
  warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
  setPluginWidgetTools(["order_card"]);
});
afterEach(() => {
  errorSpy.mockRestore();
  warnSpy.mockRestore();
  setPluginWidgetTools([]);
  delete (window as { lq?: Lq }).lq;
});

describe("custom element widgets", () => {
  it("custom element widget receives args as properties", () => {
    const tag = nextTag("order-card");
    defineProbe(tag);
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerWidget("order_card", tag);
    const item = pluginItem();
    const { store, container } = renderWidgets(registry, [userMsg("u1", "order"), item]);
    const el = container.querySelector(tag) as Probe;
    expect(el).not.toBeNull();
    expect(el.args).toEqual({ message: "2 x widget", key: "ord" });
    expect(el.interactive).toBe(true);
    expect(el.answer).toBeUndefined();
    // Properties, not attributes.
    expect(el.getAttribute("args")).toBeNull();
    expect(el.closest('[data-lq-part~="widget"]')!.getAttribute("data-widget")).toBe("order_card");

    // Re-assigned on change: answered, it is no longer interactive.
    const before = el.sets.length;
    act(() => store.setState({ view: view([userMsg("u1", "order"), { ...item, answer: { values: { decision: "approve" } } }]) }));
    expect(container.querySelector(tag)).toBe(el);
    expect(el.answer).toEqual({ values: { decision: "approve" } });
    expect(el.interactive).toBe(false);
    expect(el.sets.slice(before).sort()).toEqual(["answer", "interactive"]);
  });

  it("lq-answer event submits", async () => {
    const tag = nextTag("order-card");
    defineProbe(tag);
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerWidget("order_card", tag);
    const { answer, container, unmount } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem()]);
    const el = container.querySelector(tag) as Probe;
    // Dispatched from inside the shadow root, as an element's button handler would.
    const inner = el.shadowRoot!.querySelector("div")!;
    await act(async () => {
      inner.dispatchEvent(new CustomEvent("lq-answer", { detail: { values: { decision: "approve" } }, bubbles: true, composed: true }));
    });
    expect(answer).toHaveBeenCalledWith("call-1", { values: { decision: "approve" } });
    expect(answer).toHaveBeenCalledTimes(1);
    // The listener goes with the widget.
    unmount();
    el.dispatchEvent(new CustomEvent("lq-answer", { detail: { values: { decision: "reject" } } }));
    expect(answer).toHaveBeenCalledTimes(1);
  });

  it("an lq-answer while not interactive is refused", async () => {
    const tag = nextTag("order-card");
    defineProbe(tag);
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerWidget("order_card", tag);
    const { answer, container } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem()], { busy: true });
    const el = container.querySelector(tag) as Probe;
    expect(el.interactive).toBe(false);
    await act(async () => {
      el.dispatchEvent(new CustomEvent("lq-answer", { detail: { values: { decision: "approve" } } }));
    });
    expect(answer).not.toHaveBeenCalled();
  });

  it("shows Pending until the element is defined, then the element", async () => {
    const tag = nextTag("late-card");
    const registry = createPluginRegistry();
    registry.setLoading(true);
    createLq(readyStore(), registry).registerWidget("order_card", tag);
    const { container } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem()]);
    expect(container.querySelector(tag)).toBeNull();
    expect(container.querySelector(".lq-widget-pending")!.textContent).toContain("Preparing");
    await act(async () => {
      defineProbe(tag);
      await customElements.whenDefined(tag);
    });
    const el = (await waitFor(() => {
      const found = container.querySelector(tag);
      expect(found).not.toBeNull();
      return found;
    })) as Probe;
    // Assigned after the upgrade: the element's own setters ran.
    expect(el.sets).toEqual(expect.arrayContaining(["args", "answer", "interactive"]));
    expect(container.querySelector(".lq-widget-pending")).toBeNull();
  });

  it("a tag still undefined once plugins have loaded shows the fallback, warns once, and renders when defined", async () => {
    const tag = nextTag("never-card");
    const registry = createPluginRegistry();
    registry.setLoading(true);
    createLq(readyStore(), registry).registerWidget("order_card", tag);
    const { container } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem(), pluginItem({ id: "call-2" })]);
    expect(container.querySelectorAll(".lq-widget-pending")).toHaveLength(2);
    act(() => registry.setLoading(false));
    expect(container.querySelectorAll(".lq-widget-fallback")).toHaveLength(2);
    const warned = warnSpy.mock.calls.filter((c) => String(c[0]).includes(`<${tag}> is not defined`));
    expect(warned).toHaveLength(1);
    expect(String(warned[0][0])).toContain('widget "order_card"');
    await act(async () => {
      defineProbe(tag);
      await customElements.whenDefined(tag);
    });
    await waitFor(() => expect(container.querySelectorAll(tag)).toHaveLength(2));
  });

  it("an element that throws while its properties are set falls back, logged once and only once", () => {
    const tag = nextTag("bad-card");
    defineProbe(tag, { throwOn: "args" });
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerWidget("order_card", tag);
    const { container } = renderWidgets(registry, [userMsg("u1", "order"), pluginItem()]);
    expect(container.querySelector(".lq-widget-fallback")!.textContent).toContain("2 x widget");
    expect(errorSpy).toHaveBeenCalledTimes(1);
    expect(errorSpy.mock.calls[0][0]).toBe('[loquent] plugin widget "order_card" failed');
  });
});

describe("custom element parts", () => {
  it("custom element part replacement renders", async () => {
    const tag = nextTag("my-header");
    defineProbe(tag);
    const { container } = await renderApp((lq) => {
      lq.addHeaderAction({ id: "help", label: "Help", onClick() {} });
      lq.registerPart("header", tag);
    });
    const el = (await waitFor(() => {
      const found = container.querySelector(tag);
      expect(found).not.toBeNull();
      return found;
    })) as Probe;
    expect(container.querySelector(".lq-header")).toBeNull();
    expect(el.props!.title).toBe("Chat");
    // The header's buttons as data: the chat list toggle, plugin actions and the built-ins, in order.
    expect(el.actions!.map((a) => a.id)).toEqual(["toggle-nav", "help", "appearance"]);
    expect(el.actions!.map((a) => a.label)).toEqual(["Hide chats", "Help", "Appearance"]);
    expect(typeof el.actions![2].onClick).toBe("function");
    // Replace mode: no built-in children.
    expect(el.children).toHaveLength(0);
  });

  it("an action that throws through el.actions is logged, never thrown into the element", async () => {
    const tag = nextTag("my-header");
    defineProbe(tag);
    const err = new Error("action boom");
    const { container } = await renderApp((lq) => {
      lq.addHeaderAction({ id: "bad", label: "Bad", onClick: () => { throw err; } });
      lq.registerPart("header", tag);
    });
    const el = (await waitFor(() => {
      const found = container.querySelector(tag);
      expect(found).not.toBeNull();
      return found;
    })) as Probe;
    const bad = el.actions!.find((a) => a.id === "bad")!;
    expect(() => bad.onClick()).not.toThrow();
    expect(errorSpy).toHaveBeenCalledWith('[loquent] header action "bad" failed', err);
    expect(Object.isFrozen(el.actions)).toBe(true);
    expect(Object.isFrozen(bad)).toBe(true);
  });

  it("the actions open the panel from a custom element header", async () => {
    const tag = nextTag("my-header");
    defineProbe(tag);
    const { container } = await renderApp((lq) => lq.registerPart("header", tag));
    const el = (await waitFor(() => {
      const found = container.querySelector(tag);
      expect(found).not.toBeNull();
      return found;
    })) as Probe;
    act(() => el.actions!.find((a) => a.id === "appearance")!.onClick());
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });

  it("a custom element wrapper gets the built-in part as light-DOM children", () => {
    const tag = nextTag("my-wrap");
    defineProbe(tag);
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerPart("composer", tag, { mode: "wrap" });
    const Default = ({ a }: { a: number }) => h("p", { "data-testid": "default" }, `a=${a}`);
    const { container } = render(
      <PluginContext.Provider value={registry}>
        <Slot name="composer" props={{ a: 1 }} Default={Default} />
      </PluginContext.Provider>,
    );
    const el = container.querySelector(tag) as Probe;
    expect(el.props).toEqual({ a: 1 });
    expect(el.querySelector('[data-testid="default"]')!.textContent).toBe("a=1");
  });

  it("shows Default until the element is defined", async () => {
    const tag = nextTag("late-part");
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerPart("sidebar", tag);
    const Default = () => h("p", { "data-testid": "default" }, "built in");
    const { container } = render(
      <PluginContext.Provider value={registry}>
        <Slot name="sidebar" props={{}} Default={Default} />
      </PluginContext.Provider>,
    );
    expect(screen.getByTestId("default")).toBeTruthy();
    await act(async () => {
      defineProbe(tag);
      await customElements.whenDefined(tag);
    });
    await waitFor(() => expect(container.querySelector(tag)).not.toBeNull());
    expect(screen.queryByTestId("default")).toBeNull();
  });

  it("an element that throws falls back to Default", () => {
    const tag = nextTag("bad-part");
    defineProbe(tag, { throwOn: "props" });
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerPart("sidebar", tag);
    render(
      <PluginContext.Provider value={registry}>
        <Slot name="sidebar" props={{}} Default={() => h("p", { "data-testid": "default" })} />
      </PluginContext.Provider>,
      { onCaughtError },
    );
    expect(screen.getByTestId("default")).toBeTruthy();
    expect(errorSpy).toHaveBeenCalledTimes(1);
    expect(errorSpy.mock.calls[0][0]).toBe('[loquent] plugin part "sidebar" failed');
  });
});

describe("the property bridge", () => {
  it("a property no longer passed is cleared", () => {
    const tag = nextTag("bridge-el");
    defineProbe(tag);
    const { container, rerender } = render(<CustomElement tag={tag} properties={{ args: { a: 1 }, actions: ["x"] }} />);
    const el = container.querySelector(tag) as Probe;
    expect(el.actions).toEqual(["x"]);
    rerender(<CustomElement tag={tag} properties={{ args: { a: 1 } }} />);
    expect(el.actions).toBeUndefined();
    expect(el.args).toEqual({ a: 1 });
  });

  it("a tag change on the same mount moves the listener and assigns every property afresh", () => {
    const [a, b] = [nextTag("first-el"), nextTag("second-el")];
    defineProbe(a);
    defineProbe(b);
    const onAnswer = vi.fn();
    const props = { args: { a: 1 }, interactive: true };
    const { container, rerender } = render(<CustomElement tag={a} properties={props} onAnswer={onAnswer} />);
    const first = container.querySelector(a) as Probe;
    rerender(<CustomElement tag={b} properties={props} onAnswer={onAnswer} />);
    const second = container.querySelector(b) as Probe;
    expect(second).not.toBeNull();
    // Same values, new element: assigned again, not skipped as unchanged.
    expect(second.sets.sort()).toEqual(["args", "interactive"]);
    expect(second.args).toBe(props.args);
    first.dispatchEvent(new CustomEvent("lq-answer", { detail: "old" }));
    expect(onAnswer).not.toHaveBeenCalled();
    second.dispatchEvent(new CustomEvent("lq-answer", { detail: "new" }));
    expect(onAnswer).toHaveBeenCalledWith("new");
  });
});

describe("custom element names", () => {
  it("valid names are lowercase with a hyphen", () => {
    for (const ok of ["order-card", "x-y", "my-el.v2", "a-", "my_el-1"]) expect(isCustomElementName(ok), ok).toBe(true);
    for (const bad of ["ordercard", "OrderCard", "Order-card", "order-Card", "1-card", "-card", "order card", "font-face", "annotation-xml", ""]) {
      expect(isCustomElementName(bad), bad).toBe(false);
    }
  });

  it("registerPart and registerWidget refuse an invalid tag with a clear error", () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    expect(() => lq.registerWidget("order_card", "OrderCard")).toThrow(/"OrderCard" is not a valid custom element name.*hyphen.*"order-card"/);
    expect(() => lq.registerPart("header", "header")).toThrow(/lq.registerPart: "header" is not a valid custom element name/);
    expect(() => lq.registerPart("header", "font-face")).toThrow(/not a valid custom element name/);
  });
});

describe("a custom element header's actions (I3)", () => {
  type Act = HeaderAction & { expanded?: boolean; icon?: unknown };
  const findEl = async (container: HTMLElement, tag: string) =>
    (await waitFor(() => {
      const found = container.querySelector(tag);
      expect(found).not.toBeNull();
      return found;
    })) as Probe;

  it("at 390px el.actions carry the nav toggle with expanded, which opens the chat list", async () => {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("max-width"), addEventListener() {}, removeEventListener() {} }) as unknown as MediaQueryList);
    try {
      const tag = nextTag("my-header");
      defineProbe(tag);
      const { container } = await renderApp((lq) => {
        lq.addHeaderAction({ id: "help", label: "Help", icon: "?", onClick() {} });
        lq.addHeaderAction({ id: "node", label: "Node", icon: h("b", null, "N"), onClick() {} });
        lq.registerPart("header", tag);
      });
      const el = await findEl(container, tag);
      const acts = () => el.actions as readonly Act[];
      expect(acts().map((a) => a.id)).toEqual(["toggle-nav", "help", "node", "appearance"]);
      expect(acts()[0]).toMatchObject({ id: "toggle-nav", label: "Show chats", expanded: false });
      // A string icon is passed on; a React node cannot be, so it is left out.
      expect(acts()[1].icon).toBe("?");
      expect("icon" in acts()[2]).toBe(false);
      expect(acts()[3]).toMatchObject({ id: "appearance", expanded: false });
      act(() => acts()[0].onClick());
      await waitFor(() => expect(container.querySelector(".lq-layout")!.className).toContain("nav-open"));
      expect(acts()[0]).toMatchObject({ id: "toggle-nav", label: "Hide chats", expanded: true });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("the appearance action reports expanded while the panel is open", async () => {
    const tag = nextTag("my-header");
    defineProbe(tag);
    const { container } = await renderApp((lq) => lq.registerPart("header", tag));
    const el = await findEl(container, tag);
    const appearance = () => (el.actions as readonly Act[]).find((a) => a.id === "appearance")!;
    act(() => appearance().onClick());
    await screen.findByRole("dialog");
    expect(appearance().expanded).toBe(true);
  });

  it("closing the panel returns focus to the element's own button in its shadow root", async () => {
    const tag = nextTag("shadow-header");
    class ShadowHeader extends HTMLElement {
      #actions: readonly HeaderAction[] = [];
      constructor() {
        super();
        const root = this.attachShadow({ mode: "open" });
        root.innerHTML = `<button type="button">Appearance</button>`;
        root.querySelector("button")!.addEventListener("click", () => this.#actions.find((a) => a.id === "appearance")?.onClick());
      }
      set actions(v: readonly HeaderAction[]) {
        this.#actions = v;
      }
    }
    customElements.define(tag, ShadowHeader);
    const { container } = await renderApp((lq) => lq.registerPart("header", tag));
    const el = await findEl(container, tag);
    const button = el.shadowRoot!.querySelector("button")!;
    button.focus();
    expect(el.shadowRoot!.activeElement).toBe(button);
    act(() => button.click());
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(document.activeElement).toBe(el);
    expect(el.shadowRoot!.activeElement).toBe(button);
  });

  it("at 390px closing the chat list returns focus to the element's own toggle", async () => {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("max-width"), addEventListener() {}, removeEventListener() {} }) as unknown as MediaQueryList);
    try {
      const tag = nextTag("nav-header");
      class NavHeader extends HTMLElement {
        #actions: readonly HeaderAction[] = [];
        constructor() {
          super();
          const root = this.attachShadow({ mode: "open" });
          root.innerHTML = `<button type="button">Chats</button>`;
          root.querySelector("button")!.addEventListener("click", () => this.#actions.find((a) => a.id === "toggle-nav")?.onClick());
        }
        set actions(v: readonly HeaderAction[]) {
          this.#actions = v;
        }
      }
      customElements.define(tag, NavHeader);
      const { container } = await renderApp((lq) => lq.registerPart("header", tag));
      const el = await findEl(container, tag);
      const button = el.shadowRoot!.querySelector("button")!;
      button.focus();
      act(() => button.click());
      await waitFor(() => expect(container.querySelector(".lq-layout")!.className).toContain("nav-open"));
      fireEvent.keyDown(window, { key: "Escape" });
      await waitFor(() => expect(container.querySelector(".lq-layout")!.className).toContain("nav-closed"));
      expect(document.activeElement).toBe(el);
      expect(el.shadowRoot!.activeElement).toBe(button);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("at 390px closing the chat list with no toggle to return to focuses the composer", async () => {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("max-width"), addEventListener() {}, removeEventListener() {} }) as unknown as MediaQueryList);
    try {
      const tag = nextTag("my-header");
      defineProbe(tag);
      const { container } = await renderApp((lq) => lq.registerPart("header", tag));
      const el = await findEl(container, tag);
      (document.activeElement as HTMLElement | null)?.blur();
      act(() => (el.actions as readonly Act[]).find((a) => a.id === "toggle-nav")!.onClick());
      await waitFor(() => expect(container.querySelector(".lq-layout")!.className).toContain("nav-open"));
      fireEvent.keyDown(window, { key: "Escape" });
      await waitFor(() => expect(container.querySelector(".lq-layout")!.className).toContain("nav-closed"));
      expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Message" }));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("closing the panel with no Appearance button to return to focuses the composer", async () => {
    const tag = nextTag("my-header");
    defineProbe(tag);
    const { container } = await renderApp((lq) => lq.registerPart("header", tag));
    const el = await findEl(container, tag);
    (document.activeElement as HTMLElement | null)?.blur();
    act(() => (el.actions as readonly Act[]).find((a) => a.id === "appearance")!.onClick());
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Message" }));
  });
});

describe("a part's custom element that is never defined (M7)", () => {
  it("warns once, after plugins have loaded, and shows Default meanwhile", () => {
    const tag = nextTag("never-part");
    const registry = createPluginRegistry();
    registry.setLoading(true);
    createLq(readyStore(), registry).registerPart("sidebar", tag);
    const Default = () => h("p", { "data-testid": "default" }, "built in");
    render(
      <PluginContext.Provider value={registry}>
        <Slot name="sidebar" props={{}} Default={Default} />
        <Slot name="sidebar" props={{}} Default={Default} />
      </PluginContext.Provider>,
    );
    const warned = () => warnSpy.mock.calls.filter((c) => String(c[0]).includes(`<${tag}>`));
    expect(warned()).toHaveLength(0);
    act(() => registry.setLoading(false));
    expect(screen.getAllByTestId("default")).toHaveLength(2);
    expect(warned()).toHaveLength(1);
    expect(String(warned()[0][0])).toMatch(/part "sidebar".*not defined/);
  });
});

describe("el.actions is stable (Ruling Q49)", () => {
  it("keeps its identity across a streamed delta", async () => {
    const tag = nextTag("stable-header");
    defineProbe(tag);
    const { container, store } = await renderApp((lq) => lq.registerPart("header", tag));
    const el = (await waitFor(() => {
      const found = container.querySelector(tag);
      expect(found).not.toBeNull();
      return found;
    })) as Probe;
    act(() => {
      store.setState({ view: view([userMsg("u1", "hi"), { kind: "message", id: "a1", role: "assistant", text: "", attachments: [], streaming: true }], "running") });
    });
    const before = el.actions;
    const setsBefore = el.sets.filter((k) => k === "actions").length;
    act(() => {
      store.setState({ view: applyEvent(store.getState().view, { type: "TEXT_MESSAGE_CONTENT", messageId: "a1", delta: "Hello" }) });
    });
    act(() => {
      store.setState({ view: applyEvent(store.getState().view, { type: "TEXT_MESSAGE_CONTENT", messageId: "a1", delta: " there" }) });
    });
    expect(container.textContent).toContain("Hello there");
    expect(el.actions).toBe(before);
    expect(el.sets.filter((k) => k === "actions").length).toBe(setsBefore);
  });
});
