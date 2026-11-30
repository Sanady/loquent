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

function logOnce(source: object, what: string, error: unknown) {
  if (logged.has(source)) return;
  logged.add(source);
  console.error(`[loquent] plugin ${what} failed`, error);
}

/**
 * Isolates plugin code that throws while rendering: it shows `fallback` (the plain built-in)
 * instead and logs the error once per registration (`source`; `what` names it in the log).
 *
 * An error marked as the built-in's (thrown inside the `Default` a wrapper rendered) may still
 * come from plugin content passed into `Default` as props. So it is not logged at once: the
 * fallback renders the built-in with the original props. If that throws again, the built-in
 * is really broken and the error goes on, as without the plugin, never logged as the plugin's.
 * If the fallback renders, the plugin's props were to blame, and it is logged then.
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
    if (!isBuiltinError(error)) logOnce(this.props.source, this.props.what, error);
  }
  componentDidUpdate() {
    // The fallback committed: an error marked as the built-in's came from the plugin's props.
    if (this.state.failed && isBuiltinError(this.state.error)) logOnce(this.props.source, this.props.what, this.state.error);
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

/** Marks an error thrown inside the built-in part a plugin wraps, and passes it on. */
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
  // The component that threw: the first frame of the component stack ("    at Name (...)").
  const component = info.componentStack?.match(/^\s*at ([\w$.]+)/m)?.[1];
  const boundary = info.errorBoundary?.constructor?.name || "Anonymous";
  console.error(
    "%o\n\n%s\n\n%s\n",
    error,
    component ? `The above error occurred in the <${component}> component.` : "The above error occurred in one of your React components.",
    `React will try to recreate this component tree from scratch using the error boundary you provided, ${boundary}.`,
  );
}

/** Run a header action's onClick, logging (never throwing) when it fails. */
export function runAction(action: HeaderAction): void {
  try {
    action.onClick();
  } catch (e) {
    console.error(`[loquent] header action "${action.id}" failed`, e);
  }
}

/** Custom element tags a widget or part waited for in vain, warned about once each. */
const neverDefined = new Set<string>();

/** Warn once per tag that a plugin's custom element is still undefined after plugins loaded. */
function useNeverDefinedWarning(missing: boolean, tag: string | null, what: string, shows: string) {
  useEffect(() => {
    if (!missing || !tag || neverDefined.has(tag)) return;
    neverDefined.add(tag);
    console.warn(
      `[loquent] ${what}: the custom element <${tag}> is not defined after plugins loaded, so ${shows} shows. ` +
        `Define it with customElements.define("${tag}", ...) before or in setup.`,
    );
  }, [missing, tag, what, shows]);
}

/** The event a custom element dispatches to answer its widget (`detail` is the answer). */
export const ANSWER_EVENT = "lq-answer";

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
export function CustomElement({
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
  // What was assigned, and to which element: a new element (another tag) starts afresh.
  const assigned = useRef<{ el: Element | null; values: Map<string, unknown> }>({ el: null, values: new Map() });
  useLayoutEffect(() => {
    const el = ref.current as (HTMLElement & Record<string, unknown>) | null;
    if (!el) return;
    if (assigned.current.el !== el) assigned.current = { el, values: new Map() };
    const { values } = assigned.current;
    for (const [k, v] of Object.entries(properties)) {
      if (values.has(k) && Object.is(values.get(k), v)) continue;
      el[k] = v;
      values.set(k, v);
    }
    // A property no longer passed is cleared, not left stale.
    for (const k of [...values.keys()]) {
      if (k in properties) continue;
      el[k] = undefined;
      values.delete(k);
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
    el.addEventListener(ANSWER_EVENT, on);
    return () => el.removeEventListener(ANSWER_EVENT, on);
  }, [tag]);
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
 * its light-DOM children (show it with a `<slot>`). Until the element is defined, `Default` shows
 * (with a one-time warning if it is still undefined once plugins have loaded).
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
  const plugins = usePlugins();
  const entry = plugins.part(name);
  const tag = entry && typeof entry.C === "string" ? entry.C : null;
  const defined = useDefined(tag);
  useNeverDefinedWarning(!!tag && !defined && !plugins.loading(), tag, `part "${name}"`, "the built-in part");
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
  const onClick = () => runAction(action);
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
 * A custom element shows Pending until it is defined; still undefined once plugins have loaded,
 * it shows the fallback (with a one-time warning) until it is.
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
  const loading = usePlugins().loading();
  const { C } = entry;
  const tag = typeof C === "string" ? C : null;
  const defined = useDefined(tag);
  useNeverDefinedWarning(!!tag && !defined && !loading, tag, `widget "${tool}"`, "the fallback");
  if (tag && !defined) return loading ? <Pending /> : fallback;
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
