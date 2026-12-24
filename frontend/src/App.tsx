import { Component, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode, type RefObject } from "react";
import { api as defaultApi } from "./api/client";
import { AppearancePanel, SafeModeBanner, type PanelSection } from "./components/AppearancePanel";
import { ConnectionsPanel } from "./components/ConnectionsPanel";
import { Composer } from "./components/Composer";
import { Header } from "./components/Header";
import { IconArrowDown, IconX } from "./components/icons";
import { Login } from "./components/Login";
import { MessageList } from "./components/MessageList";
import { ThreadList } from "./components/ThreadList";
import { part } from "./parts";
import { createLq, createPluginRegistry, PluginContext, readTokens, type Lq, type PluginRegistry } from "./plugins/api";
import { loadPluginCss, loadPlugins, type Importer } from "./plugins/loader";
import { Slot } from "./plugins/Slot";
import { appStore, isFor, noticeOf, type AppStore } from "./state/store";
import { StoreProvider, useApp, useAppStore } from "./storeContext";
import { applyPrefs, isSafeMode, onPrefsUserMismatch, prefsOwner, prefsThemeId, setPrefsUser, usePrefs, type Prefs, type PrefsApi } from "./state/appearance";
import { watchReturn } from "./state/watchReturn";
import { allowedThemes, previewTheme, useSystemDark } from "./theme";
import { ThemeContext, type ThemeState } from "./themeContext";

declare global {
  interface Window {
    /** The plugin API, also passed to each plugin's default export. Absent in safe mode. */
    lq?: Lq;
  }
}

const NAV_ID = "lq-nav";
const NARROW = "(max-width: 720px)";
const NEAR_BOTTOM_PX = 96;

function useMediaQuery(query: string): boolean {
  const get = () => {
    try {
      return typeof window.matchMedia === "function" && window.matchMedia(query).matches;
    } catch {
      return false;
    }
  };
  const [matches, setMatches] = useState(get);
  useEffect(() => {
    let q: MediaQueryList;
    try {
      if (typeof window.matchMedia !== "function") return;
      q = window.matchMedia(query);
    } catch {
      return;
    }
    if (typeof q.addEventListener !== "function") return;
    const on = () => setMatches(q.matches);
    q.addEventListener("change", on);
    return () => q.removeEventListener("change", on);
  }, [query]);
  return matches;
}

function Notice() {
  const store = useAppStore();
  const notice = useApp(noticeOf);
  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => store.setState({ notice: null }), 8000);
    return () => clearTimeout(t);
  }, [notice, store]);
  if (!notice) return null;
  return (
    <div className="lq-notice" role="status">
      <span>{notice}</span>
      <button type="button" className="lq-icon-btn lq-icon-btn-sm" aria-label="Dismiss" onClick={() => store.setState({ notice: null })}>
        <IconX />
      </button>
    </div>
  );
}

/** The focused element, looking inside open shadow roots (a custom element's own button). */
function deepActiveElement(): HTMLElement | null {
  let a: Element | null = document.activeElement;
  while (a?.shadowRoot?.activeElement) a = a.shadowRoot.activeElement;
  return a instanceof HTMLElement ? a : null;
}

/** Where focus goes when there is nothing to return it to: the composer, else the conversation. */
function focusFallback() {
  const box = document.querySelector<HTMLTextAreaElement>('[data-lq-part~="composer"] textarea');
  if (box && !box.disabled) {
    box.focus();
    return;
  }
  const main = document.querySelector<HTMLElement>('[data-lq-part~="conversation"]');
  if (!main) return;
  if (!main.hasAttribute("tabindex")) main.setAttribute("tabindex", "-1");
  main.focus();
}

/** True for the Appearance shortcut, Ctrl/Cmd+Shift+. : the physical key (e.code), so it works on any layout. */
export function isAppearanceShortcut(e: KeyboardEvent): boolean {
  return e.code === "Period" && e.shiftKey && (e.ctrlKey || e.metaKey) && !e.altKey;
}

