import { render } from "@testing-library/react";
import { createElement as h } from "react";
import { afterEach, describe, expect, it } from "vitest";
import snapshotJson from "../__snapshots__/plugin-api.json";
import { Header } from "../components/Header";
import { MessageList } from "../components/MessageList";
import { setPluginWidgetTools } from "../state/reducer";
import { StoreProvider } from "../storeContext";
import { readyStore, userMsg, view } from "../test/helpers";
import { createLq, createPluginRegistry, PART_MODES, PLUGIN_ITEM_KEYS, PluginContext, SLOT_PARTS, type PluginRegistry } from "./api";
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
/** The properties Loquent assigns to a custom element widget and a custom element header. */
function elementPropertyNames(): string[] {
  const set = new Set<string>();
  class Probe extends HTMLElement {}
  for (const k of ["args", "answer", "interactive", "props", "actions", "item", "submit", "Default", "title"]) {
    Object.defineProperty(Probe.prototype, k, {
      set: () => void set.add(k),
      get: () => undefined,
    });
  }
  const widgetTag = `contract-widget-${++n}`;
  const headerTag = `contract-header-${n}`;
  customElements.define(widgetTag, class extends Probe {});
  customElements.define(headerTag, class extends Probe {});
  const registry = createPluginRegistry();
  const lq = createLq(readyStore(), registry);
  lq.registerWidget("order_card", widgetTag);
  lq.registerPart("header", headerTag);
  renderHost(registry);
  return [...set].sort();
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
      elementProperties: elementPropertyNames(),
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
