import type { Ref } from "react";
import { part } from "../parts";
import { useApp } from "../storeContext";
import { plainTitle } from "../text";
import { IconLogout, IconPalette, IconPlus, IconSidebar } from "./icons";

export function Header({
  toggleRef,
  navId,
  navOpen,
  onToggleNav,
  appearanceRef,
  appearanceOpen = false,
  onAppearance,
}: {
  toggleRef?: Ref<HTMLButtonElement>;
  navId: string | null;
  navOpen: boolean;
  onToggleNav: () => void;
  appearanceRef?: Ref<HTMLButtonElement>;
  appearanceOpen?: boolean;
  /** Opens the Appearance panel; null hides the button (allow_user_prefs off). */
  onAppearance: (() => void) | null;
}) {
  const appName = useApp((s) => s.config?.app_name ?? "");
  // The open thread's title; the app name when no thread is open or it has no title yet.
  const threadTitle = useApp((s) => {
    const t = s.currentThreadId ? s.threads.find((x) => x.id === s.currentThreadId) : undefined;
    return t ? plainTitle(t.title) : "";
  });
  const title = threadTitle || appName;
  const logo = useApp((s) => s.config?.logo_url ?? null);
  const canLogout = useApp((s) => s.config?.auth === "password" && !!s.user);
  const logout = useApp((s) => s.logout);
  const newThread = useApp((s) => s.newThread);

  return (
    <header className="lq-header" {...part("header")}>
      {navId && (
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
      )}
      {/* With the chat list hidden, the header is the only place the brand appears. */}
      {!navId && logo && <img src={logo} alt="" className="lq-logo" />}
      <div className="lq-header-title" {...part("header-title")} title={title}>
        {title}
      </div>
      <div className="lq-header-actions" {...part("header-actions")}>
        {!navId && (
          <button type="button" className="lq-icon-btn" aria-label="New chat" title="New chat" onClick={newThread}>
            <IconPlus />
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
      </div>
    </header>
  );
}
