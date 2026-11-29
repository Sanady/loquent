/**
 * The user's appearance prefs on the client: the localStorage cache, applying prefs and user
 * CSS to the page, reconciling with the server, Reset, and safe mode.
 *
 * - The cache is per user: `{userId, prefs, gates}` under one key (one browser, one cached user).
 *   Prefs apply only for the user they belong to (Ruling Q25): never on the login screen, and
 *   once the signed-in user is known (setPrefsUser), a cache or in-memory set owned by anyone
 *   else is dropped before anything of theirs could show. `gates` are the settings last seen
 *   (allow_user_prefs, allow_user_css, lock_tokens), applied to the cache at first paint.
 * - First paint: main.tsx applies the cached prefs before React renders (bootPrefs), only when
 *   the cache names its user; then, once the user is known, GET api/prefs. The server wins and
 *   the cache follows it.
 * - Another tab's save is picked up when this tab becomes visible or focused again. This
 *   module never PUTs on its own: only an explicit save (savePrefs) or Reset writes.
 * - `?safe=1` skips the cached and the server prefs and user CSS for that page load. It keeps
 *   the cache; Reset clears it. The developer brand, locks and custom.css still apply.
 * - A `?theme=` preview beats the theme pref and is never persisted (theme.ts).
 */
import { useSyncExternalStore } from "react";
import type { Api, AppConfig, OwnedPrefs, Prefs } from "../api/client";
import { allowedThemes, applyAppearance, effectiveThemeId, PREFS_SHEET_ID, previewTheme, systemDark, type ThemePref } from "../theme";
import { THEMES, type ThemeId } from "../themes";
import { forbiddenCss } from "./userCss";

export type { Prefs };

/** The localStorage key of the cached prefs. */
export const PREFS_KEY = "lq-prefs";
/** The `<style>` holding the user's CSS: the last child of <body>, after branding/custom.css. */
export const USER_CSS_ID = "lq-user-css";

export type PrefsApi = Pick<Api, "getPrefs" | "putPrefs" | "deletePrefs">;

/** savePrefs rejects with this when the server answered for a user other than this page's. */
export class PrefsOwnerMismatch extends Error {
  constructor() {
    super("prefs_user_mismatch");
    this.name = "PrefsOwnerMismatch";
  }
}
/** The config keys prefs depend on; null before the config has loaded. */
export type PrefsConfig = Partial<Pick<AppConfig, "default_theme" | "themes" | "allow_user_css" | "allow_user_prefs" | "lock_tokens">>;

export interface ApplyOptions {
  /** The root element (default <html>). */
  el?: HTMLElement;
  /** A session-only theme choice (not stored); it beats the pref, a `?theme=` preview beats it. */
  theme?: ThemePref;
  /** The OS dark preference (default: read now). */
  dark?: boolean;
  /** The page query (default: location.search). */
  search?: string;
}

const search = () => (typeof window === "undefined" ? "" : window.location.search);

/** `?safe=1`: this page load ignores the user's prefs and CSS. */
export function isSafeMode(query: string = search()): boolean {
  return new URLSearchParams(query).get("safe") === "1";
}

// ---------- shape and cache ----------

const THEME_PREFS: readonly string[] = ["system", ...THEMES];

/** Keep only well-typed known keys; null for anything that is not a plain object. */
function sanitize(raw: unknown): Prefs | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  const out: Prefs = {};
  if (typeof r.theme === "string" && THEME_PREFS.includes(r.theme)) out.theme = r.theme as ThemePref;
  if (typeof r.accent === "string" && r.accent.trim()) out.accent = r.accent;
  if (r.text === "s" || r.text === "m" || r.text === "l") out.text = r.text;
  if (r.density === "comfortable" || r.density === "compact") out.density = r.density;
  if (typeof r.css === "string" && r.css) out.css = r.css;
  return out;
}

/** The settings that limit prefs, as last seen (cached with the prefs for first paint). */
export interface Gates {
  allow_user_prefs: boolean;
  allow_user_css: boolean;
  lock_tokens: string[];
}

