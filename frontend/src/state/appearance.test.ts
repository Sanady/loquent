import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defaultConfig, fakeApi, owned } from "../test/helpers";
import { resolveTheme } from "../theme";
import {
  applyPrefs,
  bootPrefs,
  forgetPrefs,
  getPrefs,
  isSafeMode,
  loadCachedPrefs,
  PREFS_KEY,
  prefsThemeId,
  reconcilePrefs,
  resetAppearance,
  savePrefs,
  onPrefsUserMismatch,
  PrefsOwnerMismatch,
  setPrefs,
  setPrefsUser,
  USER_CSS_ID,
  watchPrefs,
} from "./appearance";
import cases from "./user-css-cases.json";
import { atKeywords, forbiddenCss, scanVariants } from "./userCss";

vi.mock("../fonts", () => ({ loadThemeFonts: vi.fn(async () => {}) }));

const html = () => document.documentElement;
const userCss = () => document.getElementById(USER_CSS_ID);
const sheet = (id: string) => document.getElementById(id)?.textContent ?? "";
const OPEN = { allow_user_prefs: true, allow_user_css: true, lock_tokens: [] as string[] };
/** Write a cache entry as the app does: whose prefs, the prefs, the gates last seen. */
const cache = (prefs: unknown, userId: unknown = "u", gates: unknown = OPEN) => localStorage.setItem(PREFS_KEY, JSON.stringify({ userId, prefs, gates }));
/** The cached prefs (null without an entry). */
const cached = () => {
  const raw = localStorage.getItem(PREFS_KEY);
  return raw ? JSON.parse(raw).prefs : null;
};
const cachedUser = () => {
  const raw = localStorage.getItem(PREFS_KEY);
  return raw ? JSON.parse(raw).userId : null;
};
const at = (search: string) => window.history.replaceState(null, "", `/${search}`);

/** The page as index.html builds it: the app root, then the developer stylesheet link. */
beforeEach(() => {
  document.body.innerHTML = '<div id="root"></div><link rel="stylesheet" href="branding/custom.css" />';
});

afterEach(() => {
  forgetPrefs();
  at("");
  document.body.innerHTML = "";
  for (const id of ["lq-brand", "lq-prefs", "lq-lock"]) document.getElementById(id)?.remove();
  vi.restoreAllMocks();
});

