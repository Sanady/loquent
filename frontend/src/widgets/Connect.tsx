import { useEffect, useState } from "react";
import { useAppStore } from "../storeContext";
import type { CardProps } from "./registry";
import { Badge, Card, text, useCard } from "./mcpCard";

/** Asks the user to connect their account on an MCP server, by leaving the page to sign in. */
export function Connect(props: CardProps) {
  const { item, args, interactive, closed } = props;
  const store = useAppStore();
  const card = useCard(props);
  const [leaving, setLeaving] = useState(false);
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
  const connect = () =>
    void card.run(async () => {
      setLeaving(true);
      const error = await store.getState().connect(server!);
      if (error) setLeaving(false);
      return error;
    });

  let body;
  if (item.answer !== undefined) {
    const { connected } = Object(item.answer) as { connected?: unknown };
    // An agent can ask for a server that isn't there: the answer is then Loquent's refusal.
    body = typeof item.answer === "string" ? <p className="lq-widget-pending">{item.answer}</p> : <Badge ok={connected === true}>{connected === true ? "Connected" : "Not connected"}</Badge>;
  } else {
    body = interactive && (
      <>
        <p className="lq-widget-hint">You will leave this page to sign in, and come back here afterwards.</p>
        <div className="lq-widget-actions">
          {server && (
            <button type="button" className="lq-btn lq-btn-primary" disabled={disabled} onClick={connect}>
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
