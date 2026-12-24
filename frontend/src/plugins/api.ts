/**
 * The plugin API (React flavour): the `lq` object a plugin's default export receives, and the
 * registry it writes into. Slot, the header and the widget host read the registry and re-render
 * whenever a plugin registers something, also long after loading (async code).
 *
 * Plugins get only what is listed on `Lq`: registration, read-only hooks and token values.
 * Nothing that changes the app's state (the store, its actions) is reachable from here.
 */
import * as React from "react";
import * as ReactDOMBase from "react-dom";
import { createRoot, hydrateRoot } from "react-dom/client";
import { createContext, useContext, useMemo, useSyncExternalStore, type ComponentType, type ReactNode } from "react";
import { useStore } from "zustand";
import type { AppConfig, User } from "../api/client";
import { CONTRACT_TOKENS, STYLE_CONTRACT_VERSION } from "../parts";
import { isWidgetTool, type RunState } from "../state/reducer";
import type { AppStore } from "../state/store";
import { plainTitle } from "../text";
import { useThemeInfo } from "../themeContext";
import { toPluginItems, type PluginItem } from "./items";

export { PLUGIN_ITEM_KEYS, PLUGIN_ITEM_STATES, type PluginItem, type PluginItemKind, type PluginItemState } from "./items";

/**
 * `lq.ReactDOM`: the app's react-dom, plus `createRoot` and `hydrateRoot` from react-dom/client
 * (a plugin rendering React into its own custom element's shadow root needs a root).
 */
const ReactDOM = Object.freeze({ ...ReactDOMBase, createRoot, hydrateRoot });

/** The parts a plugin may replace or wrap, each rendered through a Slot. */
export const SLOT_PARTS = ["header", "sidebar", "empty-state", "message", "composer", "login"] as const;
export type SlotPart = (typeof SLOT_PARTS)[number];

export type PartMode = "replace" | "wrap";

/**
 * The modes each part allows. `composer`, `login` and `empty-state` are wrap-only in 1.x so far:
 * their built-ins hold behaviour (sending, signing in, suggestions) with no props API yet.
 */
export const PART_MODES: Readonly<Record<SlotPart, readonly PartMode[]>> = Object.freeze({
  header: Object.freeze(["replace", "wrap"] as const),
  sidebar: Object.freeze(["replace", "wrap"] as const),
  "empty-state": Object.freeze(["wrap"] as const),
  message: Object.freeze(["replace", "wrap"] as const),
  composer: Object.freeze(["wrap"] as const),
  login: Object.freeze(["wrap"] as const),
});

/** What a plugin widget component receives. */
export interface WidgetProps {
  /** The tool call's arguments: `{message, key?, ...}`. */
  args: Record<string, unknown>;
  /** The stored answer, once the widget has been answered. */
  answer?: unknown;
  /** False while a run is starting or running, or once answered (or not the latest widget). */
  interactive: boolean;
  /**
   * Answer the tool call. Resolves true when the server accepted the answer (once the run it
   * started is over), false when it was refused: not interactive, busy, invalid, or a 400.
   * It never rejects.
   */
  submit(value: unknown): Promise<boolean>;
}

export interface HeaderAction {
  id: string;
  label: string;
  icon?: ReactNode;
  onClick(): void;
}

/**
 * A header button as data, for a custom element header (`el.actions`): the built-in
 * `toggle-nav`, `new-chat`, `connections`, `appearance` and `sign-out` that apply, and the plugin actions.
 */
export interface ElementAction {
  id: string;
  label: string;
  /** A plugin action's icon, when it is a string (a React node cannot be passed on). */
  icon?: string;
  /** `toggle-nav`, `connections` and `appearance`: whether the chat list or the panel is open (aria-expanded). */
  expanded?: boolean;
  onClick(): void;
}