/** The cache entry: whose prefs, the prefs, and the gates seen when they were written. */
export interface CachedPrefs {
  userId: string;
  prefs: Prefs;
  gates: Gates;
}

/** Until a config says otherwise: nothing allowed beyond what the prefs themselves carry. */
const CLOSED: Gates = { allow_user_prefs: false, allow_user_css: false, lock_tokens: [] };

function sanitizeGates(raw: unknown): Gates {
  if (!raw || typeof raw !== "object") return CLOSED;
  const g = raw as Record<string, unknown>;
  return {
    allow_user_prefs: g.allow_user_prefs === true,
    allow_user_css: g.allow_user_css === true,
    lock_tokens: Array.isArray(g.lock_tokens) ? g.lock_tokens.filter((t): t is string => typeof t === "string") : [],
  };
}

/** The cache entry, or null when there is none, it names no user, or storage is unavailable. */
export function loadCache(): CachedPrefs | null {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    if (!raw) return null;
    const c = JSON.parse(raw) as Record<string, unknown> | null;
    if (!c || typeof c !== "object" || typeof c.userId !== "string" || !c.userId) return null;
    const prefs = sanitize(c.prefs);
    return prefs ? { userId: c.userId, prefs, gates: sanitizeGates(c.gates) } : null;
  } catch {
    return null;
  }
}

/** The cached prefs, limited by the cached gates; null without a cache entry that names its user. */
export function loadCachedPrefs(): Prefs | null {
  const c = loadCache();
  return c ? allowed(c.prefs, c.gates) : null;
}

function writeCache(userId: string | null, p: Prefs | null): void {
  try {
    if (userId && p && Object.keys(p).length) localStorage.setItem(PREFS_KEY, JSON.stringify({ userId, prefs: p, gates: gates ?? CLOSED }));
    else localStorage.removeItem(PREFS_KEY);
  } catch {
    /* storage unavailable: the server copy still holds */
  }
}

// ---------- current prefs (for React) ----------

let current: Prefs | null = null;
/** Whose prefs `current` (and the cache) are; null when nobody's. */
let owner: string | null = null;
/** The signed-in user: undefined while unknown, null when nobody is signed in. */
let user: string | null | undefined = undefined;
/** The settings last seen in a config. */
let gates: Gates | null = null;
const listeners = new Set<() => void>();

export function getPrefs(): Prefs | null {
  return current;
}

/** Whose the in-memory prefs are (null with none). */
export function prefsOwner(): string | null {
  return owner;
}

/** Set the in-memory prefs (and, when given, whose they are). Nothing is cached or applied. */
export function setPrefs(p: Prefs | null, ownerId: string | null = owner): void {
  current = p;
  owner = p ? ownerId : null;
  for (const fn of [...listeners]) fn();
}

