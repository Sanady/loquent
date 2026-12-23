import { useMemo } from "react";
import { IconQuestion } from "../components/icons";
import { safeUrl } from "../safeUrl";
import { useApp } from "../storeContext";
import { FieldInputs, parseSchema, useFields, Values, type Field } from "./fields";
import type { CardProps } from "./registry";
import { Badge, Card, ScrollBox, text, useCard, type Fact } from "./mcpCard";

type Answering = Pick<ReturnType<typeof useCard>, "disabled" | "send">;

const ANSWERED: Record<string, string> = { accept: "Accepted", decline: "Declined", cancel: "Cancelled" };

/** The link, if it is one to open and leads to the host the card names. */
function linkTo(args: Record<string, unknown>): URL | null {
  const url = safeUrl(args.url);
  const host = text(args.host);
  if (!url || !host) return null;
  // Both read by the same parser, so that a default port or an IPv6 spelling can't differ.
  return safeUrl(`${url.protocol}//${host}`)?.host === url.host ? url : null;
}

function FormBody({ item, fields, server, disabled, send }: Answering & { item: CardProps["item"]; fields: Field[]; server: string }) {
  const form = useFields(item.id, fields);
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        const { values, invalid } = form.read();
        if (values) send({ action: "accept", values });
        else invalid?.focus();
      }}
    >
      <p className="lq-widget-hint lq-mcp-legend">
        <span className="lq-mcp-said">
          Text beside a coloured line is from <bdi>{server}</bdi>.
        </span>
      </p>
      <fieldset className="lq-widget-group" disabled={disabled} aria-label="Your answer">
        <FieldInputs {...form} />
      </fieldset>
      <div className="lq-widget-actions">
        <button type="submit" className="lq-btn lq-btn-primary" disabled={disabled}>
          <span>
            Send answer to <bdi>{server}</bdi>
          </span>
        </button>
        <button type="button" className="lq-btn" disabled={disabled} onClick={() => send({ action: "decline" })}>
          Decline
        </button>
      </div>
    </form>
  );
}

function LinkBody({ url, disabled, send }: Answering & { url: URL | null }) {
  return (
    <>
      {url ? (
        <div className="lq-mcp-link">
          <dl className="lq-widget-values lq-mcp-facts">
            <div>
              <dt>Opens</dt>
              <dd>
                <bdi>{url.host}</bdi>
              </dd>
            </div>
          </dl>
          <a className="lq-btn lq-btn-primary" href={url.href} target="_blank" rel="noopener noreferrer">
            <span>
              Open link <span className="lq-sr">to {url.host} in a new tab</span>
            </span>
          </a>
        </div>
      ) : (
        <p className="lq-widget-error">The link can’t be opened safely, so it is not shown.</p>
      )}
      <div className="lq-widget-actions">
        {url && (
          <button type="button" className="lq-btn" disabled={disabled} onClick={() => send({ action: "accept" })}>
            Done
          </button>
        )}
        <button type="button" className="lq-btn" disabled={disabled} onClick={() => send({ action: "cancel" })}>
          Cancel
        </button>
      </div>
    </>
  );
}

/** A question an MCP server asks in the middle of a tool call. Its words are the server's. */
export function Elicit(props: CardProps) {
  const { item, args, interactive, closed } = props;
  const card = useCard(props);
  const app = useApp((s) => s.config?.app_name);
  const server = text(args.server) ?? "unknown";
  const tool = text(args.tool);
  const { mode } = args;
  const fields = useMemo(() => (mode === "form" ? parseSchema(args.schema, true) : null), [mode, args.schema]);
  const answering = { disabled: card.disabled, send: card.send };

  let body;
  if (item.answer !== undefined) {
    const action = String(item.answer?.action);
    const label = mode === "url" && action === "accept" ? "Done" : mode === "form" && action === "accept" ? "Answered" : (ANSWERED[action] ?? "Answered");
    body = (
      <>
        {fields && action === "accept" && <Values fields={fields} values={item.answer?.values} />}
        <Badge ok={action === "accept"}>{label}</Badge>
      </>
    );
  } else if (!interactive) body = null;
  else if (fields) body = <FormBody item={item} fields={fields} server={server} {...answering} />;
  else if (mode === "url") body = <LinkBody url={linkTo(args)} {...answering} />;
  else {
    body = (
      <>
        {mode !== "confirm" && <p className="lq-widget-error">This form can’t be displayed.</p>}
        <div className="lq-widget-actions">
          {mode === "confirm" && (
            <button type="button" className="lq-btn lq-btn-primary" disabled={card.disabled} onClick={() => card.send({ action: "accept" })}>
              Accept
            </button>
          )}
          <button type="button" className="lq-btn" disabled={card.disabled} onClick={() => card.send({ action: "decline" })}>
            Decline
          </button>
        </div>
      </>
    );
  }

  return (
    <Card
      widget="elicit"
      band={
        <>
          <IconQuestion />
          <span>
            Question from the MCP server <bdi>{server}</bdi>
          </span>
        </>
      }
      title={
        <>
          The MCP server <bdi>{server}</bdi> is asking
        </>
      }
      facts={[["Server", server], ...(tool ? [["Tool", tool] satisfies Fact] : [])]}
      card={card}
      closed={closed}
    >
      <p className="lq-widget-hint">This comes from the server, not from {app || "this app"}. Send only what you want it to have.</p>
      <ScrollBox label={`Message from ${server}`}>{text(args.message) ?? "(no message)"}</ScrollBox>
      {body}
    </Card>
  );
}