/**
 * Read-only views of the app state. `items` are PluginItems (a stable projection, frozen);
 * `config` is the app's live object, shared with the rest of the UI: read it, never mutate it
 * (development builds deep-freeze both, so a mutation throws there).
 */
export interface ThreadInfo {
  /** The open thread's id; null for a new chat. */
  id: string | null;
  title: string;
  /** The thread's items as PluginItems, read-only. Their text and args come from the model: render them as text. */
  items: readonly PluginItem[];
  run: RunState;
  /** True while a run is starting or running (send and answer would be refused). */
  busy: boolean;
}

export interface ConfigInfo {
  /** The server config, live and read-only: do not mutate. */
  config: AppConfig | null;
  /** The signed-in user: undefined while not yet known, null when nobody is signed in. */
  user: User | null | undefined;
}

export interface ThemeInfo {
  id: string;
  scheme: "light" | "dark";
  /** The computed `--lq-*` values, by contract token name (`accent`, `space-4`, ...). */
  tokens: Readonly<Record<string, string>>;
}

// A component: a function or class, or a memo/forwardRef/lazy object; or a string, the tag of a
// custom element the plugin defines itself (the Web Component flavour).
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyProps = any;
type AnyComponent = ComponentType<AnyProps>;

/** A React component, or a custom element tag name (the Web Component flavour). */
export type PluginComponent<P> = ComponentType<P> | string;

export interface Lq {
  version: typeof STYLE_CONTRACT_VERSION;
  React: typeof React;
  ReactDOM: typeof ReactDOM;
  registerPart(name: SlotPart | "appearance-panel", C: PluginComponent<AnyProps>, opts?: { mode?: PartMode }): void;
  registerWidget(tool: string, C: PluginComponent<WidgetProps>): void;
  addHeaderAction(a: HeaderAction): void;
  useThread(): Readonly<ThreadInfo>;
  useConfig(): Readonly<ConfigInfo>;
  useTheme(): ThemeInfo;
  tokens(): Record<string, string>;
}

// ---------- the registry ----------

export interface PartEntry {
  /** A React component, or a custom element tag. */
  C: PluginComponent<AnyProps>;
  mode: PartMode;
  /** Unique per registration: a new registration remounts the part (and its error boundary). */
  id: number;
}

export interface WidgetEntry {
  /** A React component, or a custom element tag. */
  C: PluginComponent<WidgetProps>;
  /** Unique per registration: a new registration remounts the widget (and its error boundary). */
  id: number;
}

export interface PluginRegistry {
  part(name: SlotPart): PartEntry | undefined;
  widget(tool: string): WidgetEntry | undefined;
  actions(): readonly HeaderAction[];
  /** Unique per registration of the action: a new registration remounts it (and its error boundary). */
  actionId(a: HeaderAction): number;
  /** True while plugins are loading: an unknown plugin widget shows Pending, not Fallback. */
  loading(): boolean;
  setLoading(on: boolean): void;
  setPart(name: SlotPart, C: PluginComponent<AnyProps>, mode: PartMode): void;
  setWidget(tool: string, C: PluginComponent<WidgetProps>): void;
  addAction(a: HeaderAction): void;
  subscribe(fn: () => void): () => void;
  /** Bumped on every change (the useSyncExternalStore snapshot). */
  version(): number;
  /** Set once loading has started for this registry, so plugins load once per page. */
  started: boolean;
}

