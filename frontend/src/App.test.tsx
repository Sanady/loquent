import { act, fireEvent, render, screen } from "@testing-library/react";
import { Profiler, useState, type ComponentType } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { loadThemeFonts } from "./fonts";
import { ApiError } from "./api/client";
import { bootPrefs, forgetPrefs, getPrefs, PREFS_KEY, setPrefs, USER_CSS_ID, watchPrefs } from "./state/appearance";
import { createLq, createPluginRegistry } from "./plugins/api";
import { createAppStore } from "./state/store";
import { botMsg, defaultConfig, fakeApi, owned, readyStore, userMsg, view } from "./test/helpers";

vi.mock("./fonts", () => ({ loadThemeFonts: vi.fn(async () => {}) }));

const OPEN = { allow_user_prefs: true, allow_user_css: true, lock_tokens: [] };

const threads = [
  { id: "t1", title: "First chat", updated_at: new Date().toISOString() },
  { id: "t2", title: "Second chat", updated_at: new Date().toISOString() },
];

async function renderApp(config = defaultConfig(), over = {}) {
  const api = fakeApi(config, { threads: vi.fn(async () => threads), ...over });
  const store = createAppStore(api, { pageQuery: () => ({}) });
  const utils = render(<App store={store} api={api} />);
  await screen.findByRole("form", { name: /message/i });
  return { ...utils, store, api };
}

/** Pick a theme card in the Appearance panel (a live preview; nothing is saved). */
async function pickTheme(name: string) {
  if (!screen.queryByRole("dialog")) fireEvent.click(screen.getByRole("button", { name: "Appearance" }));
  fireEvent.click(await screen.findByRole("radio", { name }));
}

