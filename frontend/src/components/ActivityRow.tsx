import { useId, useState, type ReactNode } from "react";
import { part } from "../parts";
import { toolOrigin, type Item } from "../state/reducer";
import { IconChevron } from "./icons";

type Step = Extract<Item, { kind: "step" }>;
type Tool = Extract<Item, { kind: "tool" }>;

function pretty(raw: string | undefined): string {
  if (raw === undefined || raw === "") return "";
  if (/\d{16}/.test(raw)) return raw; // JSON.parse could change such a number
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
}

/**
 * A row's status. "waiting": an MCP call held until the user has answered. "failed": its result
 * is an error. "stopped": it was still running when its run ended, so it never will finish.
 */
export type ActivityStatus = "running" | "waiting" | "done" | "failed" | "stopped";

/** The status of a step or tool: one still "running" after its run ended is "stopped". */
export function activityStatus(item: Step | Tool, runEnded: boolean, held = false): ActivityStatus {
  if (item.status !== "running") return item.kind === "tool" && item.failed ? "failed" : "done";
  return held ? "waiting" : runEnded ? "stopped" : "running";
}

const STATE = { running: "running", waiting: "running", done: "done", failed: "error", stopped: "stopped" } as const;

function Row({
  label,
  kind,
  status,
  children,
}: {
  label: ReactNode;
  kind: string;
  status: ActivityStatus;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <div
      className={`lq-activity lq-activity-${kind}${open ? " is-open" : ""}`}
      {...part(["activity", kind === "tool" ? "activity-tool" : "activity-step"], { state: STATE[status] })}
    >
      <button
        type="button"
        className="lq-activity-head"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
      >
        <span className="lq-activity-dot" aria-hidden="true" />
        <span className="lq-activity-label">{label}</span>
        <span className="lq-sr">{status}</span>
        <span className="lq-activity-chevron">
          <IconChevron />
        </span>
      </button>
      {open && (
        <div id={id} className={`lq-activity-body lq-${kind}-detail`}>
          {children}
        </div>
      )}
    </div>
  );
}

const STEP_NOTE: Record<ActivityStatus, string> = { running: "In progress…", waiting: "Waiting", done: "Completed", failed: "Failed", stopped: "Stopped before it finished" };
const NO_RESULT: Partial<Record<ActivityStatus, string>> = {
  running: "Waiting for result…",
  waiting: "Waiting for your answer…",
  stopped: "No result: the run ended first.",
};

export function StepRow({ item, runEnded = false }: { item: Step; runEnded?: boolean }) {
  const status = activityStatus(item, runEnded);
  return (
    <Row label={item.name} kind="step" status={status}>
      <p className="lq-activity-note">{STEP_NOTE[status]}</p>
    </Row>
  );
}

export function ToolRow({ item, runEnded = false, held = false }: { item: Tool; runEnded?: boolean; held?: boolean }) {
  const status = activityStatus(item, runEnded, held);
  const origin = toolOrigin(item);
  const args = pretty(item.args);
  const result = pretty(item.result);
  return (
    <Row
      label={
        origin ? (
          <>
            <bdi className="lq-activity-server">{origin.server}</bdi> · <bdi>{origin.tool}</bdi>
          </>
        ) : (
          item.name
        )
      }
      kind="tool"
      status={status}
    >
      {origin && (
        <div className="lq-io">
          <span className="lq-io-label">Tool name</span>
          <code className="lq-io-name">{item.name}</code>
        </div>
      )}
      <div className="lq-io">
        <span className="lq-io-label">Arguments</span>
        <pre>{args || "{}"}</pre>
      </div>
      <div className="lq-io">
        <span className="lq-io-label">{status === "failed" ? "Error" : "Result"}</span>
        <pre>{NO_RESULT[status] ?? (result || "(empty)")}</pre>
      </div>
    </Row>
  );
}
