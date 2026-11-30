import { useCallback, useEffect, useId, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { ApiError, type AppConfig } from "../api/client";
import { loadThemeFonts } from "../fonts";
import { part } from "../parts";
import {
  getPrefs,
  PrefsOwnerMismatch,
  reconcilePrefs,
  resetAppearance,
  retryPrefs,
  savePrefs,
  usePrefs,
  useResetting,
  useSaving,
  type Prefs,
  type PrefsApi,
} from "../state/appearance";
import { forbiddenCss } from "../state/userCss";
import { allowedThemes, parseColor, resolveThemeId, type Density, type TextSize, type ThemePref } from "../theme";
import { THEME_LABEL, THEME_TOKENS, type ThemeId } from "../themes";
import { IconShield, IconX } from "./icons";

/**
 * The Appearance panel: a modal side sheet where a chat user picks a theme, an accent, text
 * size, density and personal CSS, and can reset all of it.
 *
 * - Everything is a draft until Save. The draft previews live (choices at once, custom CSS
 *   300 ms after typing stops) through `onPreview`; closing without saving reverts to the
 *   saved prefs. Nothing here writes except Save (savePrefs) and Reset (resetAppearance).
 * - The saved prefs are read from the store (usePrefs/getPrefs), never from the return value
 *   of savePrefs or reconcilePrefs (a stale answer is returned but not applied).
 * - In safe mode (`?safe=1`) the saved prefs are not loaded, so the panel offers Reset only:
 *   a Save from an empty draft would overwrite the real prefs.
 * - Opened from the shortcut, the user's CSS is paused while the panel is open (`cssPaused`,
 *   Ruling Q32): a note says so, and editing the CSS resumes it (`onResumeCss`) when the edit
 *   previews.
 * - A Save and a Reset never race: Reset is disabled while a save is in flight, Save while a
 *   Reset is.
 */

/** How long custom CSS waits after the last keystroke before it previews. */
export const CSS_PREVIEW_MS = 300;

/** The preset accents: hues that read as distinct in all four themes. */
export const ACCENTS: readonly { name: string; value: string }[] = [
  { name: "Blue", value: "#2563eb" },
  { name: "Violet", value: "#7c3aed" },
  { name: "Rose", value: "#e11d48" },
  { name: "Orange", value: "#ea580c" },
  { name: "Green", value: "#16a34a" },
  { name: "Teal", value: "#0d9488" },
];

const TEXT_SIZES: readonly { value: TextSize; label: string }[] = [
  { value: "s", label: "Small" },
  { value: "m", label: "Medium" },
  { value: "l", label: "Large" },
];
const DENSITIES: readonly { value: Density; label: string }[] = [
  { value: "comfortable", label: "Comfortable" },
  { value: "compact", label: "Compact" },
];

export type PanelSection = "top" | "reset";

type PanelConfig = Pick<AppConfig, "themes" | "default_theme" | "allow_user_css" | "lock_tokens" | "max_user_css_kb">;

const isMac = () => typeof navigator !== "undefined" && /mac|iphone|ipad/i.test(navigator.platform || navigator.userAgent);

/** The draft as it would be stored: defaults and anything the settings don't allow are left out. */
export function normalizePrefs(p: Prefs, cfg: { allow_user_css: boolean; lock_tokens: readonly string[] }): Prefs {
  const out: Prefs = {};
  if (p.theme) out.theme = p.theme;
  if (p.accent?.trim() && !cfg.lock_tokens.includes("accent")) out.accent = p.accent.trim();
  if (p.text && p.text !== "m") out.text = p.text;
  if (p.density && p.density !== "comfortable") out.density = p.density;
  if (p.css?.trim() && cfg.allow_user_css) out.css = p.css;
  return out;
}

const KEYS = ["theme", "accent", "text", "density", "css"] as const;
const samePrefs = (a: Prefs, b: Prefs) => KEYS.every((k) => (a[k] ?? "") === (b[k] ?? ""));

const utf8 = new TextEncoder();
export const cssBytes = (css: string) => utf8.encode(css).length;

/** "640 B", "1.5 KB". */
export function formatBytes(n: number): string {
  return n < 1024 ? `${n} B` : `${(n / 1024).toFixed(1)} KB`;
}

const CSS_FORBIDDEN = "Custom CSS can't use @import, @layer, @property or a closing </style> tag.";
const cssTooLarge = (kb: number) => `Custom CSS is over the ${kb} KB limit.`;

/** A refused save in plain words; `css` when it is about the custom CSS. */
export function saveErrorMessage(e: unknown, maxKb: number): { text: string; css?: boolean; reload?: boolean } {
  if (e instanceof PrefsOwnerMismatch) return { text: "You were signed out or switched accounts in another tab. Reload to continue.", reload: true };
  if (!(e instanceof ApiError)) return { text: "Couldn't save your appearance. Check your connection and try again." };
  if (e.status === 429) return { text: "Too many changes — try again in a moment." };
  if (e.status === 401) return { text: "You were signed out. Sign in again to save your appearance.", reload: true };
  if (e.code === "csrf") return { text: "Your session expired. Reload the page and try again.", reload: true };
  switch (e.reason) {
    case "css_too_large":
      return { text: cssTooLarge(maxKb), css: true };
    case "css_forbidden":
      return { text: CSS_FORBIDDEN, css: true };
    case "theme_not_allowed":
      return { text: "That theme isn't available any more. Pick another one." };
    case "prefs_disabled":
      return { text: "Personal appearance settings are turned off for this app." };
    case "accent_invalid":
      return { text: "That accent isn't a color the app can use. Pick another one." };
    case "accent_locked":
      return { text: "This app sets the accent color, so it can't be changed." };
    case "invalid":
      return { text: "Some of these settings weren't accepted. Reload the page and try again." };
  }
  return { text: "Couldn't save your appearance. Try again." };
}

/** `#rrggbb` for a color input (which takes nothing else), or null. */
function toHex(color: string | undefined): string | null {
  const rgb = color ? parseColor(color) : null;
  return rgb ? `#${rgb.map((c) => Math.round(c).toString(16).padStart(2, "0")).join("")}` : null;
}

/** The light and dark themes "system" switches between. */
const systemPair = (themes: ThemeId[]) => [resolveThemeId("system", { themes }, false), resolveThemeId("system", { themes }, true)] as const;

/** A tiny chat window drawn with one theme's own tokens (data-lq-theme scopes them here). */
function Thumb({ theme }: { theme: ThemeId }) {
  return (
    <span className="lq-thumb" data-lq-theme={theme}>
      <span className="lq-thumb-side">
        <span className="lq-thumb-chip is-active" />
        <span className="lq-thumb-chip" />
        <span className="lq-thumb-chip" />
      </span>
      <span className="lq-thumb-main">
        <span className="lq-thumb-aa">Aa</span>
        <span className="lq-thumb-bubble" />
        <span className="lq-thumb-line" />
        <span className="lq-thumb-line is-short" />
        <span className="lq-thumb-composer">
          <span className="lq-thumb-send" />
        </span>
      </span>
    </span>
  );
}

function focusables(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>("button, input, textarea, select, a[href], [tabindex]:not([tabindex='-1'])")].filter(
    (el) => !(el as HTMLButtonElement).disabled && !el.closest("[inert]") && !el.closest("fieldset:disabled"),
  );
}