describe("App", () => {
  it('no "Loquent" text rendered with default config', async () => {
    const { container } = await renderApp();
    await screen.findByText("First chat");
    expect(container.textContent ?? "").not.toMatch(/loquent/i);
    expect(container.innerHTML).not.toMatch(/loquent/i);
    expect(document.title).not.toMatch(/loquent/i);
    // With no thread open, the header shows the configured name.
    expect(screen.getByRole("banner").textContent).toContain("Chat");
  });

  it("the sidebar shows the configured logo and app name; the header the open thread's title", async () => {
    const { api } = await renderApp(defaultConfig({ app_name: "Acme Assistant", logo_url: "branding/logo" }));
    const nav = screen.getByRole("navigation", { name: /chats/i });
    const brand = nav.querySelector('[data-lq-part~="sidebar-header"]')!;
    expect(brand.textContent).toContain("Acme Assistant");
    expect(brand.querySelector("img")?.getAttribute("src")).toBe("branding/logo");
    expect(document.title).toBe("Acme Assistant");

    // No thread open: the header title falls back to the app name.
    const title = () => screen.getByRole("banner").querySelector('[data-lq-part~="header-title"]')!.textContent;
    expect(title()).toBe("Acme Assistant");
    fireEvent.click(await screen.findByRole("button", { name: "Second chat" }));
    await vi.waitFor(() => expect(title()).toBe("Second chat"));
    // Let the thread load settle inside the test, so nothing resolves after it ends.
    await vi.waitFor(() => expect(api.thread).toHaveBeenCalledWith("t2"));
    await act(async () => {
      await api.thread.mock.results[0].value;
    });
    expect(title()).toBe("Second chat");
  });

  it("the header title follows a rename of the open thread and falls back to the app name on delete", async () => {
    let list = [...threads];
    const { api } = await renderApp(defaultConfig({ app_name: "Acme Assistant" }), {
      threads: vi.fn(async () => list),
      renameThread: vi.fn(async (id: string, title: string) => {
        list = list.map((t) => (t.id === id ? { ...t, title } : t));
        return {};
      }),
      deleteThread: vi.fn(async (id: string) => {
        list = list.filter((t) => t.id !== id);
      }),
    });
    const title = () => screen.getByRole("banner").querySelector('[data-lq-part~="header-title"]')!.textContent;
    fireEvent.click(await screen.findByRole("button", { name: "Second chat" }));
    await vi.waitFor(() => expect(title()).toBe("Second chat"));
    await act(async () => {
      await api.thread.mock.results[0].value;
    });

    fireEvent.click(screen.getByRole("button", { name: "Rename Second chat" }));
    const input = screen.getByRole("textbox", { name: "Chat title" });
    fireEvent.change(input, { target: { value: "Billing question" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await vi.waitFor(() => expect(title()).toBe("Billing question"));

    fireEvent.click(screen.getByRole("button", { name: "Delete Billing question" }));
    fireEvent.click(screen.getByRole("button", { name: /confirm delete/i }));
    await vi.waitFor(() => expect(api.deleteThread).toHaveBeenCalledWith("t2"));
    await vi.waitFor(() => expect(title()).toBe("Acme Assistant"));
  });

  it("with the chat list hidden, the header shows the logo", async () => {
    await renderApp(defaultConfig({ app_name: "Acme Assistant", logo_url: "branding/logo", hide: ["thread_list"] }));
    const banner = screen.getByRole("banner");
    expect(banner.querySelector("img")?.getAttribute("src")).toBe("branding/logo");
    expect(banner.querySelector('[data-lq-part~="header-title"]')!.textContent).toBe("Acme Assistant");
  });

  it("thread list hidden by config", async () => {
    await renderApp(defaultConfig({ hide: ["thread_list"] }));
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.queryByText("First chat")).toBeNull();
    expect(screen.queryByRole("button", { name: /show chats|hide chats/i })).toBeNull();
  });

  it("thread list shown by default", async () => {
    await renderApp();
    expect(screen.getByRole("navigation", { name: /chats/i })).toBeTruthy();
    expect(await screen.findByText("Second chat")).toBeTruthy();
  });

  it("stop button only while running; regenerate only when idle", async () => {
    const { store } = await renderApp();
    const items = [userMsg("u1", "hi"), botMsg("a1", "hello", true)];

    act(() => store.setState({ view: view(items, "running") }));
    expect(screen.getByRole("button", { name: /stop/i })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /regenerate/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /^send/i })).toBeNull();

    act(() => store.setState({ view: view([items[0], botMsg("a1", "hello")], "idle") }));
    expect(screen.queryByRole("button", { name: /stop/i })).toBeNull();
    expect(screen.getByRole("button", { name: /regenerate/i })).toBeTruthy();

    act(() => store.setState({ starting: true }));
    expect(screen.queryByRole("button", { name: /regenerate/i })).toBeNull();
    expect(screen.getByRole("button", { name: /stop/i })).toBeTruthy();
  });

  it("stop calls store.stop", async () => {
    const { store } = await renderApp();
    const stop = vi.fn(async () => {});
    act(() => store.setState({ view: view([userMsg("u1", "hi")], "running"), stop }));
    fireEvent.click(screen.getByRole("button", { name: /stop/i }));
    expect(stop).toHaveBeenCalled();
  });

  it("shows the login screen with the auth error when auth is password and there is no user", async () => {
    const store = readyStore({ config: defaultConfig({ auth: "password" }), user: null, authError: "Invalid username or password." });
    const login = vi.fn(async () => {});
    store.setState({ login, init: vi.fn(async () => {}) });
    render(<App store={store} />);
    expect(screen.getByRole("alert").textContent).toContain("Invalid username or password.");
    fireEvent.change(screen.getByLabelText(/username/i), { target: { value: "ann" } });
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "pw" } });
    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
    expect(login).toHaveBeenCalledWith("ann", "pw");
    expect(screen.queryByRole("form", { name: /message/i })).toBeNull();
  });

  it("delete asks for inline confirmation before calling deleteThread", async () => {
    const confirmSpy = vi.spyOn(window, "confirm");
    const { store } = await renderApp();
    await screen.findByText("First chat");
    const deleteThread = vi.fn(async () => {});
    act(() => store.setState({ deleteThread }));

    fireEvent.click(screen.getByRole("button", { name: "Delete First chat" }));
    expect(deleteThread).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /cancel/i }));
    expect(deleteThread).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Delete First chat" }));
    fireEvent.click(screen.getByRole("button", { name: /confirm delete/i }));
    expect(deleteThread).toHaveBeenCalledWith("t1");
    expect(confirmSpy).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it("shows a 409 error item from a refused delete inline", async () => {
    const { store } = await renderApp();
    act(() =>
      store.setState({
        view: view([userMsg("u1", "hi"), { kind: "error", message: "A reply is already in progress.", code: "run_in_progress" }]),
      }),
    );
    expect(screen.getByText("A reply is already in progress.")).toBeTruthy();
  });

  it("opening a thread calls openThread", async () => {
    const { store } = await renderApp();
    const openThread = vi.fn(async () => {});
    act(() => store.setState({ openThread }));
    fireEvent.click(await screen.findByRole("button", { name: "Second chat" }));
    expect(openThread).toHaveBeenCalledWith("t2");
  });

  it("picking a theme in the Appearance panel switches theme and fonts, with no color mode", async () => {
    vi.mocked(loadThemeFonts).mockClear();
    const { container } = await renderApp(defaultConfig({ default_theme: "graphite", themes: ["graphite", "midnight", "editorial"] }));
    const html = document.documentElement;
    expect(container.querySelector(".lq-root")!.hasAttribute("data-mode")).toBe(false);
    expect(html.getAttribute("data-lq-theme")).toBe("graphite");
    expect(html.getAttribute("data-lq-scheme")).toBe("light");
    expect(loadThemeFonts).toHaveBeenLastCalledWith("graphite");

    await pickTheme("Midnight");
    expect(html.getAttribute("data-lq-theme")).toBe("midnight");
    expect(html.getAttribute("data-lq-scheme")).toBe("dark");
    expect(loadThemeFonts).toHaveBeenLastCalledWith("midnight");

    await pickTheme("Editorial");
    expect(html.getAttribute("data-lq-theme")).toBe("editorial");
    await pickTheme("Graphite");
    expect(html.getAttribute("data-lq-theme")).toBe("graphite");
    expect(localStorage.getItem("lq-color-mode")).toBeNull();
  });

  it("the effective theme follows the system scheme and loads its fonts", async () => {
    vi.mocked(loadThemeFonts).mockClear();
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("dark"), addEventListener() {}, removeEventListener() {} }) as unknown as MediaQueryList);
    try {
      await renderApp(defaultConfig());
      expect(document.documentElement.getAttribute("data-lq-theme")).toBe("midnight");
      expect(loadThemeFonts).toHaveBeenCalledWith("midnight");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  describe("stored prefs", () => {
    afterEach(() => forgetPrefs());

    it("apply with the config, and the panel previews another theme without saving", async () => {
      setPrefs({ theme: "editorial", text: "l", css: "a { color: red }" }, "u");
      const { api } = await renderApp(defaultConfig({ default_theme: "graphite", themes: ["graphite", "midnight", "editorial"] }));
      const html = document.documentElement;
      expect(html.getAttribute("data-lq-theme")).toBe("editorial");
      expect(html.getAttribute("data-lq-text")).toBe("l");
      expect(document.getElementById(USER_CSS_ID)?.textContent).toBe("a { color: red }");
      await pickTheme("Graphite");
      expect(html.getAttribute("data-lq-theme")).toBe("graphite");
      expect(html.getAttribute("data-lq-text")).toBe("l"); // other prefs stay
      expect(api.putPrefs).not.toHaveBeenCalled();
    });

    it("settings that disallow a pref win over it", async () => {
      setPrefs({ theme: "editorial", css: "a{}" }, "u");
      await renderApp(defaultConfig({ default_theme: "graphite", themes: ["graphite"], allow_user_css: false }));
      expect(document.documentElement.getAttribute("data-lq-theme")).toBe("graphite");
      expect(document.getElementById(USER_CSS_ID)).toBeNull();
    });

    it("a ?theme= preview beats the pref and nothing is saved", async () => {
      setPrefs({ theme: "editorial" }, "u");
      window.history.replaceState(null, "", "/?theme=midnight");
      try {
        const { api } = await renderApp();
        expect(document.documentElement.getAttribute("data-lq-theme")).toBe("midnight");
        expect(api.putPrefs).not.toHaveBeenCalled();
        expect(localStorage.length).toBe(0);
      } finally {
        window.history.replaceState(null, "", "/");
      }
    });

    it("signing out drops the prefs and the cache", async () => {
      localStorage.setItem(PREFS_KEY, JSON.stringify({ userId: "u", prefs: { css: "a{}" }, gates: OPEN }));
      setPrefs({ css: "a{}" }, "u");
      await renderApp(defaultConfig({ auth: "password" }));
      expect(document.getElementById(USER_CSS_ID)).not.toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
      await vi.waitFor(() => expect(document.getElementById(USER_CSS_ID)).toBeNull());
      expect(localStorage.getItem(PREFS_KEY)).toBeNull();
    });

    // Ruling Q25: one browser, two people.
    const A_PREFS = { theme: "editorial", text: "l", accent: "#facc15", css: "a { color: red }" };
    const userSheets = () => [document.getElementById(USER_CSS_ID), document.getElementById("lq-prefs")];
    const passwordApi = (over = {}) =>
      fakeApi(defaultConfig({ auth: "password", default_theme: "graphite" }), {
        threads: vi.fn(async () => threads),
        me: vi.fn(async () => Promise.reject(new ApiError(401, "unauthorized"))),
        ...over,
      });

    it("an expired session goes to login with A's cache present, and nothing of A's is applied", async () => {
      localStorage.setItem(PREFS_KEY, JSON.stringify({ userId: "A", prefs: A_PREFS, gates: OPEN }));
      bootPrefs(); // first paint, before the config and user are known
      expect(document.getElementById(USER_CSS_ID)).not.toBeNull();
      const api = passwordApi();
      const stop = watchPrefs(api);
      try {
        render(<App store={createAppStore(api, { pageQuery: () => ({}) })} />);
        await screen.findByRole("button", { name: /sign in/i });
        expect(userSheets()).toEqual([null, null]);
        expect(document.documentElement.getAttribute("data-lq-theme")).toBe("graphite");
        expect(document.documentElement.getAttribute("data-lq-text")).toBe("m");
        // Nobody is signed in: A's cache is forgotten, and nothing was fetched for anyone.
        await vi.waitFor(() => expect(localStorage.getItem(PREFS_KEY)).toBeNull());
        expect(getPrefs()).toBeNull();
        expect(api.getPrefs).not.toHaveBeenCalled();
      } finally {
        stop();
      }
    });

    it("A's cache, then B signs in: A's prefs are never applied for B", async () => {
      localStorage.setItem(PREFS_KEY, JSON.stringify({ userId: "A", prefs: A_PREFS, gates: OPEN }));
      bootPrefs();
      let answer!: (p: object) => void;
      let fail!: (e: Error) => void;
      const api = passwordApi({
        login: vi.fn(async () => ({ user: { id: "B" }, csrf: "c" })),
        getPrefs: vi.fn(() => new Promise((res, rej) => ((answer = res), (fail = rej)))),
      });
      const stop = watchPrefs(api);
      const seen: (string | null)[] = [];
      const watch = new MutationObserver(() => seen.push(document.getElementById(USER_CSS_ID)?.textContent ?? null));
      try {
        render(<App store={createAppStore(api, { pageQuery: () => ({}) })} />);
        await screen.findByRole("button", { name: /sign in/i });
        watch.observe(document, { subtree: true, childList: true, characterData: true });
        fireEvent.change(screen.getByLabelText(/username/i), { target: { value: "bea" } });
        fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "pw" } });
        fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
        await screen.findByRole("form", { name: /message/i });
        // B is signed in and B's GET is still in flight: nothing of A's shows.
        await vi.waitFor(() => expect(api.getPrefs).toHaveBeenCalled());
        expect(userSheets()).toEqual([null, null]);
        expect(document.documentElement.getAttribute("data-lq-text")).toBe("m");
        expect(localStorage.getItem(PREFS_KEY)).toBeNull();
        // B's GET fails: still nothing of A's.
        fail(new Error("offline"));
        await act(async () => {});
        expect(userSheets()).toEqual([null, null]);
        expect(getPrefs()).toBeNull();
        // The next fetch (the tab is shown again) brings B's own prefs.
        api.getPrefs.mockResolvedValueOnce(owned({ css: "b { color: blue }" }, "B"));
        await act(async () => void window.dispatchEvent(new Event("focus")));
        await vi.waitFor(() => expect(document.getElementById(USER_CSS_ID)?.textContent).toBe("b { color: blue }"));
        expect(JSON.parse(localStorage.getItem(PREFS_KEY)!).userId).toBe("B");
        expect(seen).not.toContain("a { color: red }");
        void answer;
      } finally {
        watch.disconnect();
        stop();
      }
    });

    it("prefs answered for another user make the app re-check who is signed in", async () => {
      const me = vi.fn(async () => ({ user: { id: "u" }, csrf: "" }));
      const api = fakeApi(defaultConfig(), {
        threads: vi.fn(async () => threads),
        me,
        getPrefs: vi.fn(async () => owned({ css: "x { color: red }" }, "other")),
      });
      const stop = watchPrefs(api);
      try {
        render(<App store={createAppStore(api, { pageQuery: () => ({}) })} />);
        await screen.findByRole("form", { name: /message/i });
        await vi.waitFor(() => expect(api.getPrefs).toHaveBeenCalled());
        await vi.waitFor(() => expect(me).toHaveBeenCalledTimes(2));
        expect(document.getElementById(USER_CSS_ID)).toBeNull();
        expect(localStorage.getItem(PREFS_KEY)).toBeNull();
      } finally {
        stop();
      }
    });

    it("no-auth: the cache of the same local user stays; another user's is dropped", async () => {
      localStorage.setItem(PREFS_KEY, JSON.stringify({ userId: "someone-else", prefs: A_PREFS, gates: OPEN }));
      bootPrefs();
      const api = fakeApi(defaultConfig(), { threads: vi.fn(async () => threads), getPrefs: vi.fn(async () => owned({ text: "s" })) });
      const stop = watchPrefs(api);
      try {
        render(<App store={createAppStore(api, { pageQuery: () => ({}) })} />);
        await screen.findByRole("form", { name: /message/i });
        await vi.waitFor(() => expect(document.documentElement.getAttribute("data-lq-text")).toBe("s"));
        expect(document.getElementById(USER_CSS_ID)).toBeNull();
        expect(JSON.parse(localStorage.getItem(PREFS_KEY)!)).toMatchObject({ userId: "u", prefs: { text: "s" } });
      } finally {
        stop();
      }
    });
  });

  it("?theme= previews an allowed theme, ignores others, and is not persisted", async () => {
    const html = document.documentElement;
    window.history.replaceState(null, "", "/?theme=midnight");
    try {
      const { unmount } = await renderApp(defaultConfig({ default_theme: "graphite", themes: ["graphite", "midnight"] }));
      expect(html.getAttribute("data-lq-theme")).toBe("midnight");
      expect(localStorage.length).toBe(0);
      unmount();
      window.history.replaceState(null, "", "/?theme=editorial");
      await renderApp(defaultConfig({ default_theme: "graphite", themes: ["graphite", "midnight"] }));
      expect(html.getAttribute("data-lq-theme")).toBe("graphite");
      expect(localStorage.length).toBe(0);
    } finally {
      window.history.replaceState(null, "", "/");
    }
  });

  it("system follows a brand background's scheme, not the OS (Q14a)", async () => {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("dark"), addEventListener() {}, removeEventListener() {} }) as unknown as MediaQueryList);
    try {
      await renderApp(defaultConfig({ theme: { background: "#ffffff" } }));
      expect(document.documentElement.getAttribute("data-lq-theme")).toBe("graphite");
      expect(document.documentElement.getAttribute("data-lq-scheme")).toBe("light");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("a brand background fixes the scheme in every theme (R25)", async () => {
    await renderApp(defaultConfig({ default_theme: "graphite", theme: { background: "#111111", text: "#eeeeee" } }));
    const html = document.documentElement;
    expect(html.getAttribute("data-lq-theme")).toBe("graphite");
    expect(html.getAttribute("data-lq-scheme")).toBe("dark");
    expect(document.documentElement.getAttribute("data-lq-custom-colors")).toBe("background surface text muted");
    await pickTheme("Graphite Dark");
    expect(document.documentElement.getAttribute("data-lq-theme")).toBe("graphite-dark");
    expect(html.getAttribute("data-lq-scheme")).toBe("dark");
    expect(getComputedStyle(document.documentElement).getPropertyValue("--lq-bg").trim()).toBe("#111111");
  });

  it("thread titles are shown without markdown syntax", async () => {
    await renderApp(defaultConfig(), {
      threads: vi.fn(async () => [{ id: "t9", title: "Show me **markdown**: a [list](https://x.y)", updated_at: new Date().toISOString() }]),
    });
    expect(await screen.findByRole("button", { name: "Show me markdown: a list" })).toBeTruthy();
  });

  it("delete Cancel returns focus to the delete button; Confirm moves it to New chat", async () => {
    const { store } = await renderApp();
    await screen.findByText("First chat");
    act(() => store.setState({ deleteThread: vi.fn(async () => {}) }));

    fireEvent.click(screen.getByRole("button", { name: "Delete First chat" }));
    fireEvent.click(screen.getByRole("button", { name: /cancel/i }));
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Delete First chat" }));

    fireEvent.click(screen.getByRole("button", { name: "Delete First chat" }));
    fireEvent.keyDown(screen.getByRole("button", { name: /confirm delete/i }), { key: "Escape" });
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Delete First chat" }));

    fireEvent.click(screen.getByRole("button", { name: "Delete First chat" }));
    fireEvent.click(screen.getByRole("button", { name: /confirm delete/i }));
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /new chat/i }));
  });

  it("Enter held down in the chats is one press", async () => {
    const { store } = await renderApp();
    await screen.findByText("First chat");
    const [deleteThread, newThread] = [vi.fn(async () => {}), vi.fn()];
    act(() => store.setState({ deleteThread, newThread }));
    // Not prevented, the browser clicks the button that has the focus.
    const enter = (repeat = false) => {
      const el = document.activeElement!;
      if (fireEvent.keyDown(el, { key: "Enter", repeat }) && el instanceof HTMLButtonElement) fireEvent.click(el);
    };

    act(() => screen.getByRole("button", { name: "Rename First chat" }).focus());
    enter();
    const title = () => screen.getByRole("textbox", { name: "Chat title" });
    fireEvent.keyDown(title(), { key: "Enter", repeat: true });
    fireEvent.keyDown(title(), { key: "Enter" });

    act(() => screen.getByRole("button", { name: "Delete First chat" }).focus());
    enter();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /confirm delete/i }));
    enter(true);
    expect(deleteThread).not.toHaveBeenCalled();
    enter();
    expect(deleteThread).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /new chat/i }));
    enter(true);
    expect(newThread).not.toHaveBeenCalled();
  });

  describe("narrow screens", () => {
    beforeEach(() => {
      vi.stubGlobal(
        "matchMedia",
        vi.fn((q: string) => ({ matches: q.includes("max-width"), addEventListener: () => {}, removeEventListener: () => {} })),
      );
    });
    afterEach(() => vi.unstubAllGlobals());

    it("the drawer is modal: main is inert, Escape closes it and focus returns to the toggle", async () => {
      const { container } = await renderApp();
      await screen.findByText("First chat");
      const main = container.querySelector(".lq-main")!;
      const layout = container.querySelector(".lq-layout")!;
      expect(main.hasAttribute("inert")).toBe(false);
      expect(layout.classList.contains("nav-open")).toBe(false);

      fireEvent.click(screen.getByRole("button", { name: "Show chats" }));
      expect(layout.classList.contains("nav-open")).toBe(true);
      expect(main.hasAttribute("inert")).toBe(true);
      expect(container.querySelector("#lq-nav")!.contains(document.activeElement)).toBe(true);

      fireEvent.keyDown(window, { key: "Escape" });
      expect(layout.classList.contains("nav-open")).toBe(false);
      expect(main.hasAttribute("inert")).toBe(false);
      expect(document.activeElement).toBe(screen.getByRole("button", { name: "Show chats" }));
    });

    it("Escape in the rename field cancels the rename only, not the drawer", async () => {
      const { container } = await renderApp();
      await screen.findByText("First chat");
      fireEvent.click(screen.getByRole("button", { name: "Show chats" }));
      fireEvent.click(screen.getByRole("button", { name: "Rename First chat" }));
      const input = screen.getByRole("textbox", { name: "Chat title" });
      fireEvent.keyDown(input, { key: "Escape" });
      expect(screen.queryByRole("textbox", { name: "Chat title" })).toBeNull();
      expect(container.querySelector(".lq-layout")!.classList.contains("nav-open")).toBe(true);
      expect(document.activeElement).toBe(screen.getByRole("button", { name: "Rename First chat" }));
    });
  });
});

