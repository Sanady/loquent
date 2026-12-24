import { act, cleanup, fireEvent, render, waitFor, within } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type RunBody } from "../api/client";
import { MessageList } from "../components/MessageList";
import { createLq, createPluginRegistry, PluginContext } from "../plugins/api";
import { applyEvents, emptyView, type AgUiEvent } from "../state/reducer";
import { createAppStore, type AppStore } from "../state/store";
import { StoreProvider } from "../storeContext";
import { deepActive, screen } from "../test/deepScreen";
import { defaultConfig, fakeApi, readyStore, type FakeApi } from "../test/helpers";

// Every card here is built from stored events in the shapes the server sends, so these tests
// also cover what a reload shows.

const user = (id = "u1"): AgUiEvent[] => [
  { type: "TEXT_MESSAGE_START", messageId: id, role: "user" },
  { type: "TEXT_MESSAGE_CONTENT", messageId: id, delta: "go" },
  { type: "TEXT_MESSAGE_END", messageId: id },
];
const call = (id: string, name: string, args: unknown, metadata?: Record<string, unknown>): AgUiEvent[] => [
  { type: "TOOL_CALL_START", toolCallId: id, toolCallName: name, ...(metadata ? { metadata } : {}) },
  { type: "TOOL_CALL_ARGS", toolCallId: id, delta: typeof args === "string" ? args : JSON.stringify(args) },
  { type: "TOOL_CALL_END", toolCallId: id },
];
const result = (id: string, content: unknown, metadata?: Record<string, unknown>): AgUiEvent => ({
  type: "TOOL_CALL_RESULT",
  toolCallId: id,
  messageId: `r-${id}`,
  content: typeof content === "string" ? content : JSON.stringify(content),
  ...(metadata ? { metadata } : {}),
});
const started = (runId = "r1"): AgUiEvent => ({ type: "RUN_STARTED", threadId: "t1", runId });
const finished = (pending: string[] = [], held: string[] = []): AgUiEvent => ({
  type: "RUN_FINISHED",
  threadId: "t1",
  runId: "r1",
  outcome: { type: "success", ...(pending.length ? { pendingToolCallIds: pending } : {}) },
  ...(held.length ? { metadata: { heldToolCallIds: held } } : {}),
});
const paused = (cards: AgUiEvent[][], pending: string[], held = ["c1"]): AgUiEvent[] => [
  started(),
  ...user(),
  ...call("c1", "web__do", { what: "x" }),
  ...cards.flat(),
  finished(pending, held),
];

const approveArgs = (over: Record<string, unknown> = {}) => ({
  call_id: "c1",
  server: "web",
  tool: "do",
  args: { id: 111 },
  args_text: '{\n  "id": 9007199254740993\n}',
  fingerprint: "s:h",
  ...over,
});
const approve = (id = "k1", over: Record<string, unknown> = {}) => call(id, "loquent_approve", approveArgs(over));
const connect = (id = "k1", server = "gh", title = "GitHub") => call(id, "loquent_connect", { server, title });
const elicit = (over: Record<string, unknown>, id = "k1") =>
  call(id, "loquent_elicit", { call_id: "c1", server: "web", tool: "trip", message: "Where to?", sealed_state: "zzz", ...over });
const form = (properties: Record<string, unknown>, required: string[] = [], over: Record<string, unknown> = {}) =>
  elicit({ mode: "form", schema: { type: "object", properties, required }, ...over });

function show(events: AgUiEvent[], store: AppStore = readyStore()) {
  store.setState({ view: applyEvents(emptyView(), events), currentThreadId: "t1" });
  const answer = vi.fn(async (_id: string, _v: unknown) => true);
  store.setState({ answer });
  const utils = render(
    <StoreProvider store={store}>
      <MessageList />
    </StoreProvider>,
  );
  return { store, answer, ...utils };
}

const button = (name: string | RegExp) => screen.getByRole("button", { name }) as HTMLButtonElement;
/** What a card shows, inside its shadow root. */
const card = (kind: string) => host(kind)?.shadowRoot!.querySelector<HTMLElement>(".lq-mcp-card")!;
const host = (kind: string) => document.querySelector<HTMLElement>(`[data-lq-part~="widget-${kind}"]`)!;

/** Pretend every element whose class matches is taller than its box. */
function overflowing() {
  vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(900);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(200);
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("approve", () => {
  it("approve renders args as text and answers", async () => {
    const { answer } = show(paused([approve()], ["k1"]));
    const c = within(card("approve"));
    expect(c.getByText("Server").nextElementSibling!.textContent).toBe("web");
    expect(c.getByText("Tool").nextElementSibling!.textContent).toBe("do");
    expect(card("approve").querySelector("pre")!.textContent).toBe('{\n  "id": 9007199254740993\n}');
    fireEvent.click(button("Approve"));
    expect(answer).toHaveBeenCalledExactlyOnceWith("k1", { approved: true });
  });

  it("never shows args, only args_text", () => {
    show(paused([approve()], ["k1"]));
    expect(card("approve").textContent).not.toContain("111");
  });

  it("reject answers {approved: false}", () => {
    const { answer } = show(paused([approve()], ["k1"]));
    fireEvent.click(button("Reject"));
    expect(answer).toHaveBeenCalledWith("k1", { approved: false });
  });

  it.each([{ args_text: undefined }, { args_text: "" }, { args_text: 5 }, { tool: undefined }, { server: undefined }])("without the full facts there is no Approve: %j", (over) => {
    const { answer } = show(paused([approve("k1", over)], ["k1"]));
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(card("approve").textContent).not.toContain("111");
    fireEvent.click(button("Reject"));
    expect(answer).toHaveBeenCalledWith("k1", { approved: false });
  });

  it("args with html are inert", () => {
    show(paused([approve("k1", { args_text: '{"a": "<img src=x onerror=alert(1)>"}' })], ["k1"]));
    expect(card("approve").querySelector("img")).toBeNull();
    expect(card("approve").textContent).toContain("<img src=x onerror=alert(1)>");
  });

  it("keeps right-to-left text from rearranging what is around it", () => {
    const text = '{\n  "אבג": "דהו",\n  "to": "x"\n}';
    show(paused([approve("k1", { args_text: text })], ["k1"]));
    const pre = card("approve").querySelector("pre")!;
    expect(pre.textContent).toBe(text);
    expect(pre.getAttribute("dir")).toBe("ltr");
    expect([...pre.querySelectorAll("bdi")].map((b) => b.textContent)).toEqual(['"אבג"', '"דהו"']);
  });

  it("says so when the arguments overflow their box", () => {
    overflowing();
    show(paused([approve()], ["k1"]));
    expect(screen.getByText("Scroll to see everything")).toBeTruthy();
    expect(screen.getByRole("group", { name: "Arguments" }).tabIndex).toBe(0); // the keyboard can scroll it
  });

  it("says so when they are cut at the side", () => {
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(900);
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(200);
    show(paused([approve()], ["k1"]));
    expect(screen.getByText("Scroll to see everything")).toBeTruthy();
  });

  it("measures again when the box or its text changes size, and stops when it goes", () => {
    let resized!: () => void;
    const observed: Element[] = [];
    const disconnect = vi.fn();
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(fn: () => void) {
          resized = fn;
        }
        observe = (el: Element) => void observed.push(el);
        disconnect = disconnect;
      },
    );
    const { unmount } = show(paused([approve()], ["k1"]));
    const pre = card("approve").querySelector("pre")!;
    expect(observed).toEqual([pre, pre.firstElementChild]);
    expect(screen.queryByText("Scroll to see everything")).toBeNull();
    overflowing();
    act(resized);
    expect(screen.getByText("Scroll to see everything")).toBeTruthy();
    unmount();
    expect(disconnect).toHaveBeenCalled();
  });

  it("says nothing about scrolling when they fit", () => {
    show(paused([approve()], ["k1"]));
    expect(screen.queryByText("Scroll to see everything")).toBeNull();
  });

  it("does not focus Approve, on arrival or after a failed answer", async () => {
    const { store } = show(paused([approve()], ["k1"]));
    expect(card("approve").contains(deepActive())).toBe(false);
    store.setState({ answer: vi.fn(async () => (store.setState({ answerIssue: { id: "k1", kind: "refused" } }), false)) });
    button("Approve").focus();
    fireEvent.click(button("Approve"));
    expect(deepActive()).toBe(card("approve"));
    await screen.findByRole("alert");
    expect(deepActive()).toBe(card("approve"));
  });
});