/** A header button that opens a panel. */
interface PanelButton {
  ref: RefObject<HTMLButtonElement | null>;
  open: boolean;
  /** null: no such button (allow_user_prefs off; no server takes the user's account). */
  onOpen: (() => void) | null;
}

function Chat({ appearance, connections, inert, safeBanner }: { appearance: PanelButton; connections: PanelButton; inert: boolean; safeBanner: ReactNode }) {
  const store = useAppStore();
  const showThreads = useApp((s) => !(s.config?.hide ?? []).includes("thread_list"));
  const items = useApp((s) => s.view.items);
  const threadId = useApp((s) => s.currentThreadId);
  const narrow = useMediaQuery(NARROW);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const navOpen = showThreads && (narrow ? drawerOpen : !collapsed);
  const drawerModal = showThreads && narrow && drawerOpen;
  const toggleRef = useRef<HTMLButtonElement>(null);
  // Stable, so a custom element header's el.actions keeps its identity while a run streams.
  const onToggleNav = useCallback(() => (narrow ? setDrawerOpen((o) => !o) : setCollapsed((c) => !c)), [narrow]);
  // What opened the drawer: the built-in toggle, or a custom element header's own button.
  const navOpener = useRef<HTMLElement | null>(null);
  const wasModal = useRef(false);

  const scroller = useRef<HTMLElement>(null);
  const stick = useRef(true);
  const [atBottom, setAtBottom] = useState(true);

  const toBottom = useCallback((smooth = false) => {
    const el = scroller.current;
    if (!el) return;
    stick.current = true;
    setAtBottom(true);
    if (smooth && typeof el.scrollTo === "function") el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    else el.scrollTop = el.scrollHeight;
  }, []);

  // Follow streaming output while the reader is at the bottom; leave them alone once they scroll up.
  useLayoutEffect(() => {
    if (stick.current) toBottom();
  }, [items, toBottom]);
  useLayoutEffect(() => toBottom(), [threadId, toBottom]);
  useEffect(
    () =>
      store.subscribe((s, prev) => {
        if (s.starting && !prev.starting) toBottom();
      }),
    [store, toBottom],
  );

  const onScroll = useCallback(() => {
    const el = scroller.current;
    if (!el) return;
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
    stick.current = near;
    setAtBottom(near);
  }, []);

  // Content can grow without new items (images, math, expanded rows): keep following while a
  // run streams, otherwise just refresh whether the reader is at the bottom.
  const following = useApp((s) => s.view.run === "running" || s.starting);
  useEffect(() => {
    const el = scroller.current;
    const content = el?.firstElementChild;
    if (!el || !content || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => {
      if (following && stick.current) el.scrollTop = el.scrollHeight;
      else onScroll();
    });
    ro.observe(content);
    return () => ro.disconnect();
  }, [following, onScroll]);

  // Narrow drawer is modal: focus moves into it on open, Escape closes it, and focus returns
  // to the toggle on close (a custom element header's own button when it opened the drawer).
  // (The rest of the page is inert meanwhile, see below.)
  useEffect(() => {
    if (!drawerModal) {
      if (wasModal.current) {
        const back = toggleRef.current ?? navOpener.current;
        if (back?.isConnected) back.focus();
        // Nothing to return to (or it could not take focus): never leave focus in the closed drawer.
        const now = document.activeElement;
        if (!now || now === document.body || now.closest(`#${NAV_ID}`)) focusFallback();
      }
      wasModal.current = false;
      return;
    }
    wasModal.current = true;
    navOpener.current = deepActiveElement();
    document.querySelector<HTMLElement>(`#${NAV_ID} button`)?.focus();
    // An Escape something else already handled (an open panel) leaves the drawer open.
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && !e.defaultPrevented && setDrawerOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawerModal]);

  const layout = ["lq-layout", showThreads ? "has-nav" : "no-nav", navOpen ? "nav-open" : "nav-closed", narrow ? "is-narrow" : ""]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={layout} inert={inert}>
      {showThreads && (
        <div className="lq-nav-wrap" inert={!navOpen} {...(narrow && drawerOpen ? part("drawer") : {})}>
          <Slot
            name="sidebar"
            Default={ThreadList}
            props={{ id: NAV_ID, onNavigate: () => narrow && setDrawerOpen(false), onClose: narrow ? () => setDrawerOpen(false) : undefined }}
          />
        </div>
      )}
      {showThreads && narrow && drawerOpen && <div className="lq-scrim" aria-hidden="true" onClick={() => setDrawerOpen(false)} />}
      <div className="lq-main" inert={drawerModal} {...part("main")}>
        <Header
          toggleRef={toggleRef}
          navId={showThreads ? NAV_ID : null}
          navOpen={navOpen}
          onToggleNav={onToggleNav}
          appearanceRef={appearance.ref}
          appearanceOpen={appearance.open}
          onAppearance={appearance.onOpen}
          connectionsRef={connections.ref}
          connectionsOpen={connections.open}
          onConnections={connections.onOpen}
        />
        {safeBanner}
        <Notice />
        <main className="lq-conversation" {...part("conversation")} ref={scroller} onScroll={onScroll}>
          <div className="lq-column">
            <MessageList />
          </div>
        </main>
        <div className="lq-dock">
          {!atBottom && (
            <button type="button" className="lq-jump" aria-label="Scroll to latest" onClick={() => toBottom(true)}>
              <IconArrowDown />
            </button>
          )}
          <div className="lq-column">
            <Slot name="composer" Default={Composer} props={{}} />
          </div>
        </div>
      </div>
    </div>
  );
}

