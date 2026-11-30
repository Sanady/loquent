import {
  Component,
  createElement,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ComponentType,
  type ErrorInfo,
  type ReactNode,
} from "react";
import { part } from "../parts";
import { Pending, useAnswer } from "../widgets/common";
import type { WidgetItem } from "../widgets/registry";
import { usePlugins, type HeaderAction, type SlotPart, type WidgetEntry } from "./api";

/** What has been logged already, so a broken registration logs once, not once per instance. */
const logged = new WeakSet<object>();

/** Errors thrown by a built-in part rendered inside a plugin's wrapper (see BuiltinGuard). */
const builtinErrors = new WeakSet<object>();
const isBuiltinError = (e: unknown) => !!e && typeof e === "object" && builtinErrors.has(e);

/**
 * Isolates plugin code that throws while rendering: it shows `fallback` instead and logs the
 * error once per registration (`source`; `what` names it in the log). An error from a built-in
 * part inside a plugin's wrapper is not the plugin's: it is passed on, as without the plugin.
 */
export class PluginBoundary extends Component<
  { what: string; source: object; fallback: ReactNode; children: ReactNode },
  { failed: boolean; error: unknown }
> {
  state = { failed: false, error: undefined as unknown };
  static getDerivedStateFromError(error: unknown) {
    return { failed: true, error };
  }
  componentDidCatch(error: unknown, _info: ErrorInfo) {
    if (isBuiltinError(error) || logged.has(this.props.source)) return;
    logged.add(this.props.source);
    console.error(`[loquent] plugin ${this.props.what} failed`, error);
  }
  render() {
    if (!this.state.failed) return this.props.children;
    if (isBuiltinError(this.state.error)) throw this.state.error;
    return this.props.fallback;
  }
}

/** Marks an error thrown by the built-in part a plugin wraps, and passes it on. */
class BuiltinGuard extends Component<{ children: ReactNode }, { failed: boolean; error: unknown }> {
  state = { failed: false, error: undefined as unknown };
  static getDerivedStateFromError(error: unknown) {
    if (error && typeof error === "object") builtinErrors.add(error);
    return { failed: true, error };
  }
  render() {
    if (this.state.failed) throw this.state.error;
    return this.props.children;
  }
}

/**
 * The root's `onCaughtError` (main.tsx): React's default logs every error an error boundary
 * catches. Plugin errors are logged once by PluginBoundary instead, so they are skipped here;
 * every other caught error is logged as React does by default.
 */
export function onCaughtError(error: unknown, info: { componentStack?: string; errorBoundary?: Component<unknown> | undefined }) {
  if (info.errorBoundary instanceof PluginBoundary || info.errorBoundary instanceof BuiltinGuard) return;
  if (!import.meta.env.DEV) {
    console.error(error);
    return;
  }
  const name = info.errorBoundary?.constructor?.name || "Anonymous";
  console.error(
    "%o\n\n%s\n\n%s\n",
    error,
    "The above error occurred in one of your React components.",
    `React will try to recreate this component tree from scratch using the error boundary you provided, ${name}.`,
  );
}

const guardedDefaults = new WeakMap<object, ComponentType<object>>();

/** `Default` for a wrapper: the built-in part, whose own errors are never blamed on the plugin. */
function guarded<P extends object>(Default: ComponentType<P>): ComponentType<P> {
  let G = guardedDefaults.get(Default) as ComponentType<P> | undefined;
  if (!G) {
    const Guarded = (props: P) => (
      <BuiltinGuard>
        <Default {...props} />
      </BuiltinGuard>
    );
    Guarded.displayName = Default.displayName || Default.name || "Default";
    G = Guarded;
    guardedDefaults.set(Default, G as ComponentType<object>);
  }
  return G;
}

// ---------- the Web Component flavour ----------

/** True once the custom element `tag` is defined (null: no tag, nothing to wait for). */
function useDefined(tag: string | null): boolean {
  const isDefined = () => !!tag && typeof customElements !== "undefined" && !!customElements.get(tag);
  const [defined, setDefined] = useState<string | null>(() => (isDefined() ? tag : null));
  const ok = !!tag && (defined === tag || isDefined());
  useEffect(() => {
    if (!tag || ok || typeof customElements === "undefined") return;
    let live = true;
    void customElements.whenDefined(tag).then(() => live && setDefined(tag));
    return () => {
      live = false;
    };
  }, [tag, ok]);
  return ok;
}

/**
 * A plugin's custom element: `<tag>`, with `properties` assigned as element properties (again
 * whenever one changes), and an `lq-answer` CustomEvent from it passed to `onAnswer`. It is
 * only rendered once the element is defined, so the element's own property setters run.
 */
