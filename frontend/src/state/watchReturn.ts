/** Events this close together, with the page not left in between, are one return to it. */
const ONE_RETURN_MS = 1000;

/**
 * Call `run` once each time the user returns to the page: the window gets the focus, the page
 * becomes visible, or it comes back from the back/forward cache. A browser sends several of these
 * events for one return. Returns a stop function.
 */
export function watchReturn(run: () => void): () => void {
  let last = -Infinity;
  const back = () => {
    const now = performance.now();
    if (now - last < ONE_RETURN_MS) return;
    last = now;
    run();
  };
  const left = () => void (last = -Infinity);
  const onVisibility = () => (document.visibilityState === "visible" ? back() : left());
  const onShow = (e: PageTransitionEvent) => void (e.persisted && back());
  document.addEventListener("visibilitychange", onVisibility);
  window.addEventListener("focus", back);
  window.addEventListener("pageshow", onShow);
  window.addEventListener("blur", left);
  window.addEventListener("pagehide", left);
  return () => {
    document.removeEventListener("visibilitychange", onVisibility);
    window.removeEventListener("focus", back);
    window.removeEventListener("pageshow", onShow);
    window.removeEventListener("blur", left);
    window.removeEventListener("pagehide", left);
  };
}
