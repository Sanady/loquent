import { useEffect, useRef, useState, type ComponentProps, type ReactNode } from "react";
import { part, type PartName } from "../parts";
import { useApp, useAppStore } from "../storeContext";
import type { WidgetItem } from "./registry";

/** Parse a widget's args into an object, or null when missing/malformed. */
export function argsObject(item: WidgetItem): Record<string, unknown> | null {
  let a: unknown = item.args;
  if (typeof a === "string") {
    try {
      a = JSON.parse(a);
    } catch {
      return null;
    }
  }
  return a && typeof a === "object" && !Array.isArray(a) ? (a as Record<string, unknown>) : null;
}

export function Fallback({ message, note = "This form can't be displayed." }: { message?: string; note?: string }) {
  return (
    <div className="lq-widget lq-widget-fallback" {...part("widget")}>
      {message ? <p className="lq-widget-message">{message}</p> : null}
      <p className="lq-widget-pending">{note}</p>
    </div>
  );
}

export function Pending() {
  return (
    <div className="lq-widget" role="status" {...part("widget")}>
      <p className="lq-widget-pending">Preparing…</p>
    </div>
  );
}

const WIDGET_PART: Record<string, PartName> = {
  confirm: "widget-confirm",
  select: "widget-select",
  form: "widget-form",
  approve: "widget-approve",
  connect: "widget-connect",
  elicit: "widget-elicit",
};

export function Shell({ widget, children, ...rest }: { widget: string; children: ReactNode } & ComponentProps<"div">) {
  return (
    <div className="lq-widget" data-widget={widget} {...rest} {...part(WIDGET_PART[widget] ? ["widget", WIDGET_PART[widget]] : "widget")}>
      {children}
    </div>
  );
}

/**
 * Shared submit logic: answer through the store, stay disabled while the store would refuse a
 * run (busy: also after RUN_FINISHED until the run's stream closes) or one runs, and re-enable
 * if the call settles without the widget being answered (refused or failed).
 */
export function useAnswer(item: WidgetItem, interactive: boolean) {
  const store = useAppStore();
  const busy = useApp((s) => s.starting || s.busy || s.view.run === "running");
  const [sent, setSent] = useState(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const disabled = !interactive || busy || sent;
  /** Resolves true when the server accepted the answer (once its run is over), false when refused. Never rejects. */
  const submit = (value: unknown): Promise<boolean> => {
    if (disabled) return Promise.resolve(false);
    setSent(true);
    let answered: Promise<boolean>;
    try {
      answered = store.getState().answer(item.id, value);
    } catch {
      answered = Promise.resolve(false);
    }
    return answered
      .catch(() => false)
      .then((ok) => {
        if (mounted.current) setSent(false);
        return ok === true;
      });
  };
  return { disabled, submit };
}
