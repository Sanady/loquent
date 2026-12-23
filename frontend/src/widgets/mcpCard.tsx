/** What Loquent's own cards around MCP tool calls share. Server and model text is always text. */
import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { AnswerIssueNote, Shell, useAnswer } from "./common";
import type { CardProps } from "./registry";

/**
 * A card's answer. Sending moves the focus to the card itself, which stays when its buttons go,
 * and never back to a button: a stray Enter must not approve anything.
 */
export function useCard({ item, interactive }: CardProps) {
  const { disabled, submit } = useAnswer(item, interactive);
  const ref = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string | null>(null);
  /** Do something that ends in an error to show, or in null. */
  const run = async (fn: () => Promise<string | null>) => {
    if (disabled) return;
    setError(null);
    ref.current?.focus({ preventScroll: true });
    setError(await fn());
  };
  // What became of an answer is the store's to say (AnswerIssueNote).
  const send = (value: Record<string, unknown>) => void run(async () => (await submit(value), null));
  return { id: item.id, answered: item.answer !== undefined, ref, disabled, error, run, send };
}

/** A labelled value: `Server web`. */
export type Fact = [label: string, value: string];

export function Card({
  widget,
  title,
  facts = [],
  band,
  card,
  closed,
  children,
}: {
  widget: string;
  title: ReactNode;
  facts?: Fact[];
  /** A strip across the top that sets the card apart. */
  band?: ReactNode;
  card: ReturnType<typeof useCard>;
  closed: boolean;
  children: ReactNode;
}) {
  const id = useId();
  return (
    <Shell widget={widget} className="lq-widget lq-mcp-card" ref={card.ref} tabIndex={-1} role="group" aria-labelledby={`${id}-title ${id}-facts`}>
      {band && <p className="lq-mcp-band">{band}</p>}
      <p className="lq-widget-message lq-mcp-title" id={`${id}-title`}>
        {title}
      </p>
      {facts.length > 0 && (
        <dl className="lq-widget-values lq-mcp-facts" id={`${id}-facts`}>
          {facts.map(([label, value]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>
                <bdi>{value}</bdi>
              </dd>
            </div>
          ))}
        </dl>
      )}
      {children}
      {closed && <p className="lq-widget-pending">This is no longer waiting for an answer.</p>}
      {card.error && (
        <p className="lq-widget-error" role="alert">
          {card.error}
        </p>
      )}
      {!card.answered && <AnswerIssueNote id={card.id} onCheck={() => card.ref.current?.focus({ preventScroll: true })} />}
    </Shell>
  );
}

/** What the user chose. */
export function Badge({ ok, children }: { ok: boolean; children: ReactNode }) {
  return (
    <p className="lq-widget-answer">
      <span className={`lq-widget-badge ${ok ? "is-ok" : "is-no"}`}>{children}</span>
    </p>
  );
}

/** Text from outside in a box of its own, which scrolls when it is long and then says so. */
export function ScrollBox({ label, mono, children }: { label: string; mono?: boolean; children: ReactNode }) {
  const id = useId();
  const ref = useRef<HTMLPreElement>(null);
  const [over, setOver] = useState(false);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setOver(el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    // The box changes with the window, its content (fonts, text size) with neither.
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    if (el.firstElementChild) ro.observe(el.firstElementChild);
    return () => ro.disconnect();
  }, [children]);
  return (
    <div className="lq-mcp-quote">
      <p className="lq-io-label" id={id}>
        {label}
      </p>
      <pre ref={ref} className={mono ? "is-mono" : undefined} dir={mono ? "ltr" : "auto"} role="group" aria-labelledby={id} tabIndex={over ? 0 : undefined}>
        <span>{children}</span>
      </pre>
      {over && <p className="lq-mcp-more">Scroll to see everything</p>}
    </div>
  );
}

export const text = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
