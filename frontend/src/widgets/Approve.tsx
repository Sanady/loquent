import { useMemo } from "react";
import type { CardProps } from "./registry";
import { Badge, Card, ScrollBox, text, useCard, type Fact } from "./mcpCard";

/**
 * The arguments with each string that is not plain ASCII isolated: right-to-left text next to
 * right-to-left text would otherwise swap a key with its value.
 */
function isolated(args: string) {
  return args.split(/("[^"\\]*(?:\\.[^"\\]*)*")/).map((s, i) => (/[^\0-\x7f]/.test(s) ? <bdi key={i}>{s}</bdi> : s));
}

/** Asks the user to let an MCP tool call run. */
export function Approve(props: CardProps) {
  const { item, args, interactive, closed } = props;
  const card = useCard(props);
  const server = text(args.server);
  const tool = text(args.tool);
  // Never args.args: parsing changes large numbers, and what is approved is what is shown.
  const shown = text(args.args_text);
  const body = useMemo(() => shown && isolated(shown), [shown]);
  const answered = item.answer !== undefined;
  const facts: Fact[] = [["Server", server ?? "Unknown"], ["Tool", tool ?? "Unknown"]];

  return (
    <Card widget="approve" title="Run this tool?" facts={facts} card={card} closed={closed}>
      {body ? (
        <ScrollBox label="Arguments" mono>
          {body}
        </ScrollBox>
      ) : (
        <p className="lq-widget-error">The arguments can’t be shown, so this can’t be approved.</p>
      )}
      {answered ? (
        <Badge ok={item.answer?.approved === true}>{item.answer?.approved === true ? "Approved" : "Rejected"}</Badge>
      ) : (
        interactive && (
          <div className="lq-widget-actions">
            {server && tool && body && (
              <button type="button" className="lq-btn lq-btn-primary" disabled={card.disabled} onClick={() => card.send({ approved: true })}>
                Approve
              </button>
            )}
            <button type="button" className="lq-btn" disabled={card.disabled} onClick={() => card.send({ approved: false })}>
              Reject
            </button>
          </div>
        )
      )}
    </Card>
  );
}
