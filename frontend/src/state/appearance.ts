/**
 * The user's appearance prefs on the client: the localStorage cache, applying prefs and user
 * CSS to the page, reconciling with the server, Reset, and safe mode.
 *
 * - First paint: main.tsx applies the cached prefs before React renders, then reconciles with
 *   GET api/prefs. The server wins and the cache follows it.
 * - Another tab's save is picked up when this tab becomes visible or focused again. This
 *   module never PUTs on its own: only an explicit save (savePrefs) or Reset writes.
 * - `?safe=1` skips the cached and the server prefs and user CSS for that page load. It keeps
 *   the cache; Reset clears it. The developer brand, locks and custom.css still apply.
 * - A `?theme=` preview beats the theme pref and is never persisted (theme.ts).
 */
import { useSyncExternalStore } from "react";
import type { Api, AppConfig, Prefs } from "../api/client";
import { allowedThemes, applyAppearance, effectiveThemeId, PREFS_SHEET_ID, previewTheme, systemDark, type ThemePref } from "../theme";
import { THEMES, type ThemeId } from "../themes";
import { forbiddenCss } from "./userCss";

export type { Prefs };

/** The localStorage key of the cached prefs. */
export const PREFS_KEY = "lq-prefs";
/** The `<style>` holding the user's CSS: the last child of <body>, after branding/custom.css. */
export const USER_CSS_ID = "lq-user-css";

export type PrefsApi = Pick<Api, "getPrefs" | "putPrefs">;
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

/** The cached prefs, or null when there are none or storage is unavailable. */
export function loadCachedPrefs(): Prefs | null {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    return raw ? sanitize(JSON.parse(raw)) : null;
  } catch {
    return null;
  }
}

function writeCache(p: Prefs | null): void {
  try {
    if (p && Object.keys(p).length) localStorage.setItem(PREFS_KEY, JSON.stringify(p));
    else localStorage.removeItem(PREFS_KEY);
  } catch {
    /* storage unavailable: the server copy still holds */
  }
}

// ---------- current prefs (for React) ----------

let current: Prefs | null = null;
const listeners = new Set<() => void>();

export function getPrefs(): Prefs | null {
  return current;
}

export function setPrefs(p: Prefs | null): void {
  current = p;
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
function allowed(p: Prefs | null, cfg: PrefsConfig | null): Prefs | null {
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

/** Write the user CSS as text into <style id="lq-user-css">, kept as the last child of <body>. */
function writeUserCss(doc: Document, css: string): void {
  let style = doc.getElementById(USER_CSS_ID);
  if (css && forbiddenCss(css)) {
    if (!warned.has(css)) {
      warned.add(css);
      console.warn("loquent appearance: user CSS with @import, @layer or </style was not applied.");
    }
    css = "";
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

function commit(p: Prefs): void {
  writeCache(p);
  setPrefs(p);
}

/**
 * Fetch the server prefs; they win over the cache, which is rewritten. Concurrent calls share
 * one request, a call waits for a save or Reset in progress, and a response that a later save,
 * Reset or sign-out has overtaken is not applied. Rejects when the fetch fails (nothing
 * changes). In safe mode nothing is fetched.
 */
export function reconcilePrefs(api: PrefsApi): Promise<Prefs> {
  if (isSafeMode()) return Promise.resolve(current ?? {});
  if (inflight) return inflight;
  const mine = ++seq;
  const run: Promise<Prefs> = (async () => {
    if (pendingWrite) await pendingWrite.catch(() => {});
    const server = sanitize(await api.getPrefs()) ?? {};
    if (mine === seq) commit(server);
    return server;
  })().finally(() => {
    if (inflight === run) inflight = null;
  });
  inflight = run;
  return run;
}

/** Explicit save (the Appearance panel): PUT the whole set, then cache and apply the result. */
export async function savePrefs(api: PrefsApi, p: Prefs): Promise<Prefs> {
  const mine = ++seq;
  inflight = null;
  const write = api.putPrefs(p);
  pendingWrite = write;
  try {
    const server = sanitize(await write) ?? {};
    if (mine === seq) commit(server);
    return server;
  } finally {
    if (pendingWrite === write) pendingWrite = null;
  }
}

/**
 * Reset appearance: clear the cache and the applied prefs and user CSS at once (so it works
 * even when the request fails), then PUT `{}` to clear the server copy. Works in safe mode.
 */
export async function resetAppearance(api: PrefsApi): Promise<void> {
  ++seq;
  inflight = null;
  commit({});
  if (typeof document !== "undefined") removeUserSheets(document);
  const write = api.putPrefs({});
  pendingWrite = write;
  try {
    await write;
  } finally {
    if (pendingWrite === write) pendingWrite = null;
  }
}

/** Sign-out: drop the cached and applied prefs so the next person doesn't get them. */
export function forgetPrefs(): void {
  ++seq;
  inflight = null;
  writeCache(null);
  setPrefs(null);
  if (typeof document !== "undefined") removeUserSheets(document);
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

/** Reconcile with the watched API (after sign-in); a no-op when nothing is watched. */
export async function refreshPrefs(): Promise<void> {
  if (!watchedApi) return;
  await reconcilePrefs(watchedApi).catch(() => {});
}
