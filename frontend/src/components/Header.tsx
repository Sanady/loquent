import { useMemo, type ReactNode, type Ref } from "react";
import { part } from "../parts";
import { usePlugins, type ElementAction } from "../plugins/api";
import { PluginAction, runAction, Slot } from "../plugins/Slot";
import { useApp } from "../storeContext";
import { plainTitle } from "../text";
import { IconLogout, IconPalette, IconPlug, IconPlus, IconSidebar } from "./icons";

export function Header({
  toggleRef,
  navId,
  navOpen,
  onToggleNav,
  appearanceRef,
  appearanceOpen = false,
  onAppearance,
  connectionsRef,
  connectionsOpen = false,
  onConnections = null,
}: {
  toggleRef?: Ref<HTMLButtonElement>;
  navId: string | null;
  navOpen: boolean;
  onToggleNav: () => void;
  appearanceRef?: Ref<HTMLButtonElement>;
  appearanceOpen?: boolean;
  /** Opens the Appearance panel; null hides the button (allow_user_prefs off). */
  onAppearance: (() => void) | null;
  connectionsRef?: Ref<HTMLButtonElement>;
  connectionsOpen?: boolean;
  /** Opens the Connections panel; null hides the button (no server takes the user's account). */
  onConnections?: (() => void) | null;
}) {
  const appName = useApp((s) => s.config?.app_name ?? "");
  // The open thread's title; the app name when no thread is open or it has no title yet.
  const threadTitle = useApp((s) => {
    const t = s.currentThreadId ? s.threads.find((x) => x.id === s.currentThreadId) : undefined;
    return t ? plainTitle(t.title) : "";
  });
  const title = threadTitle || appName;
  const canLogout = useApp((s) => s.config?.auth === "password" && !!s.user);
  const logout = useApp((s) => s.logout);
  const newThread = useApp((s) => s.newThread);

  const plugins = usePlugins();
  const pluginActions = plugins.actions();

  const navToggle = navId ? (
    <button
      ref={toggleRef}
      type="button"
      className="lq-icon-btn"
      aria-label={navOpen ? "Hide chats" : "Show chats"}
      title={navOpen ? "Hide chats" : "Show chats"}
      aria-expanded={navOpen}
      aria-controls={navId}
      onClick={onToggleNav}
    >
      <IconSidebar />
    </button>
  ) : null;

  // The header's buttons: built in (New chat, Connections, Appearance, Sign out) and plugin actions. A plugin
  // that replaces or wraps the header gets them as props.actions and must render them.
  const actions = (
    <>
      {!navId && (
        <button type="button" className="lq-icon-btn" aria-label="New chat" title="New chat" onClick={newThread}>
          <IconPlus />
        </button>
      )}
      {pluginActions.map((a) => (
        // Keyed by registration: a re-registered action gets a fresh error boundary.
        <PluginAction key={`${a.id}:${plugins.actionId(a)}`} action={a} />
      ))}
      {onConnections && (
        <button
          ref={connectionsRef}
          type="button"
          className="lq-icon-btn"
          aria-label="Connections"
          title="Connections"
          aria-haspopup="dialog"
          aria-expanded={connectionsOpen}
          onClick={onConnections}
        >
          <IconPlug />
        </button>
      )}
      {onAppearance && (
        <button
          ref={appearanceRef}
          type="button"
          className="lq-icon-btn"
          aria-label="Appearance"
          title="Appearance"
          aria-haspopup="dialog"
          aria-expanded={appearanceOpen}
          onClick={onAppearance}
        >
          <IconPalette />
        </button>
      )}
      {canLogout && (
        <button type="button" className="lq-icon-btn" aria-label="Sign out" title="Sign out" onClick={() => void logout()}>
          <IconLogout />
        </button>
      )}
    </>
  );

  // The same buttons as data, for a custom element header (`el.actions`), which cannot render
  // React nodes: built in ("toggle-nav", "new-chat", "connections", "appearance",
  // "sign-out") and plugin actions, in order. A plugin action's icon is passed on when it is a string. Each onClick
  // is the element's to call: a failure is logged, never thrown into its code.
  const actionList = useMemo<readonly ElementAction[]>(() => {
    const navLabel = navOpen ? "Hide chats" : "Show chats";
    const all: ElementAction[] = [
      ...(navId ? [{ id: "toggle-nav", label: navLabel, expanded: navOpen, onClick: onToggleNav }] : []),
      ...(!navId ? [{ id: "new-chat", label: "New chat", onClick: newThread }] : []),
      ...pluginActions.map((a) => ({ id: a.id, label: a.label, ...(typeof a.icon === "string" ? { icon: a.icon } : {}), onClick: a.onClick })),
      ...(onConnections ? [{ id: "connections", label: "Connections", expanded: connectionsOpen, onClick: onConnections }] : []),
      ...(onAppearance ? [{ id: "appearance", label: "Appearance", expanded: appearanceOpen, onClick: onAppearance }] : []),
      ...(canLogout ? [{ id: "sign-out", label: "Sign out", onClick: () => void logout() }] : []),
    ];
    return Object.freeze(all.map((a) => Object.freeze({ ...a, onClick: () => runAction(a) })));
  }, [navId, navOpen, onToggleNav, newThread, pluginActions, onConnections, connectionsOpen, onAppearance, appearanceOpen, canLogout, logout]);

  return <Slot name="header" Default={HeaderView} props={{ title, actions, navToggle }} elementProps={{ actions: actionList }} />;
}

/** The `header` part's props, for a plugin that replaces or wraps it. */
export interface HeaderProps {
  /** The open thread's title, or the app name. */
  title: string;
  /** The header buttons (built in and plugin): render them, or the Connections and Appearance buttons are gone. */
  actions: ReactNode;
  /** The show/hide chats button; null when the chat list is hidden. */
  navToggle: ReactNode;
}

/** The built-in header (the `header` part's Default). */
export function HeaderView({ title, actions, navToggle }: HeaderProps) {
  const logo = useApp((s) => s.config?.logo_url ?? null);
  return (
    <header className="lq-header" {...part("header")}>
      {navToggle}
      {/* With the chat list hidden, the header is the only place the brand appears. */}
      {!navToggle && logo && <img src={logo} alt="" className="lq-logo" />}
      <div className="lq-header-title" {...part("header-title")} title={title}>
        {title}
      </div>
      <div className="lq-header-actions" {...part("header-actions")}>
        {actions}
      </div>
    </header>
  );
}