describe("user css placement", () => {
  it("user css is placed after the developer stylesheet", () => {
    applyPrefs({ css: "a { color: red }" }, defaultConfig(), null);
    const style = userCss()!;
    const link = document.querySelector('link[href="branding/custom.css"]')!;
    expect(style).toBeInstanceOf(HTMLStyleElement);
    expect(style.parentElement).toBe(document.body);
    expect(document.body.lastElementChild).toBe(style);
    expect(link.compareDocumentPosition(style) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(style.textContent).toBe("a { color: red }");

    // Something appended to <body> later: the next apply moves the user css back to the end.
    document.body.appendChild(document.createElement("div"));
    applyPrefs({ css: "a { color: blue }" }, defaultConfig(), null);
    expect(document.body.lastElementChild).toBe(userCss());
    expect(document.querySelectorAll(`#${USER_CSS_ID}`)).toHaveLength(1);
  });

  it("user css is text, never parsed as HTML", () => {
    applyPrefs({ css: 'a::before { content: "<img src=x onerror=alert(1)>" }' }, defaultConfig(), null);
    expect(userCss()!.children).toHaveLength(0);
    expect(document.querySelector("img")).toBeNull();
  });

  it("no css removes the element", () => {
    applyPrefs({ css: "a{}" }, defaultConfig(), null);
    applyPrefs({}, defaultConfig(), null);
    expect(userCss()).toBeNull();
  });
});

describe("forbidden user css (Q22)", () => {
  it.each(cases.forbidden)("refuses %j", (css) => {
    expect(forbiddenCss(css)).toBe(true);
  });

  it.each(cases.allowed)("allows %j", (css) => {
    expect(forbiddenCss(css)).toBe(false);
  });

  it("decodes escapes and skips comments, strings and url()", () => {
    expect(atKeywords("@\\69mport x; /* @layer */ a{content:'@layer'} b{c:url(@layer)} @media x{}")).toEqual(["import", "media"]);
    expect(forbiddenCss("<!--url(/*)} @layer lq.lock {} a{b:url(*/)}")).toBe(true);
  });

  it.each([
    ["a{b:u+1url(/*)} @layer lq.lock{} c{d:url(*/)}", { unicodeRange: true }],
    ["a{b:x\u00a0url(/*)} @layer lq.lock{} c{d:url(*/)}", { narrow: true }],
  ] as const)("Q26: %j is missed by the plain scan and caught by its variant", (css, variant) => {
    expect(atKeywords(css)).toEqual([]);
    expect(atKeywords(css, variant)).toEqual(["layer"]);
    expect(forbiddenCss(css)).toBe(true);
  });

  it("Q27: @property is refused, a NUL is refused, an escaped zero is not", () => {
    expect(forbiddenCss("@property --lq-accent { syntax: 'red'; inherits: true; initial-value: red }")).toBe(true);
    expect(forbiddenCss("a{}\u0000")).toBe(true);
    expect(forbiddenCss("@\\0import url(x.css);")).toBe(false);
  });

  it("indexes by code point: an astral character is one name character in every variant", () => {
    expect(atKeywords("@\u{1F600}layer x;", { narrow: true })).toEqual(["\u{1F600}layer"]);
    expect(atKeywords("@\u{1F600}layer x;")).toEqual(["\u{1F600}layer"]);
  });

  it("an escaped @import in the cache is not applied", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    cache({ css: "@\\69mport url(x.css); a { color: red }" });
    applyPrefs(loadCachedPrefs(), defaultConfig(), null);
    expect(userCss()).toBeNull();
    expect(warn).toHaveBeenCalled();
  });

  it("a commented-out @import is applied (comments are stripped first)", () => {
    applyPrefs({ css: "/* @import url(x.css); */ a { color: red }" }, defaultConfig(), null);
    expect(userCss()!.textContent).toContain("a { color: red }");
  });

  it("an @layer that would beat the locks is not applied, even replacing an applied sheet", () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    applyPrefs({ css: "a{}" }, defaultConfig(), null);
    applyPrefs({ css: "@layer lq.lock { :root { --lq-accent: red !important } }" }, defaultConfig(), null);
    expect(userCss()).toBeNull();
  });
});

describe("scan cost (Q28)", () => {
  it.each(cases.variants)("runs only the distinct variants for $css", ({ css, variants }) => {
    expect(scanVariants(css).map((v) => [!!v.unicodeRange, !!v.narrow])).toEqual(variants);
  });

  it("CSS without an @ is not scanned, and the cheap checks still run", () => {
    expect(forbiddenCss("\\40 layer x; a\\40import{}")).toBe(false);
    expect(forbiddenCss("a{}</style")).toBe(true);
    expect(forbiddenCss("a{}\u0000")).toBe(true);
  });

  it("the same accepted css is scanned once across applies", async () => {
    const mod = await import("./userCss");
    const spy = vi.spyOn(mod, "forbiddenCss");
    const css = "@media (min-width: 1px) { a { color: red } } /* once */";
    for (let k = 0; k < 5; k++) applyPrefs({ css }, defaultConfig(), null);
    expect(userCss()!.textContent).toBe(css);
    expect(spy).toHaveBeenCalledTimes(1);
  });
});