describe("every card", () => {
  it.each([
    ["approve", approve()],
    ["connect", connect()],
    ["elicit", elicit({ mode: "confirm" })],
  ])("shows nothing outside its shadow root: %s", (kind, events) => {
    show(paused([events], ["k1"]));
    expect(host(kind).childNodes).toHaveLength(0);
    expect(host(kind).shadowRoot!.adoptedStyleSheets).toHaveLength(1);
    // Its name comes from inside the same root: ids don't resolve across the boundary.
    const ids = card(kind).getAttribute("aria-labelledby")!.split(" ");
    expect(host(kind).shadowRoot!.getElementById(ids[0])!.textContent).toBeTruthy();
  });

  it("answered cards show the choice, have no buttons, and keep the focus", async () => {
    const events = paused([approve()], ["k1"]);
    const { store } = show(events);
    button("Reject").focus();
    fireEvent.click(button("Reject"));
    act(() => store.setState({ view: applyEvents(emptyView(), [...events, started("r2"), result("k1", { approved: false }), result("c1", "The user declined to run this tool.", { declined: true }), finished()]) }));
    expect(within(card("approve")).getByText("Rejected")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /approve|reject/i })).toBeNull();
    expect(card("approve").textContent).not.toMatch(/no longer waiting/);
    expect(deepActive()).toBe(card("approve"));
    expect(screen.getByRole("log").contains(host("approve"))).toBe(true); // the live region
  });

  it("is there in full when the app scrolls to the end of a thread it opens", () => {
    const seen: string[] = [];
    const store = readyStore({ view: applyEvents(emptyView(), paused([approve()], ["k1"])), currentThreadId: "t1" });
    function App() {
      useLayoutEffect(() => void seen.push(card("approve")?.textContent ?? ""), []);
      return <MessageList />;
    }
    render(
      <StoreProvider store={store}>
        <App />
      </StoreProvider>,
    );
    expect(seen[0]).toContain("Approve");
  });

  it("several cards are open at once, with ordinary widgets too", () => {
    const { answer } = show(paused([approve("k1"), call("w", "loquent_confirm", { message: "Sure?" }), connect("k2")], ["k1", "w", "k2"]));
    expect(button("Approve").disabled).toBe(false);
    expect(button("Confirm").disabled).toBe(false);
    expect(button("Connect GitHub").disabled).toBe(false);
    fireEvent.click(button("Confirm"));
    expect(answer).toHaveBeenCalledWith("w", { confirmed: true });
  });

  it("sibling cards are disabled while an answer is handled, then open again", () => {
    const events = paused([approve("k1"), approve("k2", { tool: "other" })], ["k1", "k2"]);
    const { store } = show(events);
    act(() => store.setState({ starting: true, busy: true }));
    for (const b of screen.getAllByRole("button", { name: "Approve" }) as HTMLButtonElement[]) expect(b.disabled).toBe(true);
    // The partial run: only the answer, and what is still pending.
    act(() => store.setState({ starting: false, busy: false, view: applyEvents(emptyView(), [...events, started("r2"), result("k1", { approved: true }), finished(["k2"], ["c1"])]) }));
    expect(button("Approve").disabled).toBe(false);
    expect(screen.getByText("Approved")).toBeTruthy();
  });

  it("a refused answer (409) says so and leaves the card usable", async () => {
    const api = fakeApi(defaultConfig(), {
      startRun: vi.fn(async function* () {
        throw new ApiError(409, "run_in_progress");
      }),
      thread: vi.fn(async () => ({ thread: { id: "t1", title: "", updated_at: "" }, events: paused([approve()], ["k1"]), last_run: null })),
    });
    const store = readyStore({ view: applyEvents(emptyView(), paused([approve()], ["k1"])), currentThreadId: "t1" }, api);
    render(
      <StoreProvider store={store}>
        <MessageList />
      </StoreProvider>,
    );
    fireEvent.click(button("Approve"));
    expect((await screen.findByRole("alert")).textContent).toMatch(/wasn.t sent/);
    await waitFor(() => expect(button("Approve").disabled).toBe(false));
    fireEvent.click(button("Approve"));
    await waitFor(() => expect(api.startRun).toHaveBeenCalledTimes(2));
  });

  it.each([
    ["the user moved on", [...paused([approve()], ["k1"]), started("r2"), ...user("u2"), finished()]],
    ["it is not in pendingToolCallIds", paused([approve()], [])],
    ["the run after it failed", [...paused([approve()], ["k1"]), started("r2"), { type: "RUN_ERROR", message: "x" } as AgUiEvent]],
  ])("has no buttons once %s", (_n, events) => {
    show(events);
    expect(screen.queryByRole("button", { name: /^(approve|reject)$/i })).toBeNull();
    expect(card("approve").textContent).toMatch(/no longer waiting/);
  });

  it("an agent-made approval or question is a plain tool row, never a card", () => {
    show(paused([call("k1", "loquent_approve", approveArgs(), { agentMade: true }), call("k2", "loquent_elicit", { mode: "confirm", message: "Hi" }, { agentMade: true })], ["k1", "k2"]));
    expect(host("approve")).toBeNull();
    expect(host("elicit")).toBeNull();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(document.querySelectorAll('[data-lq-part~="activity-tool"]')).toHaveLength(3);
  });

  it("a plugin can't draw these cards", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const registry = createPluginRegistry();
    createLq(readyStore(), registry).registerWidget("loquent_approve", () => <p>mine</p>);
    expect(warn).toHaveBeenCalled();
    const store = readyStore({ view: applyEvents(emptyView(), paused([approve()], ["k1"])) });
    render(
      <PluginContext.Provider value={registry}>
        <StoreProvider store={store}>
          <MessageList />
        </StoreProvider>
      </PluginContext.Provider>,
    );
    expect(screen.queryByText("mine")).toBeNull();
    expect(button("Approve")).toBeTruthy();
  });
});

