import { useEffect, useRef, useState } from "react";
import { lossText, type DraftLoss } from "../state/draft";
import { useApp, useAppStore } from "../storeContext";
import type { CardProps } from "./registry";
import { Badge, Card, text, useCard } from "./mcpCard";

/** Asks the user to connect their account on an MCP server, by leaving the page to sign in. */
export function Connect(props: CardProps) {
  const { item, args, interactive, closed } = props;
  const store = useAppStore();
  const card = useCard(props);
  const [leaving, setLeaving] = useState(false);
  const [loss, setLoss] = useState<DraftLoss | null>(null);
  const askedAt = useRef(0);
  // The Back button can bring this page back as it was left.
  useEffect(() => {
    const back = (e: PageTransitionEvent) => e.persisted && setLeaving(false);
    window.addEventListener("pageshow", back);
    return () => window.removeEventListener("pageshow", back);
  }, []);

  const server = text(args.server);
  // When the agent opened the card, its title is the model's, not Loquent's.
  const name = (!item.agentMade && text(args.title)) || server || "This service";
  const disabled = card.disabled || leaving;
  // Leaving the page now would lose how that ends, as in the Connections panel.
  const waiting = useApp((s) => s.disconnecting !== null);
  const connect = (loseDraft = false) =>
    void card.run(async () => {
      setLeaving(true);
      setLoss(null);
      const why = await store.getState().connect(server!, { loseDraft });
      setLeaving(false);
      if (typeof why !== "object") return why;
      askedAt.current = performance.now();
      setLoss(why);
      return null;
    });
  // This button comes up where Connect was: a double click on that one must not get here.
  const leave = () => performance.now() - askedAt.current >= 500 && connect(true);
  const stay = () => {
    card.ref.current?.focus({ preventScroll: true });
    setLoss(null);
  };

  let body;
  if (item.answer !== undefined) {
    const { connected } = Object(item.answer) as { connected?: unknown };
    // An agent can ask for a server that isn't there: the answer is then Loquent's refusal.
    body = typeof item.answer === "string" ? <p className="lq-widget-pending">{item.answer}</p> : <Badge ok={connected === true}>{connected === true ? "Connected" : "Not connected"}</Badge>;
  } else if (interactive && loss) {
    body = (
      <>
        <p className="lq-widget-hint" role="alert">
          {lossText(loss)}
        </p>
        <div className="lq-widget-actions">
          <button type="button" className="lq-btn" disabled={disabled} onClick={stay}>
            Stay here
          </button>
          <button type="button" className="lq-btn lq-btn-primary" disabled={disabled || waiting} onClick={leave}>
            Leave and connect
          </button>
        </div>
      </>
    );
  } else {
    body = interactive && (
      <>
        <p className="lq-widget-hint">
          {waiting ? "Another account is being disconnected. You can connect this one when that is done." : "You will leave this page to sign in, and come back here afterwards."}
        </p>
        <div className="lq-widget-actions">
          {server && (
            <button type="button" className="lq-btn lq-btn-primary" disabled={disabled || waiting} onClick={() => connect()}>
              <span>
                Connect <bdi>{name}</bdi>
              </span>
            </button>
          )}
          <button type="button" className="lq-btn" disabled={disabled} onClick={() => card.send({ connected: false })}>
            Not now
          </button>
        </div>
      </>
    );
  }
  return (
    <Card
      widget="connect"
      title={
        <>
          <bdi>{name}</bdi> {item.answer === undefined ? "needs your account" : "account"}
        </>
      }
      card={card}
      closed={closed}
    >
      {body}
    </Card>
  );
}