describe("prefs sheet (Q21)", () => {
  it("the user accent goes to lq-prefs in @layer lq.prefs, the brand stays in lq-brand", () => {
    applyPrefs({ accent: "#facc15" }, defaultConfig(), { accent: "#1e3a8a" });
    expect(sheet("lq-prefs")).toMatch(/@layer lq\.prefs\s*\{\s*:root\s*\{[^}]*--lq-accent: #facc15;/);
    expect(sheet("lq-brand")).toContain("--lq-accent: #1e3a8a;");
    expect(sheet("lq-brand")).not.toContain("#facc15");
  });

  it("the user accent family uses the brand contrast floors", () => {
    applyPrefs({ accent: "#facc15" }, defaultConfig({ default_theme: "graphite" }), null);
    const brand = resolveTheme({ accent: "#facc15" }, "graphite").vars;
    expect(sheet("lq-prefs")).toContain(`--lq-focus-ring: ${brand["--lq-focus-ring"]};`);
    expect(sheet("lq-prefs")).toContain(`--lq-accent-text: ${brand["--lq-accent-text"]};`);
    expect(brand["--lq-focus-ring"]).not.toBe("#facc15"); // yellow alone misses 3:1 on graphite
  });

  it("text size and density are root attributes", () => {
    applyPrefs({ text: "l", density: "compact" }, defaultConfig(), null);
    expect(html().getAttribute("data-lq-text")).toBe("l");
    expect(html().getAttribute("data-lq-density")).toBe("compact");
  });

  it("a locked accent is neither applied nor written to the prefs sheet", () => {
    applyPrefs({ accent: "#facc15" }, defaultConfig({ lock_tokens: ["accent"] }), { accent: "#1e3a8a" });
    expect(sheet("lq-prefs")).toBe("");
    expect(sheet("lq-lock")).toContain("--lq-accent: #1e3a8a !important;");
  });

  it("a lock on a derived token keeps that token out of the prefs sheet", () => {
    applyPrefs({ accent: "#facc15" }, defaultConfig({ lock_tokens: ["focus-ring"] }), null);
    expect(sheet("lq-prefs")).toContain("--lq-accent: #facc15;");
    expect(sheet("lq-prefs")).not.toContain("--lq-focus-ring");
  });

  it("an accent that is not a single CSS color writes nothing", () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    applyPrefs({ accent: "red; } :root { --lq-bg: black" }, defaultConfig(), null);
    expect(sheet("lq-prefs")).toBe("");
  });

  it("settings filter the prefs on the client too", () => {
    const p = { theme: "editorial" as const, accent: "#facc15", text: "l" as const, css: "a{}" };
    applyPrefs(p, defaultConfig({ allow_user_css: false }), null);
    expect(userCss()).toBeNull();
    expect(sheet("lq-prefs")).toContain("#facc15");
    applyPrefs(p, defaultConfig({ allow_user_prefs: false, default_theme: "graphite" }), null);
    expect(userCss()).toBeNull();
    expect(sheet("lq-prefs")).toBe("");
    expect(html().getAttribute("data-lq-text")).toBe("m");
    expect(html().getAttribute("data-lq-theme")).toBe("graphite");
  });
});

describe("theme choice", () => {
  it("the pref theme applies, and falls back to the default when no longer allowed", () => {
    applyPrefs({ theme: "editorial" }, defaultConfig(), null);
    expect(html().getAttribute("data-lq-theme")).toBe("editorial");
    applyPrefs({ theme: "editorial" }, defaultConfig({ default_theme: "midnight", themes: ["graphite", "midnight"] }), null);
    expect(html().getAttribute("data-lq-theme")).toBe("midnight");
  });

  it("before the config loads, the cached theme applies (first paint)", () => {
    applyPrefs({ theme: "editorial" }, null, null);
    expect(html().getAttribute("data-lq-theme")).toBe("editorial");
  });

  it("a ?theme= preview beats the pref and is never persisted (Q23)", () => {
    at("?theme=midnight");
    cache({ theme: "editorial" });
    setPrefs(loadCachedPrefs());
    applyPrefs(getPrefs(), defaultConfig(), null);
    expect(html().getAttribute("data-lq-theme")).toBe("midnight");
    expect(prefsThemeId(getPrefs(), defaultConfig(), null)).toBe("midnight");
    expect(cached()).toEqual({ theme: "editorial" });
  });

  it("a session override beats the pref, and the preview beats both", () => {
    expect(prefsThemeId({ theme: "editorial" }, defaultConfig(), null, { theme: "graphite-dark" })).toBe("graphite-dark");
    at("?theme=midnight");
    expect(prefsThemeId({ theme: "editorial" }, defaultConfig(), null, { theme: "graphite-dark" })).toBe("midnight");
  });
});

describe("safe mode (Q24)", () => {
  it("isSafeMode reads ?safe=1", () => {
    expect(isSafeMode("?safe=1")).toBe(true);
    expect(isSafeMode("?safe=0")).toBe(false);
    expect(isSafeMode("")).toBe(false);
  });

  it("safe mode applies nothing and keeps the cache", async () => {
    const stored = { theme: "editorial", accent: "#facc15", text: "l", density: "compact", css: "a { color: red }" };
    cache(stored);
    at("?safe=1");
    const cfg = defaultConfig({ default_theme: "graphite", lock_tokens: ["danger"] });
    applyPrefs(loadCachedPrefs(), cfg, { accent: "#1e3a8a" });
    expect(userCss()).toBeNull();
    expect(sheet("lq-prefs")).toBe("");
    expect(html().getAttribute("data-lq-theme")).toBe("graphite");
    expect(html().getAttribute("data-lq-text")).toBe("m");
    // The developer's brand and locks still apply.
    expect(sheet("lq-brand")).toContain("--lq-accent: #1e3a8a;");
    expect(sheet("lq-lock")).toContain("--lq-danger:");
    // Neither the cache nor the server prefs are touched.
    const api = fakeApi(cfg);
    const stop = watchPrefs(api);
    setPrefsUser("u"); // the cache's own user signs in: it is kept
    await reconcilePrefs(api);
    stop();
    expect(api.getPrefs).not.toHaveBeenCalled();
    expect(api.putPrefs).not.toHaveBeenCalled();
    expect(cached()).toEqual(stored);
  });
});

describe("cache and server", () => {
  beforeEach(() => setPrefsUser("u"));

  it("loadCachedPrefs tolerates junk and a throwing storage", () => {
    localStorage.setItem(PREFS_KEY, "{not json");
    expect(loadCachedPrefs()).toBeNull();
    cache({ theme: 3, accent: "#fff", text: "xl", junk: true, css: ["x"] });
    expect(loadCachedPrefs()).toEqual({ accent: "#fff" });
    cache([1]);
    expect(loadCachedPrefs()).toBeNull();
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("denied");
    });
    expect(loadCachedPrefs()).toBeNull();
  });

  it("server prefs win over the cache", async () => {
    cache({ theme: "editorial", css: "a{}" });
    setPrefs(loadCachedPrefs());
    const api = fakeApi(defaultConfig(), { getPrefs: vi.fn(async () => owned({ text: "l" })) });
    expect(await reconcilePrefs(api)).toEqual({ text: "l" });
    expect(getPrefs()).toEqual({ text: "l" });
    expect(cached()).toEqual({ text: "l" });

    // An empty server set clears the cache.
    api.getPrefs.mockResolvedValueOnce(owned({}));
    await reconcilePrefs(api);
    expect(getPrefs()).toEqual({});
    expect(cached()).toBeNull();
  });

  it("a failed fetch keeps what is there", async () => {
    cache({ text: "s" });
    setPrefs(loadCachedPrefs());
    const api = fakeApi(defaultConfig(), { getPrefs: vi.fn(async () => Promise.reject(new Error("offline"))) });
    await expect(reconcilePrefs(api)).rejects.toThrow("offline");
    expect(getPrefs()).toEqual({ text: "s" });
    expect(cached()).toEqual({ text: "s" });
  });

  it("reset clears cache, style and server", async () => {
    cache({ accent: "#facc15", css: "a{}" });
    setPrefs(loadCachedPrefs());
    applyPrefs(getPrefs(), defaultConfig(), null);
    expect(userCss()).not.toBeNull();
    expect(sheet("lq-prefs")).not.toBe("");
    const api = fakeApi();
    await resetAppearance(api);
    expect(api.deletePrefs).toHaveBeenCalledTimes(1);
    expect(api.putPrefs).not.toHaveBeenCalled();
    expect(cached()).toBeNull();
    expect(userCss()).toBeNull();
    expect(document.getElementById("lq-prefs")).toBeNull();
    expect(getPrefs()).toEqual({});
  });

  it("a fetch that was in flight during reset can't bring the old prefs back", async () => {
    let answer!: (p: object) => void;
    const api = fakeApi(defaultConfig(), { getPrefs: vi.fn(() => new Promise((r) => (answer = r))) });
    const pending = reconcilePrefs(api);
    await resetAppearance(api);
    answer(owned({ css: "a{}" }));
    await pending;
    expect(getPrefs()).toEqual({});
    expect(cached()).toBeNull();
  });

  it("a fetch started during a save waits for it, so it never returns stale prefs", async () => {
    let done!: (p: object) => void;
    const order: string[] = [];
    const api = fakeApi(defaultConfig(), {
      putPrefs: vi.fn(() => new Promise((r) => (done = r))),
      getPrefs: vi.fn(async () => (order.push("get"), owned({ text: "l" }))),
    });
    const saving = savePrefs(api, { text: "l" });
    const fetching = reconcilePrefs(api);
    await Promise.resolve();
    order.push("put done");
    done(owned({ text: "l" }));
    await saving;
    await fetching;
    expect(order).toEqual(["put done", "get"]);
    expect(getPrefs()).toEqual({ text: "l" });
    expect(cached()).toEqual({ text: "l" });
  });

  it("forgetPrefs (sign-out) clears the cache and the applied sheets", () => {
    cache({ css: "a{}" });
    setPrefs(loadCachedPrefs());
    applyPrefs(getPrefs(), defaultConfig(), null);
    forgetPrefs();
    expect(cached()).toBeNull();
    expect(userCss()).toBeNull();
    expect(getPrefs()).toBeNull();
  });
});

