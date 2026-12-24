import { useCallback, type KeyboardEvent, type RefObject } from "react";

function focusables(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>("button, input, textarea, select, a[href], [tabindex]:not([tabindex='-1'])")].filter(
    (el) => !(el as HTMLButtonElement).disabled && !el.closest("[inert]") && !el.closest("fieldset:disabled"),
  );
}

/** A modal dialog's onKeyDown: Tab stays inside it. */
export function useTabTrap(dialog: RefObject<HTMLElement | null>) {
  return useCallback(
    (e: KeyboardEvent) => {
      if (e.key !== "Tab" || !dialog.current) return;
      const items = focusables(dialog.current);
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      if (e.shiftKey && (active === first || !dialog.current.contains(active))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (active === last || !dialog.current.contains(active))) {
        e.preventDefault();
        first.focus();
      }
    },
    [dialog],
  );
}
