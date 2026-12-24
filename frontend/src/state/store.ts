import { createStore, type StoreApi } from "zustand/vanilla";
import {
  api as defaultApi,
  ApiError,
  type Api,
  type AppConfig,
  type McpConnection,
  type RunBody,
  type RunStatus,
  type ThreadDetail,
  type ThreadSummary,
  type User,
} from "../api/client";
import { safeUrl } from "../safeUrl";
import { canSaveDraft, dropDrafts, dropOthersDrafts, forgetDraft, readDraft, saveDraft, type DraftLoss } from "./draft";
import { applyEvent, applyEvents, emptyView, setPluginWidgetTools, type AgUiEvent, type Attachment, type RunState, type ThreadView } from "./reducer";

const POLL_MS = 1000;
const POLL_MAX_MS = 10000;
const POLL_FAIL_NOTICE = 5;
const DELETE_WAIT_MS = 30000;
/** How long Stop waits for the server to name the run an answer started, to cancel it. */
const STOP_WAIT_MS = 5000;
/** How long to wait for a thread that is read again. */
const READ_WAIT_MS = 10000;
/** How long the browser may take to leave for a sign-in: it never does for an empty answer. */
const LEAVE_WAIT_MS = 15000;

const MESSAGES: Record<string, string> = {
  run_in_progress: "A reply is already in progress.",
  invalid_answer: "That answer is no longer valid.",
  invalid_input: "That request could not be processed.",
  unauthorized: "Please sign in again.",
  csrf: "Your session expired. Please reload the page.",
  rate_limited: "Too many requests. Please wait a moment.",
  unsupported_media_type: "That file type is not supported.",
  payload_too_large: "That file is too large.",
  not_found: "That conversation no longer exists.",
};
/** Why connecting an account could not start. */
const CONNECT_MESSAGES: Record<string, string> = {
  ...MESSAGES,
  not_found: "That service is no longer available here.",
  mcp_unavailable: "The service can’t be reached right now. Please try again in a moment.",
  mcp_setup: "Connecting to this service isn’t set up correctly. Please tell whoever runs this app.",
};

export function errorMessage(code: string): string {
  return MESSAGES[code] ?? "Something went wrong. Please try again.";
}

/**
 * What is wrong with an answer the user gave. "refused": the server did not take it. "open": it
 * may have been lost on the way, and the server has no answer. "unsure": nobody could be asked.
 */
export interface AnswerIssue {
  /** The tool call answered. */
  id: string;
  kind: "refused" | "open" | "unsure";
  /** With "open": what came between, if known. */
  why?: "lost" | "server" | "stopped";
  /** With "unsure": the user pressed Stop, so the run it started, if any, is to be cancelled. */
  stop?: boolean;
}

/** How something that started in the Connections panel went. */
export interface ConnectionsResult {
  /** Whose it is: nobody else is shown it. */
  user: string | null;
  server: string | null;
  ok: boolean;
  text: string;
  /** After a disconnect: the list read since then, null when there is none. */
  rows?: McpConnection[] | null;
}

/** What the composer holds, unsent. */
export interface HeldDraft {
  text: string;
  files: File[];
}

export interface AppState {
  config: AppConfig | null;
  /**
   * The signed-in user: undefined while unknown (before init has asked the server), null when
   * nobody is signed in. Show the login screen only for null: an unknown user is not a
   * signed-out one, and treating it so would flash the login screen (and drop the user's own
   * appearance) on every load.
   */
  user: User | null | undefined;
  authError: string | null;
  threads: ThreadSummary[];
  currentThreadId: string | null;
  view: ThreadView;
  notice: string | null;
  /** True while a run is being started (upload or POST in flight, before the first event). */
  starting: boolean;
  /**
   * True while send/answer/regenerate would be refused by the single-run guard: a run is
   * starting, or its stream is still open (the server sends RUN_FINISHED, then saves the run,
   * then closes the stream), or a thread is loading. Anything that starts a run must be
   * disabled while this is true or the view's run is "running", or the click is silently lost.
   */
  busy: boolean;
  /** The last answer that did not simply arrive, until something else is started. */
  answerIssue: AnswerIssue | null;
  /** For the Connections panel, which opens to show it and takes it away. */
  connectionsResult: ConnectionsResult | null;
  /** Whether the Connections panel is there to show a result. It says so itself. */
  connectionsShown: boolean;
  /** The MCP server being disconnected, also after the panel has been closed. */
  disconnecting: string | null;
  /** For a notice about somebody's account: whose it is. Nobody else is shown it. */
  noticeFor: { user: string | null; text: string } | null;
  /** What the composer is to show, in place of `over` (see heldDraft for a new composer). */
  restoredDraft: (HeldDraft & { over: string }) | null;
  /** Another number once what belonged to a user is gone: what a component holds goes with it. */
  epoch: number;