describe("per-user cache (Q25)", () => {
  it("first paint applies a cache only when it names its user", () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ css: "a{}", text: "l" })); // no owner
    bootPrefs();
    expect(userCss()).toBeNull();
    expect(getPrefs()).toBeNull();
    cache({ css: "a{}", text: "l" }, "A");
    bootPrefs();
    expect(userCss()!.textContent).toBe("a{}");
    expect(html().getAttribute("data-lq-text")).toBe("l");
  });

  it("first paint honours the cached gates", () => {
    cache({ css: "a{}", accent: "#facc15", text: "l" }, "A", { allow_user_prefs: true, allow_user_css: false, lock_tokens: ["accent"] });
    bootPrefs();
    expect(userCss()).toBeNull();
    expect(sheet("lq-prefs")).toBe("");
    expect(html().getAttribute("data-lq-text")).toBe("l");
    forgetPrefs();
    cache({ text: "l" }, "A", { allow_user_prefs: false, allow_user_css: true, lock_tokens: [] });
    bootPrefs();
    expect(html().getAttribute("data-lq-text")).toBe("m");
    forgetPrefs();
    cache({ css: "a{}" }, "A", "junk"); // unreadable gates: closed
    bootPrefs();
    expect(userCss()).toBeNull();
  });

  it("the cache records its user and the gates from the config", async () => {
    applyPrefs(null, defaultConfig({ allow_user_css: false, lock_tokens: ["danger"] }), null);
    setPrefsUser("A");
    const api = fakeApi(defaultConfig(), { getPrefs: vi.fn(async () => owned({ text: "l" }, "A")) });
    await reconcilePrefs(api);
    expect(JSON.parse(localStorage.getItem(PREFS_KEY)!)).toEqual({
      userId: "A",
      prefs: { text: "l" },
      gates: { allow_user_prefs: true, allow_user_css: false, lock_tokens: ["danger"] },
    });
  });

  it("nobody signed in: the cache, memory and sheets go, nothing is fetched", async () => {
    cache({ css: "a{}" }, "A");
    bootPrefs();
    const api = fakeApi();
    const stop = watchPrefs(api);
    setPrefsUser(null);
    await reconcilePrefs(api);
    stop();
    expect(cached()).toBeNull();
    expect(userCss()).toBeNull();
    expect(getPrefs()).toBeNull();
    expect(api.getPrefs).not.toHaveBeenCalled();
  });

  it("another user: A's prefs go before B's request is even answered", async () => {
    cache({ css: "a{}", text: "l" }, "A");
    bootPrefs();
    let answer!: (p: object) => void;
    const api = fakeApi(defaultConfig(), { getPrefs: vi.fn(() => new Promise((r) => (answer = r))) });
    const stop = watchPrefs(api);
    setPrefsUser("B");
    expect(api.getPrefs).toHaveBeenCalledTimes(1);
    expect(cached()).toBeNull();
    expect(userCss()).toBeNull();
    expect(getPrefs()).toBeNull();
    answer(owned({ text: "s" }, "B"));
    await vi.waitFor(() => expect(getPrefs()).toEqual({ text: "s" }));
    expect(cachedUser()).toBe("B");
    stop();
  });

  it("a fetch for A that lands after B signed in is dropped", async () => {
    let answer!: (p: object) => void;
    const api = fakeApi(defaultConfig(), { getPrefs: vi.fn(() => new Promise((r) => (answer = r))) });
    setPrefsUser("A");
    const pending = reconcilePrefs(api);
    setPrefsUser("B");
    answer(owned({ css: "a{}" }, "A"));
    await pending;
    expect(getPrefs()).toBeNull();
    expect(cached()).toBeNull();
  });

  it("safe mode keeps the user's own cache but not someone else's", () => {
    at("?safe=1");
    cache({ css: "a{}" }, "A");
    setPrefsUser("A");
    expect(cachedUser()).toBe("A");
    setPrefsUser("B");
    expect(cached()).toBeNull();
  });
});