export function createPluginRegistry(): PluginRegistry {
  const parts = new Map<SlotPart, PartEntry>();
  const widgets = new Map<string, WidgetEntry>();
  let actions: HeaderAction[] = [];
  const actionIds = new WeakMap<HeaderAction, number>();
  let loading = false;
  let version = 0;
  let registrations = 0;
  const listeners = new Set<() => void>();
  const changed = () => {
    version++;
    for (const fn of [...listeners]) fn();
  };
  return {
    part: (name) => parts.get(name),
    widget: (tool) => widgets.get(tool),
    actions: () => actions,
    actionId: (a) => actionIds.get(a) ?? 0,
    loading: () => loading,
    setLoading(on) {
      if (loading === on) return;
      loading = on;
      changed();
    },
    setPart(name, C, mode) {
      if (parts.has(name)) console.warn(`[loquent] part "${name}" was registered twice; the last registration wins`);
      parts.set(name, { C, mode, id: ++registrations });
      changed();
    },
    setWidget(tool, C) {
      if (widgets.has(tool)) console.warn(`[loquent] widget "${tool}" was registered twice; the last registration wins`);
      widgets.set(tool, { C, id: ++registrations });
      changed();
    },
    addAction(a) {
      actionIds.set(a, ++registrations);
      if (actions.some((x) => x.id === a.id)) {
        console.warn(`[loquent] header action "${a.id}" was registered twice; the last registration wins`);
        actions = actions.map((x) => (x.id === a.id ? a : x));
      } else actions = [...actions, a];
      changed();
    },
    subscribe(fn) {
      listeners.add(fn);
      return () => void listeners.delete(fn);
    },
    version: () => version,
    started: false,
  };
}

/** An empty registry for trees rendered without plugins (tests, safe mode). */
export const PluginContext = createContext<PluginRegistry>(createPluginRegistry());

/** The registry, re-rendering the caller whenever a plugin registers something. */
export function usePlugins(): PluginRegistry {
  const registry = useContext(PluginContext);
  useSyncExternalStore(registry.subscribe, registry.version, registry.version);
  return registry;
}

// ---------- tokens ----------

/** The computed `--lq-*` value of every contract token, keyed by token name. */
export function readTokens(el: Element = document.documentElement): Record<string, string> {
  const cs = getComputedStyle(el);
  const out: Record<string, string> = {};
  for (const t of CONTRACT_TOKENS) out[t] = cs.getPropertyValue(`--lq-${t}`).trim();
  return out;
}

// ---------- read-only state ----------

const frozen = new WeakSet<object>();

/**
 * Development builds only: deep-freeze what plugins get from the app's state, so a plugin
 * that mutates it fails loudly in development instead of corrupting the UI in production.
 * The app's own state updates are immutable, so freezing never gets in their way.
 */
export function devFreeze<T>(value: T): T {
  if (!import.meta.env.DEV) return value;
  const walk = (v: unknown) => {
    if (!v || typeof v !== "object" || frozen.has(v)) return;
    const proto = Object.getPrototypeOf(v);
    if (proto !== Object.prototype && proto !== Array.prototype && proto !== null) return;
    frozen.add(v);
    Object.freeze(v);
    for (const k of Object.keys(v)) walk((v as Record<string, unknown>)[k]);
  };
  walk(value);
  return value;
}

// ---------- lq ----------

const isComponent = (C: unknown): C is AnyComponent =>
  typeof C === "function" || (!!C && typeof C === "object" && "$$typeof" in (C as object));

// The HTML custom element names that are reserved, so never valid.
const RESERVED_TAGS = new Set(["annotation-xml", "color-profile", "font-face", "font-face-src", "font-face-uri", "font-face-format", "font-face-name", "missing-glyph"]);
// A valid custom element name, ASCII only: a lowercase letter first, and a hyphen.
const CUSTOM_ELEMENT_NAME = /^[a-z][a-z0-9._]*-[a-z0-9._-]*$/;

/** True for a valid custom element name, such as `order-card`. */
export function isCustomElementName(tag: string): boolean {
  return CUSTOM_ELEMENT_NAME.test(tag) && !RESERVED_TAGS.has(tag);
}

function checkComponent(what: string, C: unknown): PluginComponent<AnyProps> {
  if (typeof C === "string") {
    if (!isCustomElementName(C)) {
      throw new TypeError(
        `${what}: "${C}" is not a valid custom element name. Use lowercase letters, digits, "." or "_", starting with a letter and containing a hyphen, such as "order-card".`,
      );
    }
    return C;
  }
  if (!isComponent(C)) throw new TypeError(`${what}: expected a React component or a custom element tag name`);
  return C;
}

