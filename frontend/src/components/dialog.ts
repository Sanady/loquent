import { useCallback, type KeyboardEvent, type RefObject } from "react";

function focusables(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>("button, input, textarea, select, a[href], [tabindex]:not([tabindex='-1'])")].filter(
    (el) => !(el as HTMLButtonElement).disabled && !el.closest("[inert]") && !el.closest("fieldset:disabled"),
  );
}

/**
 * An onKeyDown for where a button puts the focus on another one: Enter held down is one press.
 * The browser would click again with every repeat, and so say yes to what the first one asked.
 */
export function ignoreHeldEnter(e: KeyboardEvent) {
  if (e.repeat && e.key === "Enter" && (e.target as Element).closest("button")) e.preventDefault();
}

/** A modal dialog's onKeyDown: Tab stays inside it, and Enter held down is one press. */
export function useTabTrap(dialog: RefObject<HTMLElement | null>) {
  return useCallback(
    (e: KeyboardEvent) => {
      ignoreHeldEnter(e);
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
