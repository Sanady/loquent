import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { McpConnection } from "../api/client";
import { part } from "../parts";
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
 * - An action moves the focus to its row, which stays while its buttons change, and never on to
 *   the new button: a stray Enter must not leave the page.
 * - A sign-in that started here comes back here (the store's connectionsResult).
 */
export function ConnectionsPanel({ onClose }: { onClose: () => void }) {
  const id = useId();
  const store = useAppStore();
  const [rows, setRows] = useState<McpConnection[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [said, setSaid] = useState("");
  const [error, setError] = useState<{ server: string | null; text: string } | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [acting, setActing] = useState<string | null>(null);

  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const keepRef = useRef<HTMLButtonElement>(null);
  const rowRefs = useRef(new Map<string, HTMLElement>());
  const open = useRef(false);
  const known = useRef<McpConnection[] | null>(null);
  const asked = useRef(0); // the newest request for the list: older answers are ignored
  const busy = useRef(false); // at once, for a second click before the next render
  const onKeyDown = useTabTrap(dialogRef);

  const show = useCallback((next: McpConnection[]) => {
    known.current = next;
    setRows(next);
    setConfirming((c) => (next.some((r) => r.server === c && r.status === "connected") ? c : null));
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
    if (changed.length) setSaid(changed.map((r) => `${r.title}: ${STATUS[r.status].label}`).join(", "));
    show(next);
    return next;
  }, [store, show]);

  useEffect(() => {
    open.current = true;
    void load();
    const onFocus = () => void (busy.current || load());
    // The Back button can bring this page back as it was left.
    const onShow = (e: PageTransitionEvent) => {
      if (!e.persisted) return;
      busy.current = false;
      setActing(null);
      void load();
    };
    window.addEventListener("focus", onFocus);
    window.addEventListener("pageshow", onShow);
    return () => {
      open.current = false;
      asked.current++;
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("pageshow", onShow);
    };
  }, [load]);

  // How a sign-in that started here went: after the first render, so that it is announced.
  const result = useApp((s) => s.connectionsResult);
  useEffect(() => {
    if (!result) return;
    if (result.ok) setSaid(result.text);
    else setError(result);
    store.setState({ connectionsResult: null });
  }, [result, store]);

  // ---------- focus ----------
  useEffect(() => closeRef.current?.focus(), []);

  // The confirm takes the focus; "Keep connected" hands it back to the Disconnect button.
  const backTo = useRef<string | null>(null);
  const cancel = useCallback(() => {
    backTo.current = confirming;
    setConfirming(null);
  }, [confirming]);
  useLayoutEffect(() => {
    if (confirming) keepRef.current?.focus();
    else if (backTo.current) rowRefs.current.get(backTo.current)?.querySelector("button")?.focus();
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
  async function run(row: McpConnection, action: () => Promise<void>) {
    if (busy.current) return;
    busy.current = true;
    asked.current++;
    rowRefs.current.get(row.server)?.focus({ preventScroll: true });
    setSaid("");
    setError(null);
    setConfirming(null);
    setActing(row.server);
    await action();
  }
  const done = () => {
    busy.current = false;
    setActing(null);
  };

  const connect = (row: McpConnection) =>
    run(row, async () => {
      const text = await store.getState().connect(row.server, () => open.current);
      if (text === null) return; // on the way out
      setError({ server: row.server, text });
      done();
    });

  const disconnect = (row: McpConnection) =>
    run(row, async () => {
      const text = await store.getState().disconnect(row.server);
      if (!open.current) return;
      // Without a clear answer it may have worked all the same: the list says.
      const now = text === null ? null : (await load())?.find((r) => r.server === row.server);
      if (!open.current) return;
      if (text === null || now?.status === "not_connected") {
        if (text === null) show((known.current ?? []).map((r) => (r.server === row.server ? { ...r, status: "not_connected" } : r)));
        setSaid(`${row.title} disconnected`);
      } else setError({ server: row.server, text });
      done();
    });

  const alert = (text: string) => (
    <p className="lq-ap-status is-error" role="alert">
      {text}
    </p>
  );
  const inRow = !!error && !!rows?.some((r) => r.server === error.server);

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
          <p className="lq-ap-status" role="status">
            {!rows && !failed ? "Loading your connections…" : said}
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
                const { label, Icon } = STATUS[r.status];
                const name = `${id}-${r.server}`;
                const verb = r.status === "connected" ? "Disconnect" : r.status === "needs_reconnect" ? "Reconnect" : "Connect";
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
                      <span className={`lq-cn-chip is-${r.status}`} id={`${name}-status`}>
                        <Icon />
                        {label}
                      </span>
                      {r.status === "needs_reconnect" && <p className="lq-ap-hint lq-cn-wide">The saved sign-in no longer works. Reconnect to use this service again.</p>}
                      {confirming === r.server ? (
                        <div className="lq-ap-confirm lq-cn-wide" role="group" aria-labelledby={`${name}-ask`} aria-describedby={`${name}-what`}>
                          <p id={`${name}-ask`}>
                            Disconnect <bdi>{r.title}</bdi>?
                          </p>
                          <p id={`${name}-what`} className="lq-cn-what">
                            This app deletes its saved access to your account and asks the service to cancel it, where the service supports that. To be sure, also remove access for
                            this app in your account at <bdi>{r.title}</bdi>.
                          </p>
                          <div className="lq-ap-actions">
                            <button ref={keepRef} type="button" className="lq-btn lq-btn-sm" onClick={cancel}>
                              Keep connected
                            </button>
                            <button type="button" className="lq-btn lq-btn-sm lq-btn-danger" onClick={() => void disconnect(r)}>
                              Yes, disconnect
                            </button>
                          </div>
                        </div>
                      ) : (
                        // Keyed: another action is another button, so the focus never slips onto it.
                        <button
                          key={verb}
                          type="button"
                          className={`lq-btn lq-btn-sm lq-cn-act${verb === "Disconnect" ? "" : " lq-btn-primary"}`}
                          aria-label={`${verb} ${r.title}`}
                          disabled={acting !== null}
                          onClick={() => {
                            if (verb !== "Disconnect") return void connect(r);
                            setSaid("");
                            setError(null);
                            setConfirming(r.server);
                          }}
                        >
                          {acting === r.server ? `${verb}ing…` : verb}
                        </button>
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