const sameTokens = (a: Readonly<Record<string, string>>, b: Readonly<Record<string, string>>) => {
  const ka = Object.keys(a);
  return ka.length === Object.keys(b).length && ka.every((k) => a[k] === b[k]);
};

/** Load the configured plugins once per page, after the first render (never in safe mode). */
function usePluginLoader(store: AppStore, registry: PluginRegistry, importer: Importer | undefined) {
  const config = useApp((s) => s.config);
  useEffect(() => {
    if (!config || registry.started || isSafeMode()) return;
    registry.started = true;
    loadPluginCss(config.plugin_css ?? []);
    const files = config.plugins ?? [];
    if (!files.length) return;
    const lq = createLq(store, registry);
    window.lq = lq;
    registry.setLoading(true);
    void loadPlugins(files, lq, importer).finally(() => registry.setLoading(false));
  }, [config, store, registry, importer]);
}

function Shell({ api, registry, importer }: { api: PrefsApi; registry: PluginRegistry; importer?: Importer }) {
  const store = useAppStore();
  usePluginLoader(store, registry, importer);
  const config = useApp((s) => s.config);
  // Only a user known to be nobody (null) gets the login screen; while the user is unknown
  // (undefined, before init has asked) the boot screen shows and the cached prefs stay.
  const userKnown = useApp((s) => s.user !== undefined);
  const needsLogin = useApp((s) => s.config?.auth === "password" && s.user === null);
  const [loaded, setLoaded] = useState(false);
  const dark = useSystemDark();
  const prefs = usePrefs();
  const safe = isSafeMode();

  // Prefs belong to the signed-in user (Ruling Q25). Once the user is known (signed in, or
  // init finished with nobody), prefs and a cache owned by anyone else are dropped and the
  // user's own are fetched. Until then only the first-paint cache shows, and never on the login
  // screen.
  const userId = useApp((s) => (s.user ? String(s.user.id ?? s.user.username ?? "") : null));

  const load = useCallback(() => {
    setLoaded(false);
    void store
      .getState()
      .init()
      .finally(() => setLoaded(true));
  }, [store]);

  useEffect(load, [load]);

  // A prefs answer for someone else means the session changed under this page (another tab
  // signed in as someone else): find out who is signed in now, which re-runs setPrefsUser.
  useEffect(() => {
    onPrefsUserMismatch(() => store.getState().init());
    return () => onPrefsUserMismatch(null);
  }, [store]);

  // Safe mode asks for no prefs, so nothing would tell it that: it asks who is signed in.
  useEffect(() => (safe ? watchReturn(() => void store.getState().checkUser()) : undefined), [safe, store]);

  // A layout effect, declared before the one that applies prefs: whoever's prefs were in
  // memory are dropped in the commit that learns the user, never in an effect after paint.
  useLayoutEffect(() => {
    if (userKnown) setPrefsUser(userId);
  }, [userKnown, userId]);

  // ---------- the Appearance and Connections panels: one at a time ----------
  const showChat = !!config && userKnown && !needsLogin;
  const canAppearance = showChat && config.allow_user_prefs !== false;
  const canConnections = showChat && !!config.mcp_connections;
  const [panel, setPanel] = useState<{ at: PanelSection; nonce: number } | null>(null);
  const [connections, setConnections] = useState(false);
  const anyPanel = !!panel || connections;
  // The user CSS is paused (not applied, nothing stored changes) while the panel is open from
  // the shortcut or in safe mode, so CSS that hides or blanks the panel can't lock the user
  // out of Reset (Ruling Q32). It resumes on close, or when the user edits the CSS.
  const [cssPaused, setCssPaused] = useState(false);
  // The panel's unsaved draft, shown live; null shows the saved prefs.
  const [draft, setDraft] = useState<Prefs | null>(null);
  const appearanceRef = useRef<HTMLButtonElement>(null);
  const connectionsRef = useRef<HTMLButtonElement>(null);
  const opener = useRef(appearanceRef);
  const returnTo = useRef<HTMLElement | null>(null);
  const wasOpen = useRef(false);

  const rememberFocus = useCallback((button: typeof appearanceRef) => {
    opener.current = button;
    if (!(document.activeElement instanceof HTMLElement && document.activeElement.closest('[role="dialog"]'))) {
      returnTo.current = deepActiveElement();
    }
  }, []);
  const openPanel = useCallback((at: PanelSection) => {
    rememberFocus(appearanceRef);
    setConnections(false);
    setPanel((p) => ({ at, nonce: (p?.nonce ?? 0) + 1 }));
    if (at === "reset" || isSafeMode()) setCssPaused(true);
  }, [rememberFocus]);
  const openPanelTop = useCallback(() => openPanel("top"), [openPanel]);
  const closePanel = useCallback(() => {
    setPanel(null);
    setDraft(null);
    setCssPaused(false);
  }, []);
  // The user has gone, maybe with no login screen in between: the panels go in the same commit,
  // with everything they hold.
  const epoch = useApp((s) => s.epoch);
  const [seenEpoch, setSeenEpoch] = useState(epoch);
  if (seenEpoch !== epoch) {
    setSeenEpoch(epoch);
    closePanel();
    setConnections(false);
  }
  const resumeCss = useCallback(() => setCssPaused(false), []);
  const openConnections = useCallback(() => {
    rememberFocus(connectionsRef);
    closePanel();
    setConnections(true);
  }, [rememberFocus, closePanel]);
  const closeConnections = useCallback(() => setConnections(false), []);

  // Back from a sign-in that started in the Connections panel: it says how that went.
  const signedIn = useApp((s) => s.connectionsResult !== null && isFor(s.connectionsResult.user, s));
  useEffect(() => {
    if (signedIn && canConnections) openConnections();
  }, [signedIn, canConnections, openConnections]);

  // Ctrl/Cmd+Shift+. opens the panel at Reset from anywhere, even when user CSS hides the
  // header (Review Focus 1). Captured on window, so nothing in the page can swallow it.
  useEffect(() => {
    if (!canAppearance) return;
    const onKey = (e: KeyboardEvent) => {
      if (!isAppearanceShortcut(e)) return;
      e.preventDefault();
      openPanel("reset");
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [canAppearance, openPanel]);

  // Closed: focus goes back to the panel's button, or where it was when the button is hidden
  // (user CSS), the shortcut opened the panel from elsewhere, or a custom element header
  // opened it (its own button, inside its shadow root). When that is gone too, the composer.
  useEffect(() => {
    if (anyPanel) {
      wasOpen.current = true;
      return;
    }
    if (!wasOpen.current) return;
    wasOpen.current = false;
    const btn = opener.current.current;
    const visible = !!btn && (typeof btn.checkVisibility !== "function" || btn.checkVisibility());
    if (visible) btn.focus();
    else {
      const back = returnTo.current;
      if (back?.isConnected) back.focus();
      if (!document.activeElement || document.activeElement === document.body) focusFallback();
    }
  }, [anyPanel]);

  // Signed out or turned off: the panel goes.
  useEffect(() => {
    if (!canAppearance) closePanel();
  }, [canAppearance, closePanel]);
  useEffect(() => {
    if (!canConnections) closeConnections();
  }, [canConnections, closeConnections]);

  const themes = allowedThemes(config?.themes);
  // `?theme=<id>` previews an allowed theme and wins over any pref (preview > pref > default).
  // It is never stored.
  const preview = previewTheme(window.location.search, themes);
  const brand = config?.theme ?? null;
  // The login screen never shows anyone's prefs or user CSS, and once the user is known only
  // their own prefs show (until then, the first-paint cache); the panel's draft previews over
  // the saved prefs. A paused user CSS is left out.
  const mine = !userKnown || prefsOwner() === userId;
  const visible = needsLogin ? null : (draft ?? (mine ? prefs : null));
  const shown = useMemo(() => (cssPaused && visible?.css ? { ...visible, css: undefined } : visible), [cssPaused, visible]);
  const theme = prefsThemeId(shown, config, brand, { dark });
  // Prefs, user CSS, brand and locks (safe mode drops the prefs and user CSS; applyPrefs knows).
  // Then the result goes into ThemeContext (lq.useTheme): the scheme and tokens are read back
  // from the page once applied, which re-renders before paint when they changed.
  const [themeState, setThemeState] = useState<ThemeState>(() => ({ id: theme, scheme: "light", prefs: null, tokens: {} }));
  useLayoutEffect(() => {
    applyPrefs(shown, config, brand, { dark });
    const root = document.documentElement;
    const next: ThemeState = {
      id: root.getAttribute("data-lq-theme") ?? theme,
      scheme: root.getAttribute("data-lq-scheme") === "dark" ? "dark" : "light",
      prefs: safe ? null : shown,
      tokens: readTokens(root),
    };
    setThemeState((prev) =>
      prev.id === next.id && prev.scheme === next.scheme && prev.prefs === next.prefs && sameTokens(prev.tokens, next.tokens) ? prev : next,
    );
  }, [shown, config, brand, dark, theme, safe]);
  // Stylesheets that arrive later change the tokens too: the developer's branding/custom.css and
  // the plugin CSS (re-read when a stylesheet link fires load), and plugins (when loading ends).
  const [cssLoads, setCssLoads] = useState(0);
  useEffect(() => {
    const onLoad = (e: Event) => {
      if (e.target instanceof HTMLLinkElement && e.target.rel === "stylesheet") setCssLoads((n) => n + 1);
    };
    // load does not bubble; a capturing listener on the document sees it for every link.
    document.addEventListener("load", onLoad, true);
    return () => document.removeEventListener("load", onLoad, true);
  }, []);
  const pluginsLoading = useSyncExternalStore(registry.subscribe, registry.loading, registry.loading);
  useLayoutEffect(() => {
    if (pluginsLoading) return;
    const tokens = readTokens(document.documentElement);
    setThemeState((prev) => (sameTokens(prev.tokens, tokens) ? prev : { ...prev, tokens }));
  }, [cssLoads, pluginsLoading]);
  useEffect(() => {
    if (config?.app_name) document.title = config.app_name;
  }, [config?.app_name]);

  let body;
  if (!config) {
    body = loaded ? (
      <main className="lq-fatal">
        <h1>Can’t reach the server</h1>
        <p>Check your connection and try again.</p>
        <button type="button" className="lq-btn lq-btn-primary" onClick={load}>
          Try again
        </button>
      </main>
    ) : (
      <div className="lq-boot" aria-busy="true" />
    );
  } else if (!userKnown) {
    body = <div className="lq-boot" aria-busy="true" />;
  } else if (needsLogin) {
    body = <Slot name="login" Default={Login} props={{}} />;
  } else {
    body = (
      <Chat
        key={epoch}
        inert={anyPanel}
        appearance={{ ref: appearanceRef, open: !!panel, onOpen: canAppearance ? openPanelTop : null }}
        connections={{ ref: connectionsRef, open: connections, onOpen: canConnections ? openConnections : null }}
        safeBanner={safe ? <SafeModeBanner api={api} /> : null}
      />
    );
  }

  return (
    <ThemeContext.Provider value={themeState}>
      <div className="lq-root" {...part("app")}>
        {body}
        {panel && canAppearance && (
          <AppearancePanel
            api={api}
            config={config}
            theme={theme}
            brandAccent={brand?.accent}
            preview={preview}
            safe={safe}
            at={panel.at}
            nonce={panel.nonce}
            cssPaused={cssPaused && !!visible?.css}
            onResumeCss={resumeCss}
            onPreview={setDraft}
            onClose={closePanel}
          />
        )}
        {connections && canConnections && <ConnectionsPanel onClose={closeConnections} />}
      </div>
    </ThemeContext.Provider>
  );
}

/** The current address with `?safe=1`: the page without plugins or personal appearance. */
export function safeModeHref(loc: Pick<Location, "pathname" | "search" | "hash"> = window.location): string {
  const q = new URLSearchParams(loc.search);
  q.set("safe", "1");
  return `${loc.pathname}?${q.toString()}${loc.hash}`;
}

/**
 * The last line of defence: an error nothing else caught (a broken built-in, or plugin code
 * that got past its PluginBoundary) shows a plain screen with a way out, never a blank page.
 * It is themed by the root's tokens, which stay applied.
 */
export class AppErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="lq-root" {...part("app")}>
        <main className="lq-fatal" role="alert">
          <h1>Something went wrong.</h1>
          <p>Reload the page to try again. If it keeps happening, open it in safe mode, without plugins or your custom appearance.</p>
          <div className="lq-fatal-actions">
            <button type="button" className="lq-btn lq-btn-primary" onClick={() => window.location.reload()}>
              Reload
            </button>
            <a className="lq-btn" href={safeModeHref()}>
              Open in safe mode
            </a>
          </div>
        </main>
      </div>
    );
  }
}

export interface PluginOptions {
  /** Where plugins register (default: a new one per App). */
  registry?: PluginRegistry;
  /** How a plugin module is imported (default: a native dynamic import). Tests pass a fake. */
  importer?: Importer;
}

/** `api` is the prefs API (tests pass a fake one); the store has its own. */
export function App({ store = appStore, api = defaultApi, plugins }: { store?: AppStore; api?: PrefsApi; plugins?: PluginOptions }) {
  const [registry] = useState(() => plugins?.registry ?? createPluginRegistry());
  return (
    <AppErrorBoundary>
      <StoreProvider store={store}>
        <PluginContext.Provider value={registry}>
          <Shell api={api} registry={registry} importer={plugins?.importer} />
        </PluginContext.Provider>
      </StoreProvider>
    </AppErrorBoundary>
  );
}
