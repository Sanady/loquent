/**
 * The plugin API (React flavour): the `lq` object a plugin's default export receives, and the
 * registry it writes into. Slot, the header and the widget host read the registry and re-render
 * whenever a plugin registers something, also long after loading (async code).
 *
 * Plugins get only what is listed on `Lq`: registration, read-only hooks and token values.
 * Nothing that changes the app's state (the store, its actions) is reachable from here.
 */
import * as React from "react";
import * as ReactDOM from "react-dom";
import { createContext, useContext, useMemo, useSyncExternalStore, type ComponentType, type ReactNode } from "react";
import { useStore } from "zustand";
import type { AppConfig, User } from "../api/client";
import { CONTRACT_TOKENS, STYLE_CONTRACT_VERSION } from "../parts";
import type { Item, RunState } from "../state/reducer";
import type { AppStore } from "../state/store";
import { plainTitle } from "../text";
import { useThemeInfo } from "../themeContext";

/** The parts a plugin may replace or wrap, each rendered through a Slot. */
export const SLOT_PARTS = ["header", "sidebar", "empty-state", "message", "composer", "login"] as const;
export type SlotPart = (typeof SLOT_PARTS)[number];

export type PartMode = "replace" | "wrap";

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

export interface ThreadInfo {
  /** The open thread's id; null for a new chat. */
  id: string | null;
  title: string;
  items: readonly Item[];
  run: RunState;
  /** True while a run is starting or running (send and answer would be refused). */
  busy: boolean;
}

export interface ConfigInfo {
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

// A component: a function or class, or a memo/forwardRef/lazy object. A string (a custom
// element tag) is part of the signature; Task 13 renders it.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyComponent = ComponentType<any>;

export interface Lq {
  version: typeof STYLE_CONTRACT_VERSION;
  React: typeof React;
  ReactDOM: typeof ReactDOM;
  registerPart(name: SlotPart | "appearance-panel", C: AnyComponent | string, opts?: { mode?: PartMode }): void;
  registerWidget(tool: string, C: ComponentType<WidgetProps> | string): void;
  addHeaderAction(a: HeaderAction): void;
  useThread(): Readonly<ThreadInfo>;
  useConfig(): Readonly<ConfigInfo>;
  useTheme(): ThemeInfo;
  tokens(): Record<string, string>;
}

// ---------- the registry ----------

export interface PartEntry {
  C: AnyComponent;
  mode: PartMode;
  /** Unique per registration: a new registration remounts the part (and its error boundary). */
  id: number;
}

export interface PluginRegistry {
  part(name: SlotPart): PartEntry | undefined;
  widget(tool: string): ComponentType<WidgetProps> | undefined;
  actions(): readonly HeaderAction[];
  /** True while plugins are loading: an unknown plugin widget shows Pending, not Fallback. */
  loading(): boolean;
  setLoading(on: boolean): void;
  setPart(name: SlotPart, C: AnyComponent, mode: PartMode): void;
  setWidget(tool: string, C: ComponentType<WidgetProps>): void;
  addAction(a: HeaderAction): void;
  subscribe(fn: () => void): () => void;
  /** Bumped on every change (the useSyncExternalStore snapshot). */
  version(): number;
  /** Set once loading has started for this registry, so plugins load once per page. */
  started: boolean;
}

export function createPluginRegistry(): PluginRegistry {
  const parts = new Map<SlotPart, PartEntry>();
  const widgets = new Map<string, ComponentType<WidgetProps>>();
  let actions: HeaderAction[] = [];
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
      widgets.set(tool, C);
      changed();
    },
    addAction(a) {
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

// ---------- lq ----------

const WEB_COMPONENTS_LATER = "Web Component parts arrive in Task 13";

const isComponent = (C: unknown): C is AnyComponent =>
  typeof C === "function" || (!!C && typeof C === "object" && "$$typeof" in (C as object));

function checkComponent(what: string, C: unknown): AnyComponent {
  if (typeof C === "string") throw new Error(WEB_COMPONENTS_LATER);
  if (!isComponent(C)) throw new TypeError(`${what}: expected a React component`);
  return C;
}

/** Create the `lq` object over the app's store, registering into `registry`. */
export function createLq(store: AppStore, registry: PluginRegistry = createPluginRegistry()): Lq {
  const lq: Lq = {
    version: STYLE_CONTRACT_VERSION,
    React,
    ReactDOM,

    registerPart(name, C, opts = {}) {
      if (name === "appearance-panel") throw new Error("appearance-panel cannot be replaced");
      if (!(SLOT_PARTS as readonly string[]).includes(name)) {
        throw new Error(`lq.registerPart: unknown part "${String(name)}". Valid parts: ${SLOT_PARTS.join(", ")}.`);
      }
      const mode = opts.mode ?? "replace";
      if (mode !== "replace" && mode !== "wrap") throw new Error(`lq.registerPart: mode must be "replace" or "wrap", not "${String(mode)}"`);
      registry.setPart(name as SlotPart, checkComponent("lq.registerPart", C), mode);
    },

    registerWidget(tool, C) {
      if (typeof tool !== "string" || !tool) throw new TypeError("lq.registerWidget: the tool name must be a non-empty string");
      registry.setWidget(tool, checkComponent("lq.registerWidget", C));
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
      return useMemo(() => Object.freeze({ id, title, items, run, busy }), [id, title, items, run, busy]);
    },

    useConfig() {
      const config = useStore(store, (s) => s.config);
      const user = useStore(store, (s) => s.user);
      return useMemo(() => Object.freeze({ config, user }), [config, user]);
    },

    useTheme() {
      const t = useThemeInfo();
      return useMemo(() => ({ id: t.id, scheme: t.scheme, tokens: t.tokens }), [t.id, t.scheme, t.tokens]);
    },

    tokens: () => readTokens(),
  };
  return Object.freeze(lq);
}
