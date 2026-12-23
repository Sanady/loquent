import { useEffect, useRef, useState, type ComponentProps, type ReactNode } from "react";
import { part, type PartName } from "../parts";
import type { AnswerIssue } from "../state/store";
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

const OPEN = {
  lost: "The connection was lost, and no answer is recorded.",
  server: "Something went wrong on the server, and no answer is recorded.",
  stopped: "Stopped. No answer is recorded.",
};

function issueText({ kind, why }: AnswerIssue): string {
  if (kind === "refused") return "Your answer wasn’t sent. Please try again.";
  if (kind === "unsure") return "We can’t tell yet whether your answer arrived.";
  return `${why ? OPEN[why] : "No answer is recorded."} Please choose again.`;
}

/** What is wrong with the answer to a widget, if anything, with a way to find out more. */
export function AnswerIssueNote({ id, onCheck }: { id: string; onCheck?: () => void }) {
  const store = useAppStore();
  const issue = useApp((s) => (s.answerIssue?.id === id ? s.answerIssue : null));
  if (!issue) return null;
  return (
    <div className="lq-widget-issue">
      <p className="lq-widget-error" role="alert">
        {issueText(issue)}
      </p>
      {issue.kind === "unsure" && (
        <button
          type="button"
          className="lq-btn lq-btn-sm"
          onClick={() => {
            onCheck?.();
            void store.getState().checkAnswer();
          }}
        >
          Check again
        </button>
      )}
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
  // Its answer may have arrived: only the server can say, so no second one until it has.
  const unsure = useApp((s) => s.answerIssue?.kind === "unsure" && s.answerIssue.id === item.id);
  const [sent, setSent] = useState(false);
  const sending = useRef(false); // at once, for a second click before the next render
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const disabled = !interactive || busy || sent || unsure;
  /** Resolves true when the server accepted the answer (once its run is over), false when refused. Never rejects. */
  const submit = (value: unknown): Promise<boolean> => {
    if (disabled || sending.current) return Promise.resolve(false);
    sending.current = true;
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
        sending.current = false;
        if (mounted.current) setSent(false);
        return ok === true;
      });
  };
  return { disabled, submit };
}