  init(): Promise<void>;
  /**
   * Find out whether somebody else has signed in since, in another tab: then nothing of the last
   * user is left. For the same user, or when nobody can say, nothing changes.
   */
  checkUser(): Promise<void>;
  login(username: string, password: string): Promise<void>;
  logout(): Promise<void>;
  refreshThreads(): Promise<void>;
  renameThread(id: string, title: string): Promise<void>;
  deleteThread(id: string): Promise<void>;
  openThread(id: string): Promise<void>;
  newThread(): void;
  /**
   * send/answer/regenerate return a promise that settles when the run ENDS (stream finished,
   * polling reached a terminal status, or the user switched threads). It resolves true if the
   * server accepted the run (or may have, when the user left before it replied to a message),
   * false otherwise. A refused call (another run starting or running)
   * resolves false immediately without touching `starting`; an accepted one flips `starting`
   * true synchronously, which is how the composer knows the send was taken.
   */
  send(text: string, files: (File | Attachment)[]): Promise<boolean>;
  /**
   * As send. When the connection drops or the server refuses, the stored thread decides what
   * became of the answer: true if it holds this very answer, else false (see answerIssue).
   */
  answer(toolCallId: string, value: unknown): Promise<boolean>;
  /** Ask the server again what became of an answer that is "unsure". */
  checkAnswer(): Promise<void>;
  regenerate(): Promise<boolean>;
  /**
   * Leave the page to connect the user's account on an MCP server. Resolves with why the
   * browser did not leave; with what leaving would lose, for the user to agree to first (then
   * `loseDraft`); or null when there is nothing to say. From the Connections panel, `inPanel`
   * says whether that is still open: if not, the page stays. The sign-in comes back to it.
   */
  connect(server: string, opts?: { inPanel?: () => boolean; loseDraft?: boolean }): Promise<string | DraftLoss | null>;
  /** The composer says what it holds. */
  noteDraft(text: string, files: File[]): void;
  /** What a new composer starts with: a plugin wrapped it, or the same user signed in again. */
  heldDraft(): HeldDraft;
  /**
   * Sending failed (`epoch`: the one it was sent in; `gone`: so is that composer). True if the
   * store sees to the draft: then the composer needn't show it.
   */
  giveBackDraft(sent: HeldDraft & { epoch: number; gone: boolean }): boolean;
  /** The MCP servers that take the user's own account, and whether it is connected. */
  mcpConnections(): Promise<McpConnection[]>;
  /**
   * Forget the user's account on an MCP server, one at a time. How it went is told in the
   * Connections panel (connectionsResult), or with a notice when that is closed.
   */
  disconnect(row: McpConnection): Promise<void>;
  /**
   * Stop the run. A message still being sent is dropped at once. An answer may already have
   * started the run, so that one is cancelled as soon as it is known.
   */
  stop(): Promise<void>;
}

export type AppStore = StoreApi<AppState>;

const idOf = (user: User | null | undefined): string | null => (user ? String(user.id ?? user.username ?? "") : null);

/** Whether what belongs to `user` may be shown: not when somebody else is signed in. */
export const isFor = (user: string | null, s: AppState) => !s.user || idOf(s.user) === user;

/** The notice to show, if it is for the one who is signed in. */
export const noticeOf = (s: AppState) => (s.noticeFor && s.noticeFor.text === s.notice && !isFor(s.noticeFor.user, s) ? null : s.notice);

/** Whether two JSON values are the same, whatever the order of their keys. */
function sameJson(a: unknown, b: unknown): boolean {
  if (a === null || b === null || typeof a !== "object" || typeof b !== "object") return a === b;
  const [x, y] = [Object.entries(a), new Map(Object.entries(b))];
  return Array.isArray(a) === Array.isArray(b) && x.length === y.size && x.every(([k, v]) => y.has(k) && sameJson(v, y.get(k)));
}

const isTerminal = (s: RunStatus) => s !== "running";
const runFromStatus = (s: RunStatus): RunState =>
  s === "running" ? "running" : s === "interrupted" ? "interrupted" : s === "failed" ? "failed" : s === "cancelled" ? "cancelled" : "idle";

/** A thread view rebuilt from GET /api/threads/{id}. */
function viewFromDetail(detail: ThreadDetail): ThreadView {
  let view = applyEvents(emptyView(), detail.events);
  const lr = detail.last_run;
  if (lr) view = { ...view, runId: lr.id, lastSeq: lr.last_seq, run: runFromStatus(lr.status) };
  if (!lr || isTerminal(lr.status)) {
    // The run is over: a message whose END never arrived (interrupted, failed) is not streaming.
    view = { ...view, items: view.items.map((it) => (it.kind === "message" && it.streaming ? { ...it, streaming: false } : it)) };
  }
  return view;
}

/**
 * What a stored thread says about the answer to call `id`: whether it is there, and the run that
 * took it if that one is still going. A pending Stop may cancel that run and no other: the
 * thread may have a newer one that the user wants, from another tab too.
 */
function answerIn({ events, last_run: run }: ThreadDetail, id: string): { stored: boolean; run: string | null } {
  const started = events.map((e) => e.type).lastIndexOf("RUN_STARTED");
  const answered = events.map((e) => e.type === "TOOL_CALL_RESULT" && e.toolCallId === id).lastIndexOf(true);
  // The last run may not have written anything yet: then the last RUN_STARTED is an older one's.
  const last = events[started];
  const its = run?.status === "running" && answered > started && last?.type === "RUN_STARTED" && last.runId === run.id;
  return { stored: answered >= 0, run: its ? run.id : null };
}

const MAX_QUERY_KEYS = 20;
const MAX_QUERY_BYTES = 1024;

/** Keep the first 20 entries and drop any whose key or value exceeds 1024 UTF-8 bytes (server limits). */
export function trimPageQuery(entries: Iterable<[string, string]>): Record<string, string> {
  const enc = new TextEncoder();
  const out: Record<string, string> = {};
  let n = 0;
  for (const [k, v] of entries) {
    if (n >= MAX_QUERY_KEYS) break;
    if (enc.encode(k).length > MAX_QUERY_BYTES || enc.encode(v).length > MAX_QUERY_BYTES) continue;
    out[k] = v;
    n++;
  }
  return out;
}

