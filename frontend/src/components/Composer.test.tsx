import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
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
  ])("comes back once after %s", async (_n, hash) => {
    const a = await load("#t=t1");
    type(a.box, "Unsent, 100 % <b>mine</b>");
    await leave(a.store);
    expect(assign).toHaveBeenCalledOnce();
    expect((await load(hash)).box.value).toBe("Unsent, 100 % <b>mine</b>");
    expect(sessionStorage).toHaveLength(0);
    expect((await load(hash)).box.value).toBe("");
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

  it("leaves nothing behind when the page did not leave, or Back brought it back", async () => {
    const a = await load("#t=t1", "ann", { mcpConnect: vi.fn(async () => Promise.reject(new ApiError(502, "mcp_unavailable"))) });
    type(a.box, "mine");
    expect(await leave(a.store)).toMatch(/can’t be reached/);
    expect(sessionStorage).toHaveLength(0);
    const b = await load("#t=t1");
    type(b.box, "mine");
    await leave(b.store);
    expect(sessionStorage).toHaveLength(1);
    act(() => void window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true })));
    expect(sessionStorage).toHaveLength(0);
    expect(b.box.value).toBe("mine");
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
