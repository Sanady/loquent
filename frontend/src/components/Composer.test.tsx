import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { flushSync } from "react-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/client";
import { StoreProvider } from "../storeContext";
import { createAppStore, type AppStore } from "../state/store";
import { defaultConfig, fakeApi, readyStore, userMsg, view } from "../test/helpers";
import { Composer } from "./Composer";

function renderComposer(store: AppStore) {
  render(
    <StoreProvider store={store}>
      <Composer />
    </StoreProvider>,
  );
  return screen.getByRole("textbox", { name: /message/i }) as HTMLTextAreaElement;
}

const deferred = <T,>() => {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
};

describe("Composer", () => {
  it("the composer part is the visible card, and its keyboard ring follows input modality", () => {
    const store = readyStore();
    const box = renderComposer(store);
    const card = box.closest('[data-lq-part~="composer"]')!;
    expect(card.classList.contains("lq-composer-box")).toBe(true);
    expect(card.tagName).not.toBe("FORM");

    // Reached by Tab: the ring class is on while focused, off on blur.
    act(() => box.blur());
    fireEvent.keyDown(window, { key: "Tab" });
    act(() => box.focus());
    expect(card.classList.contains("is-kbd-focus")).toBe(true);
    act(() => box.blur());
    expect(card.classList.contains("is-kbd-focus")).toBe(false);

    // A click inside the keyboard-focused box drops the ring.
    act(() => box.blur());
    fireEvent.keyDown(window, { key: "Tab" });
    act(() => box.focus());
    expect(card.classList.contains("is-kbd-focus")).toBe(true);
    fireEvent.pointerDown(box);
    expect(card.classList.contains("is-kbd-focus")).toBe(false);

    // Reached by pointer: no ring.
    act(() => box.blur());
    fireEvent.pointerDown(window);
    act(() => box.focus());
    expect(card.classList.contains("is-kbd-focus")).toBe(false);
  });

  it("send is disabled without text and enabled with text", () => {
    const store = readyStore();
    const box = renderComposer(store);
    const send = screen.getByRole("button", { name: /send/i }) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    fireEvent.change(box, { target: { value: "   " } });
    expect(send.disabled).toBe(true);
    fireEvent.change(box, { target: { value: "hello" } });
    expect(send.disabled).toBe(false);
  });

  it("clears the text once starting flips true (send accepted)", async () => {
    const store = readyStore();
    const d = deferred<boolean>();
    const send = vi.fn(() => {
      store.setState({ starting: true });
      return d.promise;
    });
    store.setState({ send });
    const box = renderComposer(store);
    fireEvent.change(box, { target: { value: "hello" } });
    fireEvent.submit(screen.getByRole("form", { name: /message/i }));
    expect(send).toHaveBeenCalledWith("hello", []);
    expect(box.value).toBe("");
    await act(async () => d.resolve(true));
  });

  it("keeps the text when send is refused without starting", async () => {
    const store = readyStore();
    const send = vi.fn(async () => false);
    store.setState({ send });
    const box = renderComposer(store);
    fireEvent.change(box, { target: { value: "keep me" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("form", { name: /message/i }));
    });
    expect(send).toHaveBeenCalled();
    expect(box.value).toBe("keep me");
  });

  it("starting flipped by something else does not clear a draft", () => {
    const store = readyStore();
    const box = renderComposer(store);
    fireEvent.change(box, { target: { value: "draft" } });
    act(() => store.setState({ starting: true }));
    expect(box.value).toBe("draft");
  });

  it("Enter sends, Shift+Enter does not, IME composition does not", () => {
    const store = readyStore();
    const send = vi.fn(async () => false);
    store.setState({ send });
    const box = renderComposer(store);
    fireEvent.change(box, { target: { value: "hi" } });

    fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
    expect(send).not.toHaveBeenCalled();
    fireEvent.keyDown(box, { key: "Enter", isComposing: true });
    expect(send).not.toHaveBeenCalled();
    fireEvent.keyDown(box, { key: "Enter", keyCode: 229 });
    expect(send).not.toHaveBeenCalled();
    fireEvent.keyDown(box, { key: "Enter" });
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("cannot submit while running or starting", () => {
    const store = readyStore({ view: view([userMsg("u1", "x")], "running") });
    const send = vi.fn(async () => false);
    store.setState({ send });
    const box = renderComposer(store);
    fireEvent.change(box, { target: { value: "hi" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(send).not.toHaveBeenCalled();
    act(() => store.setState({ view: view([], "idle"), starting: true }));
    fireEvent.keyDown(box, { key: "Enter" });
    expect(send).not.toHaveBeenCalled();
  });

  it("send is disabled while the previous run's stream is still open (busy), not Stop", () => {
    const store = readyStore({ view: view([userMsg("u1", "x")], "idle"), busy: true });
    const send = vi.fn(async () => false);
    store.setState({ send });
    const box = renderComposer(store);
    fireEvent.change(box, { target: { value: "hi" } });
    const btn = screen.getByRole("button", { name: "Send message" }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    fireEvent.keyDown(box, { key: "Enter" });
    expect(send).not.toHaveBeenCalled();
    act(() => store.setState({ busy: false }));
    expect(btn.disabled).toBe(false);
  });

  it("attach button only when config.attachments; files can be sent alone", () => {
    const store = readyStore();
    renderComposer(store);
    expect(screen.queryByRole("button", { name: /attach/i })).toBeNull();
  });

  it("files are kept until accepted and sent without text", () => {
    const store = readyStore({ config: defaultConfig({ attachments: true }) });
    const send = vi.fn(() => {
      store.setState({ starting: true });
      return new Promise<boolean>(() => {});
    });
    store.setState({ send });
    renderComposer(store);
    expect(screen.getByRole("button", { name: /attach/i })).toBeTruthy();
    const input = document.querySelector("input[type=file]") as HTMLInputElement;
    const file = new File(["abc"], "notes.txt", { type: "text/plain" });
    fireEvent.change(input, { target: { files: [file] } });
    expect(screen.getByText("notes.txt")).toBeTruthy();
    const sendBtn = screen.getByRole("button", { name: /send/i }) as HTMLButtonElement;
    expect(sendBtn.disabled).toBe(false);
    fireEvent.click(sendBtn);
    expect(send).toHaveBeenCalledWith("", [file]);
    expect(screen.queryByText("notes.txt")).toBeNull();
  });

  it("rejects files over max_upload_mb without adding them", () => {
    const store = readyStore({ config: defaultConfig({ attachments: true, max_upload_mb: 1 }) });
    renderComposer(store);
    const input = document.querySelector("input[type=file]") as HTMLInputElement;
    const big = new File([new Uint8Array(2 * 1024 * 1024)], "big.bin");
    fireEvent.change(input, { target: { files: [big] } });
    expect(screen.queryByText("big.bin")).toBeNull();
    expect(screen.getByRole("alert").textContent).toMatch(/big\.bin/);
  });
});

describe("Composer upload limits and failed uploads (item 13)", () => {
  it("rejects types outside allowed_upload_types with an inline notice", () => {
    const store = readyStore({ config: defaultConfig({ attachments: true, allowed_upload_types: ["image/png", "text/plain"] }) });
    renderComposer(store);
    const input = document.querySelector("input[type=file]") as HTMLInputElement;
    expect(input.accept).toBe("image/png,text/plain");
    const ok = new File(["x"], "pic.png", { type: "image/png" });
    const bad = new File(["x"], "tool.exe", { type: "application/x-msdownload" });
    const unknown = new File(["x"], "blob.xyz", { type: "" });
    fireEvent.change(input, { target: { files: [ok, bad, unknown] } });
    expect(screen.getByText("pic.png")).toBeTruthy();
    expect(screen.queryByText("tool.exe")).toBeNull();
    const alert = screen.getByRole("alert").textContent ?? "";
    expect(alert).toMatch(/tool\.exe/);
    expect(alert).toMatch(/blob\.xyz/);
    expect(alert).toMatch(/not a supported file type|not supported/);
  });

  it("type matching ignores case and parameters", () => {
    const store = readyStore({ config: defaultConfig({ attachments: true, allowed_upload_types: ["text/plain"] }) });
    renderComposer(store);
    const input = document.querySelector("input[type=file]") as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(["x"], "a.txt", { type: "Text/Plain;charset=utf-8" })] } });
    expect(screen.getByText("a.txt")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("restores the draft text and files when the accepted send fails (upload error)", async () => {
    const store = readyStore({ config: defaultConfig({ attachments: true }) });
    const d = deferred<boolean>();
    const send = vi.fn(() => {
      store.setState({ starting: true });
      return d.promise;
    });
    store.setState({ send });
    const box = renderComposer(store);
    const input = document.querySelector("input[type=file]") as HTMLInputElement;
    const file = new File(["abc"], "notes.txt", { type: "text/plain" });
    fireEvent.change(input, { target: { files: [file] } });
    fireEvent.change(box, { target: { value: "see attached" } });
    fireEvent.submit(screen.getByRole("form", { name: /message/i }));
    expect(box.value).toBe("");
    expect(screen.queryByText("notes.txt")).toBeNull();
    await act(async () => {
      store.setState({ starting: false });
      d.resolve(false);
    });
    expect(box.value).toBe("see attached");
    expect(screen.getByText("notes.txt")).toBeTruthy();
  });

  it("does not restore after a successful send", async () => {
    const store = readyStore();
    const d = deferred<boolean>();
    store.setState({
      send: vi.fn(() => {
        store.setState({ starting: true });
        return d.promise;
      }),
    });
    const box = renderComposer(store);
    fireEvent.change(box, { target: { value: "hello" } });
    fireEvent.submit(screen.getByRole("form", { name: /message/i }));
    await act(async () => d.resolve(true));
    expect(box.value).toBe("");
  });
});

describe("a draft and leaving to sign in", () => {
  const detail = (id: string) => ({ thread: { id, title: "", updated_at: "" }, events: [], last_run: null });
  const connectable = { mcpConnect: vi.fn(async () => ({ authorize_url: "https://auth.example.com/a" })), thread: vi.fn(async (id: string) => detail(id)) };
  const assign = vi.fn();
  /** Starting a run that the server doesn't answer, until `hold`'s function refuses it. */
  const unanswered = (hold: (reject: (e: unknown) => void) => void) =>
    // eslint-disable-next-line require-yield
    vi.fn(async function* () {
      await new Promise((_r, reject) => hold(reject));
    });
  /** A page load at `hash`, signed in as `user`. */
  async function load(hash: string, user = "ann", over: Record<string, unknown> = {}) {
    cleanup();
    history.replaceState(null, "", `/${hash}`);
    const api = fakeApi(defaultConfig({ attachments: true }), { ...connectable, me: vi.fn(async () => ({ user: { id: user }, csrf: "" })), login: vi.fn(async () => ({ user: { id: user }, csrf: "" })), ...over });
    const store = createAppStore(api);
    const box = renderComposer(store);
    await act(() => store.getState().init());
    return { api, store, box };
  }
  const type = (box: HTMLTextAreaElement, value: string) => fireEvent.change(box, { target: { value } });
  /** Go to sign in: the page is told to go, as far as jsdom can. */
  async function leave(store: AppStore) {
    const { pathname, search, hash } = window.location;
    vi.stubGlobal("location", { pathname, search, hash, assign });
    let result: unknown = "gone";
    void store.getState().connect("gh").then((r) => (result = r));
    await act(async () => {});
    vi.unstubAllGlobals();
    return result;
  }
  beforeEach(() => {
    assign.mockClear();
    sessionStorage.clear();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    sessionStorage.clear();
  });

  it.each([
    ["it worked", "#t=t1&mcp=connected:gh"],
    ["it failed", "#t=t1&mcp=failed:gh"],
    ["the user went back", "#t=t1"],
  ])("comes back after %s, until it is sent", async (_n, hash) => {
    const a = await load("#t=t1");
    type(a.box, "Unsent, 100 % <b>mine</b>");
    await leave(a.store);
    expect(assign).toHaveBeenCalledOnce();
    expect((await load(hash)).box.value).toBe("Unsent, 100 % <b>mine</b>");
    const { box } = await load(hash, "ann", { startRun: unanswered(() => {}) }); // nothing was sent yet
    expect(box.value).toBe("Unsent, 100 % <b>mine</b>");
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await act(async () => {});
    expect(box.value).toBe("");
    expect(sessionStorage).toHaveLength(0);
    expect((await load(hash)).box.value).toBe("");
  });

  it("comes back as it was last edited, to a composer made anew and after a reload", async () => {
    const a = await load("#t=t1");
    type(a.box, "first");
    await leave(a.store);
    const b = await load("#t=t1");
    cleanup();
    const again = renderComposer(b.store); // as when a plugin wraps the composer
    expect(again.value).toBe("first");
    type(again, "second");
    cleanup();
    expect(renderComposer(b.store).value).toBe("second");
    const c = await load("#t=t1");
    expect(c.box.value).toBe("second");
    type(c.box, "");
    type(c.box, "third");
    expect((await load("#t=t1")).box.value).toBe("third");
  });

  it("that came back stays in its thread", async () => {
    const a = await load("#t=t1");
    type(a.box, "for one");
    await leave(a.store);
    const { box, store } = await load("#t=t1");
    type(box, "for one!");
    await act(() => store.getState().openThread("t2"));
    expect(box.value).toBe("");
    type(box, "for two");
    act(() => store.getState().newThread());
    await act(() => store.getState().openThread("t1"));
    expect(box.value).toBe("for two"); // what is being written is never replaced
    type(box, "");
    act(() => store.getState().newThread());
    await act(() => store.getState().openThread("t1"));
    expect(box.value).toBe("for one!");
  });

  it("changes with the thread when both have one", async () => {
    for (const id of ["t1", "t2"]) {
      const a = await load(`#t=${id}`);
      type(a.box, `for ${id}`);
      await leave(a.store);
    }
    const { box, store } = await load("#t=t1");
    for (const id of ["t2", "t1", "t2"]) {
      await act(() => store.getState().openThread(id));
      expect(box.value).toBe(`for ${id}`);
    }
  });

  it("is not taken for cleared by a composer that has yet to show it", async () => {
    const a = await load("#t=t1");
    type(a.box, "mine");
    await leave(a.store);
    cleanup();
    const store = createAppStore(a.api);
    await store.getState().init();
    store.getState().noteDraft("", []); // rendered before the draft came, committed after
    expect(renderComposer(store).value).toBe("mine");
    expect((await load("#t=t1")).box.value).toBe("mine");
  });

  it("is there again when sending it failed, also to a composer made meanwhile", async () => {
    const a = await load("#t=t1");
    type(a.box, "mine");
    await leave(a.store);
    let fail!: (e: unknown) => void;
    const { box, store } = await load("#t=t1", "ann", { startRun: unanswered((reject) => (fail = reject)) });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await act(async () => {});
    expect(box.value).toBe("");
    expect(sessionStorage).toHaveLength(0);
    cleanup();
    const again = renderComposer(store);
    expect(again.value).toBe("");
    await act(async () => fail(new ApiError(429, "rate_limited")));
    expect(again.value).toBe("mine");
    expect((await load("#t=t1")).box.value).toBe("mine");
  });

  it("whose sending fails after the user went to another thread waits in its own", async () => {
    const a = await load("#t=t1");
    type(a.box, "for one");
    await leave(a.store);
    let fail!: (e: unknown) => void;
    const { box, store } = await load("#t=t1", "ann", { startRun: unanswered((reject) => (fail = reject)) });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await act(async () => {});
    await act(() => store.getState().openThread("t2"));
    await act(async () => fail(new ApiError(429, "rate_limited")));
    expect(box.value).toBe("");
    await act(() => store.getState().openThread("t1"));
    expect(box.value).toBe("for one");
  });

  /** A run that is answered with `events` when `go` is called, and ends when it is aborted. */
  const answered = (threadId: string) => {
    let go!: () => void;
    const startRun = vi.fn(async function* (_b: unknown, signal: AbortSignal) {
      await new Promise<void>((resolve, reject) => {
        go = resolve;
        signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      });
      yield { seq: 1, event: { type: "RUN_STARTED", threadId, runId: "r1" } };
      yield { seq: 2, event: { type: "RUN_FINISHED" } };
    });
    return { startRun, go: () => act(async () => go()) };
  };
  const send = async () => {
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await act(async () => {});
  };

  it("a follow-up stays when a new chat gets its id, and belongs to that chat", async () => {
    const a = await load("");
    type(a.box, "first words");
    await leave(a.store);
    const run = answered("t9");
    const { box, store } = await load("", "ann", { startRun: run.startRun });
    expect(box.value).toBe("first words");
    await send();
    type(box, "and then");
    await run.go();
    expect(store.getState().currentThreadId).toBe("t9");
    expect(box.value).toBe("and then");
    expect((await load("")).box.value).toBe("");
    const b = await load("#t=t9");
    expect(b.box.value).toBe("and then");
    type(b.box, "and then some");
    expect((await load("#t=t9")).box.value).toBe("and then some");
  });

  it.each(["that was kept", "that was not kept"])("a text %s is not back when another thread is opened before the first event", async (kind) => {
    if (kind === "that was kept") {
      const a = await load("#t=t1");
      type(a.box, "sent");
      await leave(a.store);
    }
    const run = answered("t1");
    const { box, store } = await load("#t=t1", "ann", { startRun: run.startRun });
    type(box, "sent");
    await send();
    await act(() => store.getState().openThread("t2"));
    expect(box.value).toBe("");
    await act(() => store.getState().openThread("t1"));
    expect(box.value).toBe("");
    expect((await load("#t=t1")).box.value).toBe("");
  });

  it("is still not back when the first event comes just after another thread was opened", async () => {
    let go!: () => void;
    const startRun = vi.fn(async function* () {
      await new Promise<void>((r) => (go = r));
      yield { seq: 1, event: { type: "RUN_STARTED", threadId: "t1", runId: "r1" } };
    });
    const { box, store } = await load("#t=t1", "ann", { startRun });
    type(box, "sent");
    await send();
    await act(() => store.getState().openThread("t2"));
    await act(async () => go());
    expect(box.value).toBe("");
  });

  it("stays in the box when its thread is deleted, as the text of a new chat", async () => {
    const a = await load("#t=t1");
    type(a.box, "mine");
    await leave(a.store);
    const { box, store } = await load("#t=t1");
    await act(() => store.getState().deleteThread("t1"));
    expect(box.value).toBe("mine");
    expect((await load("#t=t1")).box.value).toBe("");
    expect((await load("")).box.value).toBe("mine");
  });

  it("of a deleted thread does not take the place of the new chat's", async () => {
    for (const [hash, text] of [["", "for a new chat"], ["#t=t1", "mine"]]) {
      const a = await load(hash);
      type(a.box, text);
      await leave(a.store);
    }
    const { box, store } = await load("#t=t1");
    await act(() => store.getState().deleteThread("t1"));
    expect(box.value).toBe("mine");
    expect((await load("")).box.value).toBe("for a new chat");
  });

  it("goes with a thread that is deleted while another is open", async () => {
    const a = await load("#t=t1");
    type(a.box, "mine");
    await leave(a.store);
    const { store } = await load("#t=t2");
    await act(() => store.getState().deleteThread("t1"));
    expect(sessionStorage).toHaveLength(0);
  });

  it.each([["t2", "t3"], ["t2", "t1"], ["t3", "t2"], ["t3", "t1"]])("two changes at once, to %s and %s, mix nothing up", async (first, second) => {
    for (const id of ["t1", "t2"]) {
      const a = await load(`#t=${id}`);
      type(a.box, `for ${id}`);
      await leave(a.store);
    }
    const own = (id: string) => (id === "t3" ? "" : `for ${id}`);
    const { box, store } = await load("#t=t1");
    await act(async () => {
      void store.getState().openThread(first);
      void store.getState().openThread(second);
    });
    expect(box.value).toBe(own(second));
    if (box.value) type(box, `${box.value}!`);
    for (const id of ["t1", "t2", "t3"]) expect((await load(`#t=${id}`)).box.value).toBe(own(id) + (own(id) && id === second ? "!" : ""));
  });

  it("is kept for Back, Forward and then finishing the sign-in", async () => {
    const a = await load("#t=t1");
    type(a.box, "mine");
    await leave(a.store);
    act(() => void window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true })));
    expect(a.box.value).toBe("mine");
    type(a.box, "mine, longer");
    expect((await load("#t=t1&mcp=connected:gh")).box.value).toBe("mine, longer");
  });

  it("that was sent meanwhile is not there when Back brings an older page", async () => {
    const a = await load("#t=t1");
    type(a.box, "mine");
    await leave(a.store);
    sessionStorage.clear(); // as the page after the sign-in does when it sends the text
    act(() => void window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true })));
    expect(a.box.value).toBe("");
  });

  it("of another thread is left alone by connecting, clearing the box and sending", async () => {
    const a = await load("#t=t1");
    type(a.box, "for one");
    await leave(a.store);
    const b = await load("#t=t2");
    type(b.box, "for two");
    await leave(b.store);
    type(b.box, "");
    expect((await load("#t=t2")).box.value).toBe("");
    expect((await load("#t=t1")).box.value).toBe("for one");
  });

  it("never reaches somebody who takes the session over", async () => {
    const a = await load("#t=t1");
    type(a.box, "ann's secret");
    await leave(a.store);
    const { api, store } = await load("#t=t1");
    api.me.mockImplementation(async () => ({ user: { id: "bob" }, csrf: "" }));
    const { epoch } = store.getState();
    await act(() => store.getState().init());
    expect(store.getState().epoch).not.toBe(epoch); // the app makes the composer anew then
    cleanup();
    expect(renderComposer(store).value).toBe("");
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("secret");
  });

  it("of a new chat comes back to a new chat", async () => {
    const a = await load("");
    type(a.box, "first words");
    await leave(a.store);
    // Not in the thread that another address opens, not even while that loads.
    const { box, store } = await load("#t=t2");
    expect(box.value).toBe("");
    act(() => store.getState().newThread());
    expect(box.value).toBe("first words");
  });

  it("is never shown in another thread, and waits for its own", async () => {
    const a = await load("#t=t1");
    type(a.box, "for one");
    await leave(a.store);
    const { box, store } = await load("#t=t2");
    expect(box.value).toBe("");
    act(() => store.getState().newThread());
    expect(box.value).toBe("");
    await act(() => store.getState().openThread("t1"));
    expect(box.value).toBe("for one");
  });

  it("is never shown to another user, and is gone then", async () => {
    const a = await load("#t=t1");
    type(a.box, "ann's secret");
    await leave(a.store);
    expect((await load("#t=t1", "bob")).box.value).toBe("");
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("secret");
    expect((await load("#t=t1", "ann")).box.value).toBe("");
  });

  it("is gone after signing out", async () => {
    const a = await load("#t=t1");
    type(a.box, "mine");
    await leave(a.store);
    await act(() => a.store.getState().logout());
    expect(sessionStorage).toHaveLength(0);
    expect((await load("#t=t1")).box.value).toBe("");
  });

  it("waits for the sign-in here when the session has ended", async () => {
    const a = await load("#t=t1");
    type(a.box, "mine");
    await leave(a.store);
    const { box, store } = await load("#t=t1&mcp=failed:gh", "ann", { me: vi.fn(async () => Promise.reject(new ApiError(401, "unauthorized"))) });
    expect(box.value).toBe("");
    await act(() => store.getState().login("ann", "x"));
    expect(box.value).toBe("mine");
  });

  it("never replaces what the user has typed since", async () => {
    const a = await load("#t=t1");
    type(a.box, "old");
    await leave(a.store);
    let reply!: (v: unknown) => void;
    cleanup();
    history.replaceState(null, "", "/#t=t1");
    const store = createAppStore(fakeApi(defaultConfig(), { me: vi.fn(async () => ({ user: { id: "ann" }, csrf: "" })), thread: vi.fn(() => new Promise((r) => (reply = r))) }));
    const box = renderComposer(store);
    const init = store.getState().init();
    await act(async () => {});
    type(box, "new");
    await act(async () => (reply(detail("t1")), init));
    expect(box.value).toBe("new");
    expect(sessionStorage).toHaveLength(1); // nor is the old one lost: it waits for an empty box
  });

  it("follows the composer while the page is still here", async () => {
    const a = await load("#t=t1");
    type(a.box, "mi");
    await leave(a.store);
    type(a.box, "mine, all of it");
    expect((await load("#t=t1")).box.value).toBe("mine, all of it");
    const b = await load("#t=t1");
    type(b.box, "sent");
    await leave(b.store);
    type(b.box, "");
    expect(sessionStorage).toHaveLength(0);
  });

  it("leaves nothing behind when the page did not leave", async () => {
    const a = await load("#t=t1", "ann", { mcpConnect: vi.fn(async () => Promise.reject(new ApiError(502, "mcp_unavailable"))) });
    type(a.box, "mine");
    expect(await leave(a.store)).toMatch(/can’t be reached/);
    expect(sessionStorage).toHaveLength(0);
  });

  it("asks when files are attached, also ones added while the server was asked", async () => {
    const attach = () => fireEvent.change(document.querySelector("input[type=file]")!, { target: { files: [new File(["x"], "a.txt", { type: "text/plain" })] } });
    const a = await load("#t=t1");
    attach();
    expect(await leave(a.store)).toEqual({ files: 1, text: false });
    let reply!: (v: unknown) => void;
    const b = await load("#t=t1", "ann", { mcpConnect: vi.fn(() => new Promise((r) => (reply = r))) });
    const result = b.store.getState().connect("gh");
    attach();
    reply({ authorize_url: "https://auth.example.com/a" });
    expect(await result).toEqual({ files: 1, text: false });
    expect(assign).not.toHaveBeenCalled();
  });

  it.each(["blocked", "full"])("connecting works with storage that is %s, and asks before a text is lost", async (kind) => {
    const broken = () => {
      throw new DOMException("no", kind === "full" ? "QuotaExceededError" : "SecurityError");
    };
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(broken);
    if (kind === "blocked") for (const m of ["getItem", "removeItem"] as const) vi.spyOn(Storage.prototype, m).mockImplementation(broken);
    const a = await load("#t=t1");
    await leave(a.store); // nothing to lose
    expect(assign).toHaveBeenCalledOnce();
    const b = await load("#t=t1");
    type(b.box, "mine");
    expect(await leave(b.store)).toEqual({ files: 0, text: true });
    expect(assign).toHaveBeenCalledOnce();
    const { hash } = window.location;
    vi.stubGlobal("location", { pathname: "/", search: "", hash, assign });
    void b.store.getState().connect("gh", { loseDraft: true });
    await act(async () => {});
    expect(assign).toHaveBeenCalledTimes(2);
  });
});

