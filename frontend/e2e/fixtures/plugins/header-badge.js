// header-badge.js: a React plugin with no build step.
//
// It wraps the header and adds a small badge before the header's buttons. A wrapper gets the
// header's props (title, actions, navToggle) plus Default, the built-in header. It passes the
// buttons on in props.actions: a header plugin that drops them drops the Appearance button
// too (Ctrl/Cmd+Shift+. still opens the panel).
//
// Styling lives in header-badge.css beside this file, which Loquent links automatically.
export default function setup(lq) {
  const { React } = lq;
  const h = React.createElement;

  function Badge() {
    // Read-only hooks: the theme the page shows, and the server config.
    const theme = lq.useTheme();
    const { config } = lq.useConfig();
    const label = `${config?.app_name ?? "Loquent"} demo, ${theme.id} theme`;
    return h("span", { className: "hb-badge", title: label, "aria-label": label }, "Demo");
  }

  lq.registerPart(
    "header",
    ({ Default, actions, ...props }) => h(Default, { ...props, actions: h(React.Fragment, null, h(Badge), actions) }),
    { mode: "wrap" },
  );
}