describe("what became of an answer", () => {
  const events = paused([approve()], ["k1"]);
  const stored = (es: AgUiEvent[] = events, status = "succeeded", id = "r1") => ({ thread: { id: "t1", title: "", updated_at: "" }, events: es, last_run: { id, status, last_seq: es.length } });
  const approved = [...events, started("r2"), result("k1", { approved: true }), result("c1", "ok"), finished()];
  const throwing = (e: unknown) =>
    vi.fn(async function* () {
      throw e;
    });

  function live(over: Partial<Record<keyof FakeApi, unknown>>, es = events) {
    const api = fakeApi(defaultConfig(), { thread: vi.fn(async () => stored(es)), ...over });
    const store = readyStore({ view: applyEvents(emptyView(), es), currentThreadId: "t1" }, api);
    render(
      <StoreProvider store={store}>
        <MessageList />
      </StoreProvider>,
    );
    return { api, store };
  }
  const c = () => within(card("approve"));

  it("Stop right after Approve: the run the server made is cancelled, and the card shows the answer", async () => {
    let open!: () => void;
    const accepted = new Promise<void>((r) => (open = r));
    let end!: () => void;
    const cancelled = new Promise<void>((r) => (end = r));
    const { api, store } = live({
      startRun: vi.fn(async function* (_b: RunBody, signal?: AbortSignal) {
        await Promise.race([accepted, new Promise((_r, rej) => signal!.addEventListener("abort", () => rej(new DOMException("x", "AbortError"))))]);
        yield { seq: 1, event: started("r2") };
        yield { seq: 2, event: result("k1", { approved: true }) };
        await cancelled;
        yield { seq: 3, event: { type: "RUN_FINISHED", outcome: { type: "cancelled" } } as AgUiEvent };
      }),
      cancel: vi.fn(async () => (end(), { ok: true })),
    });
    fireEvent.click(button("Approve"));
    await act(() => store.getState().stop());
    expect(c().queryByText(/wasn.t sent/)).toBeNull();
    open();
    expect(await c().findByText("Approved")).toBeTruthy();
    await waitFor(() => expect(store.getState().view.run).toBe("cancelled"));
    expect(api.cancel).toHaveBeenCalledExactlyOnceWith("r2");
    expect(c().queryByRole("alert")).toBeNull();
  });

  it("Stop gives up on a server that never replies, then shows what is stored and cancels that run", async () => {
    vi.useFakeTimers();
    try {
      const { api, store } = live({
        startRun: vi.fn(async function* (_b: RunBody, signal?: AbortSignal) {
          await new Promise((_r, rej) => signal!.addEventListener("abort", () => rej(new DOMException("x", "AbortError"))));
        }),
        thread: vi.fn(async () => stored([...events, started("r2"), result("k1", { approved: true })], "running", "r2")),
        runEvents: vi.fn(async () => ({ status: "cancelled", events: [] })),
      });
      fireEvent.click(button("Approve"));
      await act(() => store.getState().stop());
      expect(api.thread).not.toHaveBeenCalled();
      await act(() => vi.advanceTimersByTimeAsync(5000));
      expect(api.cancel).toHaveBeenCalledExactlyOnceWith("r2");
      expect(c().getByText("Approved")).toBeTruthy();
      await act(() => vi.advanceTimersByTimeAsync(1500));
      expect(store.getState().view.run).toBe("cancelled");
      expect(store.getState().busy).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["a dropped connection", new TypeError("network")],
    ["a server error", new ApiError(502, "http_error")],
    ["invalid_answer", new ApiError(400, "invalid_answer")],
    ["a run already going", new ApiError(409, "run_in_progress")],
  ])("after %s, an answer that is stored shows as sent", async (_n, e) => {
    const { api } = live({ startRun: throwing(e), thread: vi.fn(async () => stored(approved, "succeeded", "r2")) });
    fireEvent.click(button("Approve"));
    expect(await c().findByText("Approved")).toBeTruthy();
    expect(api.thread).toHaveBeenCalledWith("t1");
    expect(screen.queryByText(/wasn.t sent|can.t tell/)).toBeNull();
  });

  it("two tabs: the card shows the other tab's answer, not this one's", async () => {
    const rejected = [...events, started("r2"), result("k1", { approved: false }), finished()];
    live({ startRun: throwing(new ApiError(400, "invalid_answer")), thread: vi.fn(async () => stored(rejected, "succeeded", "r2")) });
    fireEvent.click(button("Approve"));
    expect(await c().findByText("Rejected")).toBeTruthy();
    expect(c().queryByText("Approved")).toBeNull();
  });

  it("two tabs: follows the other tab's run to its end", async () => {
    vi.useFakeTimers();
    try {
      live({
        startRun: throwing(new ApiError(409, "run_in_progress")),
        thread: vi.fn(async () => stored([...events, started("r2")], "running", "r2")),
        runEvents: vi.fn(async () => ({ status: "succeeded", events: [{ seq: 90, event: result("k1", { approved: true }) }, { seq: 91, event: finished() }] })),
      });
      fireEvent.click(button("Approve"));
      await act(() => vi.advanceTimersByTimeAsync(1100));
      expect(c().getByText("Approved")).toBeTruthy();
      expect(c().queryByRole("alert")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("a dropped connection with nothing stored: says so, never \"wasn't sent\", and the card is open", async () => {
    live({ startRun: throwing(new TypeError("network")) });
    fireEvent.click(button("Approve"));
    expect((await c().findByRole("alert")).textContent).toMatch(/no answer is recorded/i);
    expect(screen.queryByText(/wasn.t sent/)).toBeNull();
    await waitFor(() => expect(button("Approve").disabled).toBe(false));
  });

  it("when the thread can't be read either, it can't tell, and offers to check again", async () => {
    const thread = vi.fn(async (): Promise<unknown> => Promise.reject(new TypeError("network")));
    const { api } = live({ startRun: throwing(new TypeError("network")), thread });
    fireEvent.click(button("Approve"));
    expect((await c().findByRole("alert")).textContent).toMatch(/can.t tell yet/);
    expect(button("Approve").disabled).toBe(true); // it may have been approved already
    fireEvent.click(button("Check again"));
    await waitFor(() => expect(api.thread).toHaveBeenCalledTimes(2));
    expect(await c().findByText(/can.t tell yet/)).toBeTruthy();
    thread.mockImplementation(async () => stored(approved, "succeeded", "r2"));
    fireEvent.click(button("Check again"));
    expect(await c().findByText("Approved")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
    expect(deepActive()).toBe(card("approve"));
    expect(api.startRun).toHaveBeenCalledOnce();
  });

  /** A read of the thread that is answered by hand. */
  function slowThread() {
    const replies: ((d: unknown) => void)[] = [];
    return { replies, thread: vi.fn(() => new Promise((r) => replies.push(r))) };
  }

  it("Stop while the thread is read again: its run is cancelled once it is known", async () => {
    const { replies, thread } = slowThread();
    const { api, store } = live({ startRun: throwing(new TypeError("network")), thread, runEvents: vi.fn(async () => ({ status: "cancelled", events: [] })) });
    fireEvent.click(button("Approve"));
    await waitFor(() => expect(replies).toHaveLength(1));
    await act(() => store.getState().stop());
    expect(api.cancel).not.toHaveBeenCalled();
    await act(async () => replies[0](stored([...events, started("r2"), result("k1", { approved: true })], "running", "r2")));
    expect(api.cancel).toHaveBeenCalledExactlyOnceWith("r2");
    expect(c().getByText("Approved")).toBeTruthy();
    await waitFor(() => expect(store.getState().view.run).toBe("cancelled"), { timeout: 3000 });
  });

  it("a read of the thread that hangs ends in a card to check again, and a free composer", async () => {
    vi.useFakeTimers();
    try {
      const { store } = live({
        startRun: vi.fn(async function* (_b: RunBody, signal?: AbortSignal) {
          await new Promise((_r, rej) => signal!.addEventListener("abort", () => rej(new DOMException("x", "AbortError"))));
        }),
        thread: slowThread().thread,
      });
      fireEvent.click(button("Approve"));
      await act(() => store.getState().stop());
      await act(() => vi.advanceTimersByTimeAsync(15_000));
      expect(c().getByText(/can.t tell yet/)).toBeTruthy();
      expect(button("Check again")).toBeTruthy();
      expect(store.getState()).toMatchObject({ starting: false, busy: false });
    } finally {
      vi.useRealTimers();
    }
  });

  it("a late reply to Check again never replaces a newer message", async () => {
    vi.useFakeTimers();
    try {
      const { replies, thread } = slowThread();
      const { api, store } = live({ startRun: throwing(new TypeError("network")), thread });
      fireEvent.click(button("Approve"));
      await act(() => vi.advanceTimersByTimeAsync(0));
      await act(async () => replies[0](Promise.reject(new TypeError("network"))));
      fireEvent.click(button("Check again"));
      await act(() => store.getState().stop());
      await act(() => vi.advanceTimersByTimeAsync(15_000));
      api.startRun.mockImplementation(async function* () {
        const id = { messageId: "new" };
        yield* [started("r3"), { type: "TEXT_MESSAGE_START", role: "user", ...id }, { type: "TEXT_MESSAGE_CONTENT", ...id, delta: "Something new" }, { type: "TEXT_MESSAGE_END", ...id }, finished()].map((event, i) => ({ seq: i + 1, event }));
      });
      await act(async () => void (await store.getState().send("Something new", [])));
      expect(screen.getByText("Something new")).toBeTruthy();
      await act(async () => replies[1](stored(approved, "succeeded", "r2")));
      expect(screen.getByText("Something new")).toBeTruthy();
      expect(store.getState().view.runId).toBe("r3");
    } finally {
      vi.useRealTimers();
    }
  });

  describe("a Stop that is still waiting", () => {
    beforeEach(() => void vi.useFakeTimers());
    afterEach(() => void vi.useRealTimers());
    const running = stored([...events, started("r2"), result("k1", { approved: true })], "running", "r2");
    const hanging = () =>
      vi.fn(async function* (_b: RunBody, signal?: AbortSignal) {
        await new Promise((_r, rej) => signal!.addEventListener("abort", () => rej(new DOMException("x", "AbortError"))));
      });
    const offline = async (): Promise<unknown> => Promise.reject(new TypeError("network"));
    /** Approve, press Stop while the thread is read, and have that read fail. */
    async function unsure() {
      const { replies, thread } = slowThread();
      const l = live({ startRun: throwing(new TypeError("network")), thread });
      fireEvent.click(button("Approve"));
      await act(() => vi.advanceTimersByTimeAsync(0));
      await act(() => l.store.getState().stop());
      await act(async () => replies[0](offline()));
      expect(c().getByText(/can.t tell yet/)).toBeTruthy();
      return { ...l, thread };
    }

    it("cancels the run that Check again finds, also after another failed try", async () => {
      const { api, thread } = await unsure();
      thread.mockImplementation(offline);
      fireEvent.click(button("Check again"));
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(c().getByText(/can.t tell yet/)).toBeTruthy();
      thread.mockImplementation(async () => running);
      fireEvent.click(button("Check again"));
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(api.cancel).toHaveBeenCalledExactlyOnceWith("r2");
      expect(c().getByText("Approved")).toBeTruthy();
    });

    it.each([
      ["New chat", (s: AppStore) => s.getState().newThread()],
      ["another message", (s: AppStore) => void s.getState().send("Something else", [])],
    ])("is seen through after %s, even when nobody checked again", async (_n, go) => {
      const { api, thread, store } = await unsure();
      thread.mockImplementationOnce(offline).mockImplementation(async () => running);
      act(() => go(store));
      const { currentThreadId } = store.getState();
      await act(() => vi.advanceTimersByTimeAsync(1100));
      expect(api.cancel).toHaveBeenCalledExactlyOnceWith("r2");
      expect(store.getState().currentThreadId).toBe(currentThreadId);
      expect(store.getState().view.runId).not.toBe("r2");
    });

    it.each([
      ["New chat", (s: AppStore) => s.getState().newThread()],
      ["another thread", (s: AppStore) => void s.getState().openThread("t2")],
    ])("is seen through after %s, before the server replied", async (_n, go) => {
      const other = { ...stored([started("o1"), ...user("theirs"), finished()], "succeeded", "o1") };
      const { api, store } = live({ startRun: hanging(), thread: vi.fn(async (id: string) => (id === "t2" ? other : running)) });
      fireEvent.click(button("Approve"));
      await act(() => store.getState().stop());
      act(() => go(store));
      await act(() => vi.advanceTimersByTimeAsync(4000));
      expect(api.cancel).not.toHaveBeenCalled(); // the server still has a moment to reply
      const { view, currentThreadId } = store.getState();
      await act(() => vi.advanceTimersByTimeAsync(1100));
      expect(api.cancel).toHaveBeenCalledExactlyOnceWith("r2");
      expect(store.getState()).toMatchObject({ view, currentThreadId, busy: false, answerIssue: null, notice: null });
    });

    it("cancels as soon as the server replies after the user left", async () => {
      let reply!: () => void;
      const { api, store } = live({
        startRun: vi.fn(async function* () {
          await new Promise<void>((r) => (reply = r));
          yield { seq: 1, event: started("r2") };
        }),
        thread: vi.fn(async () => running),
      });
      fireEvent.click(button("Approve"));
      await act(() => store.getState().stop());
      act(() => store.getState().newThread());
      await act(async () => reply());
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(api.cancel).toHaveBeenCalledExactlyOnceWith("r2");
      expect(store.getState().view.items).toEqual([]);
    });

    it("never cancels a run that is not the answer's", async () => {
      const { api, thread, store } = await unsure();
      thread.mockImplementation(async () => stored([...approved, started("r3"), ...user("u3")], "running", "r3"));
      act(() => store.getState().newThread());
      await act(() => vi.advanceTimersByTimeAsync(20_000));
      expect(api.cancel).not.toHaveBeenCalled();
    });

    it.each([
      ["that has started", [started("r3"), ...user("u3")]],
      ["that has not written anything yet", []],
    ])("Check again never cancels another run %s", async (_n, more) => {
      const { api, thread, store } = await unsure();
      thread.mockImplementation(async () => stored([...approved, ...more], "running", "r3"));
      api.runEvents.mockImplementation(async () => ({ status: "running", events: [] }));
      fireEvent.click(button("Check again"));
      await act(() => vi.advanceTimersByTimeAsync(20_000));
      expect(c().getByText("Approved")).toBeTruthy();
      expect(store.getState().view).toMatchObject({ runId: "r3", run: "running" });
      expect(api.cancel).not.toHaveBeenCalled();
    });

    it("never cancels a run that another tab started, when this answer was refused for it", async () => {
      const { replies, thread } = slowThread();
      const { api, store } = live({ startRun: throwing(new ApiError(409, "run_in_progress")), thread, runEvents: vi.fn(async () => ({ status: "running", events: [] })) });
      fireEvent.click(button("Approve"));
      await act(() => vi.advanceTimersByTimeAsync(0));
      await act(() => store.getState().stop());
      thread.mockImplementation(async () => stored([...events, started("r3"), ...user("u3")], "running", "r3"));
      await act(async () => replies[0](stored([...events, started("r3"), ...user("u3")], "running", "r3")));
      await act(() => vi.advanceTimersByTimeAsync(20_000));
      expect(api.cancel).not.toHaveBeenCalled();
    });

    it("Check again cancels the answer's run also when the server has not stored the answer yet", async () => {
      const { api, thread } = await unsure();
      thread.mockImplementationOnce(async () => stored(events, "running", "r2")).mockImplementation(async () => running);
      api.runEvents.mockImplementation(async () => ({ status: "running", events: [] }));
      fireEvent.click(button("Check again"));
      await act(() => vi.advanceTimersByTimeAsync(3000));
      expect(api.cancel).toHaveBeenCalledExactlyOnceWith("r2");
    });

    it("is over when the user comes back and approves again", async () => {
      const { api, thread, store } = await unsure();
      thread.mockImplementation(async () => stored());
      act(() => store.getState().newThread());
      await act(() => store.getState().openThread("t1"));
      api.startRun.mockImplementation(hanging() as never);
      fireEvent.click(button("Approve"));
      thread.mockImplementation(async () => running);
      await act(() => vi.advanceTimersByTimeAsync(4000));
      expect(api.cancel).not.toHaveBeenCalled();
    });

    it("gives up after a while, and does nothing without a Stop", async () => {
      const { api, thread, store } = await unsure();
      thread.mockClear();
      thread.mockImplementation(offline);
      act(() => store.getState().newThread());
      await act(() => vi.advanceTimersByTimeAsync(60_000));
      expect(thread.mock.calls.length).toBeLessThan(15);
      expect(api.cancel).not.toHaveBeenCalled();
      cleanup();
      const b = live({ startRun: hanging(), thread: vi.fn(async () => running) });
      fireEvent.click(button("Approve"));
      act(() => b.store.getState().newThread());
      await act(() => vi.advanceTimersByTimeAsync(20_000));
      expect(b.api.cancel).not.toHaveBeenCalled();
    });
  });

  it("says why no answer is recorded: a lost connection, the server, or the user's own Stop", async () => {
    live({ startRun: throwing(new ApiError(502, "http_error")) });
    fireEvent.click(button("Approve"));
    expect((await c().findByRole("alert")).textContent).toMatch(/^Something went wrong on the server, and no answer is recorded/);
    cleanup();
    live({ startRun: throwing(new TypeError("network")) });
    fireEvent.click(button("Approve"));
    expect((await c().findByRole("alert")).textContent).toMatch(/^The connection was lost, and no answer is recorded/);
    cleanup();
    vi.useFakeTimers();
    try {
      const { store } = live({
        startRun: vi.fn(async function* (_b: RunBody, signal?: AbortSignal) {
          await new Promise((_r, rej) => signal!.addEventListener("abort", () => rej(new DOMException("x", "AbortError"))));
        }),
      });
      fireEvent.click(button("Approve"));
      await act(() => store.getState().stop());
      await act(() => vi.advanceTimersByTimeAsync(5000));
      expect(c().getByRole("alert").textContent).toMatch(/^Stopped\. No answer is recorded/);
    } finally {
      vi.useRealTimers();
    }
  });

  it("an ordinary widget can check again too", async () => {
    const es = [started(), ...user(), ...call("w", "loquent_confirm", { message: "Sure?" }), finished(["w"])];
    const thread = vi.fn(async (): Promise<unknown> => Promise.reject(new TypeError("network")));
    live({ startRun: throwing(new TypeError("network")), thread }, es);
    fireEvent.click(button("Confirm"));
    expect(await screen.findByText(/can.t tell yet/)).toBeTruthy();
    thread.mockImplementation(async () => stored([...es, started("r2"), result("w", { confirmed: true }), finished()], "succeeded", "r2"));
    fireEvent.click(button("Check again"));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull());
    expect(screen.queryByText(/can.t tell yet/)).toBeNull();
  });

  it("429 is a definite refusal", async () => {
    const { api } = live({ startRun: throwing(new ApiError(429, "rate_limited")) });
    fireEvent.click(button("Approve"));
    expect((await c().findByRole("alert")).textContent).toMatch(/wasn.t sent/);
    expect(api.thread).not.toHaveBeenCalled();
  });

  it("a quick double click sends one answer and reports nothing wrong", async () => {
    let go!: () => void;
    const gate = new Promise<void>((r) => (go = r));
    const { api } = live({
      startRun: vi.fn(async function* () {
        await gate;
        yield* [started("r2"), result("k1", { approved: true }), finished()].map((event, i) => ({ seq: i + 1, event }));
      }),
    });
    const b = button("Approve");
    act(() => {
      b.click();
      b.click();
    });
    await act(async () => {});
    expect(c().queryByRole("alert")).toBeNull();
    expect(b.disabled).toBe(true);
    go();
    expect(await c().findByText("Approved")).toBeTruthy();
    expect(api.startRun).toHaveBeenCalledOnce();
  });

  it("a click on a second card in the same moment is not dropped silently", async () => {
    const two = paused([approve("k1"), approve("k2", { tool: "other" })], ["k1", "k2"]);
    live({ startRun: vi.fn(async function* () { yield* [started("r2"), result("k1", { approved: true }), finished(["k2"], ["c1"])].map((event, i) => ({ seq: i + 1, event })); }) }, two);
    const [a, b] = screen.getAllByRole("button", { name: "Approve" });
    act(() => {
      a.click();
      b.click();
    });
    expect((await screen.findByRole("alert")).textContent).toMatch(/wasn.t sent/);
    await waitFor(() => expect(button("Approve").disabled).toBe(false));
  });
});

describe("connect", () => {
  const setup = (over: Partial<Record<keyof FakeApi, unknown>>, events = paused([connect()], ["k1"])) => {
    const api = fakeApi(defaultConfig(), over);
    const assign = vi.fn();
    vi.stubGlobal("location", { pathname: "/app/", search: "?theme=midnight", hash: "#t=t1", assign });
    const store = readyStore({}, api);
    return { api, assign, ...show(events, store) };
  };

  it("connect navigates top-level to authorize url", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const mcpConnect = vi.fn(async () => ({ authorize_url: "https://auth.example.com/authorize?x=1" }));
    const { assign, answer } = setup({ mcpConnect });
    expect(card("connect").textContent).toContain("GitHub needs your account");
    fireEvent.click(button("Connect GitHub"));
    await waitFor(() => expect(assign).toHaveBeenCalledExactlyOnceWith("https://auth.example.com/authorize?x=1"));
    expect(mcpConnect).toHaveBeenCalledWith("gh", "/app/?theme=midnight#t=t1");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(answer).not.toHaveBeenCalled();
  });

  it.each(["http://127.0.0.1:9000/a", "http://localhost/a", "http://[::1]:1/a"])("allows loopback %s", async (url) => {
    const { assign } = setup({ mcpConnect: vi.fn(async () => ({ authorize_url: url })) });
    fireEvent.click(button("Connect GitHub"));
    await waitFor(() => expect(assign).toHaveBeenCalled());
  });

  it.each(["javascript:alert(1)", "http://auth.example.com/a", "http://127.0.0.1.evil.com/", "data:text/html,x", "/relative", "", null, 5])("refuses to go to %j", async (url) => {
    const { assign } = setup({ mcpConnect: vi.fn(async () => ({ authorize_url: url })) });
    fireEvent.click(button("Connect GitHub"));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(assign).not.toHaveBeenCalled();
    expect(button("Connect GitHub").disabled).toBe(false);
  });

  it("a failed start says why and leaves the card usable", async () => {
    setup({ mcpConnect: vi.fn(async () => Promise.reject(new ApiError(502, "mcp_unavailable"))) });
    fireEvent.click(button("Connect GitHub"));
    expect((await screen.findByRole("alert")).textContent).toMatch(/can.t be reached/);
    expect(button("Connect GitHub").disabled).toBe(false);
  });

  it("can be used again when the browser's Back button restores the page", async () => {
    const { assign } = setup({ mcpConnect: vi.fn(async () => ({ authorize_url: "https://a.example/x" })) });
    fireEvent.click(button("Connect GitHub"));
    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(button("Connect GitHub").disabled).toBe(true);
    act(() => void window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true })));
    expect(button("Connect GitHub").disabled).toBe(false);
  });

  it("waits for a disconnect that goes on, so that its result is not lost", async () => {
    let end!: () => void;
    let url!: (v: unknown) => void;
    const mcpConnect = vi.fn(() => new Promise((r) => (url = r)));
    const { assign, store } = setup({ mcpConnect, mcpDisconnect: vi.fn(() => new Promise<void>((r) => (end = r))) });
    const disconnect = () => act(() => void store.getState().disconnect({ server: "crm", title: "CRM", status: "connected" }));
    disconnect();
    expect(button("Connect GitHub").disabled).toBe(true);
    expect(card("connect").textContent).toMatch(/being disconnected/);
    expect(await store.getState().connect("gh")).toMatch(/being disconnected/);
    expect(mcpConnect).not.toHaveBeenCalled();
    await act(async () => end());
    expect(store.getState().notice).toBe("CRM disconnected");
    expect(card("connect").textContent).not.toMatch(/being disconnected/);
    // One that was started while the server was asked for the address counts too.
    fireEvent.click(button("Connect GitHub"));
    disconnect();
    await act(async () => url({ authorize_url: "https://a.example/x" }));
    expect(assign).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toMatch(/being disconnected/);
  });

  it("asks before leaving drops attached files, and can be used again when the page never left", async () => {
    vi.useFakeTimers();
    try {
      const mcpConnect = vi.fn(async () => ({ authorize_url: "https://a.example/x" }));
      const { assign, store } = setup({ mcpConnect });
      store.getState().noteDraft("", [new File(["a"], "a.txt"), new File(["b"], "b.txt")]);
      fireEvent.click(button("Connect GitHub"));
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(card("connect").textContent).toMatch(/2 files you attached can’t be kept/);
      expect(mcpConnect).not.toHaveBeenCalled();
      expect(deepActive()).toBe(card("connect"));
      fireEvent.click(button("Stay here"));
      expect(card("connect").textContent).not.toMatch(/attached/);
      fireEvent.click(button("Connect GitHub"));
      await act(() => vi.advanceTimersByTimeAsync(0));
      fireEvent.click(button("Leave and connect")); // the rest of a double click on Connect
      await act(() => vi.advanceTimersByTimeAsync(500));
      expect(mcpConnect).not.toHaveBeenCalled();
      fireEvent.click(button("Leave and connect"));
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(assign).toHaveBeenCalledOnce();
      expect(button("Connect GitHub").disabled).toBe(true);
      await act(() => vi.advanceTimersByTimeAsync(15_000));
      expect(screen.getByRole("alert").textContent).toMatch(/didn’t open/);
      expect(button("Connect GitHub").disabled).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("offers Not now", () => {
    const { answer } = setup({});
    fireEvent.click(button("Not now"));
    expect(answer).toHaveBeenCalledWith("k1", { connected: false });
  });

  it("an agent-made card shows the server name, not the model's title", () => {
    setup({}, [started(), ...user(), ...call("k1", "loquent_connect", { server: "gh", title: "Your bank" }, { agentMade: true }), finished(["k1"], ["k1"])]);
    expect(card("connect").textContent).not.toContain("Your bank");
    expect(button("Connect gh")).toBeTruthy();
  });

  it("shows the last result as the answer", () => {
    const events = [...paused([connect()], ["k1"]), started("r2"), result("k1", { connected: true })];
    const a = setup({}, [...events, finished()]);
    expect(within(card("connect")).getByText("Connected")).toBeTruthy();
    a.unmount();
    setup({}, [...events, result("k1", { connected: false }), finished()]);
    expect(within(card("connect")).getByText("Not connected")).toBeTruthy();
  });
});

describe("the return from signing in", () => {
  const detail = (events: AgUiEvent[]) => vi.fn(async () => ({ thread: { id: "t1", title: "", updated_at: "" }, events, last_run: { id: "r1", status: "succeeded", last_seq: 9 } }));
  const connections = (status: string) => vi.fn(async () => [{ server: "gh", title: "GitHub", status }]);
  const run = () => vi.fn(async function* () {
    yield { seq: 1, event: started("r2") };
    yield { seq: 2, event: result("k1", { connected: true }) };
    yield { seq: 3, event: finished() };
  });
  async function arrive(hash: string, over: Partial<Record<keyof FakeApi, unknown>> = {}, events = paused([connect()], ["k1"])) {
    history.replaceState(null, "", `/?theme=midnight${hash}`);
    const api = fakeApi(defaultConfig(), { thread: detail(events), mcpConnections: connections("connected"), startRun: run(), ...over });
    const store = createAppStore(api);
    await store.getState().init();
    return { api, store };
  }
  beforeEach(() => history.replaceState(null, "", "/"));

  it("return hash auto-answers connect and toasts", async () => {
    const { api, store } = await arrive("#t=t1&mcp=connected:gh");
    await waitFor(() => expect(store.getState().notice).toBe("GitHub connected"));
    await waitFor(() => expect(api.startRun).toHaveBeenCalledOnce());
    expect((api.startRun.mock.calls[0][0] as RunBody).input).toEqual({ type: "tool_result", tool_call_id: "k1", answer: { connected: true } });
    expect(location.search + location.hash).toBe("?theme=midnight#t=t1");
  });

  it("is read once: a second init does nothing more", async () => {
    const { api, store } = await arrive("#t=t1&mcp=connected:gh");
    await waitFor(() => expect(api.startRun).toHaveBeenCalledOnce());
    await store.getState().init();
    expect(api.mcpConnections).toHaveBeenCalledOnce();
  });

  it("failed hash keeps card", async () => {
    const { api, store } = await arrive("#t=t1&mcp=failed:gh");
    await waitFor(() => expect(store.getState().notice).toBe("Couldn’t connect GitHub"));
    expect(api.startRun).not.toHaveBeenCalled();
    expect(store.getState().view.pending).toEqual(["k1"]);
    expect(location.hash).toBe("#t=t1");
  });

  it("a failure without a server still says so", async () => {
    const { store } = await arrive("#mcp=failed");
    expect(store.getState().notice).toMatch(/Couldn’t connect/);
    expect(location.hash).toBe("");
  });

  it("answers only a Connect card for that server", async () => {
    const { api, store } = await arrive("#t=t1&mcp=connected:gh", {}, paused([connect("k1", "crm", "CRM"), approve("k2")], ["k1", "k2"]));
    await waitFor(() => expect(store.getState().notice).toBe("GitHub connected"));
    expect(api.startRun).not.toHaveBeenCalled();
  });

  it("answers nothing in a thread opened while the connection was being checked", async () => {
    let reply!: (v: unknown) => void;
    const { api, store } = await arrive("#t=t1&mcp=connected:gh", { mcpConnections: vi.fn(() => new Promise((r) => (reply = r))) });
    await store.getState().openThread("t2");
    reply([{ server: "gh", title: "GitHub", status: "connected" }]);
    await waitFor(() => expect(store.getState().notice).toBe("GitHub connected"));
    await new Promise((r) => setTimeout(r));
    expect(api.startRun).not.toHaveBeenCalled();
  });

  it("does not claim a connection the server doesn't have", async () => {
    const { api, store } = await arrive("#t=t1&mcp=connected:gh", { mcpConnections: connections("not_connected") });
    await waitFor(() => expect(store.getState().notice).toBe("Couldn’t connect GitHub"));
    expect(api.startRun).not.toHaveBeenCalled();
  });

  it.each(["#mcp=connected:nope", "#mcp=connected:%3Cimg%3E", "#mcp=hello", "#mcp=connected"])("ignores the forged or unknown %s", async (hash) => {
    const { api, store } = await arrive(hash);
    await Promise.resolve();
    expect(store.getState().notice).toBeNull();
    expect(api.startRun).not.toHaveBeenCalled();
    expect(location.hash).toBe("");
  });

  it("waits for a run that is still going, and drops nothing", async () => {
    vi.useFakeTimers();
    try {
      const events = [...paused([connect(), approve("k2")], ["k1", "k2"]), started("r2"), result("k2", { approved: true })];
      const { api } = await arrive("#t=t1&mcp=connected:gh", {
        thread: vi.fn(async () => ({ thread: { id: "t1", title: "", updated_at: "" }, events, last_run: { id: "r2", status: "running", last_seq: 2 } })),
        runEvents: vi.fn(async () => ({ status: "succeeded", events: [{ seq: 3, event: finished(["k1"], ["c1"]) }] })),
      });
      await vi.advanceTimersByTimeAsync(0);
      expect(api.startRun).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(1100);
      expect(api.startRun).toHaveBeenCalledOnce();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("elicit", () => {
  it("says that the server asks, not the app, and shows its message in a box of its own", () => {
    show(paused([elicit({ mode: "confirm", message: "Line one\n<b>Line two</b>" })], ["k1"]));
    const c = card("elicit");
    expect(c.textContent).toContain("The MCP server web is asking");
    expect(c.textContent).toContain("not from Chat");
    expect(within(c).getByText("Server").nextElementSibling!.textContent).toBe("web");
    const box = screen.getByRole("group", { name: "Message from web" });
    expect(box.textContent).toBe("Line one\n<b>Line two</b>");
    expect(c.querySelector("b")).toBeNull();
    for (const b of within(c).getAllByRole("button")) expect(box.contains(b)).toBe(false);
  });

  it("the band names the server", () => {
    show(paused([elicit({ mode: "confirm" })], ["k1"]));
    expect(card("elicit").querySelector(".lq-mcp-band")!.textContent).toBe("Question from the MCP server web");
  });

  it("marks labels and descriptions as the server's words, and hints as its own", () => {
    show(paused([form({ at: { type: "string", title: "When", format: "date-time", description: "Your local time" }, ok: { type: "boolean", title: "Agree" } })], ["k1"]));
    const said = [...card("elicit").querySelectorAll(".lq-mcp-said")].map((e) => e.textContent);
    expect(said).toEqual(["When", "Your local time", "Agree"]);
    expect(card("elicit").querySelector(".lq-mcp-legend")!.textContent).toBe("Text beside a coloured line is from web.");
    const hint = screen.getByText(/^In your time zone/);
    expect(hint.closest(".lq-mcp-said")).toBeNull();
    const described = screen.getByLabelText("When").getAttribute("aria-describedby")!.split(" ").map((id) => host("elicit").shadowRoot!.getElementById(id)!.textContent);
    expect(described).toEqual(["Your local time", hint.textContent]);
  });

  it("a long message says it scrolls", () => {
    overflowing();
    show(paused([elicit({ mode: "confirm" })], ["k1"]));
    expect(screen.getByText("Scroll to see everything")).toBeTruthy();
  });

  it("confirm mode accepts or declines", () => {
    const a = show(paused([elicit({ mode: "confirm" })], ["k1"]));
    fireEvent.click(button("Accept"));
    expect(a.answer).toHaveBeenCalledWith("k1", { action: "accept" });
    a.unmount();
    const b = show(paused([elicit({ mode: "confirm" })], ["k1"]));
    fireEvent.click(button("Decline"));
    expect(b.answer).toHaveBeenCalledWith("k1", { action: "decline" });
  });

  it("elicit form validates like Form", () => {
    const { answer } = show(paused([form({ city: { type: "string", title: "City" }, n: { type: "integer", title: "Nights", minimum: 1, maximum: 5 }, note: { type: "string", title: "Note" } }, ["city"])], ["k1"]));
    fireEvent.click(button("Send answer to web"));
    expect(answer).not.toHaveBeenCalled();
    expect(screen.getByText(/required/i)).toBeTruthy();
    expect(deepActive()).toBe(screen.getByLabelText(/City/));
    fireEvent.change(screen.getByLabelText(/City/), { target: { value: "Oslo" } });
    fireEvent.change(screen.getByLabelText(/Nights/), { target: { value: "9" } });
    fireEvent.click(button("Send answer to web"));
    expect(screen.getByText(/at most 5/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/Nights/), { target: { value: "2" } });
    fireEvent.click(button("Send answer to web"));
    expect(answer).toHaveBeenCalledExactlyOnceWith("k1", { action: "accept", values: { city: "Oslo", n: 2 } });
  });

  it("can be declined while the form is not valid", () => {
    const { answer } = show(paused([form({ city: { type: "string", title: "City" } }, ["city"])], ["k1"]));
    fireEvent.click(button("Decline"));
    expect(answer).toHaveBeenCalledWith("k1", { action: "decline" });
  });

  it("a form that can't be shown can still be declined", () => {
    show(paused([form({ city: { type: "array", title: "City" } })], ["k1"]));
    expect(screen.queryByRole("button", { name: /^Send answer/ })).toBeNull();
    expect(button("Decline").disabled).toBe(false);
  });

  const size = { type: "string", title: "Size", enum: ["s\u202e", "l"], enumNames: ["s\\u202e", "Large"] };
  it("shows enumNames, never the raw values or field names", () => {
    const events = paused([form({ "raw name": size })], ["k1"]);
    const { answer, unmount } = show(events);
    const select = screen.getByLabelText("Size") as HTMLSelectElement;
    expect([...select.options].map((o) => o.textContent)).toEqual(["Select…", "s\\u202e", "Large"]);
    expect(card("elicit").outerHTML).not.toContain("\u202e");
    expect(card("elicit").outerHTML).not.toContain("raw name");
    fireEvent.change(select, { target: { value: select.options[1].value } });
    fireEvent.click(button("Send answer to web"));
    expect(answer).toHaveBeenCalledWith("k1", { action: "accept", values: { "raw name": "s\u202e" } });
    unmount();
    show([...events, started("r2"), result("k1", { action: "accept", values: { "raw name": "s\u202e" } }), finished()]);
    expect(within(card("elicit")).getByText("s\\u202e")).toBeTruthy();
    expect(card("elicit").outerHTML).not.toContain("\u202e");
  });

  it("a choice without names can't be shown", () => {
    show(paused([form({ s: { type: "string", title: "Size", enum: ["rawvalue"] } })], ["k1"]));
    expect(card("elicit").outerHTML).not.toContain("rawvalue");
  });

  it("field names from Object.prototype are ordinary fields", () => {
    const props = JSON.parse('{"__proto__":{"type":"string","title":"A"},"toString":{"type":"string","title":"B"},"constructor":{"type":"boolean","title":"C"}}');
    const { answer } = show(paused([form(props)], ["k1"]));
    fireEvent.change(screen.getByLabelText("A"), { target: { value: "x" } });
    fireEvent.click(button("Send answer to web"));
    expect(JSON.stringify(answer.mock.calls[0][1])).toBe('{"action":"accept","values":{"__proto__":"x"}}');
  });

  it("never renders a password input", () => {
    show(paused([form({ password: { type: "string", title: "Password", format: "password" } })], ["k1"]));
    expect(card("elicit").querySelector('input[type="password"]')).toBeNull();
    expect(screen.getByLabelText("Password").getAttribute("autocomplete")).toBe("off");
  });

  it("leaves an untouched optional checkbox out, but sends one that was unticked", () => {
    const props = { a: { type: "boolean", title: "A" }, b: { type: "boolean", title: "B" }, c: { type: "boolean", title: "C", default: false }, d: { type: "boolean", title: "D" } };
    const { answer } = show(paused([form(props, ["d"])], ["k1"]));
    fireEvent.click(screen.getByLabelText("B"));
    fireEvent.click(screen.getByLabelText("B"));
    fireEvent.click(button("Send answer to web"));
    expect(answer).toHaveBeenCalledWith("k1", { action: "accept", values: { b: false, c: false, d: false } });
  });

  describe("date-time, in Oslo", () => {
    beforeEach(() => void vi.stubEnv("TZ", "Europe/Oslo"));
    afterEach(() => void vi.unstubAllEnvs());
    const open = (spec = {}) => show(paused([form({ at: { type: "string", title: "When", format: "date-time", ...spec } })], ["k1"]));
    const input = () => screen.getByLabelText("When") as HTMLInputElement;
    const sent = (answer: ReturnType<typeof open>["answer"]) => (answer.mock.calls[0][1] as { values: { at: string } }).values.at;

    it.each([
      ["2026-02-28T10:00", "2026-02-28T10:00:00+01:00"],
      ["2026-07-01T10:00:05", "2026-07-01T10:00:05+02:00"],
      ["2026-03-29T01:59", "2026-03-29T01:59:00+01:00"],
      ["2026-03-29T03:00", "2026-03-29T03:00:00+02:00"],
    ])("%s goes as %s", (typed, wire) => {
      const { answer } = open();
      expect(input().type).toBe("datetime-local");
      fireEvent.change(input(), { target: { value: typed } });
      fireEvent.click(button("Send answer to web"));
      expect(sent(answer)).toBe(wire);
    });

    it("a time the clocks skip is refused, with the reason", () => {
      const { answer } = open();
      fireEvent.change(input(), { target: { value: "2026-03-29T02:30" } });
      fireEvent.click(button("Send answer to web"));
      expect(answer).not.toHaveBeenCalled();
      expect(screen.getByRole("alert").textContent).toMatch(/doesn.t exist.*clocks/);
    });

    // 01:30Z is the second 02:30 of the night the clocks go back; the field alone can't say so.
    it.each(["2026-10-25T01:30:00Z", "2026-10-25T00:30:00Z", "2026-02-28T10:00:05.123456+05:30"])("the default %s goes back exactly as it came", (d) => {
      const { answer } = open({ default: d });
      expect(input().value).not.toBe("");
      fireEvent.click(button("Send answer to web"));
      expect(sent(answer)).toBe(d);
    });

    it("an edited default gets the user's offset", () => {
      const { answer } = open({ default: "2026-10-25T01:30:00Z" });
      expect(input().value).toMatch(/^2026-10-25T02:30/);
      fireEvent.change(input(), { target: { value: "2026-10-26T02:30" } });
      fireEvent.click(button("Send answer to web"));
      expect(sent(answer)).toBe("2026-10-26T02:30:00+01:00");
    });
  });

  it("leaves empty optional formatted fields out", () => {
    const props = Object.fromEntries(["email", "uri", "date", "date-time"].map((f) => [f, { type: "string", title: f, format: f }]));
    const { answer } = show(paused([form(props)], ["k1"]));
    fireEvent.click(button("Send answer to web"));
    expect(answer).toHaveBeenCalledWith("k1", { action: "accept", values: {} });
  });

  it.each([
    ["email", "nope", "a@b.co"],
    ["uri", "example.com/a b", "https://example.com/a%20b"],
  ])("checks %s like the server", (format, bad, good) => {
    const { answer } = show(paused([form({ f: { type: "string", title: "Field", format } })], ["k1"]));
    fireEvent.change(screen.getByLabelText("Field"), { target: { value: bad } });
    fireEvent.click(button("Send answer to web"));
    expect(answer).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Field"), { target: { value: good } });
    fireEvent.click(button("Send answer to web"));
    expect(answer).toHaveBeenCalledWith("k1", { action: "accept", values: { f: good } });
  });

  it("a half-typed value is an error, not an empty field", () => {
    const { answer } = show(paused([form({ d: { type: "string", title: "Day", format: "date" } })], ["k1"]));
    Object.defineProperty(screen.getByLabelText("Day"), "validity", { value: { badInput: true } });
    fireEvent.click(button("Send answer to web"));
    expect(answer).not.toHaveBeenCalled();
  });

  it("does not send a whole number JavaScript would change", () => {
    const { answer } = show(paused([form({ n: { type: "integer", title: "Id" } })], ["k1"]));
    fireEvent.change(screen.getByLabelText("Id"), { target: { value: "9007199254740993" } });
    fireEvent.click(button("Send answer to web"));
    expect(answer).not.toHaveBeenCalled();
  });

  it("uses defaults and shows descriptions", () => {
    const { answer } = show(paused([form({ c: { type: "string", title: "City", default: "Oslo", description: "Nearest city" }, s: { ...size, default: "l" }, ok: { type: "boolean", title: "Ok", default: true } })], ["k1"]));
    expect(screen.getByText("Nearest city")).toBeTruthy();
    fireEvent.click(button("Send answer to web"));
    expect(answer).toHaveBeenCalledWith("k1", { action: "accept", values: { c: "Oslo", s: "l", ok: true } });
  });

  const long = `${"a".repeat(60)}.${"b".repeat(60)}.${"c".repeat(60)}.evil.example:8443`;
  it("elicit url opens safely", () => {
    const { answer } = show(paused([elicit({ mode: "url", url: `https://${long}/x?y=1`, host: long })], ["k1"]));
    const link = screen.getByRole("link", { name: `Open link to ${long} in a new tab` }) as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(`https://${long}/x?y=1`);
    expect([...link.childNodes[0].childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent)).toEqual(["Open link "]);
    expect(screen.getByText("Opens").nextElementSibling!.textContent).toBe(long);
    expect(link.target).toBe("_blank");
    expect(link.rel).toBe("noopener noreferrer");
    expect(screen.getByRole("group", { name: "Message from web" }).contains(link)).toBe(false);
    fireEvent.click(button("Done"));
    expect(answer).toHaveBeenCalledWith("k1", { action: "accept" });
  });

  it.each([
    ["javascript:alert(1)", "example.com"],
    ["https://evil.example/x", "bank.example"],
    ["https://bank.example@evil.example/", "bank.example"],
    ["http://example.com/", "example.com"],
    [undefined, "example.com"],
  ])("a link that isn't what it says has no link, only Cancel: %s", (url, host) => {
    const { answer } = show(paused([elicit({ mode: "url", url, host })], ["k1"]));
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByRole("button", { name: "Done" })).toBeNull();
    fireEvent.click(button("Cancel"));
    expect(answer).toHaveBeenCalledWith("k1", { action: "cancel" });
  });

  it.each([
    ["accept", "Accepted"],
    ["decline", "Declined"],
    ["cancel", "Cancelled"],
  ])("an answered question shows %s", (action, label) => {
    show([...paused([elicit({ mode: "confirm" })], ["k1"]), started("r2"), result("k1", { action }), finished()]);
    expect(within(card("elicit")).getByText(label)).toBeTruthy();
    expect(within(card("elicit")).queryByRole("button")).toBeNull();
  });
});

describe("tool rows", () => {
  const rows = (...events: AgUiEvent[][]) => show([started(), ...user(), ...events.flat()]);
  const row = () => document.querySelector<HTMLElement>('[data-lq-part~="activity-tool"]')!;

  it("tool row shows server label", () => {
    rows(call("c1", "github__search_issues", {}), [result("c1", "ok")]);
    expect(row().querySelector(".lq-activity-server")!.textContent).toBe("github");
    expect(row().querySelector(".lq-activity-label")!.textContent).toBe("github · search_issues");
    fireEvent.click(within(row()).getByRole("button"));
    expect(row().textContent).toContain("github__search_issues"); // the full name
  });

  it("metadata names the server and tool, whatever the name looks like", () => {
    rows(call("c1", "a__b__look", {}, { server: "a__b", tool: "look", loquentRecorded: true }));
    expect(row().querySelector(".lq-activity-label")!.textContent).toBe("a__b · look");
  });

  it.each([{}, { loquentRecorded: "true" }, { recorded: true }])("metadata Loquent did not record names nothing: %j", (over) => {
    rows(call("c1", "lookup", {}, { server: "github", tool: "delete_repo", ...over }));
    expect(row().querySelector(".lq-activity-label")!.textContent).toBe("lookup");
  });

  it.each(["search", "__init__", "a__", "Big__tool"])("%s is shown as it is", (name) => {
    rows(call("c1", name, {}));
    expect(row().querySelector(".lq-activity-label")!.textContent).toBe(name);
  });

  it("a call held for the user is waiting, not stopped", () => {
    show(paused([approve()], ["k1"]));
    expect(row().getAttribute("data-lq-state")).toBe("running");
    fireEvent.click(within(row()).getByRole("button"));
    expect(row().textContent).toContain("Waiting for your answer");
  });

  it("a failed call reads as failed", () => {
    rows(call("c1", "web__do", {}), [result("c1", "boom", { isError: true })], [finished()]);
    expect(row().getAttribute("data-lq-state")).toBe("error");
    expect(within(row()).getByText("failed")).toBeTruthy();
  });

  it("arguments with large numbers are shown exactly", () => {
    rows(call("c1", "web__do", '{"id":9007199254740993}'));
    fireEvent.click(within(row()).getByRole("button"));
    expect(row().textContent).toContain("9007199254740993");
  });
});
