import type { ReactNode } from "react";
import { sourceItem, type PluginItem } from "../plugins/items";
import type { Item } from "../state/reducer";
import { useApp } from "../storeContext";
import { part } from "../parts";
import { AttachmentChip } from "./AttachmentChip";
import { CopyButton } from "./CopyButton";
import { Markdown } from "./Markdown";

type Msg = Extract<Item, { kind: "message" }>;

/**
 * The `message` part's Default: the built-in message for `props.item`, a PluginItem. A wrapper
 * may pass Default a changed copy (say, other text): its role and text win over the stored
 * message, which still supplies what the projection leaves out (attachments).
 */
export function MessagePart({ item, actions }: { item: PluginItem; actions?: ReactNode }) {
  const source = sourceItem(item);
  const stored = useApp((s) => (source ? undefined : s.view.items.find((x) => x.kind === "message" && x.id === item.id)));
  const base = (source ?? stored) as Item | undefined;
  const role = item.role === "user" ? "user" : "assistant";
  const text = typeof item.text === "string" ? item.text : "";
  let msg: Msg;
  if (base?.kind === "message") msg = base.role === role && base.text === text ? base : { ...base, role, text };
  else msg = { kind: "message", id: item.id, role, text, attachments: [], streaming: item.state === "streaming" };
  return <Message item={msg} actions={actions} />;
}

export function Message({ item, actions }: { item: Msg; actions?: ReactNode }) {
  if (item.role === "user") {
    return (
      <div className="lq-msg lq-msg-user" {...part("message", { role: "user" })}>
        <span className="lq-sr">You said:</span>
        {item.attachments.length > 0 && (
          <div className="lq-chips">
            {item.attachments.map((a) => (
              <AttachmentChip key={a.id} file={a} />
            ))}
          </div>
        )}
        {item.text && <div className="lq-bubble" {...part("message-user")}>{item.text}</div>}
      </div>
    );
  }
  const empty = item.text === "";
  return (
    <div
      className={`lq-msg lq-msg-assistant${item.streaming ? " is-streaming" : ""}`}
      {...part("message", { role: "assistant", state: item.streaming ? "streaming" : "done" })}
    >
      <span className="lq-sr">Assistant said:</span>
      {item.attachments.length > 0 && (
        <div className="lq-chips">
          {item.attachments.map((a) => (
            <AttachmentChip key={a.id} file={a} />
          ))}
        </div>
      )}
      <div {...part("message-assistant")}>{empty && item.streaming ? <Typing /> : <Markdown text={item.text} />}</div>
      {!item.streaming && !empty && (
        <div className="lq-msg-actions" {...part("message-actions")}>
          <CopyButton text={item.text} label="Copy message" />
          {actions}
        </div>
      )}
    </div>
  );
}

export function Typing() {
  return (
    <span className="lq-typing" role="status">
      <span />
      <span />
      <span />
      <span className="lq-sr">Assistant is responding</span>
    </span>
  );
}