describe("Stop and Send share a place: one press on Stop never sends", () => {
  /** A reply is running, and `text` is written meanwhile. */
  function running(text = "next") {
    const send = vi.fn(async () => false);
    const stop = vi.fn(async () => store.setState({ view: view([], "idle") }));
    const store: AppStore = readyStore({ view: view([userMsg("u1", "x")], "running"), send, stop });
    const box = renderComposer(store);
    fireEvent.change(box, { target: { value: text } });
    return { store, send, stop, box, end: () => act(() => store.setState({ view: view([], "idle") })) };
  }
  const button = (name: "Stop response" | "Send message") => screen.getByRole("button", { name }) as HTMLButtonElement;

  it("a click that ends the reply at once does not go on to send", () => {
    const { store, send, stop } = running();
    // The browser renders before it carries out what a click does by itself: so does this.
    store.subscribe(() => flushSync(() => {}));
    fireEvent.click(button("Stop response"));
    expect(stop).toHaveBeenCalledTimes(1);
    expect(button("Send message").disabled).toBe(false);
    expect(send).not.toHaveBeenCalled();
  });

  it.each([
    ["pointer", (b: HTMLElement) => fireEvent.pointerDown(b)],
    ["Space", (b: HTMLElement) => fireEvent.keyDown(b, { key: " " })],
  ])("a press that began on Stop (%s) and ends on Send does nothing; the next one sends", (_name, down) => {
    const { send, stop, end } = running();
    down(button("Stop response"));
    end();
    fireEvent.click(button("Send message"));
    expect(send).not.toHaveBeenCalled();
    expect(stop).not.toHaveBeenCalled();
    down(button("Send message"));
    fireEvent.click(button("Send message"));
    expect(send).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["let go outside", () => fireEvent.pointerUp(document.body)],
    ["cancelled", (b: HTMLElement) => fireEvent.pointerCancel(b)],
  ])("a press that is %s is over: a later click without a press counts", (_name, over) => {
    const { send, end } = running();
    fireEvent.pointerDown(button("Stop response"));
    over(button("Stop response"));
    end();
    fireEvent.click(button("Send message"));
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("Enter held down is one press, on the button and in the box", () => {
    const { send, box, end } = running();
    // Not prevented: the browser clicks the button.
    expect(fireEvent.keyDown(button("Stop response"), { key: "Enter" })).toBe(true);
    end();
    expect(fireEvent.keyDown(button("Send message"), { key: "Enter", repeat: true })).toBe(false);
    expect(fireEvent.keyDown(box, { key: "Enter", repeat: true })).toBe(false);
    expect(send).not.toHaveBeenCalled();
    fireEvent.keyDown(box, { key: "Enter" });
    expect(send).toHaveBeenCalledTimes(1);
  });

  it.each(["next", ""])("the focus on Stop moves to the box when the reply ends (written meanwhile: %j)", (text) => {
    const { box, end } = running(text);
    act(() => button("Stop response").focus());
    end();
    expect(document.activeElement).toBe(box);
  });

  it("the focus on Send stays on the button when it turns into Stop", () => {
    const { store, end } = running();
    end();
    act(() => button("Send message").focus());
    act(() => store.setState({ starting: true }));
    expect(document.activeElement).toBe(button("Stop response"));
  });

  it("focus elsewhere stays where it is when the reply ends", () => {
    const { end } = running();
    act(() => (document.activeElement as HTMLElement).blur());
    end();
    expect(document.activeElement).toBe(document.body);
  });
});
