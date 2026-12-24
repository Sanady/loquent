export type Attachment = { id: string; name: string; content_type: string; size: number; url?: string };

export type Item =
  | { kind: "message"; id: string; role: "user" | "assistant"; text: string; attachments: Attachment[]; streaming: boolean }
  | { kind: "step"; name: string; status: "running" | "done" }
  // origin: the MCP server and tool, when Loquent recorded them (else see toolOrigin). failed:
  // the result is an error.
  | { kind: "tool"; id: string; name: string; args: string; result?: string; status: "running" | "done"; origin?: ToolOrigin; failed?: true }
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  // A plugin widget (widget "plugin") also carries its tool name. argsInvalid: the streamed
  // args were not valid JSON (args is then the placeholder {}). agentMade: a Connect card the
  // agent opened itself, so its args are the model's words.
  | { kind: "widget"; id: string; widget: BuiltinWidget | McpCard | "plugin"; tool?: string; args: any; answer?: any; argsComplete: boolean; argsInvalid?: true; agentMade?: true }
  | { kind: "error"; message: string; code?: string };

type BuiltinWidget = "confirm" | "select" | "form";
/** The cards Loquent itself opens around MCP tool calls. */
export type McpCard = "approve" | "connect" | "elicit";
export interface ToolOrigin {
  server: string;
  tool: string;
}

export type RunState = "idle" | "running" | "cancelled" | "failed" | "interrupted";

export interface ThreadView {
  items: Item[];
  run: RunState;
  runId?: string;
  lastSeq: number;
  /** The calls that wait for the user, from the last RUN_FINISHED: only these can be answered. */
  pending?: string[];
  /** The agent's MCP calls that wait with them: they go on once everything is answered. */
  held?: string[];
}

export type AgUiEvent =
  | { type: "RUN_STARTED"; threadId?: string; runId?: string }
  | { type: "RUN_FINISHED"; threadId?: string; runId?: string; outcome?: { type: string; pendingToolCallIds?: string[] }; metadata?: { heldToolCallIds?: string[] } & Record<string, unknown> }
  | { type: "RUN_ERROR"; message: string; code?: string }
  | { type: "TEXT_MESSAGE_START"; messageId: string; role?: string; metadata?: { attachments?: Attachment[] } & Record<string, unknown> }
  | { type: "TEXT_MESSAGE_CONTENT"; messageId: string; delta: string }
  | { type: "TEXT_MESSAGE_END"; messageId: string }
  | { type: "STEP_STARTED"; stepName: string }
  | { type: "STEP_FINISHED"; stepName: string }
  | { type: "TOOL_CALL_START"; toolCallId: string; toolCallName: string; parentMessageId?: string; metadata?: Record<string, unknown> }
  | { type: "TOOL_CALL_ARGS"; toolCallId: string; delta: string }
  | { type: "TOOL_CALL_END"; toolCallId: string }
  | { type: "TOOL_CALL_RESULT"; toolCallId: string; content: string; messageId?: string; metadata?: Record<string, unknown> }
  | { type: string; [key: string]: unknown };

const WIDGETS: ReadonlyMap<string, BuiltinWidget> = new Map([
  ["loquent_confirm", "confirm"],
  ["loquent_select", "select"],
  ["loquent_form", "form"],
]);
const MCP_CARDS: ReadonlyMap<string, McpCard> = new Map([
  ["loquent_approve", "approve"],
  ["loquent_connect", "connect"],
  ["loquent_elicit", "elicit"],
]);

/** True for a card only Loquent may open and draw: never a plugin's, whatever it registers. */
export function isMcpCard(widget: string): widget is McpCard {
  return widget === "approve" || widget === "connect" || widget === "elicit";
}

/**
 * The MCP server and tool behind a tool call: as Loquent recorded them, else from a name like
 * `<server>__<tool>`. The name is a guess: an agent's own tool may look the same, so whoever
 * shows this must also show the full name somewhere.
 */