export function subscribePrefs(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/** The current prefs, re-rendering when they change. */
export function usePrefs(): Prefs | null {
  return useSyncExternalStore(subscribePrefs, getPrefs, getPrefs);
}

// ---------- applying ----------

/** What the current settings allow of `p` (the client copy of the server's GET filter). */
function allowed(p: Prefs | null, cfg: PrefsConfig | Gates | null): Prefs | null {
  if (!p || !cfg) return p;
  if (cfg.allow_user_prefs === false) return null;
  const out = { ...p };
  if (cfg.allow_user_css === false) delete out.css;
  if (cfg.lock_tokens?.includes("accent")) delete out.accent;
  return out;
}

const effective = (p: Prefs | null, cfg: PrefsConfig | null, query: string) => (isSafeMode(query) ? null : allowed(p, cfg));

/** The theme the page shows: `?theme=` preview > session choice > pref > default. */
export function prefsThemeId(p: Prefs | null, cfg: PrefsConfig | null, brand: Record<string, string> | null, opts: ApplyOptions = {}): ThemeId {
  const query = opts.search ?? search();
  const prefs = effective(p, cfg, query);
  const themes = allowedThemes(cfg?.themes);
  const preview = previewTheme(query, themes);
  return effectiveThemeId(preview, opts.theme ?? prefs?.theme, { default_theme: cfg?.default_theme, themes, brand }, opts.dark ?? systemDark());
}

/** Warn once per distinct refusal: applyPrefs runs on every render. */
const warned = new Set<string>();
/** The last user CSS that passed the check: applyPrefs runs on every render, the scan once. */
let acceptedCss: string | null = null;

/** Write the user CSS as text into <style id="lq-user-css">, kept as the last child of <body>. */
function writeUserCss(doc: Document, css: string): void {
  let style = doc.getElementById(USER_CSS_ID);
  if (css && css !== acceptedCss) {
    if (forbiddenCss(css)) {
      if (!warned.has(css)) {
        warned.add(css);
        console.warn("loquent appearance: user CSS with @import, @layer, @property, a NUL or </style was not applied.");
      }
      css = "";
    } else acceptedCss = css;
  }
  if (!css) {
    style?.remove();
    return;
  }
  if (!(style instanceof HTMLStyleElement)) {
    style?.remove();
    style = doc.createElement("style");
    style.id = USER_CSS_ID;
  }
  // Last in <body>, so it follows the developer's branding/custom.css link (index.html) and
  // wins on equal specificity. Re-appended if anything was added after it.
  const parent = doc.body ?? doc.documentElement;
  if (parent.lastElementChild !== style) parent.appendChild(style);
  if (style.textContent !== css) style.textContent = css;
}

function noteGates(cfg: PrefsConfig): void {
  gates = { allow_user_prefs: cfg.allow_user_prefs !== false, allow_user_css: cfg.allow_user_css !== false, lock_tokens: [...(cfg.lock_tokens ?? [])] };
}

function removeUserSheets(doc: Document): void {
  doc.getElementById(USER_CSS_ID)?.remove();
  doc.getElementById(PREFS_SHEET_ID)?.remove();
}

/**
 * Apply prefs to the page: the theme, text size and density root attributes, the accent family
 * in `<style id="lq-prefs">` (@layer lq.prefs) and the user CSS in `<style id="lq-user-css">`,
 * together with the developer brand and locks (applyAppearance). `cfg` may be null before the
 * config has loaded (first paint from the cache). In safe mode the prefs are ignored. Nothing
 * here persists anything.
 */
export function applyPrefs(p: Prefs | null, cfg: PrefsConfig | null, brand: Record<string, string> | null, opts: ApplyOptions = {}): void {
  if (cfg) noteGates(cfg);
  const el = opts.el ?? document.documentElement;
  const prefs = effective(p, cfg, opts.search ?? search());
  const theme = prefsThemeId(p, cfg, brand, opts);
  applyAppearance({ theme, accent: prefs?.accent, text: prefs?.text, density: prefs?.density }, brand, el, cfg?.lock_tokens ?? []);
  writeUserCss(el.ownerDocument, prefs?.css ?? "");
}

// ---------- server ----------

/** Bumped by every write and reconcile: an older response never overwrites a newer state. */
let seq = 0;
let inflight: Promise<Prefs> | null = null;
let pendingWrite: Promise<unknown> | null = null;

let resolveUser: (() => unknown) | null = null;

/** Saves and Resets in flight: the panel keeps a Save and a Reset from racing (M5). */
const writing = { save: 0, reset: 0 };
const writeListeners = new Set<() => void>();
const subscribeWrites = (fn: () => void) => {
  writeListeners.add(fn);
  return () => void writeListeners.delete(fn);
};
function track(kind: keyof typeof writing, write: Promise<unknown>): void {
  const step = (by: number) => {
    writing[kind] = Math.max(0, writing[kind] + by);
    for (const fn of [...writeListeners]) fn();
  };
  step(1);
  const done = () => step(-1);
  write.then(done, done);
}
const isSaving = () => writing.save > 0;
const isResetting = () => writing.reset > 0;

/** True while a save is in flight, re-rendering when that changes. */
export function useSaving(): boolean {
  return useSyncExternalStore(subscribeWrites, isSaving, isSaving);
}

/** True while a Reset is in flight, re-rendering when that changes. */
export function useResetting(): boolean {
  return useSyncExternalStore(subscribeWrites, isResetting, isResetting);
}

/**
 * What to do when a prefs answer belongs to someone other than the user this page holds (the
 * session changed under it, e.g. another tab signed in as someone else): re-resolve who is
 * signed in (App passes the store's init, whose me() then calls setPrefsUser).
 */
export function onPrefsUserMismatch(fn: (() => unknown) | null): void {
  resolveUser = fn;
}

/**
 * The prefs of an answer, when it belongs to the user this page holds. Otherwise null: the
 * answer is neither cached nor applied, and the signed-in user is re-resolved.
 */
let warnedNoOwner = false;

function ownAnswer(answer: OwnedPrefs): Prefs | null {
  if (typeof user === "string" && answer.user === user) return sanitize(answer.prefs) ?? {};
  if (answer.user === null && !warnedNoOwner) {
    // A proxy that drops response headers, or a server without it: prefs can't be trusted.
    warnedNoOwner = true;
    console.warn("loquent appearance: the prefs answer has no X-Loquent-User header; ignored.");
  }
  resolveUser?.();
  return null;
}

/** Store the server's answer for the signed-in user: memory and cache. */
function commit(p: Prefs): void {
  const who = typeof user === "string" ? user : null;
  writeCache(who, p);
  setPrefs(p, who);
}

/** Drop the prefs from memory and page (anything in flight is ignored when it lands). */
function clearMemory(): void {
  ++seq;
  inflight = null;
  setPrefs(null, null);
  if (typeof document !== "undefined") removeUserSheets(document);
}

/** ...and from the cache. */
function clearPrefs(): void {
  clearMemory();
  writeCache(null, null);
}

/** The user a cache entry names: a string, null for an entry naming nobody, undefined for none. */
function cachedOwner(): string | null | undefined {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    if (!raw) return undefined;
    const c = JSON.parse(raw) as { userId?: unknown } | null;
    return c && typeof c.userId === "string" && c.userId ? c.userId : null;
  } catch {
    return null;
  }
}

