import { part } from "../parts";
import { toPluginItem } from "../plugins/items";
import { Slot } from "../plugins/Slot";
import { isMcpCard, type Item } from "../state/reducer";
import { useApp } from "../storeContext";
import { AnswerIssueNote } from "../widgets/common";
import { renderWidget } from "../widgets/registry";
import { StepRow, ToolRow } from "./ActivityRow";
import { IconAlert, IconRefresh } from "./icons";
import { MessagePart, Typing } from "./Message";

function lastAssistantIndex(items: Item[]): number {
  for (let i = items.length - 1; i >= 0; i--) {
    const it = items[i];
    if (it.kind === "message") return it.role === "assistant" ? i : -1;
  }
  return -1;
}

/** An error in the conversation. The one that ended a failed run carries its Retry. */
function ErrorItem({ item, onRetry, busy }: { item: Extract<Item, { kind: "error" }>; onRetry?: () => void; busy?: boolean }) {
  return (
    <div className="lq-error" {...part("error", { state: "error" })}>
      <IconAlert />
      <span className="lq-error-text">{item.message}</span>
      {onRetry && (
        <button type="button" className="lq-btn lq-btn-sm" onClick={onRetry} disabled={busy}>
          <IconRefresh />
          Retry
        </button>
      )}
    </div>
  );
}

/**
 * The greeting: a heading and one line under it. Suggestion chips render only when some are
 * passed; nothing configures them yet, so MessageList passes none.
 */
export function EmptyState({ suggestions = [] }: { suggestions?: readonly string[] }) {
  const logo = useApp((s) => s.config?.logo_url ?? null);
  const send = useApp((s) => s.send);
  return (
    <div className="lq-empty" {...part("empty-state")}>
      {logo && <img className="lq-empty-logo" src={logo} alt="" />}
      <h1 className="lq-empty-title">How can I help?</h1>
      <p className="lq-empty-sub">Ask a question or describe what you need.</p>
      {suggestions.length > 0 && (
        <ul className="lq-suggestions" aria-label="Suggestions">
          {suggestions.map((s) => (
            <li key={s}>
              <button type="button" className="lq-suggestion" onClick={() => void send(s, [])}>
                {s}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function MessageList() {
  const view = useApp((s) => s.view);
  const starting = useApp((s) => s.starting);
  // Regenerate/Retry are refused while busy (e.g. the last run's stream is still closing).
  const busy = useApp((s) => s.busy);
  const regenerate = useApp((s) => s.regenerate);
  const { items, run } = view;
  const running = run === "running";

  if (items.length === 0 && !starting && !running) return <Slot name="empty-state" Default={EmptyState} props={{}} />;

  const idle = !starting && (run === "idle" || run === "cancelled");
  const regenAt = idle ? lastAssistantIndex(items) : -1;
  const last = items[items.length - 1];
  // Only what the last run left pending can be answered, and only after the last user message.
  // Without that list (no run has finished yet) it is the last widget without an answer.
  let lastUser = -1;
  let lastPending = -1;
  items.forEach((it, i) => {
    if (it.kind === "message" && it.role === "user") lastUser = i;
    if (it.kind === "widget" && it.answer === undefined) lastPending = i;
  });
  const answerable = (id: string, i: number) =>
    i > lastUser && (run === "idle" || running) && (view.pending ? view.pending.includes(id) : i === lastPending);
  // A step or tool still "running" is stopped once its run is over: the run is no longer live,
  // or it belongs to an earlier turn (before the last user message).
  const runLive = starting || running;
  // A failed run that ended on an error offers Retry on the error itself, not in a run note.
  const retryOnError = !starting && run === "failed" && last?.kind === "error";
  const showTyping =
    (running || starting) && !(last?.kind === "message" && last.role === "assistant" && last.streaming);

  return (
    <div className="lq-log" role="log" aria-live="polite" aria-busy={running} aria-label="Conversation">
      {items.map((it, i) => {
        switch (it.kind) {
          case "message":
            return (
              <Slot
                key={`m-${it.id}`}
                name="message"
                Default={MessagePart}
                props={{
                  item: toPluginItem(it, i),
                  actions:
                    i === regenAt ? (
                      <button type="button" className="lq-action" onClick={() => void regenerate()} disabled={busy} aria-label="Regenerate response" title="Regenerate">
                        <IconRefresh />
                      </button>
                    ) : undefined,
                }}
              />
            );
          case "step":
            return <StepRow key={`s-${i}`} item={it} runEnded={!runLive || i < lastUser} />;
          case "tool":
            return <ToolRow key={`t-${it.id}`} item={it} runEnded={!runLive || i < lastUser} held={!runLive && !!view.held?.includes(it.id)} />;
          case "widget": {
            const interactive = answerable(it.id, i);
            return (
              <div key={`w-${it.id}`} className="lq-widget-slot">
                {renderWidget(it, { interactive, closed: it.answer === undefined && !interactive && (!runLive || i < lastUser) })}
                {!isMcpCard(it.widget) && it.answer === undefined && <AnswerIssueNote id={it.id} />}
              </div>
            );
          }
          case "error":
            return (
              <ErrorItem
                key={`e-${i}`}
                item={it}
                onRetry={retryOnError && i === items.length - 1 ? () => void regenerate() : undefined}
                busy={busy}
              />
            );
          default:
            return null;
        }
      })}
      {showTyping && (
        <div className="lq-msg lq-msg-assistant" {...part("message", { role: "assistant", state: "streaming" })}>
          <div {...part("message-assistant")}>
            <Typing />
          </div>
        </div>
      )}
      {!starting && !retryOnError && (run === "failed" || run === "interrupted") && (
        <div className="lq-run-note">
          <span>{run === "interrupted" ? "The response was interrupted." : "The response did not finish."}</span>
          <button type="button" className="lq-btn lq-btn-quiet" onClick={() => void regenerate()} disabled={busy}>
            <IconRefresh />
            Retry
          </button>
        </div>
      )}
      {run === "cancelled" && !starting && <div className="lq-run-note lq-run-note-quiet">Stopped</div>}
    </div>
  );
}