export function toolOrigin(item: { name: string; origin?: ToolOrigin }): ToolOrigin | null {
  if (item.origin) return item.origin;
  const m = /^([a-z][a-z0-9_-]{0,31}?)__(.+)$/.exec(item.name);
  return m && { server: m[1], tool: m[2] };
}

/** The plugin widget tool names the server offers (`/api/config.plugin_widgets`). */
let pluginWidgets: ReadonlySet<string> = new Set();

/**
 * Name the plugin widget tools: their calls become widget items (`widget: "plugin"`), drawn by
 * the plugin that registered the tool, or the built-in Fallback when none did (safe mode, or a
 * plugin that failed to load). The store sets this from the config before any thread loads.
 */
export function setPluginWidgetTools(names: readonly string[]): void {
  pluginWidgets = new Set(names.filter((n) => !WIDGETS.has(n) && !MCP_CARDS.has(n)));
}

/** True for a widget tool the server offers: a built-in, or a plugin's (`plugin_widgets`). */
export function isWidgetTool(name: string): boolean {
  return WIDGETS.has(name) || pluginWidgets.has(name);
}

export function emptyView(): ThreadView {
  return { items: [], run: "idle", lastSeq: 0 };
}

function mapItem(items: Item[], index: number, fn: (i: Item) => Item): Item[] {
  return items.map((it, n) => (n === index ? fn(it) : it));
}

function findIndex(items: Item[], pred: (i: Item) => boolean): number {
  for (let n = items.length - 1; n >= 0; n--) if (pred(items[n])) return n;
  return -1;
}

const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x) => typeof x === "string") : []);

/** The item a tool call opens. */
function callItem(id: string, name: string, meta: Record<string, unknown>): Item {
  const agentMade = meta.agentMade === true;
  const mcp = MCP_CARDS.get(name);
  // An agent can't ask for approval or put a server's question: such a call opened nothing.
  if (mcp && !(agentMade && mcp !== "connect")) {
    return { kind: "widget", id, widget: mcp, args: "", argsComplete: false, ...(agentMade ? { agentMade } : {}) };
  }
  const widget = WIDGETS.get(name);
  if (widget) return { kind: "widget", id, widget, args: "", argsComplete: false };
  if (pluginWidgets.has(name)) return { kind: "widget", id, widget: "plugin", tool: name, args: "", argsComplete: false };
  // Only Loquent's own mark makes the names true: an agent can write any metadata it likes.
  const { server, tool, loquentRecorded } = meta;
  const origin = loquentRecorded === true && typeof server === "string" && typeof tool === "string" ? { origin: { server, tool } } : {};
  return { kind: "tool", id, name, args: "", status: "running", ...origin };
}

function parseJson(raw: string): { ok: true; value: unknown } | { ok: false } {
  try {
    return { ok: true, value: JSON.parse(raw) };
  } catch {
    return { ok: false };
  }
}

