import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { CSS_PREVIEW_MS } from "./AppearancePanel";
import { ApiError, type AppConfig } from "../api/client";
import { bootPrefs, forgetPrefs, getPrefs, PREFS_KEY, savePrefs, setPrefs, USER_CSS_ID } from "../state/appearance";
import { createAppStore } from "../state/store";
import appearanceCss from "../styles/components/appearance.css?raw";
import { contrast, parseColor } from "../theme";
import { THEMES, THEME_TOKENS } from "../themes";
import { defaultConfig, fakeApi, owned } from "../test/helpers";

vi.mock("../fonts", () => ({ loadThemeFonts: vi.fn(async () => {}) }));

beforeAll(() => {
  // jsdom has no layout: scrolling is a no-op we can observe.
  if (!Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = () => {};
});

afterEach(() => {
  forgetPrefs();
  vi.useRealTimers();
  window.history.replaceState(null, "", "/");
});

async function renderApp(config: AppConfig = defaultConfig(), over: Record<string, unknown> = {}) {
  const api = fakeApi(config, over);
  const store = createAppStore(api, { pageQuery: () => ({}) });
  const utils = render(<App store={store} api={api} />);
  await screen.findByRole("form", { name: /message/i });
  return { ...utils, api, store };
}

const appearanceButton = () => screen.getByRole("button", { name: "Appearance" });

async function openPanel() {
  fireEvent.click(appearanceButton());
  return screen.findByRole("dialog", { name: "Appearance" });
}

const html = () => document.documentElement;
const userCss = () => document.getElementById(USER_CSS_ID)?.textContent ?? null;
const shortcut = (over: KeyboardEventInit = {}) =>
  fireEvent.keyDown(window, { code: "Period", key: ">", ctrlKey: true, shiftKey: true, ...over });

describe("AppearancePanel", () => {
  it("only allowed themes are offered", async () => {
    await renderApp(defaultConfig({ default_theme: "system", themes: ["midnight", "graphite"] }));
    const dialog = await openPanel();
    const themes = within(within(dialog).getByRole("group", { name: "Theme" })).getAllByRole("radio");
    // System first, then the allowed themes in configured order.
    expect(themes.map((r) => r.getAttribute("aria-label"))).toEqual(["System, follows your device", "Midnight", "Graphite"]);
    // Each card is a live preview: its own theme tokens scope to it.
    const cards = dialog.querySelectorAll(".lq-theme-card [data-lq-theme]");
    expect([...cards].map((c) => c.getAttribute("data-lq-theme"))).toEqual(["graphite", "midnight", "midnight", "graphite"]);
    expect(within(dialog).queryByRole("radio", { name: "Editorial" })).toBeNull();
  });

  it("the theme section is left out when only one theme is allowed", async () => {
    await renderApp(defaultConfig({ default_theme: "editorial", themes: ["editorial"] }));
    const dialog = await openPanel();
    expect(within(dialog).queryByRole("group", { name: "Theme" })).toBeNull();
    expect(within(dialog).getByRole("group", { name: "Text size" })).toBeTruthy();
  });

  it("accent hidden when locked", async () => {
    await renderApp(defaultConfig({ lock_tokens: ["accent"] }));
    const dialog = await openPanel();
    expect(within(dialog).queryByRole("group", { name: "Accent" })).toBeNull();
    expect(within(dialog).queryByLabelText("Custom accent color")).toBeNull();
  });

  it("accent swatches are named radios, plus a custom color", async () => {
    await renderApp();
    const dialog = await openPanel();
    const group = within(dialog).getByRole("group", { name: "Accent" });
    const names = within(group)
      .getAllByRole("radio")
      .map((r) => r.getAttribute("aria-label"));
    expect(names).toEqual(["Theme default", "Blue", "Violet", "Rose", "Orange", "Green", "Teal"]);
    expect(within(group).getByRole("radio", { name: "Theme default" })).toHaveProperty("checked", true);
    fireEvent.click(within(group).getByRole("radio", { name: "Rose" }));
    await vi.waitFor(() => expect(document.getElementById("lq-prefs")?.textContent).toContain("--lq-accent: #e11d48"));
    const custom = within(group).getByLabelText("Custom accent color");
    expect(custom.hasAttribute("aria-describedby")).toBe(false);
    fireEvent.change(custom, { target: { value: "#123456" } });
    await vi.waitFor(() => expect(document.getElementById("lq-prefs")?.textContent).toContain("#123456"));
    expect(within(group).getByRole("radio", { name: "Rose" })).toHaveProperty("checked", false);
    // No radio is checked then: the custom colour says it is the selected one.
    expect(document.getElementById(custom.getAttribute("aria-describedby")!)?.textContent).toBe("Selected");
  });

  it("css editor hidden when user css disabled", async () => {
    await renderApp(defaultConfig({ allow_user_css: false }));
    const dialog = await openPanel();
    expect(within(dialog).queryByRole("textbox", { name: "Custom CSS" })).toBeNull();
  });

  it("the whole panel is hidden when user prefs are off", async () => {
    await renderApp(defaultConfig({ allow_user_prefs: false }));
    expect(screen.queryByRole("button", { name: "Appearance" })).toBeNull();
    shortcut();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("live preview applies after 300ms without saving", async () => {
    const { api } = await renderApp();
    const dialog = await openPanel();
    vi.useFakeTimers();
    fireEvent.change(within(dialog).getByRole("textbox", { name: "Custom CSS" }), { target: { value: "body { color: red }" } });
    act(() => void vi.advanceTimersByTime(299));
    expect(userCss()).toBeNull();
    act(() => void vi.advanceTimersByTime(1));
    expect(userCss()).toBe("body { color: red }");
    expect(api.putPrefs).not.toHaveBeenCalled();
    expect(localStorage.getItem(PREFS_KEY)).toBeNull();
    vi.useRealTimers();
    // Closing without saving goes back to the saved prefs.
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(userCss()).toBeNull();
    expect(api.putPrefs).not.toHaveBeenCalled();
  });

  it("Escape and the scrim ask before discarding unsaved changes; Cancel and Close don't", async () => {
    await renderApp();
    let dialog = await openPanel();
    const textbox = within(dialog).getByRole("textbox", { name: "Custom CSS" });
    textbox.focus();
    fireEvent.change(textbox, { target: { value: "a { color: red }" } });
    fireEvent.click(within(dialog).getByRole("radio", { name: "Large" }));

    // Escape while typing: the panel stays and asks; the draft is still shown.
    fireEvent.keyDown(textbox, { key: "Escape" });
    const ask = within(dialog).getByRole("group", { name: "Discard unsaved changes?" });
    expect(document.activeElement).toBe(within(ask).getByRole("button", { name: "Keep editing" }));
    expect(html().getAttribute("data-lq-text")).toBe("l");
    expect(within(dialog).queryByRole("button", { name: "Save" })).toBeNull(); // the confirm takes its place
    // Keep editing: back where the user was, nothing lost.
    fireEvent.click(within(ask).getByRole("button", { name: "Keep editing" }));
    expect(document.activeElement).toBe(textbox);
    expect(within(dialog).queryByRole("group", { name: "Discard unsaved changes?" })).toBeNull();
    expect((textbox as HTMLTextAreaElement).value).toBe("a { color: red }");
    // Escape on the confirm backs out of it, too.
    fireEvent.keyDown(textbox, { key: "Escape" });
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(within(dialog).queryByRole("group", { name: "Discard unsaved changes?" })).toBeNull();
    // An Escape that ends an input method composition is the IME's, not ours.
    fireEvent.keyDown(textbox, { key: "Escape", isComposing: true });
    expect(within(dialog).queryByRole("group", { name: "Discard unsaved changes?" })).toBeNull();

    // The scrim asks too; Discard closes and reverts.
    fireEvent.click(document.querySelector(".lq-ap-scrim")!);
    fireEvent.click(within(dialog).getByRole("button", { name: "Discard" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(html().getAttribute("data-lq-text")).toBe("m");

    // Close (×) is immediate even with unsaved changes.
    dialog = await openPanel();
    fireEvent.click(within(dialog).getByRole("radio", { name: "Small" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    // Nothing unsaved: Escape and the scrim close at once.
    await openPanel();
    fireEvent.click(document.querySelector(".lq-ap-scrim")!);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("choices preview at once and Cancel reverts them", async () => {
    setPrefs({ theme: "graphite", text: "l" }, "u");
    await renderApp(defaultConfig({ default_theme: "graphite" }), { getPrefs: vi.fn(async () => owned({ theme: "graphite", text: "l" })) });
    const dialog = await openPanel();
    fireEvent.click(within(dialog).getByRole("radio", { name: "Midnight" }));
    fireEvent.click(within(dialog).getByRole("radio", { name: "Small" }));
    fireEvent.click(within(dialog).getByRole("radio", { name: "Compact" }));
    expect(html().getAttribute("data-lq-theme")).toBe("midnight");
    expect(html().getAttribute("data-lq-text")).toBe("s");
    expect(html().getAttribute("data-lq-density")).toBe("compact");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(html().getAttribute("data-lq-theme")).toBe("graphite");
    expect(html().getAttribute("data-lq-text")).toBe("l");
    expect(html().getAttribute("data-lq-density")).toBe("comfortable");
  });

  it("save puts prefs", async () => {
    const { api } = await renderApp(defaultConfig({ default_theme: "graphite" }));
    const dialog = await openPanel();
    const save = within(dialog).getByRole("button", { name: "Save" });
    expect(save).toHaveProperty("disabled", true); // nothing changed yet
    fireEvent.click(within(dialog).getByRole("radio", { name: "Midnight" }));
    fireEvent.change(within(dialog).getByRole("textbox", { name: "Custom CSS" }), { target: { value: "a { color: red }" } });
    // The status region is there from the start (empty), so its new text is announced.
    const status = dialog.querySelector(".lq-ap-foot [role=status]")!;
    expect(status.textContent).toBe("");
    save.focus();
    fireEvent.click(save);
    await vi.waitFor(() => expect(api.putPrefs).toHaveBeenCalledWith({ theme: "midnight", css: "a { color: red }" }));
    await vi.waitFor(() => expect(status.textContent).toBe("Saved."));
    expect(dialog.querySelector(".lq-ap-foot [role=status]")).toBe(status);
    // Save is disabled now; focus moved on rather than dropping to <body>.
    expect(document.activeElement).toBe(within(dialog).getByRole("button", { name: "Close" }));
    // The saved set is what the page shows and caches, and it stays after the panel closes.
    expect(getPrefs()).toEqual({ theme: "midnight", css: "a { color: red }" });
    expect(JSON.parse(localStorage.getItem(PREFS_KEY)!).prefs).toEqual({ theme: "midnight", css: "a { color: red }" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(html().getAttribute("data-lq-theme")).toBe("midnight");
    expect(userCss()).toBe("a { color: red }");
  });

  it("defaults are not stored: Medium, Comfortable and an empty editor save nothing", async () => {
    setPrefs({ text: "l", css: "a{}" }, "u");
    const { api } = await renderApp(defaultConfig(), { getPrefs: vi.fn(async () => owned({ text: "l", css: "a{}" })) });
    const dialog = await openPanel();
    fireEvent.click(within(dialog).getByRole("radio", { name: "Medium" }));
    fireEvent.change(within(dialog).getByRole("textbox", { name: "Custom CSS" }), { target: { value: "" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await vi.waitFor(() => expect(api.putPrefs).toHaveBeenCalledWith({}));
  });

  it("shortcut opens panel at reset", async () => {
    await renderApp();
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    shortcut();
    const dialog = await screen.findByRole("dialog", { name: "Appearance" });
    const reset = within(dialog).getByRole("button", { name: "Reset appearance" });
    expect(document.activeElement).toBe(reset);
    expect(scroll.mock.contexts).toContain(reset.closest("section"));
    scroll.mockRestore();
  });

  it("the shortcut uses the key code (any layout), with Cmd as well as Ctrl", async () => {
    await renderApp();
    fireEvent.keyDown(window, { code: "Period", key: "ю", metaKey: true, shiftKey: true });
    expect(await screen.findByRole("dialog", { name: "Appearance" })).toBeTruthy();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    // Without Shift, or a different key with the same character, nothing opens.
    fireEvent.keyDown(window, { code: "Period", key: ".", ctrlKey: true });
    fireEvent.keyDown(window, { code: "Comma", key: ".", ctrlKey: true, shiftKey: true });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("is a modal dialog: focus moves in, Tab is trapped, Escape closes and focus returns", async () => {
    await renderApp();
    appearanceButton().focus();
    const dialog = await openPanel();
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(dialog.hasAttribute("data-lq-part")).toBe(true);
    expect(dialog.getAttribute("data-lq-part")).toContain("appearance-panel");
    expect(dialog.contains(document.activeElement)).toBe(true);
    // The rest of the page is inert meanwhile.
    expect(screen.getByRole("banner", { hidden: true }).closest("[inert]")).not.toBeNull();

    const focusable = [...dialog.querySelectorAll<HTMLElement>("button:not(:disabled), input:not(:disabled), textarea")];
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    last.focus();
    fireEvent.keyDown(dialog, { key: "Tab" });
    expect(document.activeElement).toBe(first);
    first.focus();
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(last);

    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(appearanceButton());
    expect(appearanceButton().getAttribute("aria-expanded")).toBe("false");
  });

  it("one Escape closes the panel opened over the narrow drawer, not the drawer too", async () => {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("max-width"), addEventListener() {}, removeEventListener() {} }) as unknown as MediaQueryList);
    try {
      await renderApp();
      fireEvent.click(screen.getByRole("button", { name: /show chats/i }));
      expect(document.querySelector('[data-lq-part~="drawer"]')).not.toBeNull();
      shortcut();
      const dialog = await screen.findByRole("dialog", { name: "Appearance" });
      fireEvent.keyDown(dialog, { key: "Escape" });
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(document.querySelector('[data-lq-part~="drawer"]')).not.toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("theme cards are disabled while a ?theme= preview is active; other sections work", async () => {
    window.history.replaceState(null, "", "/?theme=midnight");
    await renderApp(defaultConfig({ default_theme: "graphite" }));
    const dialog = await openPanel();
    const group = within(dialog).getByRole("group", { name: "Theme" });
    expect(within(group).getByText("Previewing Midnight from the link")).toBeTruthy();
    for (const r of within(group).getAllByRole("radio")) expect(r).toHaveProperty("disabled", true);
    fireEvent.click(within(dialog).getByRole("radio", { name: "Large" }));
    expect(html().getAttribute("data-lq-text")).toBe("l");
    expect(html().getAttribute("data-lq-theme")).toBe("midnight");
  });

  it("reset sits behind a confirm and clears everything", async () => {
    setPrefs({ theme: "editorial", css: "a{}" }, "u");
    const { api } = await renderApp(defaultConfig({ default_theme: "graphite" }), { getPrefs: vi.fn(async () => owned({ theme: "editorial", css: "a{}" })) });
    await vi.waitFor(() => expect(html().getAttribute("data-lq-theme")).toBe("editorial"));
    const dialog = await openPanel();
    fireEvent.click(within(dialog).getByRole("button", { name: "Reset appearance" }));
    expect(api.deletePrefs).not.toHaveBeenCalled();
    const keep = within(dialog).getByRole("button", { name: "Keep my appearance" });
    expect(document.activeElement).toBe(keep);
    fireEvent.click(keep);
    expect(api.deletePrefs).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Reset appearance" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Yes, reset" }));
    await vi.waitFor(() => expect(api.deletePrefs).toHaveBeenCalled());
    expect(html().getAttribute("data-lq-theme")).toBe("graphite");
    expect(userCss()).toBeNull();
    expect(getPrefs()).toEqual({});
    await within(dialog).findByText("Appearance reset.");
  });

  describe("the shortcut pauses the user's CSS (Ruling Q32)", () => {
    const CSS = '[data-lq-part~="appearance-panel"] { display: none }';
    const PAUSED = "Your custom CSS is paused while this panel is open from the shortcut.";
    const withCss = async (css = CSS) => {
      setPrefs({ css }, "u");
      localStorage.setItem(PREFS_KEY, JSON.stringify({ userId: "u", prefs: { css }, gates: { allow_user_prefs: true, allow_user_css: true, lock_tokens: [] } }));
      const r = await renderApp(defaultConfig(), { getPrefs: vi.fn(async () => owned({ css })) });
      await vi.waitFor(() => expect(userCss()).toBe(css));
      return r;
    };

    it("opened by the shortcut, the panel shows without the user's CSS; stored prefs and cache are untouched; closing resumes it", async () => {
      const { api } = await withCss();
      const cache = localStorage.getItem(PREFS_KEY);
      shortcut();
      const dialog = await screen.findByRole("dialog", { name: "Appearance" });
      expect(userCss()).toBeNull();
      // The note sits outside the scrolling body (which opens at Reset) and describes the dialog.
      const note = within(dialog).getByText(PAUSED);
      expect(note.closest(".lq-ap-body")).toBeNull();
      expect(dialog.getAttribute("aria-describedby")).toBe(note.id);
      // Pausing is a view of this page only: nothing is written or forgotten.
      expect(getPrefs()).toEqual({ css: CSS });
      expect(localStorage.getItem(PREFS_KEY)).toBe(cache);
      expect(api.putPrefs).not.toHaveBeenCalled();
      // Other choices still preview while paused, without the CSS.
      fireEvent.click(within(dialog).getByRole("radio", { name: "Large" }));
      expect(html().getAttribute("data-lq-text")).toBe("l");
      expect(userCss()).toBeNull();
      fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(userCss()).toBe(CSS);
    });

    it("editing the CSS resumes it: the draft previews as usual", async () => {
      await withCss();
      shortcut();
      const dialog = await screen.findByRole("dialog", { name: "Appearance" });
      vi.useFakeTimers();
      fireEvent.change(within(dialog).getByRole("textbox", { name: "Custom CSS" }), { target: { value: "a { color: red }" } });
      // Not before the preview: the saved CSS never comes back in between.
      act(() => void vi.advanceTimersByTime(CSS_PREVIEW_MS - 1));
      expect(userCss()).toBeNull();
      act(() => void vi.advanceTimersByTime(1));
      expect(userCss()).toBe("a { color: red }");
      expect(within(dialog).queryByText(PAUSED)).toBeNull();
    });

    it("after Reset the page is normal, and stays so on close", async () => {
      const { api } = await withCss();
      shortcut();
      const dialog = await screen.findByRole("dialog", { name: "Appearance" });
      fireEvent.click(within(dialog).getByRole("button", { name: "Reset appearance" }));
      fireEvent.click(within(dialog).getByRole("button", { name: "Yes, reset" }));
      await vi.waitFor(() => expect(api.deletePrefs).toHaveBeenCalled());
      expect(within(dialog).queryByText(PAUSED)).toBeNull();
      fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
      expect(userCss()).toBeNull();
    });

    it("opened from the Appearance button, nothing is paused", async () => {
      await withCss("a { color: red }");
      const dialog = await openPanel();
      expect(userCss()).toBe("a { color: red }");
      expect(within(dialog).queryByText(PAUSED)).toBeNull();
    });

    it("no note without custom CSS", async () => {
      await renderApp();
      shortcut();
      const dialog = await screen.findByRole("dialog", { name: "Appearance" });
      expect(within(dialog).queryByText(PAUSED)).toBeNull();
    });
  });

  describe("a save and a reset never race", () => {
    const deferred = () => {
      let resolve!: (v: unknown) => void;
      const promise = new Promise((r) => (resolve = r));
      return { promise, resolve };
    };

    it("Reset (and its confirm) is disabled while a save is in flight", async () => {
      const put = deferred();
      await renderApp(defaultConfig(), { putPrefs: vi.fn(() => put.promise) });
      const dialog = await openPanel();
      fireEvent.click(within(dialog).getByRole("button", { name: "Reset appearance" }));
      fireEvent.click(within(dialog).getByRole("radio", { name: "Large" }));
      fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
      await vi.waitFor(() => expect(within(dialog).getByRole("button", { name: "Yes, reset" })).toHaveProperty("disabled", true));
      fireEvent.click(within(dialog).getByRole("button", { name: "Keep my appearance" }));
      expect(within(dialog).getByRole("button", { name: "Reset appearance" })).toHaveProperty("disabled", true);
      await act(async () => put.resolve(owned({ text: "l" })));
      expect(within(dialog).getByRole("button", { name: "Reset appearance" })).toHaveProperty("disabled", false);
    });

    it("Save is disabled while a reset is in flight", async () => {
      const del = deferred();
      await renderApp(defaultConfig(), { deletePrefs: vi.fn(() => del.promise) });
      const dialog = await openPanel();
      fireEvent.click(within(dialog).getByRole("button", { name: "Reset appearance" }));
      fireEvent.click(within(dialog).getByRole("button", { name: "Yes, reset" }));
      fireEvent.click(within(dialog).getByRole("radio", { name: "Large" }));
      expect(within(dialog).getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
      await act(async () => del.resolve(owned({})));
      expect(within(dialog).getByRole("button", { name: "Save" })).toHaveProperty("disabled", false);
    });
  });

  describe("when the appearance can't be loaded", () => {
    it("auth none and no user: an inline error with Try again, never loading forever", async () => {
      const me = vi.fn(async (): Promise<unknown> => Promise.reject(new ApiError(500, "server_error")));
      const api = fakeApi(defaultConfig(), { me });
      render(<App store={createAppStore(api, { pageQuery: () => ({}) })} api={api} />);
      await screen.findByRole("form", { name: /message/i });
      const dialog = await openPanel();
      const alert = await within(dialog).findByRole("alert");
      expect(alert.textContent).toContain("Couldn't load your appearance.");
      expect(within(dialog).getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
      // Try again finds out who is signed in, then loads their prefs.
      me.mockImplementation(async () => ({ user: { id: "u" }, csrf: "" }));
      api.getPrefs.mockImplementation(async () => owned({ text: "l" }));
      fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
      await vi.waitFor(() => expect(within(dialog).getByRole("radio", { name: "Large" })).toHaveProperty("checked", true));
      expect(within(dialog).queryByRole("alert")).toBeNull();
      fireEvent.click(within(dialog).getByRole("radio", { name: "Small" }));
      expect(within(dialog).getByRole("button", { name: "Save" })).toHaveProperty("disabled", false);
    });

    it("a failed fetch: an inline error, and Try again fetches again", async () => {
      const getPrefsApi = vi.fn(async () => Promise.reject(new ApiError(503, "unavailable")));
      const { api } = await renderApp(defaultConfig(), { getPrefs: getPrefsApi });
      const dialog = await openPanel();
      const alert = await within(dialog).findByRole("alert");
      expect(alert.textContent).toContain("Couldn't load your appearance.");
      api.getPrefs.mockImplementation(async () => owned({ density: "compact" }));
      fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
      await vi.waitFor(() => expect(within(dialog).getByRole("radio", { name: "Compact" })).toHaveProperty("checked", true));
      expect(within(dialog).queryByRole("alert")).toBeNull();
    });
  });

  describe("errors", () => {
    const save = async (over: Record<string, unknown>, css = "a { color: red }", config = defaultConfig()) => {
      const { api } = await renderApp(config, over);
      const dialog = await openPanel();
      fireEvent.change(within(dialog).getByRole("textbox", { name: "Custom CSS" }), { target: { value: css } });
      fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
      return { api, dialog };
    };
    const refuse = (status: number, code: string, reason?: string) => vi.fn(async () => Promise.reject(new ApiError(status, code, reason)));

    it.each([
      ["css_too_large", "Custom CSS is over the 32 KB limit."],
      ["css_forbidden", "Custom CSS can't use @import, @layer, @property or a closing </style> tag."],
      ["theme_not_allowed", "That theme isn't available any more. Pick another one."],
      ["prefs_disabled", "Personal appearance settings are turned off for this app."],
      ["accent_invalid", "That accent isn't a color the app can use. Pick another one."],
      ["accent_locked", "This app sets the accent color, so it can't be changed."],
      ["invalid", "Some of these settings weren't accepted. Reload the page and try again."],
    ])("the server's %s is shown in plain words", async (reason, message) => {
      const { dialog } = await save({ putPrefs: refuse(400, "invalid_prefs", reason) }, "a { color: red }", defaultConfig({ max_user_css_kb: 32 }));
      expect((await within(dialog).findByRole("alert")).textContent).toBe(message);
    });

    it("429 asks to wait", async () => {
      const { dialog } = await save({ putPrefs: refuse(429, "rate_limited") });
      expect((await within(dialog).findByRole("alert")).textContent).toBe("Too many changes — try again in a moment.");
    });

    it("an answer for another user asks to reload and caches nothing", async () => {
      const { dialog } = await save({ putPrefs: vi.fn(async (p: object) => owned(p, "someone-else")) });
      const alert = await within(dialog).findByRole("alert");
      expect(alert.textContent).toContain("You were signed out or switched accounts in another tab. Reload to continue.");
      expect(within(alert).getByRole("button", { name: "Reload" })).toBeTruthy();
      expect(localStorage.getItem(PREFS_KEY)).toBeNull();
      expect(getPrefs()).not.toEqual(expect.objectContaining({ css: "a { color: red }" }));
    });

    it("forbidden css is caught before Save, with nothing sent", async () => {
      const { api, dialog } = await save({}, "@import url(x.css);");
      const textbox = within(dialog).getByRole("textbox", { name: "Custom CSS" });
      expect((await within(dialog).findByRole("alert")).textContent).toBe("Custom CSS can't use @import, @layer, @property or a closing </style> tag.");
      expect(textbox.getAttribute("aria-invalid")).toBe("true");
      expect(api.putPrefs).not.toHaveBeenCalled();
    });

    it("css over the limit is caught before Save; a live byte counter shows the limit", async () => {
      const { api } = await renderApp(defaultConfig({ max_user_css_kb: 1 }));
      const dialog = await openPanel();
      const textbox = within(dialog).getByRole("textbox", { name: "Custom CSS" });
      const counter = document.getElementById(textbox.getAttribute("aria-describedby")!.split(" ")[0])!;
      expect(counter.textContent).toBe("0 B of 1 KB");
      fireEvent.change(textbox, { target: { value: "é".repeat(300) } }); // 600 bytes
      expect(counter.textContent).toBe("600 B of 1 KB");
      fireEvent.change(textbox, { target: { value: "a".repeat(1025) } });
      expect(counter.textContent).toBe("1.0 KB of 1 KB");
      fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
      expect((await within(dialog).findByRole("alert")).textContent).toBe("Custom CSS is over the 1 KB limit.");
      expect(api.putPrefs).not.toHaveBeenCalled();
    });
  });

  describe("safe mode", () => {
    it("shows the banner, and its Reset clears the stored appearance", async () => {
      window.history.replaceState(null, "", "/?safe=1");
      const { api } = await renderApp();
      const banner = screen.getByRole("region", { name: "Safe mode" });
      expect(banner.textContent).toContain("Safe mode: your custom appearance and plugins are off for this page");
      const status = within(banner).getByRole("status");
      expect(status.textContent).toBe("");
      const reset = within(banner).getByRole("button", { name: "Reset appearance" });
      reset.focus();
      fireEvent.click(reset);
      await vi.waitFor(() => expect(api.deletePrefs).toHaveBeenCalled());
      await vi.waitFor(() => expect(status.textContent).toBe("Appearance reset."));
      expect(within(banner).getByRole("status")).toBe(status);
      const leave = within(banner).getByRole("link", { name: "Leave safe mode" });
      expect(leave.getAttribute("href")).toBe("/");
      // The Reset button is gone; focus moved on to the way out.
      expect(within(banner).queryByRole("button", { name: "Reset appearance" })).toBeNull();
      expect(document.activeElement).toBe(leave);
    });

    it("the panel offers only Reset (nothing it showed could be saved over the real prefs)", async () => {
      window.history.replaceState(null, "", "/?safe=1");
      await renderApp();
      const dialog = await openPanel();
      expect(within(dialog).queryByRole("group", { name: "Theme" })).toBeNull();
      expect(within(dialog).queryByRole("button", { name: "Save" })).toBeNull();
      expect(within(dialog).getByRole("button", { name: "Reset appearance" })).toBeTruthy();
    });

    it("Leave safe mode follows the current address", async () => {
      window.history.replaceState(null, "", "/?safe=1");
      await renderApp();
      const banner = screen.getByRole("region", { name: "Safe mode" });
      // The address changed after the banner rendered (a thread opened, a hash): the link
      // is built from where the page is now.
      window.history.replaceState(null, "", "/t/abc?theme=midnight&safe=1#latest");
      const leave = within(banner).getByRole("link", { name: "Leave safe mode" });
      const stop = (e: Event) => e.preventDefault(); // jsdom can't navigate
      window.addEventListener("click", stop);
      try {
        fireEvent.click(leave);
      } finally {
        window.removeEventListener("click", stop);
      }
      expect(leave.getAttribute("href")).toBe("/t/abc?theme=midnight#latest");
    });

    it("the banner's Reset is disabled while a save is in flight", async () => {
      window.history.replaceState(null, "", "/?safe=1");
      let resolve!: (v: unknown) => void;
      const { api } = await renderApp();
      api.putPrefs.mockImplementation(() => new Promise((r) => (resolve = r)));
      const banner = screen.getByRole("region", { name: "Safe mode" });
      // Another part of this page saving (the panel can't in safe mode; savePrefs can).
      let saving!: Promise<unknown>;
      act(() => void (saving = savePrefs(api, { text: "l" }).catch(() => {})));
      expect(within(banner).getByRole("button", { name: "Reset appearance" })).toHaveProperty("disabled", true);
      await act(async () => {
        resolve(owned({ text: "l" }));
        await saving;
      });
      expect(within(banner).getByRole("button", { name: "Reset appearance" })).toHaveProperty("disabled", false);
    });

    it("no banner outside safe mode", async () => {
      await renderApp();
      expect(screen.queryByRole("region", { name: "Safe mode" })).toBeNull();
    });
  });

  it("boot: while the user is unknown the login screen is not shown and the cached css stays", async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ userId: "u", prefs: { css: "a { color: red }" }, gates: { allow_user_prefs: true, allow_user_css: true, lock_tokens: [] } }));
    bootPrefs();
    let me!: (v: unknown) => void;
    const api = fakeApi(defaultConfig({ auth: "password" }), { me: vi.fn(() => new Promise((res) => (me = res))) });
    const seen: (string | null)[] = [];
    const watch = new MutationObserver(() => seen.push(userCss()));
    watch.observe(document, { subtree: true, childList: true, characterData: true });
    try {
      render(<App store={createAppStore(api, { pageQuery: () => ({}) })} api={api} />);
      await vi.waitFor(() => expect(api.me).toHaveBeenCalled());
      await act(async () => {});
      expect(screen.queryByRole("button", { name: /sign in/i })).toBeNull();
      expect(userCss()).toBe("a { color: red }");
      me({ user: { id: "u" }, csrf: "c" });
      await screen.findByRole("form", { name: /message/i });
      expect(userCss()).toBe("a { color: red }");
      expect(seen).not.toContain(null); // never stripped on the way
    } finally {
      watch.disconnect();
    }
  });
});

describe("appearance.css", () => {
  it("the chosen segment has an accent border of 3:1 or better against its fill and the track, in every theme", () => {
    const rule = /\.lq-seg-opt:has\(input:checked\)\s*\{([^}]*)\}/.exec(appearanceCss)?.[1] ?? "";
    expect(rule).toMatch(/border-color:\s*var\(--lq-accent\)/);
    expect(rule).toMatch(/background:\s*var\(--lq-surface-raised\)/);
    expect(appearanceCss).toMatch(/\.lq-seg\s*\{[^}]*background:\s*var\(--lq-bg-subtle\)/);
    expect(/\.lq-seg-opt\s*\{[^}]*border:\s*2px solid transparent/.test(appearanceCss)).toBe(true);
    for (const t of THEMES) {
      const tok = THEME_TOKENS[t];
      for (const against of ["surface-raised", "bg-subtle"] as const) {
        const ratio = contrast(parseColor(tok.accent)!, parseColor(tok[against])!);
        expect(ratio, `${t}: accent on ${against}`).toBeGreaterThanOrEqual(3);
      }
    }
  });
});