export interface AppearancePanelProps {
  api: PrefsApi;
  config: PanelConfig;
  /** The theme the page shows now (for the "Theme default" accent swatch). */
  theme: ThemeId;
  /** The brand accent (config.theme.accent), which is the default accent when set. */
  brandAccent?: string;
  /** An active `?theme=` preview: the theme cards are disabled while it lasts (Ruling Q23). */
  preview: ThemeId | null;
  safe: boolean;
  /** Where to open: the top, or scrolled to Reset (the shortcut). `nonce` re-runs it. */
  at: PanelSection;
  nonce?: number;
  /** The user's CSS is paused while the panel is open (opened from the shortcut). */
  cssPaused?: boolean;
  /** The user edited the CSS and the edit now previews: stop pausing it. */
  onResumeCss?: () => void;
  /** Show the draft on the page (null: back to the saved prefs). Never saves. */
  onPreview: (p: Prefs | null) => void;
  onClose: () => void;
}

export function AppearancePanel({
  api,
  config,
  theme,
  brandAccent,
  preview,
  safe,
  at,
  nonce = 0,
  cssPaused = false,
  onResumeCss,
  onPreview,
  onClose,
}: AppearancePanelProps) {
  const id = useId();
  const saved = usePrefs();
  const themes = allowedThemes(config.themes);
  const lockedAccent = config.lock_tokens.includes("accent");
  const cfg = useMemo(() => ({ allow_user_css: config.allow_user_css, lock_tokens: config.lock_tokens as string[] }), [config.allow_user_css, config.lock_tokens]);
  const maxKb = config.max_user_css_kb;

  // The draft starts from the saved prefs; `base` is what it started from.
  const [base, setBase] = useState<Prefs>(() => getPrefs() ?? {});
  const [draft, setDraft] = useState<Prefs>(base);
  const [busy, setBusy] = useState(false);
  const saving = useSaving();
  const resetting = useResetting();
  // `retry`: the prefs couldn't be loaded; the message offers Try again.
  const [status, setStatus] = useState<{ kind: "ok" | "error" | "loading"; text: string; reload?: boolean; retry?: boolean } | null>(null);
  const [cssError, setCssError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [resetNote, setResetNote] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  // Escape or a scrim click with unsaved changes asks first (Ruling Q31); Cancel and × don't.
  const [discarding, setDiscarding] = useState(false);

  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const resetRef = useRef<HTMLElement>(null);
  const resetButtonRef = useRef<HTMLButtonElement>(null);
  const keepRef = useRef<HTMLButtonElement>(null);
  const keepEditingRef = useRef<HTMLButtonElement>(null);
  const beforeDiscard = useRef<HTMLElement | null>(null);
  const cssTyped = useRef(false);
  const wasConfirming = useRef(false);
  const wasDiscarding = useRef(false);

  // Load the saved prefs when they aren't in memory yet (never in safe mode: they are skipped).
  // When that fails, or nobody is known to be signed in, say so and offer Try again rather
  // than loading forever (Save stays off meanwhile: an empty draft must not overwrite them).
  const loaded = safe || saved !== null;
  const load = useCallback(
    (retry: boolean) => {
      let live = true;
      setStatus({ kind: "loading", text: "Loading your appearance…" });
      void (retry ? retryPrefs(api) : reconcilePrefs(api))
        .catch(() => {})
        .then(() => {
          if (live && getPrefs() === null) setStatus({ kind: "error", text: "Couldn't load your appearance.", retry: true });
        });
      return () => void (live = false);
    },
    [api],
  );
  useEffect(() => {
    if (safe || saved !== null) return;
    return load(false);
  }, [load, safe, saved]);

  // The saved prefs changed under the panel (loaded, another tab, a save): an untouched draft
  // follows them; an edited one keeps the user's edits.
  useEffect(() => {
    if (saved === null) return;
    setStatus((s) => (s?.kind === "loading" || s?.retry ? null : s));
    if (samePrefs(base, saved)) return;
    if (samePrefs(normalizePrefs(draft, cfg), normalizePrefs(base, cfg))) setDraft(saved);
    setBase(saved);
  }, [saved, base, draft, cfg]);

  // Live preview of the draft: choices at once, typed CSS once typing pauses.
  const previewed = useRef(false);
  useEffect(() => {
    if (safe) return;
    const same = samePrefs(normalizePrefs(draft, cfg), normalizePrefs(base, cfg));
    if (same && !previewed.current) return;
    const show = () => {
      previewed.current = true;
      onPreview(same ? null : normalizePrefs(draft, cfg));
      // An edit to a paused CSS resumes it, with the edit (never the saved CSS in between).
      if (cssTyped.current) onResumeCss?.();
      if (draft.css && forbiddenCss(draft.css)) setCssError(CSS_FORBIDDEN);
    };
    if (!cssTyped.current) return show();
    const t = setTimeout(show, CSS_PREVIEW_MS);
    return () => clearTimeout(t);
  }, [draft, base, cfg, safe, onPreview, onResumeCss]);

  // Open: fonts for the thumbnails; focus moves in (to Reset when asked) and Reset scrolls into view.
  const themeKey = themes.join(" ");
  useEffect(() => {
    for (const t of themeKey.split(" ") as ThemeId[]) loadThemeFonts(t).catch(() => {});
  }, [themeKey]);
  useEffect(() => {
    if (at === "reset") {
      resetRef.current?.scrollIntoView?.({ block: "nearest" });
      (resetButtonRef.current ?? keepRef.current)?.focus({ preventScroll: true });
    } else closeRef.current?.focus();
  }, [at, nonce]);

  // The confirm takes focus; cancelling it hands focus back to the Reset button.
  useEffect(() => {
    if (confirming) keepRef.current?.focus();
    else if (wasConfirming.current) resetButtonRef.current?.focus();
    wasConfirming.current = confirming;
  }, [confirming]);

  const dirty = !samePrefs(normalizePrefs(draft, cfg), normalizePrefs(base, cfg));

  // Escape and the scrim close the panel, but never silently drop unsaved changes: with a
  // dirty draft they ask first, inside the panel.
  const requestClose = useCallback(() => {
    if (!dirty) return onClose();
    beforeDiscard.current = document.activeElement instanceof HTMLElement && dialogRef.current?.contains(document.activeElement) ? document.activeElement : null;
    setDiscarding(true);
  }, [dirty, onClose]);

  // The discard confirm takes focus; "Keep editing" hands it back to where it was.
  useEffect(() => {
    if (discarding) keepEditingRef.current?.focus();
    else if (wasDiscarding.current) (beforeDiscard.current?.isConnected ? beforeDiscard.current : closeRef.current)?.focus();
    wasDiscarding.current = discarding;
  }, [discarding]);

  // Escape backs out of an open confirm, else closes (asking first when there are unsaved
  // changes), wherever focus is. Not while an input method is composing.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || e.isComposing) return;
      e.preventDefault();
      if (discarding) setDiscarding(false);
      else if (confirming) setConfirming(false);
      else requestClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [confirming, discarding, requestClose]);

  // Tab stays inside the dialog.
  const onKeyDown = useCallback((e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Tab" || !dialogRef.current) return;
    const items = focusables(dialogRef.current);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (e.shiftKey && (active === first || !dialogRef.current.contains(active))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && (active === last || !dialogRef.current.contains(active))) {
      e.preventDefault();
      first.focus();
    }
  }, []);

  const change = (patch: Prefs, typed = false) => {
    cssTyped.current = typed;
    if (typed) setCssError(null);
    setStatus((s) => (s?.kind === "loading" || s?.retry ? s : null));
    setDiscarding(false);
    setDraft((d) => ({ ...d, ...patch }));
  };
  const css = draft.css ?? "";
  const bytes = cssBytes(css);
  const over = bytes > maxKb * 1024;

  async function save() {
    setStatus(null);
    setResetNote(null);
    const body = normalizePrefs(draft, cfg);
    if (body.css && cssBytes(body.css) > maxKb * 1024) return setCssError(cssTooLarge(maxKb));
    if (body.css && forbiddenCss(body.css)) return setCssError(CSS_FORBIDDEN);
    setCssError(null);
    setBusy(true);
    try {
      await savePrefs(api, body);
      // What the page shows is the store's copy, not the answer (Task 9: a stale answer is
      // returned but not applied).
      const now = getPrefs() ?? {};
      cssTyped.current = false;
      setBase(now);
      setDraft(now);
      onPreview(null);
      setStatus({ kind: "ok", text: "Saved." });
      // Save is disabled now (nothing left to save): focus would fall to <body>.
      closeRef.current?.focus();
    } catch (e) {
      const m = saveErrorMessage(e, maxKb);
      if (m.css) setCssError(m.text);
      else setStatus({ kind: "error", text: m.text, reload: m.reload });
    } finally {
      setBusy(false);
    }
  }

  async function reset() {
    setConfirming(false);
    setStatus(null);
    setCssError(null);
    const done = resetAppearance(api); // clears this page and the cache at once
    cssTyped.current = false;
    setBase({});
    setDraft({});
    onPreview(null);
    try {
      await done;
      setResetNote({ kind: "ok", text: "Appearance reset." });
    } catch {
      setResetNote({ kind: "error", text: "Reset on this device, but the saved copy couldn't be cleared. Try again." });
    }
  }

  const themeChoice: ThemePref = draft.theme ?? (config.default_theme !== "system" && themes.includes(config.default_theme) ? config.default_theme : "system");
  const [lightPair, darkPair] = systemPair(themes);
  const defaultAccent = brandAccent ?? THEME_TOKENS[theme].accent;
  const accentPreset = ACCENTS.find((a) => a.value === draft.accent?.toLowerCase());
  const customAccent = !!draft.accent && !accentPreset;
  const shortcut = isMac() ? "⌘ Shift ." : "Ctrl Shift .";

  const ids = {
    title: `${id}-title`,
    counter: `${id}-css-count`,
    cssHint: `${id}-css-hint`,
    cssError: `${id}-css-error`,
    reset: `${id}-reset`,
    note: `${id}-preview-note`,
    paused: `${id}-paused`,
  };
  // Shown under the head, outside the scrolling body: the shortcut opens scrolled to Reset.
  const showPaused = cssPaused && !safe;

  const resetSection = (
    <section ref={resetRef} className="lq-ap-section lq-ap-reset" aria-labelledby={ids.reset}>
      <h3 id={ids.reset} className="lq-ap-label">
        Reset
      </h3>
      <p className="lq-ap-hint">Go back to the app's own look on every device: theme, accent, text size, density and custom CSS.</p>
      {confirming ? (
        <div className="lq-ap-confirm" role="group" aria-label="Confirm reset">
          <p>Clear your appearance settings?</p>
          <div className="lq-ap-actions">
            <button ref={keepRef} type="button" className="lq-btn lq-btn-sm" onClick={() => setConfirming(false)}>
              Keep my appearance
            </button>
            <button type="button" className="lq-btn lq-btn-sm lq-btn-danger" disabled={saving} onClick={() => void reset()}>
              Yes, reset
            </button>
          </div>
        </div>
      ) : (
        <button
          ref={resetButtonRef}
          type="button"
          className="lq-btn lq-btn-sm lq-ap-reset-btn"
          disabled={saving}
          onClick={() => {
            setResetNote(null);
            setConfirming(true);
          }}
        >
          Reset appearance
        </button>
      )}
      {/* Always present, so a screen reader announces the text when it changes. */}
      <p className="lq-ap-status" role="status">
        {resetNote?.kind === "ok" ? resetNote.text : ""}
      </p>
      {resetNote?.kind === "error" && (
        <p className="lq-ap-status is-error" role="alert">
          {resetNote.text}
        </p>
      )}
      <p className="lq-ap-hint lq-ap-recover">
        <kbd>{shortcut}</kbd> opens this from anywhere. If the page ever becomes unusable, add <code>?safe=1</code> to the address to load it without
        your appearance.
      </p>
    </section>
  );

  return (
    <>
      <div className="lq-ap-scrim" aria-hidden="true" onClick={requestClose} />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={ids.title}
        aria-describedby={showPaused ? ids.paused : undefined}
        className={showPaused ? "lq-ap has-paused" : "lq-ap"}
        onKeyDown={onKeyDown}
        {...part("appearance-panel")}
      >
        <div className="lq-ap-head">
          <h2 id={ids.title} className="lq-ap-title">
            Appearance
          </h2>
          <button ref={closeRef} type="button" className="lq-icon-btn" aria-label="Close" title="Close" onClick={onClose}>
            <IconX />
          </button>
        </div>

        {showPaused && (
          <p id={ids.paused} className="lq-ap-paused">
            Your custom CSS is paused while this panel is open from the shortcut.
          </p>
        )}

        <div className="lq-ap-body">
          {safe ? (
            <p className="lq-ap-note">
              Safe mode is on, so your theme, accent, text size, density and custom CSS are off for this page. Reset clears them, or leave safe
              mode to change them.
            </p>
          ) : (
            <>
              {themes.length > 1 && (
                <fieldset className="lq-ap-section" disabled={!!preview} aria-describedby={preview ? ids.note : undefined}>
                  <legend className="lq-ap-label">Theme</legend>
                  {preview && (
                    <p id={ids.note} className="lq-ap-note">
                      Previewing {THEME_LABEL[preview]} from the link
                    </p>
                  )}
                  <div className="lq-theme-grid">
                    {(["system", ...themes] as ThemePref[]).map((t) => {
                      const follows = t === "system" && lightPair !== darkPair;
                      const label = t === "system" ? "System" : THEME_LABEL[t];
                      return (
                        <label key={t} className="lq-theme-card">
                          <input
                            type="radio"
                            className="lq-sr"
                            name={`${id}-theme`}
                            aria-label={follows ? "System, follows your device" : label}
                            disabled={!!preview}
                            checked={(preview ?? themeChoice) === t}
                            onChange={() => change({ theme: t })}
                          />
                          <span className={t === "system" ? "lq-theme-thumbs is-split" : "lq-theme-thumbs"} aria-hidden="true">
                            {t === "system" ? (
                              <>
                                <Thumb theme={lightPair} />
                                <Thumb theme={darkPair} />
                              </>
                            ) : (
                              <Thumb theme={t} />
                            )}
                          </span>
                          <span className="lq-theme-name" aria-hidden="true">
                            {label}
                            {follows && <span className="lq-theme-sub">Follows your device</span>}
                          </span>
                        </label>
                      );
                    })}
                  </div>
                </fieldset>
              )}

              {!lockedAccent && (
                <fieldset className="lq-ap-section">
                  <legend className="lq-ap-label">Accent</legend>
                  <div className="lq-swatches">
                    <label className="lq-swatch" title="Theme default" style={{ "--lqi-swatch": defaultAccent } as CSSProperties}>
                      <input type="radio" className="lq-sr" name={`${id}-accent`} aria-label="Theme default" checked={!draft.accent} onChange={() => change({ accent: undefined })} />
                      <span className="lq-swatch-dot is-default" />
                    </label>
                    {ACCENTS.map((a) => (
                      <label key={a.name} className="lq-swatch" title={a.name} style={{ "--lqi-swatch": a.value } as CSSProperties}>
                        <input type="radio" className="lq-sr" name={`${id}-accent`} aria-label={a.name} checked={accentPreset === a} onChange={() => change({ accent: a.value })} />
                        <span className="lq-swatch-dot" />
                      </label>
                    ))}
                    <span className="lq-swatch-sep" aria-hidden="true" />
                    <label className={customAccent ? "lq-swatch lq-swatch-custom is-on" : "lq-swatch lq-swatch-custom"} title="Custom color">
                      <input
                        type="color"
                        aria-label="Custom accent color"
                        aria-describedby={customAccent ? `${id}-custom-on` : undefined}
                        value={toHex(customAccent ? draft.accent : undefined) ?? toHex(defaultAccent) ?? "#4f46e5"}
                        onChange={(e) => change({ accent: e.target.value })}
                      />
                      {customAccent && (
                        <span id={`${id}-custom-on`} className="lq-sr">
                          Selected
                        </span>
                      )}
                    </label>
                  </div>
                </fieldset>
              )}

              <div className="lq-ap-pair">
                <fieldset className="lq-ap-section">
                  <legend className="lq-ap-label">Text size</legend>
                  <div className="lq-seg">
                    {TEXT_SIZES.map((o) => (
                      <label key={o.value} className={`lq-seg-opt is-text-${o.value}`}>
                        <input type="radio" className="lq-sr" name={`${id}-text`} checked={(draft.text ?? "m") === o.value} onChange={() => change({ text: o.value })} />
                        <span>{o.label}</span>
                      </label>
                    ))}
                  </div>
                </fieldset>

                <fieldset className="lq-ap-section">
                  <legend className="lq-ap-label">Density</legend>
                  <div className="lq-seg">
                    {DENSITIES.map((o) => (
                      <label key={o.value} className="lq-seg-opt">
                        <input
                          type="radio"
                          className="lq-sr"
                          name={`${id}-density`}
                          checked={(draft.density ?? "comfortable") === o.value}
                          onChange={() => change({ density: o.value })}
                        />
                        <span>{o.label}</span>
                      </label>
                    ))}
                  </div>
                </fieldset>
              </div>

              {config.allow_user_css && (
                <div className="lq-ap-section">
                  <div className="lq-ap-row">
                    <label htmlFor={`${id}-css`} className="lq-ap-label">
                      Custom CSS
                    </label>
                    <span id={ids.counter} className={over ? "lq-ap-counter is-over" : "lq-ap-counter"}>
                      {formatBytes(bytes)} of {maxKb} KB
                    </span>
                  </div>
                  <textarea
                    id={`${id}-css`}
                    className="lq-css-editor"
                    rows={8}
                    spellCheck={false}
                    autoCapitalize="off"
                    autoComplete="off"
                    autoCorrect="off"
                    placeholder={'[data-lq-part~="composer"] {\n  border-radius: var(--lq-radius-lg);\n}'}
                    aria-describedby={[ids.counter, ids.cssHint, cssError ? ids.cssError : ""].filter(Boolean).join(" ")}
                    aria-invalid={cssError ? true : undefined}
                    value={css}
                    onChange={(e) => change({ css: e.target.value }, true)}
                  />
                  {cssError && (
                    <p id={ids.cssError} className="lq-ap-status is-error" role="alert">
                      {cssError}
                    </p>
                  )}
                  <p id={ids.cssHint} className="lq-ap-hint">
                    Only you see it. It previews as you type and is kept when you save. Target parts with <code>[data-lq-part~="name"]</code>; @import,
                    @layer, @property and a closing &lt;/style&gt; tag aren't allowed.
                  </p>
                </div>
              )}
            </>
          )}

          {resetSection}
        </div>

        {!safe && (
          <div className={discarding ? "lq-ap-foot is-discarding" : "lq-ap-foot"}>
            <div className="lq-ap-foot-status">
              {/* Always present, so a screen reader announces the text when it changes. */}
              <p className="lq-ap-status" role="status">
                {status && status.kind !== "error" ? status.text : ""}
              </p>
              {status?.kind === "error" && (
                <p className="lq-ap-status is-error" role="alert">
                  {status.text}
                  {status.reload && (
                    <button type="button" className="lq-btn lq-btn-sm lq-btn-quiet" onClick={() => window.location.reload()}>
                      Reload
                    </button>
                  )}
                  {status.retry && (
                    <button type="button" className="lq-btn lq-btn-sm" onClick={() => load(true)}>
                      Try again
                    </button>
                  )}
                </p>
              )}
            </div>
            {discarding ? (
              <div className="lq-ap-discard" role="group" aria-labelledby={`${id}-discard`}>
                <p id={`${id}-discard`}>Discard unsaved changes?</p>
                <div className="lq-ap-actions">
                  <button ref={keepEditingRef} type="button" className="lq-btn" onClick={() => setDiscarding(false)}>
                    Keep editing
                  </button>
                  <button type="button" className="lq-btn lq-btn-danger" onClick={onClose}>
                    Discard
                  </button>
                </div>
              </div>
            ) : (
              <>
                <button type="button" className="lq-btn" onClick={onClose}>
                  Cancel
                </button>
                <button type="button" className="lq-btn lq-btn-primary" disabled={!dirty || busy || resetting || !loaded} onClick={() => void save()}>
                  {busy ? "Saving…" : "Save"}
                </button>
              </>
            )}
          </div>
        )}
      </div>
    </>
  );
}