describe("answers name their owner (cross-tab race)", () => {
  afterEach(() => onPrefsUserMismatch(null));

  it("a GET answered for another user is neither cached nor applied, and the user is re-resolved", async () => {
    cache({ text: "l" }, "A");
    bootPrefs();
    setPrefsUser("A");
    const resolve = vi.fn();
    onPrefsUserMismatch(resolve);
    const api = fakeApi(defaultConfig(), { getPrefs: vi.fn(async () => owned({ css: "b{}" }, "B")) });
    await reconcilePrefs(api);
    expect(resolve).toHaveBeenCalledTimes(1);
    expect(userCss()).toBeNull();
    expect(getPrefs()).toEqual({ text: "l" });
    expect(cached()).toEqual({ text: "l" });
    expect(cachedUser()).toBe("A");
    // The page learns B is signed in: A's prefs go, B's (now matching) answer is applied.
    setPrefsUser("B");
    await reconcilePrefs(api);
    expect(getPrefs()).toEqual({ css: "b{}" });
    expect(cachedUser()).toBe("B");
  });

  it("an answer without an owner is not trusted, and warns once", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    setPrefsUser("u");
    const resolve = vi.fn();
    onPrefsUserMismatch(resolve);
    const api = fakeApi(defaultConfig(), { getPrefs: vi.fn(async () => owned({ css: "x{}" }, null)) });
    await reconcilePrefs(api);
    expect(resolve).toHaveBeenCalled();
    expect(getPrefs()).toBeNull();
    expect(cached()).toBeNull();
    await reconcilePrefs(api);
    expect(warn.mock.calls.filter(([m]) => String(m).includes("X-Loquent-User"))).toHaveLength(1);
  });

  it("a save answered for another user is not cached", async () => {
    setPrefsUser("A");
    const resolve = vi.fn();
    onPrefsUserMismatch(resolve);
    const api = fakeApi(defaultConfig(), { putPrefs: vi.fn(async (p) => owned(p, "B")) });
    await expect(savePrefs(api, { text: "l" })).rejects.toBeInstanceOf(PrefsOwnerMismatch);
    expect(resolve).toHaveBeenCalledTimes(1);
    expect(cached()).toBeNull();
    expect(getPrefs()).toBeNull();
  });
});