export function applyEvent(v: ThreadView, e: AgUiEvent, seq?: number): ThreadView {
  if (seq !== undefined && seq <= v.lastSeq) return v;
  const base: ThreadView = seq !== undefined ? { ...v, lastSeq: seq } : { ...v };
  // Typed loosely: the union's catch-all member defeats narrowing.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const ev = e as any;
  const items = base.items;

  switch (e.type) {
    case "RUN_STARTED":
      return { ...base, run: "running", runId: ev.runId };
    case "RUN_FINISHED":
      return {
        ...base,
        run: ev.outcome?.type === "cancelled" ? "cancelled" : "idle",
        pending: strings(ev.outcome?.pendingToolCallIds),
        held: strings(ev.metadata?.heldToolCallIds),
      };
    case "RUN_ERROR":
      return {
        ...base,
        run: "failed",
        pending: [],
        held: [],
        items: [...items, { kind: "error", message: ev.message, code: ev.code }],
      };
    case "TEXT_MESSAGE_START": {
      if (items.some((x) => x.kind === "message" && x.id === ev.messageId)) return base;
      const attachments: Attachment[] = Array.isArray(ev.metadata?.attachments) ? ev.metadata.attachments : [];
      const item: Item = {
        kind: "message",
        id: ev.messageId,
        role: ev.role === "user" ? "user" : "assistant",
        text: "",
        attachments,
        streaming: true,
      };
      // A new message moves the thread on: nothing asked before it can be answered any more.
      const moved = ev.role === "user" ? { pending: [], held: [] } : {};
      return { ...base, ...moved, items: [...items, item] };
    }
    case "TEXT_MESSAGE_CONTENT": {
      const i = findIndex(items, (x) => x.kind === "message" && x.id === ev.messageId);
      if (i < 0) return base;
      return { ...base, items: mapItem(items, i, (x) => (x.kind === "message" ? { ...x, text: x.text + ev.delta } : x)) };
    }
    case "TEXT_MESSAGE_END": {
      const i = findIndex(items, (x) => x.kind === "message" && x.id === ev.messageId);
      if (i < 0) return base;
      return { ...base, items: mapItem(items, i, (x) => (x.kind === "message" ? { ...x, streaming: false } : x)) };
    }
    case "STEP_STARTED":
      return { ...base, items: [...items, { kind: "step", name: ev.stepName, status: "running" }] };
    case "STEP_FINISHED": {
      const i = findIndex(items, (x) => x.kind === "step" && x.name === ev.stepName && x.status === "running");
      if (i < 0) return base;
      return { ...base, items: mapItem(items, i, (x) => (x.kind === "step" ? { ...x, status: "done" } : x)) };
    }
    case "TOOL_CALL_START": {
      if (items.some((x) => (x.kind === "tool" || x.kind === "widget") && x.id === ev.toolCallId)) return base;
      return { ...base, items: [...items, callItem(ev.toolCallId, ev.toolCallName, ev.metadata ?? {})] };
    }
    case "TOOL_CALL_ARGS": {
      const i = findIndex(items, (x) => (x.kind === "tool" || x.kind === "widget") && x.id === ev.toolCallId);
      if (i < 0) return base;
      return {
        ...base,
        items: mapItem(items, i, (x) =>
          (x.kind === "tool" || x.kind === "widget") && typeof x.args === "string" ? { ...x, args: x.args + ev.delta } : x,
        ),
      };
    }
    case "TOOL_CALL_END": {
      const i = findIndex(items, (x) => x.kind === "widget" && x.id === ev.toolCallId);
      if (i < 0) return base;
      return {
        ...base,
        items: mapItem(items, i, (x) => {
          if (x.kind !== "widget") return x;
          const parsed = typeof x.args === "string" ? parseJson(x.args || "{}") : { ok: true as const, value: x.args };
          return parsed.ok ? { ...x, args: parsed.value, argsComplete: true } : { ...x, args: {}, argsComplete: true, argsInvalid: true as const };
        }),
      };
    }
    case "TOOL_CALL_RESULT": {
      const i = findIndex(items, (x) => (x.kind === "tool" || x.kind === "widget") && x.id === ev.toolCallId);
      if (i < 0) return base;
      return {
        ...base,
        items: mapItem(items, i, (x) => {
          if (x.kind === "widget") {
            const parsed = parseJson(ev.content);
            return { ...x, answer: parsed.ok ? parsed.value : ev.content };
          }
          if (x.kind !== "tool") return x;
          const { failed: _before, ...rest } = x;
          return { ...rest, result: ev.content, status: "done", ...(ev.metadata?.isError === true ? { failed: true as const } : {}) };
        }),
      };
    }
    default:
      return base;
  }
}

export function applyEvents(v: ThreadView, es: AgUiEvent[]): ThreadView {
  return es.reduce((acc, e) => applyEvent(acc, e), v);
}