/**
 * Fetch the server prefs; they win over the cache, which is rewritten. Concurrent calls share
 * one request, a call waits for a save or Reset in progress, and a response that a later save,
 * Reset or sign-out has overtaken is not applied. Rejects when the fetch fails (nothing
 * changes). In safe mode nothing is fetched.
 *
 * Render getPrefs()/usePrefs(), never this return value: when the answer was overtaken or
 * belongs to another user, the value returned is not what the page applies.
 */
export function reconcilePrefs(api: PrefsApi): Promise<Prefs> {
  // Safe mode fetches nothing; nor does anything run before the signed-in user is known.
  if (isSafeMode() || typeof user !== "string") return Promise.resolve(current ?? {});
  if (inflight) return inflight;
  const mine = ++seq;
  const run: Promise<Prefs> = (async () => {
    if (pendingWrite) await pendingWrite.catch(() => {});
    const answer = await api.getPrefs();
    if (mine !== seq) return sanitize(answer.prefs) ?? {};
    const server = ownAnswer(answer);
    if (server === null) return current ?? {};
    commit(server);
    return server;
  })().finally(() => {
    if (inflight === run) inflight = null;
  });
  inflight = run;
  return run;
}

/**
 * Explicit save (the Appearance panel): PUT the whole set, then cache and apply the result.
 * Rejects with PrefsOwnerMismatch when the server answered for another user (nothing is
 * cached or applied; the signed-in user is re-resolved), and with the ApiError of a refused
 * PUT. Render getPrefs()/usePrefs(), never the return value: a save overtaken by a later save,
 * Reset or sign-out returns the server's answer without applying it.
 */
