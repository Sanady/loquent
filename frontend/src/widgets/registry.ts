import { createElement, type ReactNode } from "react";
import { usePlugins } from "../plugins/api";
import { PluginWidget } from "../plugins/Slot";
import { isSafeMode } from "../state/appearance";
import { isMcpCard, type Item } from "../state/reducer";
import { Approve } from "./Approve";
import { Confirm, validConfirm } from "./Confirm";
import { Fallback, Pending, argsObject } from "./common";
import { Connect } from "./Connect";
import { Elicit } from "./Elicit";
import { Form, parseSchema } from "./Form";
import { Select, parseOptions } from "./Select";

export type WidgetItem = Extract<Item, { kind: "widget" }>;

export interface RenderOptions {
  /** False renders an unanswered widget disabled (it is not the last pending one). Default true. */
  interactive?: boolean;
  /** True for an unanswered MCP card whose time has passed: it says so. Default false. */
  closed?: boolean;
}

/** What each of Loquent's own MCP cards gets. `args` is {} when they can't be read. */
export interface CardProps {
  item: WidgetItem;
  args: Record<string, unknown>;
  interactive: boolean;
  closed: boolean;
}
const MCP_CARDS = { approve: Approve, connect: Connect, elicit: Elicit };

/** The tool a widget item came from: a plugin tool's own name, or a built-in's `loquent_<kind>`. */
export function widgetTool(item: WidgetItem): string {
  return item.widget === "plugin" ? (item.tool ?? "") : `loquent_${item.widget}`;
}

/** Render a widget item. Keep this export name; MessageList depends on it. */
export function renderWidget(item: WidgetItem, opts: RenderOptions = {}): ReactNode {
  return createElement(WidgetHost, { item, interactive: opts.interactive !== false, closed: opts.closed === true });
}

/**
 * A plugin's widget for the tool (looked up by tool name, before the built-ins), else the
 * built-in one. A plugin tool nobody registered shows Pending while plugins load, then Fallback.
 */
function WidgetHost({ item, interactive, closed }: { item: WidgetItem; interactive: boolean; closed: boolean }): ReactNode {
  const plugins = usePlugins();
  if (!item.argsComplete) return createElement(Pending);
  const args = argsObject(item);
  // Before the plugins: what the user approves, and whom they answer, is Loquent's to show.
  if (isMcpCard(item.widget)) return createElement(MCP_CARDS[item.widget], { item, args: args ?? {}, interactive, closed });
  const message = args && typeof args.message === "string" ? args.message : undefined;
  const fallback = createElement(Fallback, { message });
  if (!args || message === undefined) return fallback;

  const tool = widgetTool(item);
  // Keyed by registration: a plugin that registers again gets a fresh widget and error boundary.
  const entry = plugins.widget(tool);
  if (entry) return createElement(PluginWidget, { key: entry.id, item, tool, args, entry, interactive, fallback });

  switch (item.widget) {
    case "confirm":
      return validConfirm(args) ? createElement(Confirm, { item, args, interactive }) : fallback;
    case "select": {
      const options = parseOptions(args.options);
      return options ? createElement(Select, { item, args, options, interactive }) : fallback;
    }
    case "form": {
      const fields = parseSchema(args.schema);
      return fields ? createElement(Form, { item, args, fields, interactive }) : fallback;
    }
    case "plugin":
      // Safe mode loads no plugins: say so, rather than suggest the widget is broken.
      if (isSafeMode()) return createElement(Fallback, { message, note: "This plugin widget is off in safe mode." });
      return plugins.loading() ? createElement(Pending) : fallback;
    default:
      return fallback;
  }
}
