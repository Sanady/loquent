import { Component, type ComponentType, type ErrorInfo, type ReactNode } from "react";
import { part } from "../parts";
import { useAnswer } from "../widgets/common";
import type { WidgetItem } from "../widgets/registry";
import { usePlugins, type HeaderAction, type SlotPart, type WidgetProps } from "./api";

/** What has been logged already, so a broken component logs once, not once per instance. */
const logged = new WeakSet<object>();

/**
 * Isolates plugin code that throws while rendering: it shows `fallback` instead and logs the
 * error once per component (`what` names it in the log).
 */
export class PluginBoundary extends Component<{ what: string; source: object; fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch(error: unknown, _info: ErrorInfo) {
    if (logged.has(this.props.source)) return;
    logged.add(this.props.source);
    console.error(`[loquent] plugin ${this.props.what} failed`, error);
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

/**
 * A replaceable part. Without a plugin it renders `Default` with `props`, so the DOM is unchanged.
 * A replacement gets `props`; a wrapper gets `{...props, Default}`. Either falls back to `Default`
 * if it throws while rendering.
 */
export function Slot<P extends object>({ name, props, Default }: { name: SlotPart; props: P; Default: ComponentType<P> }) {
  const entry = usePlugins().part(name);
  if (!entry) return <Default {...props} />;
  const { C, mode, id } = entry;
  return (
    <PluginBoundary key={id} what={`part "${name}"`} source={C} fallback={<Default {...props} />}>
      {mode === "wrap" ? <C {...props} Default={Default} /> : <C {...props} />}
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

/** A widget drawn by a plugin (`lq.registerWidget`). */
export function PluginWidget({
  item,
  tool,
  args,
  C,
  interactive,
  fallback,
}: {
  item: WidgetItem;
  tool: string;
  args: Record<string, unknown>;
  C: ComponentType<WidgetProps>;
  interactive: boolean;
  fallback: ReactNode;
}) {
  const { disabled, submit } = useAnswer(item, interactive && item.answer === undefined);
  return (
    <PluginBoundary what={`widget "${tool}"`} source={C} fallback={fallback}>
      <div {...part("widget")} data-widget={tool}>
        <C args={args} answer={item.answer} interactive={!disabled} submit={submit} />
      </div>
    </PluginBoundary>
  );
}