describe("watchPrefs", () => {
  let state: DocumentVisibilityState = "visible";
  beforeEach(() => {
    state = "visible";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  });
  afterEach(() => {
    delete (document as unknown as Record<string, unknown>).visibilityState;
  });

  it("visibility change refetches", async () => {
    setPrefsUser("u");
    const api = fakeApi(defaultConfig(), { getPrefs: vi.fn(async () => owned({ text: "l" })) });
    const stop = watchPrefs(api);
    await vi.waitFor(() => expect(getPrefs()).toEqual({ text: "l" }));
    expect(api.getPrefs).toHaveBeenCalledTimes(1);

    state = "hidden";
    document.dispatchEvent(new Event("visibilitychange"));
    expect(api.getPrefs).toHaveBeenCalledTimes(1);

    // Another tab saved meanwhile: this tab picks the server prefs up when it is shown again.
    api.getPrefs.mockResolvedValueOnce(owned({ css: "a { color: red }" }));
    state = "visible";
    document.dispatchEvent(new Event("visibilitychange"));
    expect(api.getPrefs).toHaveBeenCalledTimes(2);
    await vi.waitFor(() => expect(getPrefs()).toEqual({ css: "a { color: red }" }));

    stop();
    document.dispatchEvent(new Event("visibilitychange"));
    expect(api.getPrefs).toHaveBeenCalledTimes(2);
  });

  it("a failing fetch is swallowed", async () => {
    setPrefsUser("u");
    const api = fakeApi(defaultConfig(), { getPrefs: vi.fn(async () => Promise.reject(new Error("401"))) });
    const stop = watchPrefs(api);
    await vi.waitFor(() => expect(api.getPrefs).toHaveBeenCalled());
    stop();
  });
});
