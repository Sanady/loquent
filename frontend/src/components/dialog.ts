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
      const active = document.activeElement;
      const at = items.indexOf(active as HTMLElement);
      const inside = !!active && dialog.current.contains(active);
      // Between two of them the browser knows best.
      if (inside && at >= 0 && items[at + (e.shiftKey ? -1 : 1)]) return;
      e.preventDefault();
      // From something Tab doesn't stop at (a row): the nearest one that way, else round.
      const way = e.shiftKey ? Node.DOCUMENT_POSITION_PRECEDING : Node.DOCUMENT_POSITION_FOLLOWING;
      const near = inside && at < 0 ? items.filter((el) => active.compareDocumentPosition(el) & way) : [];
      const from = near.length ? near : items;
      (e.shiftKey ? from[from.length - 1] : from[0])?.focus();
    },
    [dialog],
  );
}
