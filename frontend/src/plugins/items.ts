/**
 * PluginItem: the stable, read-only view of a thread item that plugins get (`useThread().items`
 * and the `message` part's `props.item`), never the app's internal reducer items, whose shape
 * may change in any release.
 *
 * Everything in a PluginItem except `id`, `kind` and `state` comes from the model or the agent:
 * render it as text (React escaping, `textContent`), never as HTML.
 */
import { toolOrigin, type Item } from "../state/reducer";

/**
 * Each kind of PluginItem and the states it can be in (pinned in src/__snapshots__/plugin-api.json).
 * message: streaming | done; activity (a step or a tool call the agent ran): running | done;
 * widget: streaming (args still arriving) | pending (waiting for an answer) | answered;
 * error: none (an error item has no `state`).
 */
export const PLUGIN_ITEM_STATES = Object.freeze({
  message: Object.freeze(["streaming", "done"] as const),
  activity: Object.freeze(["running", "done"] as const),
  widget: Object.freeze(["streaming", "pending", "answered"] as const),
  error: Object.freeze([] as const),
});

export type PluginItemKind = keyof typeof PLUGIN_ITEM_STATES;
export type PluginItemState = (typeof PLUGIN_ITEM_STATES)[PluginItemKind][number];

export interface PluginItem {
  /** Stable for the item's life: the message or tool call id; `step-<n>` / `error-<n>` otherwise. */
  id: string;
  /** "message"; "activity" (a step or a tool call the agent ran); "widget"; "error". */
  kind: PluginItemKind;
  /** Messages only. */
  role?: "user" | "assistant";
  /** A message's text, a step's name, or an error's message. */
  text?: string;
  /** The tool name of a tool call or widget (`loquent_confirm` for a built-in widget). */
  tool?: string;
  /**
   * The MCP server of a tool call, as its row shows it. Without word from the server it is taken
   * from a `<server>__<tool>` name, which an agent's own tool may also have. `tool` stays whole.
   */
  server?: string;
  /**
   * A tool call's or widget's arguments, a copy: the parsed object; null while they stream, or
   * when they are not a JSON object (malformed JSON included). Empty args ("" or "{}") are {}.
   */
  args?: Record<string, unknown> | null;
  /** A widget's stored answer once answered, a copy. */
  answer?: unknown;
  /** One of PLUGIN_ITEM_STATES[kind]; absent for an error. */
  state?: PluginItemState;
}

/** Every key a PluginItem may have (pinned in src/__snapshots__/plugin-api.json). */
export const PLUGIN_ITEM_KEYS = ["id", "kind", "role", "text", "tool", "server", "args", "answer", "state"] as const satisfies readonly (keyof PluginItem)[];

const cache = new WeakMap<Item, { index: number; value: PluginItem }>();
const sources = new WeakMap<PluginItem, Item>();

function parseArgs(raw: unknown): Record<string, unknown> | null {
  let a = raw;
  if (typeof a === "string") {
    try {
      a = JSON.parse(a);
    } catch {
      return null;
    }
  }
  return a && typeof a === "object" && !Array.isArray(a) ? (a as Record<string, unknown>) : null;
}

/** A deep copy of JSON-like data (args and answers come from JSON). */
function copy<T>(v: T): T {
  if (v === null || typeof v !== "object") return v;
  try {
    return structuredClone(v);
  } catch {
    return JSON.parse(JSON.stringify(v)) as T;
  }
}

function project(item: Item, index: number): PluginItem {
  switch (item.kind) {
    case "message":
      return { id: item.id, kind: "message", role: item.role, text: item.text, state: item.streaming ? "streaming" : "done" };
    case "step":
      return { id: `step-${index}`, kind: "activity", text: item.name, state: item.status };
    case "tool": {
      const origin = toolOrigin(item);
      return { id: item.id, kind: "activity", tool: item.name, ...(origin ? { server: origin.server } : {}), args: parseArgs(item.args), state: item.status };
    }
    case "widget": {
      const p: PluginItem = {
        id: item.id,
        kind: "widget",
        tool: item.widget === "plugin" ? (item.tool ?? "") : `loquent_${item.widget}`,
        // A copy, so a plugin never holds (or freezes) the reducer's objects.
        args: item.argsComplete && !item.argsInvalid ? copy(parseArgs(item.args)) : null,
        state: !item.argsComplete ? "streaming" : item.answer !== undefined ? "answered" : "pending",
      };
      if (item.answer !== undefined) p.answer = copy(item.answer);
      return p;
    }
    case "error":
      return { id: `error-${index}`, kind: "error", text: item.message };
  }
}

/** The PluginItem for a reducer item at `index`: the same object while the item is unchanged. */
export function toPluginItem(item: Item, index: number): PluginItem {
  const hit = cache.get(item);
  if (hit && hit.index === index) return hit.value;
  const value = Object.freeze(project(item, index));
  cache.set(item, { index, value });
  sources.set(value, item);
  return value;
}

/** The thread's items as PluginItems (a frozen array). */
export function toPluginItems(items: readonly Item[]): readonly PluginItem[] {
  return Object.freeze(items.map((it, i) => toPluginItem(it, i)));
}

/** The reducer item a PluginItem was made from; undefined for a copy a plugin made. */
export function sourceItem(item: PluginItem): Item | undefined {
  return sources.get(item);
}