function CustomElement({
  tag,
  properties,
  onAnswer,
  children,
}: {
  tag: string;
  properties: Record<string, unknown>;
  onAnswer?: (value: unknown) => void;
  children?: ReactNode;
}) {
  const ref = useRef<HTMLElement>(null);
  const assigned = useRef(new Map<string, unknown>());
  useLayoutEffect(() => {
    const el = ref.current as (HTMLElement & Record<string, unknown>) | null;
    if (!el) return;
    for (const [k, v] of Object.entries(properties)) {
      if (assigned.current.has(k) && Object.is(assigned.current.get(k), v)) continue;
      el[k] = v;
      assigned.current.set(k, v);
    }
  });
  const answer = useRef(onAnswer);
  useLayoutEffect(() => {
    answer.current = onAnswer;
  });
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const on = (e: Event) => answer.current?.((e as CustomEvent).detail);
    el.addEventListener("lq-answer", on);
    return () => el.removeEventListener("lq-answer", on);
  }, []);
  return createElement(tag, { ref }, children);
}

// ---------- slots, actions, widgets ----------

/**
 * A replaceable part. Without a plugin it renders `Default` with `props`, so the DOM is unchanged.
 * A replacement gets `props`; a wrapper gets `{...props, Default}`. Either falls back to `Default`
 * if it throws while rendering.
 *
 * A custom element replacement gets `el.props` (the same props) and each of `elementProps` as
 * properties (the header: `el.actions`); a custom element wrapper also gets the built-in part as
 * its light-DOM children (show it with a `<slot>`). Until the element is defined, `Default` shows.
 */
export function Slot<P extends object>({
  name,
  props,
  Default,
  elementProps,
}: {
  name: SlotPart;
  props: P;
  Default: ComponentType<P>;
  elementProps?: Record<string, unknown>;
}) {
  const entry = usePlugins().part(name);
  const tag = entry && typeof entry.C === "string" ? entry.C : null;
  const defined = useDefined(tag);
  if (!entry || (tag && !defined)) return <Default {...props} />;
  const { C, mode, id } = entry;
  let body: ReactNode;
  if (typeof C === "string") {
    body = (
      <CustomElement key={C} tag={C} properties={{ ...elementProps, props }}>
        {mode === "wrap" ? (
          <BuiltinGuard>
            <Default {...props} />
          </BuiltinGuard>
        ) : null}
      </CustomElement>
    );
  } else {
    body = mode === "wrap" ? <C {...props} Default={guarded(Default)} /> : <C {...props} />;
  }
  return (
    <PluginBoundary key={id} what={`part "${name}"`} source={entry} fallback={<Default {...props} />}>
      {body}
    </PluginBoundary>
  );
}

/** A plugin's header action (`lq.addHeaderAction`). */
export function PluginAction({ action }: { action: HeaderAction }) {
  const onClick = () => {
    try {
      action.onClick();
    } catch (e) {
      console.error(`[loquent] header action "${action.id}" failed`, e);
    }
  };
  return (
    <PluginBoundary what={`header action "${action.id}"`} source={action} fallback={null}>
      <button type="button" className="lq-icon-btn" aria-label={action.label} title={action.label} data-lq-action={action.id} onClick={onClick}>
        {action.icon ?? action.label}
      </button>
    </PluginBoundary>
  );
}

/**
 * A widget drawn by a plugin (`lq.registerWidget`): a React component, or a custom element that
 * gets `args`, `answer` and `interactive` as properties and answers with an `lq-answer` event.
 * The host keys it by registration, so a new registration starts with a fresh error boundary.
 */
export function PluginWidget({
  item,
  tool,
  args,
  entry,
  interactive,
  fallback,
}: {
  item: WidgetItem;
  tool: string;
  args: Record<string, unknown>;
  entry: WidgetEntry;
  interactive: boolean;
  fallback: ReactNode;
}) {
  const { disabled, submit } = useAnswer(item, interactive && item.answer === undefined);
  const { C } = entry;
  const tag = typeof C === "string" ? C : null;
  const defined = useDefined(tag);
  if (tag && !defined) return <Pending />;
  return (
    <PluginBoundary what={`widget "${tool}"`} source={entry} fallback={fallback}>
      <div className="lq-widget" {...part("widget")} data-widget={tool}>
        {typeof C === "string" ? (
          <CustomElement tag={C} properties={{ args, answer: item.answer, interactive: !disabled }} onAnswer={(v) => void submit(v)} />
        ) : (
          <C args={args} answer={item.answer} interactive={!disabled} submit={submit} />
        )}
      </div>
    </PluginBoundary>
  );
}