describe("somebody else signs in on this page", () => {
  const who = (id: string) => ({ user: { id }, csrf: "" });
  const detail = (id: string) => ({
    thread: { id, title: "Otter plans", updated_at: "" },
    events: [
      { type: "TEXT_MESSAGE_START", messageId: "m1" },
      { type: "TEXT_MESSAGE_CONTENT", messageId: "m1", delta: "all about otters" },
      { type: "TEXT_MESSAGE_END", messageId: "m1" },
    ],
    last_run: null,
  });
  /** Alice, in her thread t1, with a text and a file that she has not sent. */
  async function alice(over: Record<string, unknown> = {}, config = {}, registry = createPluginRegistry(), at = "/") {
    window.history.replaceState(null, "", `${at}#t=t1`);
    let current = "alice";
    const api = fakeApi(defaultConfig({ auth: "password", attachments: true, mcp_connections: true, ...config }), {
      me: vi.fn(async () => who(current)),
      login: vi.fn(async (name: string) => who((current = name))),
      threads: vi.fn(async () => (current === "alice" ? [{ id: "t1", title: "Otter plans", updated_at: "" }] : [{ id: "b1", title: "Bob\u2019s chat", updated_at: "" }])),
      thread: vi.fn(async (id: string) => detail(id)),
      upload: vi.fn(async () => ({ id: "f1", name: "alice.txt", size: 1, content_type: "text/plain" })),
      ...over,
    });
    const store = createAppStore(api, { pageQuery: () => ({}) });
    // What each commit shows, before it is painted.
    const seen: { user: unknown; html: string; box: string }[] = [];
    render(
      <Profiler id="app" onRender={() => seen.push({ user: store.getState().user?.id, html: document.body.innerHTML + location.hash, box: document.querySelector("textarea")?.value ?? "" })}>
        <App store={store} api={api} plugins={{ registry }} />
      </Profiler>,
    );
    await screen.findByText("all about otters");
    fireEvent.change(box(), { target: { value: "unsent otters" } });
    fireEvent.change(document.querySelector("input[type=file]")!, { target: { files: [new File(["x"], "alice.txt", { type: "text/plain" })] } });
    return {
      api,
      store,
      seen,
      /** The session is somebody else's now, by another tab. */
      become: (name: string) => void (current = name),
      /** The session is Bob's now, by another tab, and this page finds out. */
      takeOver: async (name = "bob") => {
        current = name;
        await act(() => store.getState().init());
      },
      signIn: (name: string) => act(() => store.getState().login(name, "x")),
    };
  }
  const box = () => screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
  const send = async () => {
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await act(async () => {});
  };
  const refused = () => vi.fn(async function* () { throw new ApiError(401, "unauthorized"); });
  const ALICES = /otter|alice|#t=|first of the reply/i;
  function onlyBobs({ seen, store }: Awaited<ReturnType<typeof alice>>) {
    const his = seen.filter((s) => s.user === "bob");
    expect(his.length).toBeGreaterThan(0);
    for (const s of his) {
      expect(s.html).not.toMatch(ALICES);
      expect(s.box).toBe("");
    }
    expect(document.body.innerHTML + location.hash + document.title).not.toMatch(ALICES);
    expect(screen.getByRole("button", { name: "Bob\u2019s chat" })).toBeTruthy();
    expect(store.getState()).toMatchObject({ currentThreadId: null, notice: null, answerIssue: null, starting: false, busy: false, view: { items: [], run: "idle" } });
  }
  afterEach(() => {
    sessionStorage.clear();
    window.history.replaceState(null, "", "/");
  });

  it("after a send was refused: nothing of the first user's is left", async () => {
    const m = await alice({ startRun: refused() });
    await send();
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeTruthy();
    await m.signIn("bob");
    onlyBobs(m);
  });

  it("after a send was refused: the same user finds thread, text and files again", async () => {
    const m = await alice({ startRun: refused() });
    await send();
    await m.signIn("alice");
    expect(screen.getByText("all about otters")).toBeTruthy();
    expect(box().value).toBe("unsent otters");
    expect(screen.getByRole("list", { name: "Files to send" }).textContent).toContain("alice.txt");
    expect(location.hash).toBe("#t=t1");
  });

  it("the session ends without a send: the same user finds what they were writing", async () => {
    const m = await alice();
    act(() => m.store.setState({ user: null }));
    await m.signIn("alice");
    expect(box().value).toBe("unsent otters");
    expect(screen.getByRole("list", { name: "Files to send" }).textContent).toContain("alice.txt");
  });

  it("without a login screen, while a reply is streaming: it stops, and nothing is left", async () => {
    let go!: () => void;
    let signal!: AbortSignal;
    const m = await alice({
      startRun: vi.fn(async function* (_b: unknown, s: AbortSignal) {
        signal = s;
        yield { seq: 1, event: { type: "RUN_STARTED", threadId: "t1", runId: "r1" } };
        yield { seq: 2, event: { type: "TEXT_MESSAGE_START", messageId: "m2" } };
        yield { seq: 3, event: { type: "TEXT_MESSAGE_CONTENT", messageId: "m2", delta: "first of the reply" } };
        await new Promise<void>((r) => (go = r));
        yield { seq: 4, event: { type: "TEXT_MESSAGE_CONTENT", messageId: "m2", delta: ", and more otters" } };
      }),
    });
    await send();
    await screen.findByText("first of the reply");
    fireEvent.change(box(), { target: { value: "a follow-up on otters" } });
    act(() => m.store.setState({ notice: "Otters!" }));
    await m.takeOver();
    onlyBobs(m);
    expect(signal.aborted).toBe(true);
    await act(async () => go());
    onlyBobs(m);
  });

  it("a send that fails late gives its text to nobody else", async () => {
    let fail!: (e: unknown) => void;
    const m = await alice({ upload: vi.fn(() => new Promise((_r, reject) => (fail = reject))) });
    await send();
    await m.takeOver();
    await act(async () => fail(new ApiError(413, "payload_too_large")));
    onlyBobs(m);
    expect(m.store.getState().heldDraft()).toEqual({ text: "", files: [] });
  });

  it.each(["Appearance", "Connections"])("the %s panel closes, and its state goes", async (name) => {
    const m = await alice({ mcpConnections: vi.fn(async () => [{ server: "gh", title: "Alice\u2019s otters", status: "connected" }]) });
    fireEvent.click(screen.getByRole("button", { name }));
    if (name === "Appearance") fireEvent.click(await screen.findByRole("radio", { name: "Midnight" }));
    else await screen.findByText("Alice\u2019s otters");
    await m.takeOver();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.documentElement.getAttribute("data-lq-theme")).not.toBe("midnight");
    expect(document.querySelector(".lq-layout")!.hasAttribute("inert")).toBe(false);
    onlyBobs(m);
  });

  it("a plugin never sees the new user with the old thread, and its parts start afresh", async () => {
    const registry = createPluginRegistry();
    const pairs: string[] = [];
    const lq = createLq(createAppStore(fakeApi()), registry);
    const m = await alice({}, {}, registry);
    const mine = createLq(m.store, registry);
    act(() =>
      lq.registerPart(
        "composer",
        function Wrap({ Default, ...p }: { Default: ComponentType }) {
          const [first] = useState(() => mine.useConfig);
          const { user } = first();
          const { id, items } = mine.useThread();
          const [memo] = useState(user?.id);
          pairs.push(`${String(user?.id)}:${id}:${items.length}`);
          return (
            <div data-testid="wrap" data-first={String(memo)}>
              <Default {...p} />
            </div>
          );
        },
        { mode: "wrap" },
      ),
    );
    expect(box().value).toBe("unsent otters"); // wrapped late, nothing is lost
    await m.takeOver();
    expect(pairs.filter((p) => p.startsWith("bob"))).not.toHaveLength(0);
    expect(pairs.filter((p) => p.startsWith("bob") && p !== "bob:null:0")).toEqual([]);
    expect(screen.getByTestId("wrap").dataset.first).toBe("bob");
    onlyBobs(m);
  });

  it("the same user found again changes nothing", async () => {
    const m = await alice();
    const was = box();
    await m.takeOver("alice");
    expect(box()).toBe(was);
    expect(was.value).toBe("unsent otters");
    expect(screen.getByText("all about otters")).toBeTruthy();
  });

  it("without sign-in, a refused call keeps the page as it is", async () => {
    const m = await alice({}, { auth: "none" });
    const was = box();
    act(() => m.store.setState({ user: null }));
    expect(box()).toBe(was);
    expect(was.value).toBe("unsent otters");
    expect(screen.getByText("all about otters")).toBeTruthy();
  });

  it("signing out leaves as little", async () => {
    const m = await alice();
    act(() => m.store.setState({ notice: "Otters!" }));
    await act(() => m.store.getState().logout());
    await m.signIn("bob");
    onlyBobs(m);
  });

  describe("in another tab, with this page in safe mode", () => {
    const safe = (over = {}, config = {}) => alice(over, config, undefined, "/?safe=1");
    const visibility = (state: string) => {
      Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
      document.dispatchEvent(new Event("visibilitychange"));
    };
    const restored = () => window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
    const leave = () => {
      window.dispatchEvent(new Event("blur"));
      visibility("hidden");
    };
    /** The page is shown again, with every event a browser may send for it. */
    const comeBack = () =>
      act(async () => {
        restored();
        visibility("visible");
        window.dispatchEvent(new Event("focus"));
      });
    const untouched = (was: HTMLTextAreaElement) => {
      expect(box()).toBe(was);
      expect(was.value).toBe("unsent otters");
      expect(screen.getByText("all about otters")).toBeTruthy();
      expect(screen.getByRole("list", { name: "Files to send" }).textContent).toContain("alice.txt");
      expect(location.hash).toBe("#t=t1");
    };
    afterEach(() => Reflect.deleteProperty(document, "visibilityState"));

    it.each([
      ["gets the focus", () => window.dispatchEvent(new Event("focus"))],
      ["becomes visible", () => visibility("visible")],
      ["comes back from the back/forward cache", restored],
    ])("nothing is left when the page %s", async (_when, event) => {
      const m = await safe();
      m.become("bob");
      await act(async () => void event());
      onlyBobs(m);
      expect(location.search).toBe("?safe=1");
    });

    it("a reply that is streaming stops, and nothing more of it arrives", async () => {
      let go!: () => void;
      let signal!: AbortSignal;
      const m = await safe({
        startRun: vi.fn(async function* (_b: unknown, s: AbortSignal) {
          signal = s;
          yield { seq: 1, event: { type: "RUN_STARTED", threadId: "t1", runId: "r1" } };
          yield { seq: 2, event: { type: "TEXT_MESSAGE_START", messageId: "m2" } };
          yield { seq: 3, event: { type: "TEXT_MESSAGE_CONTENT", messageId: "m2", delta: "first of the reply" } };
          await new Promise<void>((r) => (go = r));
          yield { seq: 4, event: { type: "TEXT_MESSAGE_CONTENT", messageId: "m2", delta: ", and more otters" } };
        }),
      });
      await send();
      await screen.findByText("first of the reply");
      await comeBack(); // still Alice: it goes on
      expect(signal.aborted).toBe(false);
      expect(screen.getByRole("button", { name: "Stop response" })).toBeTruthy();
      leave();
      m.become("bob");
      await comeBack();
      expect(signal.aborted).toBe(true);
      await act(async () => go());
      onlyBobs(m);
    });

    it("the same user keeps a message that is still being sent", async () => {
      let done!: (f: unknown) => void;
      const m = await safe({ upload: vi.fn(() => new Promise((r) => (done = r))), startRun: vi.fn(async function* () {}) });
      await send();
      await comeBack();
      expect(m.store.getState()).toMatchObject({ starting: true, busy: true, currentThreadId: "t1" });
      expect(box().value).toBe("");
      await act(async () => done({ id: "f1" }));
      expect(m.api.startRun).toHaveBeenCalledTimes(1);
      expect(m.api.startRun).toHaveBeenCalledWith(expect.objectContaining({ input: { type: "message", content: "unsent otters", attachments: ["f1"] } }), expect.anything());
    });

    it("asks once for each return, and reads nothing else again for the same user", async () => {
      const m = await safe();
      const was = box();
      const calls = () => [m.api.me, m.api.config, m.api.threads, m.api.thread].map((f) => f.mock.calls.length);
      const [me, ...others] = calls();
      await comeBack();
      expect(calls()).toEqual([me + 1, ...others]);
      leave();
      expect(calls()).toEqual([me + 1, ...others]);
      await comeBack();
      expect(calls()).toEqual([me + 2, ...others]);
      untouched(was);
    });

    it.each([
      ["offline", new TypeError("Failed to fetch")],
      ["the server fails", new ApiError(500, "http_error")],
      ["the session is gone, as without safe mode", new ApiError(401, "unauthorized")],
    ])("a check that fails changes nothing: %s", async (_why, error) => {
      const m = await safe();
      const was = box();
      const before = m.store.getState();
      m.api.me.mockRejectedValueOnce(error);
      await comeBack();
      untouched(was);
      expect(m.store.getState()).toBe(before);
      m.become("bob");
      leave();
      await comeBack();
      onlyBobs(m);
    });

    it("an answer from before the page was left again does not count", async () => {
      const m = await safe();
      const answers: ((v: unknown) => void)[] = [];
      m.api.me.mockImplementation(() => new Promise((r) => answers.push(r)));
      await comeBack();
      leave();
      await comeBack();
      m.become("bob");
      await act(async () => answers[1](who("bob")));
      onlyBobs(m);
      await act(async () => answers[0](who("alice")));
      onlyBobs(m);
    });

    it.each([
      ["without sign-in", { auth: "none" }, "/?safe=1"],
      ["without safe mode", {}, "/"],
    ])("no such check %s", async (_name, config, at) => {
      const m = await alice({}, config, undefined, at);
      const n = m.api.me.mock.calls.length;
      await comeBack();
      expect(m.api.me).toHaveBeenCalledTimes(n);
    });
  });
});