export async function savePrefs(api: PrefsApi, p: Prefs): Promise<Prefs> {
  const mine = ++seq;
  inflight = null;
  const write = api.putPrefs(p);
  pendingWrite = write;
  track("save", write);
  try {
    const answer = await write;
    if (mine !== seq) return sanitize(answer.prefs) ?? {};
    const server = ownAnswer(answer);
    if (server === null) throw new PrefsOwnerMismatch();
    commit(server);
    return server;
  } finally {
    if (pendingWrite === write) pendingWrite = null;
  }
}

/**
 * Reset appearance: clear the cache and the applied prefs and user CSS at once (so it works
 * even when the request fails), then DELETE api/prefs to clear the server copy (not
 * rate-limited, so recovery always works). Works in safe mode.
 */
export async function resetAppearance(api: PrefsApi): Promise<void> {
  clearPrefs();
  setPrefs({}, typeof user === "string" ? user : null);
  const write = api.deletePrefs();
  pendingWrite = write;
  track("reset", write);
  try {
    await write;
  } finally {
    if (pendingWrite === write) pendingWrite = null;
  }
}

/**
 * Load the prefs again after a failed load (the panel's Try again). When nobody is known to be
 * signed in (the user check failed), it first finds out who is (the function onPrefsUserMismatch
 * registered), then fetches. Resolves either way: read getPrefs() for the outcome (still null:
 * still not loaded).
 */
export async function retryPrefs(api: PrefsApi): Promise<void> {
  try {
    if (user === null && resolveUser) await resolveUser();
    await reconcilePrefs(api);
  } catch {
    /* getPrefs() stays null: the caller says so */
  }
}

/** Drop the cached and applied prefs and forget who is signed in (tests, and a full reset). */
export function forgetPrefs(): void {
  clearPrefs();
  user = undefined;
  gates = null;
  pendingWrite = null;
  writing.save = writing.reset = 0;
}

/**
 * The signed-in user is now known (`null`: nobody, e.g. the login screen after an expired
 * session). Prefs and a cache owned by anyone else are dropped at once, so they never show for
 * this user (or on the login screen); then, for a user, the server prefs are fetched.
 */
export function setPrefsUser(id: string | null): void {
  user = id;
  if (id === null || owner !== id) clearMemory();
  // The cache goes too unless it is this user's (in safe mode as well: safe mode keeps only
  // the user's own cache).
  const cachedFor = cachedOwner();
  if (cachedFor !== undefined && (id === null || cachedFor !== id)) writeCache(null, null);
  if (id !== null && watchedApi) void reconcilePrefs(watchedApi).catch(() => {});
}

/**
 * First paint, before React renders and before the config or user are known: apply the cached
 * prefs, limited by the cached gates, when the cache names its user. Skipped in safe mode.
 */
export function bootPrefs(): void {
  if (isSafeMode()) return;
  const c = loadCache();
  if (!c) return;
  const prefs = allowed(c.prefs, c.gates);
  setPrefs(prefs, c.userId);
  // The cached gates stand in for the config until it loads (the locks included).
  applyPrefs(prefs, { ...c.gates, lock_tokens: c.gates.lock_tokens as PrefsConfig["lock_tokens"] }, null);
}

let watchedApi: PrefsApi | null = null;

/**
 * Reconcile now, and again whenever the page becomes visible or focused (another tab may have
 * saved). Fetch errors are ignored (signed out, offline): the cache stays. Returns a stop
 * function. Does nothing in safe mode.
 */
export function watchPrefs(api: PrefsApi, doc: Document = document): () => void {
  if (isSafeMode()) return () => {};
  watchedApi = api;
  const run = () => void reconcilePrefs(api).catch(() => {});
  const onVisible = () => {
    if (doc.visibilityState === "visible") run();
  };
  const win = doc.defaultView;
  doc.addEventListener("visibilitychange", onVisible);
  win?.addEventListener("focus", run);
  run();
  return () => {
    doc.removeEventListener("visibilitychange", onVisible);
    win?.removeEventListener("focus", run);
    if (watchedApi === api) watchedApi = null;
  };
}


