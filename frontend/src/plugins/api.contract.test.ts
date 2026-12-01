import { render } from "@testing-library/react";
import { createElement as h } from "react";
import { afterEach, describe, expect, it } from "vitest";
import snapshotJson from "../__snapshots__/plugin-api.json";
import { Header } from "../components/Header";
import { MessageList } from "../components/MessageList";
import { setPluginWidgetTools } from "../state/reducer";
import { StoreProvider } from "../storeContext";
import { readyStore, userMsg, view } from "../test/helpers";
import { createLq, createPluginRegistry, PART_MODES, PLUGIN_ITEM_KEYS, PLUGIN_ITEM_STATES, PluginContext, SLOT_PARTS, type PluginRegistry } from "./api";
import { ANSWER_EVENT } from "./Slot";

// A plain JSON comparison on purpose (not toMatchSnapshot), so `vitest -u` cannot rewrite it.
const snapshot: unknown = snapshotJson;

afterEach(() => setPluginWidgetTools([]));

/** Render a plugin widget for `order_card`, and a header, through the real host components. */
function renderHost(registry: PluginRegistry) {
  setPluginWidgetTools(["order_card"]);
  const store = readyStore({
    view: view([
      userMsg("u1", "order"),
      { kind: "widget", id: "w1", widget: "plugin", tool: "order_card", args: { message: "m" }, argsComplete: true },
    ]),
  });
  render(
    h(
      PluginContext.Provider,
      { value: registry },
      h(StoreProvider, { store, children: [h(Header, { key: "h", navId: "nav", navOpen: false, onToggleNav() {}, onAppearance() {} }), h(MessageList, { key: "m" })] }),
    ),
  );
}

/** The widget props a React widget receives. */
function widgetPropKeys(): string[] {
  const registry = createPluginRegistry();
  let keys: string[] = [];
  createLq(readyStore(), registry).registerWidget("order_card", (p: object) => ((keys = Object.keys(p).sort()), null));
  renderHost(registry);
  return keys;
}

let n = 0;
/**
 * Everything the bridge assigns to a custom element widget and a custom element header, read
 * from the elements themselves: a plain element has no accessors, so each assignment leaves an
 * own property (React's own `__react*` keys aside). A new property fails the snapshot.
 */
function bridge(): { elementProperties: string[]; elementActionKeys: string[] } {
  const widgetTag = `contract-widget-${++n}`;
  const headerTag = `contract-header-${n}`;
  customElements.define(widgetTag, class extends HTMLElement {});
  customElements.define(headerTag, class extends HTMLElement {});
  const registry = createPluginRegistry();
  const lq = createLq(readyStore(), registry);
  lq.registerWidget("order_card", widgetTag);
  lq.registerPart("header", headerTag);
  // A plugin action with a string icon, so every optional ElementAction key shows.
  lq.addHeaderAction({ id: "x", label: "X", icon: "?", onClick() {} });
  renderHost(registry);
  const own = (tag: string) => Object.keys(document.querySelector(tag)!).filter((k) => !k.startsWith("__react"));
  const actions = (document.querySelector(headerTag) as unknown as { actions: readonly object[] }).actions;
  return {
    elementProperties: [...new Set([...own(widgetTag), ...own(headerTag)])].sort(),
    elementActionKeys: [...new Set(actions.flatMap((a) => Object.keys(a)))].sort(),
  };
}

describe("plugin API surface", () => {
  it("matches the committed snapshot", () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    const current = {
      version: lq.version,
      parts: [...SLOT_PARTS],
      modes: Object.fromEntries(SLOT_PARTS.map((p) => [p, [...PART_MODES[p]]])),
      lq: Object.keys(lq).sort(),
      widgetProps: widgetPropKeys(),
      pluginItem: [...PLUGIN_ITEM_KEYS].sort(),
      itemStates: Object.fromEntries(Object.entries(PLUGIN_ITEM_STATES).map(([k, v]) => [k, [...v]])),
      ...bridge(),
      answerEvent: ANSWER_EVENT,
    };
    if (JSON.stringify(current) !== JSON.stringify(snapshot)) {
      throw new Error(
        "The plugin API changed: bump lq.version (STYLE_CONTRACT_VERSION in src/parts.ts: major for a removal or rename, " +
          "minor for an addition), then update src/__snapshots__/plugin-api.json (and src/__snapshots__/contract.json) by hand.\n" +
          `Committed: ${JSON.stringify(snapshot)}\nNow:       ${JSON.stringify(current)}`,
      );
    }
    expect(current).toEqual(snapshot);
  });
});