/** Create the `lq` object over the app's store, registering into `registry`. */
export function createLq(store: AppStore, registry: PluginRegistry = createPluginRegistry()): Lq {
  const warnedTools = new Set<string>();
  const lq: Lq = {
    version: STYLE_CONTRACT_VERSION,
    React,
    ReactDOM,

    registerPart(name, C, opts = {}) {
      if (name === "appearance-panel") throw new Error("appearance-panel cannot be replaced");
      if (!(SLOT_PARTS as readonly string[]).includes(name)) {
        throw new Error(`lq.registerPart: unknown part "${String(name)}". Valid parts: ${SLOT_PARTS.join(", ")}.`);
      }
      const allowed = PART_MODES[name as SlotPart];
      const mode = opts.mode ?? "replace";
      if (mode !== "replace" && mode !== "wrap") throw new Error(`lq.registerPart: mode must be "replace" or "wrap", not "${String(mode)}"`);
      if (!allowed.includes(mode)) {
        throw new Error(`lq.registerPart: "${name}" can only be wrapped in lq.version ${STYLE_CONTRACT_VERSION}: pass { mode: "wrap" } and render Default.`);
      }
      registry.setPart(name as SlotPart, checkComponent("lq.registerPart", C), mode);
    },

    registerWidget(tool, C) {
      if (typeof tool !== "string" || !tool) throw new TypeError("lq.registerWidget: the tool name must be a non-empty string");
      const checked = checkComponent("lq.registerWidget", C);
      // Only the server decides which tools the agent may call: a widget for a tool it does not
      // offer is never shown (a misspelt name, or a missing <stem>.tools.json).
      if (!isWidgetTool(tool) && !warnedTools.has(tool)) {
        warnedTools.add(tool);
        console.warn(
          `[loquent] lq.registerWidget("${tool}"): the server offers no widget tool "${tool}", so this widget is never shown. ` +
            `Declare it in a <stem>.tools.json beside the plugin (built-in tools: loquent_confirm, loquent_select, loquent_form).`,
        );
      }
      registry.setWidget(tool, checked);
    },

    addHeaderAction(a) {
      if (!a || typeof a.id !== "string" || !a.id) throw new TypeError("lq.addHeaderAction: id must be a non-empty string");
      if (typeof a.label !== "string" || !a.label) throw new TypeError("lq.addHeaderAction: label must be a non-empty string");
      if (typeof a.onClick !== "function") throw new TypeError("lq.addHeaderAction: onClick must be a function");
      registry.addAction(Object.freeze({ id: a.id, label: a.label, icon: a.icon, onClick: a.onClick }));
    },

    useThread() {
      const id = useStore(store, (s) => s.currentThreadId);
      const items = useStore(store, (s) => s.view.items);
      const run = useStore(store, (s) => s.view.run);
      const busy = useStore(store, (s) => s.starting || s.busy || s.view.run === "running");
      const title = useStore(store, (s) => {
        const t = s.currentThreadId ? s.threads.find((x) => x.id === s.currentThreadId) : undefined;
        return t ? plainTitle(t.title) : "";
      });
      return useMemo(() => Object.freeze({ id, title, items: devFreeze(toPluginItems(items)), run, busy }), [id, title, items, run, busy]);
    },

    useConfig() {
      const config = useStore(store, (s) => s.config);
      const user = useStore(store, (s) => s.user);
      return useMemo(() => Object.freeze({ config: devFreeze(config), user }), [config, user]);
    },

    useTheme() {
      const t = useThemeInfo();
      return useMemo(() => ({ id: t.id, scheme: t.scheme, tokens: t.tokens }), [t.id, t.scheme, t.tokens]);
    },

    tokens: () => readTokens(),
  };
  return Object.freeze(lq);
}