/** `?safe=1`: a banner with a way out and Reset (Ruling Q24). */
/** The current address without `safe`: where "Leave safe mode" goes. */
function leaveSafeHref(): string {
  const q = new URLSearchParams(window.location.search);
  q.delete("safe");
  const rest = q.toString();
  return `${window.location.pathname}${rest ? `?${rest}` : ""}${window.location.hash}`;
}

export function SafeModeBanner({ api }: { api: PrefsApi }) {
  const [note, setNote] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const saving = useSaving();
  const leaveRef = useRef<HTMLAnchorElement>(null);
  // The Reset button goes once it has worked: focus moves on to the way out.
  useEffect(() => {
    if (note?.kind === "ok") leaveRef.current?.focus();
  }, [note]);
  return (
    <div className="lq-safe-banner" role="region" aria-label="Safe mode">
      <span className="lq-safe-icon">
        <IconShield />
      </span>
      <p className="lq-safe-text">
        <span>Safe mode: your custom appearance and plugins are off for this page</span>
        {/* Always present, so a screen reader announces the text when it changes. */}
        <span className="lq-ap-status" role="status">
          {note?.kind === "ok" ? note.text : ""}
        </span>
        {note?.kind === "error" && (
          <span className="lq-ap-status is-error" role="alert">
            {note.text}
          </span>
        )}
      </p>
      <div className="lq-safe-actions">
        {note?.kind !== "ok" && (
          <button
            type="button"
            className="lq-btn lq-btn-sm"
            disabled={saving}
            onClick={() =>
              void resetAppearance(api).then(
                () => setNote({ kind: "ok", text: "Appearance reset." }),
                () => setNote({ kind: "error", text: "Couldn't clear the saved copy. Try again." }),
              )
            }
          >
            Reset appearance
          </button>
        )}
        {/* Built from the address at render and again on click: it may have changed since (M6). */}
        <a ref={leaveRef} className="lq-btn lq-btn-sm lq-btn-quiet" href={leaveSafeHref()} onClick={(e) => (e.currentTarget.href = leaveSafeHref())}>
          Leave safe mode
        </a>
      </div>
    </div>
  );
}
