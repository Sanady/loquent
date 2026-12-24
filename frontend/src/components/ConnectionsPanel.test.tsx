import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { StrictMode, type ComponentType, type ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { ApiError, type McpConnection } from "../api/client";
import { createLq, createPluginRegistry } from "../plugins/api";
import { forgetPrefs } from "../state/appearance";
import { createAppStore } from "../state/store";
import { defaultConfig, fakeApi } from "../test/helpers";

vi.mock("../fonts", () => ({ loadThemeFonts: vi.fn(async () => {}) }));

afterEach(() => {
  forgetPrefs();
  sessionStorage.clear();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

const row = (server: string, status: McpConnection["status"], title = server): McpConnection => ({ server, title, status });
const ROWS = [row("gh", "connected", "GitHub"), row("crm", "needs_reconnect", "CRM"), row("wiki", "not_connected", "Wiki")];

/** The app on `address`, with `rows` as the server's connections (change them with `rows()`). */
async function mount(over: Record<string, unknown> = {}, { config = {}, address = "/", registry = createPluginRegistry() } = {}) {
  window.history.replaceState(null, "", address);
  let rows = ROWS;
  const cfg = defaultConfig({ mcp_connections: true, ...config });
  const api = fakeApi(cfg, { mcpConnections: vi.fn(async () => rows), ...over });
  const store = createAppStore(api);
  render(
    <StrictMode>
      <App store={store} api={api} plugins={{ registry }} />
    </StrictMode>,
  );
  await screen.findByRole("form", { name: /message/i });
  return { api, store, rows: (next: McpConnection[]) => void (rows = next) };
}

const opener = () => screen.getByRole("button", { name: "Connections" });
const panel = () => screen.getByRole("dialog", { name: "Connections" });
const inPanel = () => within(panel());
const button = (name: string) => inPanel().getByRole("button", { name }) as HTMLButtonElement;
const item = (title: string) => inPanel().getByRole("group", { name: new RegExp(`^${title} (Connected|Needs reconnect|Not connected|Disconnecting…)$`) });
const status = () => inPanel().getByRole("status").textContent;
async function open() {
  opener().focus();
  fireEvent.click(opener());
  await waitFor(() => expect(inPanel().getAllByRole("listitem").length).toBeGreaterThan(0));
}
/** Stand in for the address bar, to see where the page goes. */
function watchLocation() {
  const assign = vi.fn();
  vi.stubGlobal("location", { pathname: "/app/", search: "?x=1", hash: "#t=t1", href: "http://localhost/app/?x=1#t=t1", assign });
  return assign;
}
/** A call that is answered by hand. */
function held<T>() {
  const calls: { resolve: (v: T) => void; reject: (e: unknown) => void }[] = [];
  return { calls, fn: vi.fn(() => new Promise<T>((resolve, reject) => calls.push({ resolve, reject }))) };
}

describe("ConnectionsPanel", () => {
  it("hidden without per-user servers", async () => {
    await mount({}, { config: { mcp_connections: false } });
    expect(screen.getByRole("button", { name: "Appearance" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Connections" })).toBeNull();
  });

  it("lists statuses", async () => {
    await mount();
    await open();
    const seen = inPanel()
      .getAllByRole("listitem")
      .map((li) => [within(li).getByText(/^(GitHub|CRM|Wiki)$/).textContent, li.querySelector(".lq-cn-chip")!.textContent, ...within(li).getAllByRole("button").map((b) => b.getAttribute("aria-label"))]);
    expect(seen).toEqual([
      ["GitHub", "Connected", "Disconnect GitHub"],
      ["CRM", "Needs reconnect", "Reconnect CRM", "Disconnect CRM"],
      ["Wiki", "Not connected", "Connect Wiki"],
    ]);
    // Not by colour alone: each status has words and an icon of its own.
    const icons = inPanel().getAllByRole("listitem").map((li) => li.querySelector(".lq-cn-chip svg")!.innerHTML);
    expect(new Set(icons).size).toBe(3);
    expect(item("CRM").textContent).toMatch(/no longer works/);
  });

  it("shows the server's text as text", async () => {
    await mount({ mcpConnections: vi.fn(async () => [row("gh", "connected", "<img src=x onerror=alert(1)>")]) });
    await open();
    expect(panel().querySelector("img")).toBeNull();
    expect(within(inPanel().getByRole("listitem")).getByText("<img src=x onerror=alert(1)>").tagName).toBe("BDI");
  });

  it("says that it is loading, and says so when there is nothing to connect", async () => {
    const list = held<McpConnection[]>();
    await mount({ mcpConnections: list.fn });
    fireEvent.click(opener());
    await waitFor(() => expect(status()).toMatch(/^Loading/));
    await act(async () => list.calls.forEach((c) => c.resolve([])));
    expect(status()).toBe("");
    expect(panel().textContent).toMatch(/no services/);
  });

  it("a failed load says so and can be tried again, without losing the focus", async () => {
    const mcpConnections = vi.fn(async (): Promise<McpConnection[]> => Promise.reject(new TypeError("network")));
    await mount({ mcpConnections });
    fireEvent.click(opener());
    expect((await inPanel().findByRole("alert")).textContent).toMatch(/Couldn’t load/);
    expect(status()).toBe("");
    mcpConnections.mockImplementation(async () => ROWS);
    button("Try again").focus();
    fireEvent.click(button("Try again"));
    await waitFor(() => expect(inPanel().getAllByRole("listitem")).toHaveLength(3));
    expect(inPanel().queryByRole("alert")).toBeNull();
    expect(panel().contains(document.activeElement)).toBe(true);
  });

  describe("connect", () => {
    it("connect navigates top-level", async () => {
      const mcpConnect = vi.fn(async () => ({ authorize_url: "https://auth.example.com/authorize?x=1" }));
      await mount({ mcpConnect });
      await open();
      const assign = watchLocation();
      const b = button("Connect Wiki");
      act(() => {
        b.click();
        b.click();
      });
      expect(document.activeElement).toBe(item("Wiki"));
      await waitFor(() => expect(assign).toHaveBeenCalledExactlyOnceWith("https://auth.example.com/authorize?x=1"));
      expect(mcpConnect).toHaveBeenCalledExactlyOnceWith("wiki", "/app/?x=1#t=t1&panel=connections");
      // On its way out: nothing else can be started, until Back brings the page back as it was.
      for (const x of within(inPanel().getByRole("list")).getAllByRole("button")) expect((x as HTMLButtonElement).disabled).toBe(true);
      act(() => void window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true })));
      await waitFor(() => expect(button("Connect Wiki").disabled).toBe(false));
    });

    it("reconnects a connection that stopped working", async () => {
      const mcpConnect = vi.fn(async () => ({ authorize_url: "https://auth.example.com/a" }));
      await mount({ mcpConnect });
      await open();
      const assign = watchLocation();
      fireEvent.click(button("Reconnect CRM"));
      await waitFor(() => expect(assign).toHaveBeenCalledOnce());
      expect(mcpConnect.mock.calls[0]).toEqual(["crm", expect.any(String)]);
    });

    it.each(["javascript:alert(1)", "http://auth.example.com/a", "/relative", null])("refuses to go to %j", async (url) => {
      await mount({ mcpConnect: vi.fn(async () => ({ authorize_url: url })) });
      await open();
      const assign = watchLocation();
      fireEvent.click(button("Connect Wiki"));
      expect(await within(item("Wiki")).findByRole("alert")).toBeTruthy();
      expect(assign).not.toHaveBeenCalled();
      expect(button("Connect Wiki").disabled).toBe(false);
    });

    it("a failed start says why in its row", async () => {
      await mount({ mcpConnect: vi.fn(async () => Promise.reject(new ApiError(502, "mcp_unavailable"))) });
      await open();
      fireEvent.click(button("Connect Wiki"));
      expect((await within(item("Wiki")).findByRole("alert")).textContent).toMatch(/can’t be reached/);
      expect(document.activeElement).toBe(item("Wiki"));
    });

    it("closing the panel before the server replied stays on the page", async () => {
      const start = held<{ authorize_url: string }>();
      await mount({ mcpConnect: start.fn });
      await open();
      const assign = watchLocation();
      fireEvent.click(button("Connect Wiki"));
      fireEvent.keyDown(document, { key: "Escape" });
      expect(screen.queryByRole("dialog")).toBeNull();
      await act(async () => start.calls[0].resolve({ authorize_url: "https://auth.example.com/a" }));
      expect(assign).not.toHaveBeenCalled();
    });
  });

  describe("disconnect", () => {
    it("disconnect asks then calls DELETE", async () => {
      const { api } = await mount();
      await open();
      button("Disconnect GitHub").focus();
      fireEvent.click(button("Disconnect GitHub"));
      const confirm = inPanel().getByRole("group", { name: "Disconnect GitHub?" });
      expect(confirm.textContent).toMatch(/deletes its saved access to your account and asks the service to cancel it, where the service supports that/);
      expect(document.getElementById(confirm.getAttribute("aria-describedby")!)!.textContent).toMatch(/^This app deletes/);
      expect(confirm.textContent).toMatch(/remove access .*in your account at GitHub/);
      expect(document.activeElement).toBe(button("Keep connected"));
      fireEvent.click(button("Keep connected"));
      expect(document.activeElement).toBe(button("Disconnect GitHub"));
      expect(api.mcpDisconnect).not.toHaveBeenCalled();

      fireEvent.click(button("Disconnect GitHub"));
      const yes = button("Yes, disconnect");
      act(() => {
        yes.click();
        yes.click();
      });
      await waitFor(() => expect(status()).toBe("GitHub disconnected"));
      expect(api.mcpDisconnect).toHaveBeenCalledExactlyOnceWith("gh");
      expect(button("Connect GitHub").disabled).toBe(false);
      // Not on the new button: a stray Enter must not leave the page.
      expect(document.activeElement).toBe(item("GitHub"));
    });

    it("shows that it is going on, and a list asked for before never undoes it", async () => {
      const del = held<void>();
      const { api } = await mount({ mcpDisconnect: del.fn });
      await open();
      const old = held<McpConnection[]>();
      api.mcpConnections.mockImplementation(old.fn);
      act(() => void window.dispatchEvent(new Event("focus")));
      fireEvent.click(button("Disconnect GitHub"));
      fireEvent.click(button("Yes, disconnect"));
      expect(item("GitHub").textContent).toMatch(/Disconnecting…/);
      expect(document.activeElement).toBe(item("GitHub"));
      for (const b of within(inPanel().getByRole("list")).getAllByRole("button")) expect((b as HTMLButtonElement).disabled).toBe(true);
      act(() => void window.dispatchEvent(new Event("focus")));
      expect(old.calls).toHaveLength(1); // not asked while something goes on
      await act(async () => del.calls[0].resolve());
      await act(async () => old.calls[0].resolve(ROWS));
      expect(button("Connect GitHub")).toBeTruthy();
    });

    it("a failure says so, and the row stays", async () => {
      await mount({ mcpDisconnect: vi.fn(async () => Promise.reject(new ApiError(500, "http_error"))) });
      await open();
      fireEvent.click(button("Disconnect GitHub"));
      fireEvent.click(button("Yes, disconnect"));
      expect((await within(item("GitHub")).findByRole("alert")).textContent).toMatch(/Couldn’t disconnect/);
      await waitFor(() => expect(button("Disconnect GitHub").disabled).toBe(false));
      expect(document.activeElement).toBe(item("GitHub"));
    });

    it("a lost reply to a disconnect that worked shows it as disconnected", async () => {
      const { api, rows } = await mount();
      await open();
      api.mcpDisconnect.mockImplementation(async () => {
        rows([row("gh", "not_connected", "GitHub")]);
        throw new TypeError("network");
      });
      fireEvent.click(button("Disconnect GitHub"));
      fireEvent.click(button("Yes, disconnect"));
      await waitFor(() => expect(status()).toBe("GitHub disconnected"));
      expect(inPanel().queryByRole("alert")).toBeNull();
    });
  });

  describe("a disconnect that outlives the panel", () => {
    /** Confirm the disconnect, and close the panel before the server has answered. */
    async function leave(outcome: "works" | "fails", over: Record<string, unknown> = {}) {
      const del = held<void>();
      const m = await mount({ mcpDisconnect: del.fn, ...over });
      await open();
      fireEvent.click(button("Disconnect GitHub"));
      fireEvent.click(button("Yes, disconnect"));
      fireEvent.keyDown(document, { key: "Escape" });
      expect(screen.queryByRole("dialog")).toBeNull();
      const answer = () =>
        act(async () => {
          if (outcome === "works") {
            m.rows([row("gh", "not_connected", "GitHub"), ...ROWS.slice(1)]);
            del.calls[0].resolve();
          } else del.calls[0].reject(new ApiError(500, "http_error"));
        });
      return { ...m, del, answer };
    }

    it("that fails says so on the page", async () => {
      const { answer } = await leave("fails");
      await answer();
      expect(await screen.findByText(/Couldn’t disconnect GitHub/)).toBeTruthy();
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("that works says so on the page", async () => {
      const { answer } = await leave("works");
      await answer();
      expect(await screen.findByText("GitHub disconnected")).toBeTruthy();
    });

    it("never claims to know what nobody could tell", async () => {
      const { api, answer } = await leave("fails");
      api.mcpConnections.mockImplementation(async () => Promise.reject(new TypeError("network")));
      await answer();
      expect(await screen.findByText(/can’t tell whether GitHub was disconnected/)).toBeTruthy();
    });

    it.each(["works", "fails"] as const)("shows in a panel opened again, and then how it ended: it %s", async (outcome) => {
      const { api, answer, store } = await leave(outcome);
      await open();
      expect(item("GitHub").textContent).toMatch(/Disconnecting…/);
      expect(status()).toBe("Disconnecting GitHub…");
      expect(button("Connect Wiki").disabled).toBe(true);
      expect(button("Disconnecting GitHub…").disabled).toBe(true);
      await answer();
      if (outcome === "works") {
        await waitFor(() => expect(status()).toBe("GitHub disconnected"));
        expect(button("Connect GitHub").disabled).toBe(false);
      } else {
        expect((await within(item("GitHub")).findByRole("alert")).textContent).toMatch(/Couldn’t disconnect/);
        expect(button("Disconnect GitHub").disabled).toBe(false);
      }
      expect(store.getState().notice).toBeNull();
      expect(api.mcpDisconnect).toHaveBeenCalledOnce();
    });

    it("ends well in a panel whose list was still loading", async () => {
      const { api, answer } = await leave("works");
      const list = held<McpConnection[]>();
      api.mcpConnections.mockImplementation(list.fn);
      fireEvent.click(opener());
      await answer();
      await act(async () => list.calls.forEach((c, i) => c.resolve(i === list.calls.length - 1 ? [row("gh", "not_connected", "GitHub")] : ROWS)));
      expect(button("Connect GitHub")).toBeTruthy();
      expect(status()).toBe("GitHub disconnected");
    });

    it("that fails is not undone by an older list", async () => {
      const { api, answer } = await leave("fails");
      const list = held<McpConnection[]>();
      api.mcpConnections.mockImplementation(list.fn);
      fireEvent.click(opener());
      const older = list.calls.length;
      await answer(); // and the store reads the list again
      await act(async () => list.calls.slice(older).forEach((c) => c.resolve([row("gh", "needs_reconnect", "GitHub")])));
      await act(async () => list.calls.slice(0, older).forEach((c) => c.resolve(ROWS)));
      expect(button("Reconnect GitHub")).toBeTruthy();
      expect(within(item("GitHub")).getByRole("alert").textContent).toMatch(/Couldn’t disconnect/);
    });

    it("is forgotten on sign-out", async () => {
      const { answer, store } = await leave("fails", {});
      await act(() => store.getState().logout());
      await answer();
      expect(store.getState().notice).toBeNull();
    });
  });

  describe("a disconnect and who is signed in", () => {
    const user = (id: string) => ({ user: { id }, csrf: "" });
    /** Ann confirms the disconnect; `end` settles it. The session can end meanwhile. */
    async function ann() {
      const del = held<void>();
      const m = await mount(
        { mcpDisconnect: del.fn, me: vi.fn(async () => user("ann")), login: vi.fn(async (name: string) => user(name)) },
        { config: { auth: "password" } },
      );
      await open();
      fireEvent.click(button("Disconnect GitHub"));
      fireEvent.click(button("Yes, disconnect"));
      const signIn = (name: string) => act(() => m.store.getState().login(name, "x"));
      const end = (e?: unknown) => act(async () => (e ? del.calls[0].reject(e) : del.calls[0].resolve()));
      return { ...m, del, signIn, end, expire: () => act(() => m.store.setState({ user: null })) };
    }
    const nothingShown = () => {
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(document.body.textContent).not.toMatch(/disconnect/i);
    };

    it("refused with the session over: nobody else is told", async () => {
      const { signIn, end } = await ann();
      await end(new ApiError(401, "unauthorized"));
      await signIn("bob");
      nothingShown();
      await signIn("ann");
      nothingShown();
    });

    it("refused with the session over: the same user is told", async () => {
      const { signIn, end } = await ann();
      await end(new ApiError(401, "unauthorized"));
      await signIn("ann");
      expect((await within(item("GitHub")).findByRole("alert")).textContent).toMatch(/Couldn’t disconnect GitHub/);
    });

    it("that works after the session is over: nobody else is told", async () => {
      const { signIn, end, expire } = await ann();
      await expire();
      await end();
      await signIn("bob");
      nothingShown();
    });

    it("that works after the session is over: the same user is told", async () => {
      const { signIn, end, expire } = await ann();
      await expire();
      await end();
      await signIn("ann");
      expect(screen.getByText("GitHub disconnected")).toBeTruthy();
    });

    it("that ends with somebody else signed in: they are not told, and not held up", async () => {
      const { api, signIn, end, expire } = await ann();
      await expire();
      await signIn("bob");
      await open();
      expect(status()).toBe("");
      expect(button("Disconnect GitHub").disabled).toBe(false);
      const own = held<void>();
      api.mcpDisconnect.mockImplementation(own.fn);
      fireEvent.click(button("Disconnect CRM"));
      fireEvent.click(button("Yes, disconnect"));
      await end();
      expect(status()).toBe("Disconnecting CRM…"); // their own goes on
      await act(async () => own.calls[0].resolve());
      expect(status()).toBe("CRM disconnected");
      expect(document.body.textContent).not.toContain("GitHub disconnected");
    });

    it("that ends after somebody else signed in, who does nothing: they are not told", async () => {
      const { store, signIn, end, expire } = await ann();
      await expire();
      await signIn("bob");
      await end();
      nothingShown();
      expect(store.getState()).toMatchObject({ notice: null, noticeFor: null, connectionsResult: null });
    });

    it("told in the panel: gone for somebody who takes the session over", async () => {
      const { api, store, end } = await ann();
      await end(new ApiError(500, "http_error"));
      await within(item("GitHub")).findByRole("alert");
      api.me.mockImplementation(async () => user("bob"));
      await act(() => store.getState().init()); // no login screen in between
      expect(document.body.textContent).not.toMatch(/Couldn’t disconnect/);
      await open();
      expect(inPanel().queryByRole("alert")).toBeNull();
      expect(status()).toBe("");
    });

    it("told on the page: the next user does not see it", async () => {
      const { signIn, end, expire } = await ann();
      fireEvent.keyDown(document, { key: "Escape" });
      await end();
      expect(screen.getByText("GitHub disconnected")).toBeTruthy();
      await expire();
      await signIn("bob");
      nothingShown();
    });
  });

  it("a restored draft survives a plugin that wraps the composer late", async () => {
    const composer = () => screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
    const first = await mount({ mcpConnect: vi.fn(async () => ({ authorize_url: "https://auth.example.com/a" })) }, { address: "/#t=t1" });
    await waitFor(() => expect(first.store.getState().busy).toBe(false));
    fireEvent.change(composer(), { target: { value: "not sent yet" } });
    await open();
    const assign = watchLocation();
    fireEvent.click(button("Connect Wiki"));
    await waitFor(() => expect(assign).toHaveBeenCalled());
    vi.unstubAllGlobals();
    cleanup();

    const registry = createPluginRegistry();
    const { store } = await mount({}, { address: "/#t=t1&mcp=connected:gh", registry });
    await waitFor(() => expect(composer().value).toBe("not sent yet"));
    const old = composer();
    act(() =>
      createLq(store, registry).registerPart("composer", ({ Default, ...p }: { Default: ComponentType }) => <div data-testid="wrap"><Default {...p} /></div>, { mode: "wrap" }),
    );
    expect(within(screen.getByTestId("wrap")).getByRole("textbox")).toBe(composer());
    expect(composer()).not.toBe(old);
    expect(composer().value).toBe("not sent yet");
  });

  it("the warning of an old list goes with the list that a disconnect brings", async () => {
    const { api, rows } = await mount({ mcpDisconnect: vi.fn(async () => Promise.reject(new ApiError(500, "http_error"))) });
    await open();
    api.mcpConnections.mockImplementationOnce(async () => Promise.reject(new TypeError("network")));
    act(() => void window.dispatchEvent(new Event("focus")));
    await inPanel().findByText(/may be out of date/);
    rows([row("gh", "not_connected", "GitHub"), ...ROWS.slice(1)]);
    fireEvent.click(button("Disconnect GitHub"));
    fireEvent.click(button("Yes, disconnect"));
    await waitFor(() => expect(status()).toBe("GitHub disconnected"));
    expect(inPanel().queryByText(/may be out of date/)).toBeNull();
  });

  it("a connection that needs reconnecting can be disconnected too", async () => {
    const { api } = await mount();
    await open();
    fireEvent.click(button("Disconnect CRM"));
    const confirm = inPanel().getByRole("group", { name: "Disconnect CRM?" });
    fireEvent.click(within(confirm).getAllByRole("button")[0]);
    expect(document.activeElement).toBe(button("Disconnect CRM"));
    fireEvent.click(button("Disconnect CRM"));
    fireEvent.click(button("Yes, disconnect"));
    await waitFor(() => expect(status()).toBe("CRM disconnected"));
    expect(api.mcpDisconnect).toHaveBeenCalledExactlyOnceWith("crm");
  });

  it("an error goes when the status it was about changes, and when something else is started", async () => {
    const { rows, api } = await mount({ mcpConnect: vi.fn(async () => Promise.reject(new ApiError(502, "mcp_unavailable"))) });
    await open();
    fireEvent.click(button("Connect Wiki"));
    await within(item("Wiki")).findByRole("alert");
    rows([...ROWS.slice(0, 2), row("wiki", "connected", "Wiki")]);
    act(() => void window.dispatchEvent(new Event("focus")));
    await waitFor(() => expect(button("Disconnect Wiki")).toBeTruthy());
    expect(inPanel().queryByRole("alert")).toBeNull();

    fireEvent.click(button("Reconnect CRM"));
    await within(item("CRM")).findByRole("alert");
    api.mcpConnect.mockImplementation(() => new Promise(() => {}));
    fireEvent.click(button("Reconnect CRM"));
    expect(inPanel().queryByRole("alert")).toBeNull();
    expect(status()).toBe("Connecting CRM…");
  });

  it("the confirm goes when the status changes under it", async () => {
    const { rows } = await mount();
    await open();
    fireEvent.click(button("Disconnect GitHub"));
    rows([row("gh", "needs_reconnect", "GitHub"), ...ROWS.slice(1)]);
    act(() => void window.dispatchEvent(new Event("focus")));
    await waitFor(() => expect(button("Reconnect GitHub")).toBeTruthy());
    expect(inPanel().queryByRole("button", { name: "Yes, disconnect" })).toBeNull();
    expect(document.activeElement).toBe(item("GitHub"));
  });

  it("a refresh that works takes the failure of the one before away", async () => {
    const { api } = await mount();
    await open();
    api.mcpConnections.mockImplementationOnce(async () => Promise.reject(new TypeError("network")));
    act(() => void window.dispatchEvent(new Event("focus")));
    await inPanel().findByRole("alert");
    act(() => void window.dispatchEvent(new Event("focus")));
    await waitFor(() => expect(inPanel().queryByRole("alert")).toBeNull());
    expect(inPanel().queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("Tab stays inside while an action goes on", async () => {
    await mount({ mcpDisconnect: vi.fn(() => new Promise(() => {})) });
    await open();
    fireEvent.click(button("Disconnect GitHub"));
    fireEvent.click(button("Yes, disconnect"));
    for (const shiftKey of [false, true]) {
      item("GitHub").focus();
      expect(fireEvent.keyDown(item("GitHub"), { key: "Tab", shiftKey })).toBe(false);
      expect(document.activeElement).toBe(button("Close"));
    }
  });

  it("Tab from a row goes to the button next to it", async () => {
    await mount();
    await open();
    for (const [shiftKey, name] of [[false, "Reconnect CRM"], [true, "Disconnect GitHub"]] as const) {
      item("CRM").focus();
      fireEvent.keyDown(item("CRM"), { key: "Tab", shiftKey });
      expect(document.activeElement).toBe(button(name));
    }
  });

  it("can be used again when the browser never left, as after an empty answer", async () => {
    await mount({ mcpConnect: vi.fn(async () => ({ authorize_url: "https://auth.example.com/a" })) });
    await open();
    const assign = watchLocation();
    vi.useFakeTimers();
    fireEvent.click(button("Connect Wiki"));
    await act(() => vi.advanceTimersByTimeAsync(1000));
    expect(assign).toHaveBeenCalledOnce();
    expect(button("Connecting Wiki…").disabled).toBe(true);
    await act(() => vi.advanceTimersByTimeAsync(15_000));
    expect(within(item("Wiki")).getByRole("alert").textContent).toMatch(/didn’t open/);
    expect(button("Connect Wiki").disabled).toBe(false);
  });

  it("asks before leaving drops attached files", async () => {
    const mcpConnect = vi.fn(async () => ({ authorize_url: "https://auth.example.com/a" }));
    await mount({ mcpConnect }, { config: { attachments: true } });
    fireEvent.change(document.querySelector("input[type=file]")!, { target: { files: [new File(["x"], "a.txt", { type: "text/plain" })] } });
    await open();
    const assign = watchLocation();
    fireEvent.click(button("Connect Wiki"));
    const ask = await inPanel().findByRole("group", { name: "Leave to connect Wiki?" });
    expect(ask.textContent).toMatch(/file you attached can’t be kept/);
    expect(document.activeElement).toBe(button("Stay here"));
    expect(mcpConnect).not.toHaveBeenCalled();
    fireEvent.click(button("Stay here"));
    expect(document.activeElement).toBe(button("Connect Wiki"));
    fireEvent.click(button("Connect Wiki"));
    fireEvent.click(await inPanel().findByRole("button", { name: "Leave and connect" }));
    await waitFor(() => expect(assign).toHaveBeenCalledOnce());
  });

  it("reloads when the window gets the focus back, says what changed, and keeps the focus in the row", async () => {
    const { api, rows } = await mount();
    await open();
    button("Disconnect GitHub").focus();
    rows([row("gh", "not_connected", "GitHub"), ...ROWS.slice(1)]);
    act(() => void window.dispatchEvent(new Event("focus")));
    await waitFor(() => expect(button("Connect GitHub")).toBeTruthy());
    expect(status()).toBe("GitHub: Not connected");
    expect(document.activeElement).toBe(item("GitHub"));
    // A refresh that fails keeps what is known.
    api.mcpConnections.mockImplementation(async () => Promise.reject(new TypeError("network")));
    act(() => void window.dispatchEvent(new Event("focus")));
    expect((await inPanel().findByRole("alert")).textContent).toMatch(/Couldn’t refresh/);
    expect(inPanel().getAllByRole("listitem")).toHaveLength(3);
    // Closed, it asks no more.
    fireEvent.click(button("Close"));
    const { length } = api.mcpConnections.mock.calls;
    act(() => void window.dispatchEvent(new Event("focus")));
    expect(api.mcpConnections.mock.calls).toHaveLength(length);
  });

  it("focus and escape behave like appearance panel", async () => {
    await mount();
    await open();
    expect(panel().getAttribute("aria-modal")).toBe("true");
    expect(document.querySelector(".lq-layout")!.hasAttribute("inert")).toBe(true);
    expect(document.activeElement).toBe(button("Close"));
    const all = [...panel().querySelectorAll<HTMLElement>("button")];
    const [first, last] = [all[0], all[all.length - 1]];
    last.focus();
    fireEvent.keyDown(last, { key: "Tab" });
    expect(document.activeElement).toBe(first);
    fireEvent.keyDown(first, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(last);
    // Escape backs out of the confirm first, then closes.
    fireEvent.click(button("Disconnect GitHub"));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(inPanel().queryByRole("group", { name: "Disconnect GitHub?" })).toBeNull();
    expect(document.activeElement).toBe(button("Disconnect GitHub"));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(opener());
    // The scrim closes too.
    await open();
    fireEvent.click(document.querySelector(".lq-ap-scrim")!);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("the shortcut to reset the appearance still works while it is open", async () => {
    await mount();
    await open();
    fireEvent.keyDown(window, { code: "Period", key: ">", ctrlKey: true, shiftKey: true });
    expect(screen.getAllByRole("dialog").map((d) => d.getAttribute("data-lq-part"))).toEqual(["appearance-panel"]);
  });

  it("a result that comes while Appearance is open takes its place", async () => {
    const { store } = await mount();
    fireEvent.click(screen.getByRole("button", { name: "Appearance" }));
    act(() => store.setState({ connectionsResult: { user: "u", server: "gh", ok: true, text: "GitHub connected" } }));
    await waitFor(() => expect(screen.getAllByRole("dialog").map((d) => d.getAttribute("data-lq-part"))).toEqual(["connections-panel"]));
    await waitFor(() => expect(status()).toBe("GitHub connected"));
  });

  it("header action present in plugin header actions", async () => {
    const registry = createPluginRegistry();
    const store = createAppStore(fakeApi());
    let list: readonly { id: string; label: string; expanded?: boolean; onClick(): void }[] = [];
    customElements.define(
      "cn-header",
      class extends HTMLElement {
        set actions(v: typeof list) {
          list = v;
        }
      },
    );
    const lq = createLq(store, registry);
    lq.registerPart("header", (p: { actions: ReactNode }) => <div data-testid="mine">{p.actions}</div>);
    await mount({}, { registry });
    fireEvent.click(within(screen.getByTestId("mine")).getByRole("button", { name: "Connections" }));
    fireEvent.click(button("Close"));
    // The same as data, for a custom element header.
    act(() => lq.registerPart("header", "cn-header"));
    expect(list.map((a) => a.id)).toEqual(["toggle-nav", "connections", "appearance"]);
    const action = () => list.find((a) => a.id === "connections")!;
    expect(action()).toMatchObject({ label: "Connections", expanded: false });
    act(() => action().onClick());
    expect(panel()).toBeTruthy();
    expect(action().expanded).toBe(true);
  });

  it("goes when the user is signed out", async () => {
    await mount({ mcpDisconnect: vi.fn(async () => Promise.reject(new ApiError(401, "unauthorized"))) }, { config: { auth: "password" } });
    await open();
    fireEvent.click(button("Disconnect GitHub"));
    fireEvent.click(button("Yes, disconnect"));
    expect(await screen.findByRole("heading", { name: /sign in/i })).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  describe("back from a sign-in", () => {
    it("that started in the panel: opens it and says how it went there, not in a toast", async () => {
      const { store } = await mount({}, { address: "/?x=1#t=t1&panel=connections&mcp=connected:gh" });
      await waitFor(() => expect(status()).toBe("GitHub connected"));
      expect(item("GitHub").textContent).toContain("Connected");
      expect(store.getState().notice).toBeNull();
      expect(location.search + location.hash).toBe("?x=1#t=t1");
      fireEvent.keyDown(document, { key: "Escape" });
      expect(document.activeElement).toBe(opener());
      // Said once.
      await open();
      expect(status()).toBe("");
    });

    it("that failed: says so in the panel", async () => {
      await mount({}, { address: "/#panel=connections&mcp=failed:wiki" });
      expect((await screen.findByRole("alert")).textContent).toMatch(/Couldn’t connect Wiki/);
      expect(panel().contains(screen.getByRole("alert"))).toBe(true);
      expect(location.hash).toBe("");
    });

    it("never claims a connection the server doesn't have", async () => {
      await mount({}, { address: "/#panel=connections&mcp=connected:wiki" });
      expect((await screen.findByRole("alert")).textContent).toMatch(/Couldn’t connect Wiki/);
      expect(status()).not.toMatch(/connected/i);
      await waitFor(() => expect(status()).toBe("")); // the panel's own list can still be loading
      expect(screen.getByRole("alert").textContent).toMatch(/Couldn’t connect Wiki/);
    });

    it("that started on a card: says it in a toast, as before", async () => {
      const { store } = await mount({}, { address: "/#mcp=connected:gh" });
      await waitFor(() => expect(store.getState().notice).toBe("GitHub connected"));
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("a link alone doesn't open the panel", async () => {
      const { api } = await mount({}, { address: "/#panel=connections" });
      await act(async () => {});
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(api.mcpConnections).not.toHaveBeenCalled();
    });
  });
});