/** The thread id named in `location.hash` (`#t=<id>`), if any. Never the query: that is page_query. */
export function threadFromHash(): string | null {
  try {
    return new URLSearchParams(window.location.hash.replace(/^#/, "")).get("t") || null;
  } catch {
    return null;
  }
}

/** In the address a sign-in comes back to: it started in the Connections panel. */
const FROM_PANEL = "panel=connections";

/**
 * Take the result of signing in to an MCP server (`mcp=connected:<server>`, `mcp=failed`, ...)
 * out of `location.hash`, wherever the page came from: anyone can write such a link.
 */
function takeMcpReturn(): { ok: boolean; server: string | null; panel: boolean } | null {
  try {
    const { pathname, search, hash } = window.location;
    const parts = hash.replace(/^#/, "").split("&");
    const kept = parts.filter((p) => !p.startsWith("mcp=") && p !== FROM_PANEL);
    const value = parts.find((p) => p.startsWith("mcp="))?.slice(4);
    if (value === undefined) return null;
    window.history.replaceState(window.history.state, "", `${pathname}${search}${kept.length ? `#${kept.join("&")}` : ""}`);
    const m = /^(connected|failed)(?::([a-z][a-z0-9_-]{0,31}))?$/.exec(value);
    return m && (m[2] || m[1] === "failed") ? { ok: m[1] === "connected", server: m[2] ?? null, panel: parts.includes(FROM_PANEL) } : null;
  } catch {
    return null;
  }
}

/** Point `location.hash` at the open thread (or clear it) without adding a history entry. */
export function writeThreadHash(id: string | null): void {
  try {
    const { pathname, search, hash } = window.location;
    const next = id ? `#t=${encodeURIComponent(id)}` : "";
    if (hash === next || (!id && hash === "")) return;
    window.history.replaceState(window.history.state, "", `${pathname}${search}${next}`);
  } catch {
    /* no history API (or sandboxed): the thread simply isn't restored on reload */
  }
}

function defaultPageQuery(): Record<string, string> {
  try {
    return trimPageQuery(new URLSearchParams(window.location.search).entries());
  } catch {
    return {};
  }
}

export function createAppStore(
  api: Api = defaultApi,
  opts: { pageQuery?: () => Record<string, string> } = {},
): AppStore {
  const pageQuery = () => trimPageQuery(Object.entries((opts.pageQuery ?? defaultPageQuery)()));
  // Bumped whenever the visible thread changes; stale consumers stop touching the view.
  let gen = 0;
  let abort: AbortController | null = null;
  // Single-run invariant: token of the send/answer/regenerate flow currently starting or running.
  let runToken = 0;
  let busyToken: number | null = null;
  // The result of a sign-in this page came back from, until it has been dealt with.
  let mcpReturn: ReturnType<typeof takeMcpReturn> = null;
  // Bumped when the user goes (signed out, or somebody else signs in): what was asked for before
  // is nobody's business any more.
  let session = 0;
  // The last user this page knew, also after the session has ended: they find everything again.
  let owner: string | null = null;
  // The newest question who is signed in: an older answer is ignored.
  let whoAsked = 0;
  // The disconnect that is waited for.
  let ending: object | null = null;
  // What the composer holds.
  let draft: HeldDraft = { text: "", files: [] };
  // The composer's text while a copy of it is kept: once the page has been left for a sign-in,
  // or a copy was handed back. The copy follows the text until it is sent or cleared.
  let kept: { user: string | null; thread: string | null; text: string; saved: boolean } | null = null;
  // A kept text that is being sent: its copy is gone, but comes back if it isn't sent after all.
  let sending: { user: string | null; thread: string | null; text: string } | null = null;
  // Whether the thread in the address has been opened: only then is it known where the user is.
  let restored = false;

  const userId = () => idOf(store.getState().user);

  /** Tell the composer to show `text`, if it still holds `over`. */
  function showDraft(text: string, over: string, files = draft.files) {
    draft = { text, files };
    // The composer may not have come to the last one yet, and still hold what that was to replace.
    const last = store.getState().restoredDraft;
    store.setState({ restoredDraft: { text, over: last?.text === over ? last.over : over, files } });
  }

  /** Hand the open thread's copy to its own user, unless something is being written. */
  function offerDraft() {
    if (!restored || kept || draft.text !== "" || !store.getState().user) return;
    const [user, thread] = [userId(), store.getState().currentThreadId];
    const text = readDraft(user, thread);
    if (text === null) return;
    kept = { user, thread, text, saved: true };
    showDraft(text, "");
  }

  /** Another thread is open: a kept text stays behind in its own. */
  function threadChanged() {
    const old = kept;
    if (old && old.thread === store.getState().currentThreadId) return; // it has moved (moveDraft)
    kept = null;
    // Without a copy it stays in the composer, as any text does.
    if (old?.saved && old.text.trim() !== "") showDraft("", old.text);
    offerDraft();
  }

  /**
   * The open thread is about to be another without the user leaving it: a new chat gets its id,
   * or the thread is deleted. What is in the composer stays there, and its copy goes along.
   */
  function moveDraft(to: string | null) {
    if (!kept) return;
    const { user, thread, text } = kept;
    forgetDraft(user, thread);
    // Never in place of another one that waits there.
    if (readDraft(user, to) !== null) kept = null;
    else kept = { user, thread: to, text, saved: text.trim() !== "" && saveDraft(user, to, text) };
  }

  // Back can bring an old page back, after a later one has sent, changed or cleared the text.
  if (typeof window !== "undefined")
    window.addEventListener("pageshow", (e) => {
      if (!e.persisted || !kept?.saved || kept.text.trim() === "") return;
      const { text: over, user, thread } = kept;
      const text = readDraft(user, thread) ?? "";
      if (text === over) return;
      kept.text = text;
      showDraft(text, over);
    });

  // An answer whose fate is not known yet (sent, or being looked up), and whether the user
  // pressed Stop since. `stop` may change during any await: read it when it is needed.
  interface Unsettled {
    /** The call answered. */
    id: string;
    stop: boolean;
    /** The server has not replied to the answer yet; after that the thread is read. */
    sending: boolean;
    giveUp?: ReturnType<typeof setTimeout>;
  }
  let unsettled: Unsettled | null = null;
  const settled = (u: Unsettled | null = unsettled) => {
    clearTimeout(u?.giveUp);
    if (unsettled === u) unsettled = null;
  };
  // The newest attempt to answer each call: an older one no longer decides about its run.
  const attempts = new Map<string, Unsettled>();
  const unsettle = (u: Unsettled) => {
    attempts.set(u.id, u);
    return (unsettled = u);
  };
  // The call whose answer is being sent.
  let answering: string | null = null;

  /**
   * The user this page belonged to has gone: signed out (`user` null), or somebody else is
   * signed in. Everything of theirs goes in one change, so nobody sees the new user with it.
   * New state that belongs to a user is to be cleared here; what a component holds goes with
   * `epoch` (App). A reply to something they started is recognised by its `session`.
   */
  function forgetUser(user: User | null) {
    session++;
    gen++;
    settled();
    attempts.clear(); // nothing can be looked up or cancelled any more
    busyToken = null;
    abort?.abort();
    ending = answering = kept = sending = mcpReturn = null;
    draft = { text: "", files: [] };
    dropDrafts();
    store.setState((s) => ({
      user,
      epoch: s.epoch + 1,
      authError: null,
      threads: [],
      currentThreadId: null,
      view: emptyView(),
      notice: null,
      noticeFor: null,
      starting: false,
      busy: false,
      answerIssue: null,
      connectionsResult: null,
      disconnecting: null,
      restoredDraft: null,
    }));
    writeThreadHash(null); // also one that was never opened
  }

  const store = createStore<AppState>()((set, get) => {
    // Never mutate view, its items or config in place: always set new objects. Plugins read
    // them (lq.useThread, lq.useConfig), and development builds deep-freeze what they see.
    const setView = (fn: (v: ThreadView) => ThreadView) => set((s) => ({ view: fn(s.view) }));
    const pushError = (message: string, code?: string) =>
      setView((v) => ({ ...v, items: [...v.items, code ? { kind: "error", message, code } : { kind: "error", message }] }));

    const fail = (e: unknown, myGen: number) => {
      if (myGen !== gen) return;
      if (e instanceof ApiError) {
        if (e.status === 401) set({ user: null });
        pushError(errorMessage(e.code), e.code);
      } else {
        pushError(errorMessage(""));
      }
    };

    const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

    /** Read a thread again, for a while only: a reply after that is ignored. */
    function readAgain(id: string): Promise<ThreadDetail> {
      let timer: ReturnType<typeof setTimeout>;
      const late = new Promise<never>((_r, reject) => (timer = setTimeout(() => reject(new Error("timeout")), READ_WAIT_MS)));
      return Promise.race([api.thread(id), late]).finally(() => clearTimeout(timer));
    }

    /**
     * The user pressed Stop before the run of their answer was known, and it still isn't (they
     * may have left, or gone on with something else): find it and cancel it, without touching
     * the view.
     */
    async function stopLeft(threadId: string, id: string, mine = attempts.get(id)) {
      const at = session;
      for (const until = Date.now() + READ_WAIT_MS; attempts.get(id) === mine && at === session; await sleep(POLL_MS)) {
        try {
          const { stored, run } = answerIn(await readAgain(threadId), id);
          if (attempts.get(id) !== mine || at !== session) return;
          if (run) await api.cancel(run);
          if (stored) return;
          // Not stored yet: it may still be on its way.
        } catch (e) {
          if (e instanceof ApiError && e.status < 500) return;
        }
        if (Date.now() + POLL_MS > until) return;
      }
    }

    /** Stop following the open thread, which is about to go. A Stop still waiting is seen through. */
    function leave() {
      gen++;
      const { currentThreadId: threadId, answerIssue: issue } = get();
      const waiting = unsettled;
      if (waiting?.stop && waiting.sending) unsettled = null; // `consume` goes on, until `giveUp`
      else {
        settled();
        abort?.abort();
        const id = waiting ? waiting.stop && waiting.id : issue?.stop && issue.id;
        if (threadId && id) void stopLeft(threadId, id);
      }
    }

    function finalize(status: RunStatus) {
      setView((v) => {
        if (v.run !== "running") return v;
        const run = runFromStatus(status);
        if (status === "failed") return { ...v, run, items: [...v.items, { kind: "error", message: "The run failed." }] };
        return { ...v, run };
      });
    }

    async function poll(runId: string, myGen: number) {
      const stale = () => myGen !== gen || get().view.runId !== runId;
      const abandon = (run: RunState) =>
        setView((v) => (v.runId === runId && v.run === "running" ? { ...v, run } : v));
      let delay = POLL_MS;
      let failures = 0;
      for (;;) {
        await sleep(delay);
        if (stale()) return;
        let res;
        try {
          res = await api.runEvents(runId, get().view.lastSeq);
        } catch (e) {
          if (stale()) return;
          if (e instanceof ApiError && (e.status === 401 || e.status === 404)) {
            if (e.status === 401) set({ user: null });
            abandon("interrupted");
            return;
          }
          failures++;
          delay = Math.min(delay * 2, POLL_MAX_MS);
          if (failures === POLL_FAIL_NOTICE) pushError("Connection lost.");
          continue;
        }
        if (stale()) return;
        failures = 0;
        delay = POLL_MS;
        setView((v) => res.events.reduce((acc, x) => applyEvent(acc, x.event, x.seq), v));
        if (isTerminal(res.status)) {
          finalize(res.status);
          return;
        }
      }
    }

    /**
     * Consume a run's stream, falling back to polling if the connection drops. Settles when the
     * run ends; resolves true if the server accepted the run (first event received), else false.
     */
    async function consume(body: RunBody, myGen: number, ac: AbortController, release: () => void): Promise<boolean> {
      let terminal = false;
      let first = true;
      const { thread_id: threadId, input } = body;
      const answer = threadId && input.type === "tool_result" ? { threadId, id: input.tool_call_id, value: input.answer } : null;
      const mine: Unsettled = { id: answer?.id ?? "", stop: false, sending: true };
      if (answer) unsettle(mine);
      /** The user left before the server replied: a message counts as sent, unless it was refused. */
      const left = (why?: unknown) => {
        clearTimeout(mine.giveUp);
        if (first && answer && mine.stop) void stopLeft(answer.threadId, answer.id, mine);
        return !first || (input.type === "message" && !(why instanceof ApiError));
      };
      try {
        for await (const { seq, event } of api.startRun(body, ac.signal)) {
          if (myGen !== gen || ac.signal.aborted) break;
          if (first) {
            // The server accepted the run: only now start a fresh seq space.
            first = false;
            settled(mine);
            set({ starting: false });
            setView((v) => ({ ...v, lastSeq: 0, runId: undefined }));
            if (mine.stop) {
              // Stopped before there was a run to cancel. Go on reading: the run says how it ends.
              setView((v) => applyEvent(v, event, seq));
              void get().stop();
            }
            if (body.input.type === "regenerate" && body.thread_id) {
              // The superseded run's output is gone from the stored thread: show what is
              // stored (in the new run's seq space), then keep applying the stream, whose
              // events up to the reload's last_seq are skipped by seq.
              setView((v) => applyEvent(v, event, seq)); // RUN_STARTED: the new runId
              await reloadForRun(body.thread_id, myGen);
              if (myGen !== gen || ac.signal.aborted) return true;
            }
          }
          setView((v) => applyEvent(v, event, seq));
          if (event.type === "RUN_FINISHED" || event.type === "RUN_ERROR") terminal = true;
          const tid = (event as { threadId?: string }).threadId;
          if (event.type === "RUN_STARTED" && tid && get().currentThreadId === null) {
            moveDraft(tid);
            set({ currentThreadId: tid });
          }
        }
      } catch (e) {
        if (myGen !== gen) return left(e);
        if (first && answer) return await settleAnswer(answer, myGen, e, mine);
        if (ac.signal.aborted) return false;
        if (e instanceof ApiError) {
          fail(e, myGen);
          return false;
        }
        // anything else is a dropped connection: fall through to polling
      }
      if (myGen !== gen) return left();
      if (first && answer) return await settleAnswer(answer, myGen, null, mine);
      if (ac.signal.aborted) return !first;
      if (!terminal) {
        const runId = get().view.runId;
        if (runId && !first) await poll(runId, myGen);
        else pushError("Connection lost. Please try again.");
      }
      release(); // the run is over: sends are allowed again before the list refresh
      if (myGen === gen) await get().refreshThreads();
      return !first;
    }

    /** Replace the view with the stored thread if its last run is the one now running. */
    async function reloadForRun(threadId: string, myGen: number) {
      const runId = get().view.runId;
      let detail: ThreadDetail;
      try {
        detail = await readAgain(threadId);
      } catch {
        return; // keep the live view; the stored thread shows on the next open
      }
      if (myGen !== gen || !runId || detail.last_run?.id !== runId || get().view.runId !== runId) return;
      setView(() => viewFromDetail(detail));
    }

    /**
     * Show the thread as the server has it, and follow its run to the end. If the user pressed
     * Stop, also while the thread was being read, the run of their answer is cancelled first.
     * Resolves false when the thread can't be read, null when something newer was started or
     * opened meanwhile.
     */
    async function showStored(threadId: string, myGen: number, mine: Unsettled): Promise<boolean | null> {
      const token = busyToken;
      const stale = () => myGen !== gen || busyToken !== token;
      let detail: ThreadDetail;
      try {
        detail = await readAgain(threadId);
      } catch (e) {
        if (stale()) return null;
        if (e instanceof ApiError && e.status === 401) set({ user: null });
        return false;
      }
      if (stale()) return null;
      settled(mine); // from here on Stop finds the run in the view
      set({ view: viewFromDetail(detail), starting: false });
      if (detail.last_run?.status === "running") {
        if (mine.stop) {
          const { stored, run } = answerIn(detail, mine.id);
          if (run) void get().stop();
          else if (!stored) void stopLeft(threadId, mine.id, mine); // this run may be about to say it has it
        }
        await poll(detail.last_run.id, myGen);
      }
      if (stale()) return null;
      void get().refreshThreads();
      return true;
    }

    /**
     * An answer did not simply arrive (`why`: the error, null when the reply was empty). The
     * server may have taken it all the same, or one from another tab, so the thread decides.
     */
    async function settleAnswer(answer: { threadId: string; id: string; value: unknown }, myGen: number, why: unknown, mine: Unsettled): Promise<boolean> {
      const { threadId, id, value } = answer;
      mine.sending = false;
      const error = why instanceof ApiError && why.status < 500 ? why : null;
      const invalid = error?.code === "invalid_answer";
      const conflict = error?.status === 409;
      const read = error && !invalid && !conflict ? false : await showStored(threadId, myGen, mine);
      settled(mine);
      if (read === null) return false;
      const item = get().view.items.find((i) => i.kind === "widget" && i.id === id);
      if (read && item?.kind === "widget" && item.answer !== undefined) return sameJson(item.answer, value);
      const refused = error && (read || !invalid);
      if (refused) fail(error, myGen);
      const between = mine.stop ? "stopped" : why instanceof ApiError ? "server" : "lost";
      set({ answerIssue: refused ? { id, kind: "refused" } : read ? { id, kind: "open", why: between } : { id, kind: "unsure", ...(mine.stop ? { stop: true } : {}) } });
      return false;
    }

    async function openThreadImpl(id: string, quiet: boolean) {
      leave();
      const myGen = gen;
      const token = ++runToken;
      busyToken = token; // hold the guard while the thread loads
      const unhold = () => {
        if (busyToken === token) {
          busyToken = null;
          set({ busy: false });
        }
      };
      set({ currentThreadId: id, view: emptyView(), starting: false, busy: true, answerIssue: null });
      let detail: ThreadDetail;
      try {
        detail = await api.thread(id);
      } catch (e) {
        unhold();
        if (!quiet) fail(e, myGen);
        else if (myGen === gen) {
          // Restoring from the URL: an unknown or unowned id is just a new chat.
          if (e instanceof ApiError && e.status === 401) set({ user: null });
          get().newThread();
        }
        return;
      }
      unhold();
      if (myGen !== gen) return;
      const view = viewFromDetail(detail);
      set({ view });
      const lr = detail.last_run;
      if (lr?.status === "running") {
        // Detached: opening a thread must not block on the run finishing.
        void poll(lr.id, myGen).then(() => (myGen === gen ? get().refreshThreads() : undefined));
      }
    }

    /** After sign-in: reopen the thread named in the URL, if any. */
    async function restoreThread() {
      if (get().starting) return; // a send is mid-start; don't swap the thread under it
      const id = threadFromHash();
      if (id && get().currentThreadId === null) await openThreadImpl(id, true);
    }

    /** Who is signed in is known. Somebody else than before finds nothing of the last user's. */
    function arrive(user: User) {
      const id = idOf(user);
      if (owner !== null && owner !== id) forgetUser(user);
      else {
        if (id !== null) dropOthersDrafts(id);
        set({ user });
      }
      owner = id;
      return session;
    }

    /** ...then their chats, the one in the address, and what they came back with. */
    async function settleIn(mine: number) {
      await get().refreshThreads();
      if (mine !== session) return;
      await restoreThread();
      if (mine !== session) return;
      restored = true;
      offerDraft();
      void settleMcpReturn();
    }

    /** Resolves once an answer would be taken: true, or false when the user left the thread. */
    function idle(threadId: string | null): Promise<boolean> {
      const check = (s: AppState) => (s.currentThreadId !== threadId ? false : s.busy || s.view.run === "running" ? null : true);
      return new Promise((resolve) => {
        const now = check(get());
        if (now !== null) return resolve(now);
        const unsub = store.subscribe((s) => {
          const r = check(s);
          if (r === null) return;
          unsub();
          resolve(r);
        });
      });
    }

    /**
     * Back from signing in to an MCP server: say how it went, and answer the open Connect cards
     * for that server. The server checks the connection itself before it believes the answer.
     */
    async function settleMcpReturn() {
      const back = mcpReturn;
      mcpReturn = null;
      if (!back) return;
      const threadId = get().currentThreadId; // the one it came back to, whatever is opened next
      const mine = session;
      const here = async () => (await idle(threadId)) && mine === session;
      const { server } = back;
      const say = (text: string, ok = false) => set(back.panel && get().config?.mcp_connections ? { connectionsResult: { user: userId(), server, ok, text } } : { notice: text });
      if (server === null) return say("Couldn’t connect. Please try again.");
      let row;
      try {
        row = (await api.mcpConnections()).find((c) => c.server === server);
      } catch {
        if (mine === session) say("Couldn’t check the connection. Please try again.");
        return;
      }
      if (mine !== session) return;
      if (!row) return; // not a server of this app
      const ok = back.ok && row.status === "connected";
      say(ok ? `${row.title} connected` : `Couldn’t connect ${row.title}`, ok);
      if (!ok) return;
      const open = () => {
        const { items, pending = [] } = get().view;
        return items.flatMap((i) => (i.kind === "widget" && i.widget === "connect" && i.answer === undefined && pending.includes(i.id) && i.args?.server === row.server ? [i.id] : []));
      };
      if (!(await here())) return;
      // Only the cards open now: one opened by these answers means the connection didn't work.
      for (const id of open()) if ((await here()) && open().includes(id)) await get().answer(id, { connected: true });
    }

    type Flow = (myGen: number, threadId: string | null, ac: AbortController, release: () => void) => Promise<boolean>;

    /** Run a start flow exclusively. A second start while one is starting or running is a refused no-op (false). */
    async function exclusive(fn: Flow, keepIssue = false): Promise<boolean> {
      if (busyToken !== null || get().view.run === "running") return false;
      const token = ++runToken;
      busyToken = token;
      const ac = new AbortController();
      abort = ac;
      const { currentThreadId: at, answerIssue: issue } = get();
      if (!keepIssue && at && issue?.stop) void stopLeft(at, issue.id);
      set({ starting: true, busy: true, ...(keepIssue ? {} : { answerIssue: null }) });
      const release = () => {
        if (busyToken === token) {
          busyToken = null;
          set({ starting: false, busy: false });
        }
      };
      try {
        return await fn(gen, get().currentThreadId, ac, release);
      } finally {
        release();
      }
    }

    const startRunFlow =
      (input: RunBody["input"]): Flow =>
      (myGen, threadId, ac, release) =>
        consume({ thread_id: threadId, input, page_query: pageQuery() }, myGen, ac, release);

    async function waitNotRunning(id: string): Promise<void> {
      if (get().currentThreadId === id) {
        await new Promise<void>((resolve) => {
          if (get().view.run !== "running") return resolve();
          const timer = setTimeout(done, DELETE_WAIT_MS);
          const unsub = store.subscribe((s) => {
            if (s.currentThreadId !== id || s.view.run !== "running") done();
          });
          function done() {
            clearTimeout(timer);
            unsub();
            resolve();
          }
        });
        if (get().currentThreadId === id) return;
      }
      // The user switched away: watch the thread itself.
      const mine = session;
      for (let waited = 0; mine === session && waited < DELETE_WAIT_MS; waited += POLL_MS) {
        try {
          const d = await readAgain(id);
          if (d.last_run?.status !== "running") return;
        } catch {
          return;
        }
        await sleep(POLL_MS);
      }
    }

    return {
      config: null,
      user: undefined,
      authError: null,
      threads: [],
      currentThreadId: null,
      view: emptyView(),
      notice: null,
      starting: false,
      busy: false,
      answerIssue: null,
      connectionsResult: null,
      connectionsShown: false,
      disconnecting: null,
      noticeFor: null,
      restoredDraft: null,
      epoch: 0,

      async init() {
        let mine = session;
        mcpReturn = takeMcpReturn() ?? mcpReturn;
        try {
          const config = await api.config();
          setPluginWidgetTools(config.plugin_widgets ?? []);
          // Never mutated after this (plugins may see it deep-frozen in development builds).
          set({ config });
          const me = await api.me();
          if (mine !== session) return;
          mine = arrive(me.user);
          await settleIn(mine);
        } catch (e) {
          if (mine !== session) return;
          // A 401, or any failure before the user was known: nobody is signed in as far as
          // this page can tell (password mode shows the login screen).
          if ((e instanceof ApiError && e.status === 401) || (get().config && get().user === undefined)) set({ user: null });
        }
      },

      async checkUser() {
        if (!get().user || get().config?.auth === "none") return;
        const mine = session;
        const asked = ++whoAsked;
        let user: User;
        try {
          user = (await api.me()).user;
        } catch {
          return; // offline, or the session is gone: the next thing the user does says so
        }
        if (mine !== session || asked !== whoAsked || idOf(user) === owner) return;
        await settleIn(arrive(user));
      },

      async login(username, password) {
        try {
          const r = await api.login(username, password);
          set({ authError: null });
          await settleIn(arrive(r.user));
        } catch (e) {
          set({ authError: e instanceof ApiError && e.status === 401 ? "Invalid username or password." : errorMessage(e instanceof ApiError ? e.code : "") });
        }
      },

      async logout() {
        session++; // what goes on now is nobody's business any more
        try {
          await api.logout();
        } catch {
          /* session is gone either way */
        }
        forgetUser(null);
      },

      async refreshThreads() {
        const mine = session;
        try {
          const threads = await api.threads();
          if (mine === session) set({ threads });
        } catch (e) {
          if (mine === session && e instanceof ApiError && e.status === 401) set({ user: null });
        }
      },

      async renameThread(id, title) {
        const mine = session;
        try {
          await api.renameThread(id, title);
          if (mine === session) await get().refreshThreads();
        } catch (e) {
          if (mine === session) set({ notice: e instanceof ApiError ? errorMessage(e.code) : errorMessage("") });
        }
      },

      async deleteThread(id) {
        const mine = session;
        const isCurrent = get().currentThreadId === id;
        if (isCurrent && get().view.run === "running") {
          await get().stop();
          await waitNotRunning(id);
        } else if (!isCurrent) {
          try {
            const lr = (await api.thread(id)).last_run;
            if (mine !== session) return;
            if (lr?.status === "running") {
              await api.cancel(lr.id);
              await waitNotRunning(id);
            }
          } catch {
            /* let the delete itself report any problem */
          }
        }
        if (mine !== session) return;
        try {
          await api.deleteThread(id);
        } catch (e) {
          if (mine !== session) return;
          const code = e instanceof ApiError ? e.code : "";
          if (e instanceof ApiError && e.status === 401) set({ user: null });
          if (get().currentThreadId === id) pushError(errorMessage(code), code || undefined);
          else set({ notice: errorMessage(code) });
          return;
        }
        if (mine !== session) return;
        if (get().currentThreadId === id) {
          moveDraft(null);
          get().newThread();
        }
        forgetDraft(userId(), id);
        await get().refreshThreads();
      },

      openThread: (id) => openThreadImpl(id, false),

      newThread() {
        leave();
        busyToken = null;
        set({ currentThreadId: null, view: emptyView(), starting: false, busy: false, answerIssue: null });
      },

      send: (text, files) =>
        exclusive(async (myGen, threadId, ac, release) => {
          sending = null;
          if (kept && kept.text === text && kept.thread === threadId) {
            forgetDraft(kept.user, kept.thread);
            sending = { user: kept.user, thread: kept.thread, text };
            kept.text = "";
          }
          let ids: string[];
          try {
            ids = await Promise.all(files.map(async (f) => (f instanceof File ? (await api.upload(f)).id : f.id)));
          } catch (e) {
            if (!ac.signal.aborted) fail(e, myGen);
            return false;
          }
          if (myGen !== gen || ac.signal.aborted || get().currentThreadId !== threadId) return false;
          return startRunFlow({ type: "message", content: text, attachments: ids })(myGen, threadId, ac, release);
        }),

      async answer(toolCallId, value) {
        if (busyToken !== null || get().view.run === "running") {
          // Never drop a click silently, unless it repeats the one being sent.
          if (answering !== toolCallId) set({ answerIssue: { id: toolCallId, kind: "refused" } });
          return false;
        }
        answering = toolCallId;
        try {
          return await exclusive(startRunFlow({ type: "tool_result", tool_call_id: toolCallId, answer: value }));
        } finally {
          if (answering === toolCallId) answering = null;
        }
      },

      async checkAnswer() {
        const issue = get().answerIssue;
        if (issue?.kind !== "unsure") return;
        await exclusive(async (myGen, threadId) => {
          if (!threadId) return false;
          const mine = unsettle({ id: issue.id, stop: issue.stop === true, sending: false });
          const read = await showStored(threadId, myGen, mine);
          settled(mine);
          if (read === false) set({ answerIssue: { ...issue, ...(mine.stop ? { stop: true } : {}) } });
          if (!read) return false;
          const item = get().view.items.find((i) => i.kind === "widget" && i.id === issue.id);
          const answered = item?.kind === "widget" && item.answer !== undefined;
          set({ answerIssue: answered ? null : { id: issue.id, kind: "open", ...(mine.stop ? { why: "stopped" } : {}) } });
          return answered;
        }, true);
      },
      regenerate: () => exclusive(startRunFlow({ type: "regenerate" })),

      async connect(server, { inPanel, loseDraft = false } = {}) {
        const held = () => (get().disconnecting === null ? null : "Another account is being disconnected. Please try again when that is done.");
        const wait = held(); // leaving would lose how that ended
        if (wait) return wait;
        const mine = session;
        const { pathname, search, hash } = window.location;
        const back = `${pathname}${search}${inPanel ? `${hash ? `${hash}&` : "#"}${FROM_PANEL}` : hash}`;
        const loss = (): DraftLoss | null => {
          const text = draft.text.trim() !== "" && !canSaveDraft(userId(), get().currentThreadId, draft.text);
          return !loseDraft && (draft.files.length > 0 || text) ? { files: draft.files.length, text } : null;
        };
        const before = loss();
        if (before) return before;
        let url: URL | null;
        try {
          url = safeUrl((await api.mcpConnect(server, back)).authorize_url);
        } catch (e) {
          if (mine !== session) return null;
          if (e instanceof ApiError && e.status === 401) set({ user: null });
          return (e instanceof ApiError && CONNECT_MESSAGES[e.code]) || errorMessage("");
        }
        if (mine !== session || inPanel?.() === false) return null;
        if (!url) return CONNECT_MESSAGES.mcp_setup;
        const late = held();
        if (late) return late;
        const now = loss(); // the user may have gone on writing
        if (now) return now;
        const [user, at, { text: unsent }] = [userId(), get().currentThreadId, draft];
        kept = { user, thread: at, text: unsent, saved: unsent.trim() !== "" && saveDraft(user, at, unsent) };
        window.location.assign(url.href);
        // Nothing says that the browser stays here after all: wait, then say so. The draft is
        // kept all the same: a slow page may yet open, and Back is followed by Forward.
        const stayed = await new Promise<boolean>((resolve) => {
          const end = (late: boolean) => {
            clearTimeout(timer);
            window.removeEventListener("pageshow", onShow);
            resolve(late);
          };
          // The Back button can bring this page back as it was left.
          const onShow = (e: PageTransitionEvent) => void (e.persisted && end(false));
          const timer = setTimeout(end, LEAVE_WAIT_MS, true);
          window.addEventListener("pageshow", onShow);
        });
        if (!stayed || mine !== session) return null;
        const text = "The sign-in page didn’t open. Please try again.";
        if (inPanel?.() !== false) return text;
        set({ notice: text });
        return null;
      },

      noteDraft(text, files) {
        draft = { text, files };
        if (kept && !isFor(kept.user, get())) kept = null;
        if (!kept || kept.text === text) return;
        kept.text = text;
        if (text.trim() === "") forgetDraft(kept.user, kept.thread);
        else kept.saved = saveDraft(kept.user, kept.thread, text);
      },

      heldDraft: () => draft,

      giveBackDraft({ text, files, epoch, gone }) {
        if (epoch !== get().epoch) return true; // its user has gone
        const was = sending;
        if (was?.text !== text) {
          if (gone && draft.text === "" && !draft.files.length) showDraft(text, "", files);
          return gone;
        }
        sending = null;
        if (was.thread !== get().currentThreadId) return readDraft(was.user, was.thread) !== null || saveDraft(was.user, was.thread, text);
        if (draft.text !== "") return true; // something new is being written
        kept = { ...was, saved: saveDraft(was.user, was.thread, text) };
        showDraft(text, "", draft.files.length ? draft.files : files);
        return true;
      },

      async mcpConnections() {
        const mine = session;
        try {
          return await api.mcpConnections();
        } catch (e) {
          if (mine === session && e instanceof ApiError && e.status === 401) set({ user: null });
          throw e;
        }
      },

      async disconnect({ server, title }) {
        if (get().disconnecting !== null) return;
        const mine = (ending = {});
        const user = userId();
        set({ disconnecting: server });
        let why: string | null = null;
        let rows: McpConnection[] | null = null;
        try {
          await api.mcpDisconnect(server);
        } catch (e) {
          if (mine !== ending) return;
          why = (e instanceof ApiError && CONNECT_MESSAGES[e.code]) || errorMessage("");
          if (e instanceof ApiError && e.status === 401) set({ user: null });
          // It may have worked all the same: the list says.
          else rows = await get().mcpConnections().catch(() => null);
        }
        // Signed out, or somebody else has signed in since: this is not theirs to know.
        if (mine !== ending) return;
        ending = null;
        const ok = why === null || rows?.find((r) => r.server === server)?.status === "not_connected";
        const unsure = !ok && !rows && !!get().user;
        const text = ok ? `${title} disconnected` : unsure ? `We can’t tell whether ${title} was disconnected. Please check in Connections.` : `Couldn’t disconnect ${title}. ${why}`;
        // The session may be over: then it waits for the same user (see forgetUser).
        set({ disconnecting: null, ...(get().connectionsShown ? { connectionsResult: { user, server, ok, text, rows } } : { notice: text, noticeFor: { user, text } }) });
      },

      async stop() {
        if (get().starting) {
          if (unsettled) {
            // The server may have started the run already: wait to hear which, to cancel it.
            if (unsettled.stop) return;
            const ac = abort;
            unsettled.stop = true;
            unsettled.giveUp = setTimeout(() => ac?.abort(), STOP_WAIT_MS);
            return;
          }
          // Still starting: abort the pending upload/POST and free the guard.
          abort?.abort();
          busyToken = null;
          set({ starting: false, busy: false });
          return;
        }
        const myGen = gen;
        const { runId, run: state } = get().view;
        if (!runId || state !== "running") return;
        try {
          await api.cancel(runId); // keep consuming: the terminal event arrives via stream or polling
        } catch (e) {
          fail(e, myGen);
        }
      },
    };
  });
  // The open thread lives in the URL hash, so a reload reopens it.
  store.subscribe((s, prev) => {
    if (s.currentThreadId === prev.currentThreadId) return;
    writeThreadHash(s.currentThreadId);
    threadChanged();
  });
  return store;
}

export const appStore = createAppStore();

export type { AgUiEvent };
