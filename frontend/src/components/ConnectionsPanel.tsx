import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { McpConnection } from "../api/client";
import { part } from "../parts";
import { lossText, type DraftLoss } from "../state/draft";
import { isFor } from "../state/store";
import { useApp, useAppStore } from "../storeContext";
import { useTabTrap } from "./dialog";
import { IconCheck, IconCircle, IconWarning, IconX } from "./icons";

const STATUS = {
  connected: { label: "Connected", Icon: IconCheck },
  needs_reconnect: { label: "Needs reconnect", Icon: IconWarning },
  not_connected: { label: "Not connected", Icon: IconCircle },
};

/**
 * The Connections panel: a modal side sheet, like the Appearance panel, with the MCP servers
 * that take the user's own account, to connect and disconnect it. Server text is always text.
 *
 * - The list is the server's: read when the panel opens and when the window gets the focus
 *   back. One action goes on at a time, and an older answer never replaces what it did.
 * - A disconnect is the store's: it goes on, and is reported, with the panel closed.
 * - An action moves the focus to its row, which stays while its buttons change, and never on to
 *   the new button: a stray Enter must not leave the page.
 * - A sign-in that started here comes back here (the store's connectionsResult).
 */
export function ConnectionsPanel({ onClose }: { onClose: () => void }) {
  const id = useId();
  const store = useAppStore();
  const [rows, setRows] = useState<McpConnection[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [said, setSaid] = useState<{ text: string; ok?: boolean } | null>(null);
  const [error, setError] = useState<{ server: string | null; text: string } | null>(null);
  /** The question open in a row: to disconnect, or to leave although that loses something. */
  const [confirming, setConfirming] = useState<{ server: string; loss?: DraftLoss } | null>(null);
  const [connecting, setConnecting] = useState<string | null>(null);
  const disconnecting = useApp((s) => s.disconnecting);
  const acting = disconnecting ?? connecting;

  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const keepRef = useRef<HTMLButtonElement>(null);
  const rowRefs = useRef(new Map<string, HTMLElement>());
  const open = useRef(false);
  const known = useRef<McpConnection[] | null>(null);
  const asked = useRef(0); // the newest request for the list: older answers are ignored
  const busy = useRef(false); // at once, for a second click before the next render
  const onKeyDown = useTabTrap(dialogRef);

  /** Show a list. What was asked or said about a row goes when its status changes. */
  const show = useCallback((next: McpConnection[]) => {
    const before = new Map(known.current?.map((r) => [r.server, r.status]));
    const now = new Map(next.map((r) => [r.server, r.status]));
    const stays = <T extends { server: string | null }>(x: T | null) => (x?.server && before.has(x.server) && before.get(x.server) !== now.get(x.server) ? null : x);
    known.current = next;
    setRows(next);
    setConfirming(stays);
    setError(stays);
  }, []);

  /** Read the list again. Resolves null when it can't be read, or is no longer wanted. */
  const load = useCallback(async () => {
    const mine = ++asked.current;
    const next = await store
      .getState()
      .mcpConnections()
      .catch(() => null);
    if (mine !== asked.current) return null;
    setFailed(!next);
    if (!next) return null;
    const before = new Map(known.current?.map((r) => [r.server, r.status]));
    const changed = next.filter((r) => before.has(r.server) && before.get(r.server) !== r.status);
    if (changed.length) setSaid({ text: changed.map((r) => `${r.title}: ${STATUS[r.status].label}`).join(", ") });
    show(next);
    return next;
  }, [store, show]);

  useEffect(() => {
    open.current = true;
    store.setState({ connectionsShown: true });
    void load();
    const onFocus = () => void (busy.current || store.getState().disconnecting !== null || load());
    // The Back button can bring this page back as it was left.
    const onShow = (e: PageTransitionEvent) => {
      if (!e.persisted) return;
      busy.current = false;
      setConnecting(null);
      void load();
    };
    window.addEventListener("focus", onFocus);
    window.addEventListener("pageshow", onShow);
    return () => {
      open.current = false;
      store.setState({ connectionsShown: false });
      asked.current++;
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("pageshow", onShow);
    };
  }, [load, store]);

  // How a sign-in or disconnect that started here went: after the first render, so that it is
  // announced.
  const result = useApp((s) => s.connectionsResult);
  useEffect(() => {
    if (!result || !isFor(result.user, store.getState())) return;
    const { server, ok, text, rows: list } = result;
    if (list !== undefined) {
      asked.current++; // a list asked for before may be from before
      if (list) {
        setFailed(false);
        show(list);
      } else if (!known.current) void load();
      else if (ok) show(known.current.map((r) => (r.server === server ? { ...r, status: "not_connected" } : r)));
      else setFailed(true);
    }
    setSaid(ok ? { text, ok } : null);
    setError(ok ? null : { server, text });
    store.setState({ connectionsResult: null });
  }, [result, store, load, show]);

  // ---------- focus ----------
  useEffect(() => closeRef.current?.focus(), []);

  // The question takes the focus; saying no hands it back to the button that asked.
  const backTo = useRef<typeof confirming>(null);
  const cancel = useCallback(() => {
    backTo.current = confirming;
    setConfirming(null);
  }, [confirming]);
  useLayoutEffect(() => {
    if (confirming) keepRef.current?.focus();
    else if (backTo.current) rowRefs.current.get(backTo.current.server)?.querySelector<HTMLElement>(backTo.current.loss ? ".lq-cn-act" : ".lq-cn-act:last-child")?.focus();
    backTo.current = null;
  }, [confirming]);

  // What had the focus is gone (its row changed): on to the row, or the panel's Close button.
  const last = useRef<{ el: HTMLElement; server?: string } | null>(null);
  useLayoutEffect(() => {
    if (!last.current || last.current.el.isConnected) return;
    if (document.activeElement && document.activeElement !== document.body) return;
    (rowRefs.current.get(last.current.server ?? "") ?? closeRef.current)?.focus({ preventScroll: true });
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || e.isComposing) return;
      e.preventDefault();
      if (confirming) cancel();
      else onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [confirming, cancel, onClose]);

  // ---------- actions ----------
  function start(row: McpConnection, action: () => void) {
    if (busy.current || store.getState().disconnecting !== null) return;
    asked.current++;
    rowRefs.current.get(row.server)?.focus({ preventScroll: true });
    setSaid(null);
    setError(null);
    setConfirming(null);
    action();
  }

  const connect = (row: McpConnection, loseDraft = false) =>
    start(row, async () => {
      busy.current = true;
      setConnecting(row.server);
      const why = await store.getState().connect(row.server, { inPanel: () => open.current, loseDraft });
      busy.current = false;
      setConnecting(null);
      if (typeof why === "string") setError({ server: row.server, text: why });
      else if (why) setConfirming({ server: row.server, loss: why });
    });

  const disconnect = (row: McpConnection) => start(row, () => void store.getState().disconnect(row));

  const alert = (text: string) => (
    <p className="lq-ap-status is-error" role="alert">
      {text}
    </p>
  );
  const inRow = !!error && !!rows?.some((r) => r.server === error.server);
  const active = rows?.find((r) => r.server === acting);
  const progress = active && `${disconnecting ? "Disconnecting" : "Connecting"} ${active.title}…`;
  // In a long list, the row with the error may be out of sight.
  useEffect(() => {
    if (inRow) rowRefs.current.get(error?.server ?? "")?.scrollIntoView?.({ block: "nearest" });
  }, [inRow, error]);

  const question = (r: McpConnection, name: string, loss?: DraftLoss) => (
    <div className={`lq-ap-confirm lq-cn-wide${loss ? " is-leave" : ""}`} role="group" aria-labelledby={`${name}-ask`} aria-describedby={`${name}-what`}>
      <p id={`${name}-ask`}>
        {loss ? "Leave to connect" : "Disconnect"} <bdi>{r.title}</bdi>?
      </p>
      <p id={`${name}-what`} className="lq-cn-what">
        {loss ? (
          lossText(loss)
        ) : (
          <>
            This app deletes its saved access to your account and asks the service to cancel it, where the service supports that. To be sure, also remove access for this app in your
            account at <bdi>{r.title}</bdi>.
          </>
        )}
      </p>
      <div className="lq-ap-actions">
        <button ref={keepRef} type="button" className="lq-btn lq-btn-sm" onClick={cancel}>
          {loss ? "Stay here" : r.status === "connected" ? "Keep connected" : "Cancel"}
        </button>
        <button type="button" className={`lq-btn lq-btn-sm ${loss ? "lq-btn-primary" : "lq-btn-danger"}`} onClick={() => (loss ? connect(r, true) : disconnect(r))}>
          {loss ? "Leave and connect" : "Yes, disconnect"}
        </button>
      </div>
    </div>
  );

  return (
    <>
      <div className="lq-ap-scrim" aria-hidden="true" onClick={onClose} />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={`${id}-title`}
        className="lq-ap"
        onKeyDown={onKeyDown}
        onFocus={(e) => {
          const el = e.target;
          last.current = { el, server: [...rowRefs.current].find(([, row]) => row.contains(el))?.[0] };
        }}
        {...part("connections-panel")}
      >
        <div className="lq-ap-head">
          <h2 id={`${id}-title`} className="lq-ap-title">
            Connections
          </h2>
          <button ref={closeRef} type="button" className="lq-icon-btn" aria-label="Close" title="Close" onClick={onClose}>
            <IconX />
          </button>
        </div>

        <div className="lq-ap-body lq-cn-body">
          <p className="lq-ap-hint">Services this app can use with your own account. To connect one, you leave this page to sign in, and come back here afterwards.</p>
          {/* Always present, so a screen reader announces the text when it changes. */}
          <p className={`lq-ap-status${said?.ok && !progress ? " lq-cn-done" : ""}`} role="status">
            {!rows && !failed ? "Loading your connections…" : (progress ?? said?.text ?? "")}
          </p>
          {error && !inRow && alert(error.text)}
          {failed && (
            <div className="lq-cn-failed">
              {alert(rows ? "Couldn’t refresh the list, so it may be out of date." : "Couldn’t load your connections.")}
              <button
                type="button"
                className="lq-btn lq-btn-sm"
                disabled={acting !== null}
                onClick={() => {
                  setFailed(false);
                  void load();
                }}
              >
                Try again
              </button>
            </div>
          )}
          {rows?.length === 0 && <p className="lq-ap-note">There are no services to connect.</p>}
          {!!rows?.length && (
            <ul className="lq-cn-list">
              {rows.map((r) => {
                const going = disconnecting === r.server;
                const { label, Icon } = going ? { label: "Disconnecting…", Icon: IconCircle } : STATUS[r.status];
                const name = `${id}-${r.server}`;
                const verbs = { connected: ["Disconnect"], needs_reconnect: ["Reconnect", "Disconnect"], not_connected: ["Connect"] }[r.status];
                return (
                  <li key={r.server}>
                    <div
                      ref={(el) => {
                        if (el) rowRefs.current.set(r.server, el);
                        return () => void rowRefs.current.delete(r.server);
                      }}
                      className="lq-cn-row"
                      role="group"
                      tabIndex={-1}
                      aria-labelledby={`${name}-title ${name}-status`}
                    >
                      <p className="lq-cn-title" id={`${name}-title`}>
                        <bdi>{r.title}</bdi>
                      </p>
                      <span className={`lq-cn-chip is-${going ? "pending" : r.status}`} id={`${name}-status`}>
                        <Icon />
                        {label}
                      </span>
                      {r.status === "needs_reconnect" && !going && <p className="lq-ap-hint lq-cn-wide">The saved sign-in no longer works. Reconnect to use this service again.</p>}
                      {confirming?.server === r.server ? (
                        question(r, name, confirming.loss)
                      ) : (
                        <div className="lq-cn-acts">
                          {/* Keyed: another action is another button, so the focus never slips onto it. */}
                          {verbs.map((verb) => {
                            const doing = acting === r.server && (verb === "Disconnect") === !!disconnecting;
                            return (
                              <button
                                key={verb}
                                type="button"
                                className={`lq-btn lq-btn-sm lq-cn-act${verb === "Disconnect" ? "" : " lq-btn-primary"}`}
                                aria-label={doing ? `${verb}ing ${r.title}…` : `${verb} ${r.title}`}
                                disabled={acting !== null}
                                onClick={() => {
                                  if (verb !== "Disconnect") return connect(r);
                                  setSaid(null);
                                  setError(null);
                                  setConfirming({ server: r.server });
                                }}
                              >
                                {doing ? `${verb}ing…` : verb}
                              </button>
                            );
                          })}
                        </div>
                      )}
                      {inRow && error.server === r.server && <div className="lq-cn-wide">{alert(error.text)}</div>}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </div>
    </>
  );
}
