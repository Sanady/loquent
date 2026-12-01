// header-badge.js: a React plugin with no build step.
//
// It wraps the header and adds a small badge before the header's buttons. A wrapper gets the
// header's props (title, actions, navToggle) plus Default, the built-in header. It passes the
// buttons on in props.actions: a header plugin that drops them drops the Appearance button
// too (Ctrl/Cmd+Shift+. still opens the panel).
//
// It also adds a header button with lq.addHeaderAction: "Say hello" shows or hides a small
// notice under the header. Header actions have no pressed state yet (lq.version 1.0.0), so
// the toggle's state shows in the notice (a status region), not on the button.
//
// Styling lives in header-badge.css beside this file, which Loquent links automatically.
export default function setup(lq) {
  const { React } = lq;
  const h = React.createElement;

  // The notice's state lives outside React, so the action's onClick (called by Loquent) and
  // the header wrapper (a component) can share it.
  let hello = false;
  const listeners = new Set();
  const subscribe = (fn) => (listeners.add(fn), () => listeners.delete(fn));
  const toggleHello = () => {
    hello = !hello;
    for (const fn of listeners) fn();
  };

  function Badge() {
    // Read-only hooks: the theme the page shows, and the server config.
    const theme = lq.useTheme();
    const { config } = lq.useConfig();
    // The badge reads "Demo"; screen readers also hear the app and theme, as visually hidden
    // text (an aria-label on a plain <span> is not reliably announced).
    const detail = `${config?.app_name ?? "Loquent"}, ${theme.id} theme`;
    return h("span", { className: "hb-badge" }, "Demo", h("span", { className: "hb-visually-hidden" }, `: ${detail}`));
  }

  function Hello() {
    const shown = React.useSyncExternalStore(subscribe, () => hello);
    // Always in the DOM (a status region), so screen readers announce the text when it appears.
    return h("p", { className: "hb-hello", role: "status", "data-shown": shown ? "" : undefined }, shown ? "Hello from a plugin" : "");
  }

  lq.registerPart(
    "header",
    ({ Default, actions, ...props }) =>
      h(React.Fragment, null, h(Default, { ...props, actions: h(React.Fragment, null, h(Badge), actions) }), h(Hello)),
    { mode: "wrap" },
  );

  // A header button: Loquent renders it before Appearance, with the label as its accessible
  // name and tooltip. The icon is a React node (a custom element header gets string icons only).
  const icon = h(
    "svg",
    { width: 18, height: 18, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 1.75, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": "true", focusable: "false" },
    h("path", { d: "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12Z" }),
  );
  lq.addHeaderAction({ id: "hello", label: "Say hello", icon, onClick: toggleHello });
}
