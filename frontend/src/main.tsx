import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
// Cascade order: the layer statement first, then scale tokens, themes and components (all
// layered). KaTeX's stylesheet (unlayered) loads with KaTeX, on demand (components/richText.ts).
import "./styles/layers.css";
import "./styles/tokens.css";
// Deprecated 0.1 token names, read-only aliases (not part of the contract).
import "./styles/legacy.css";
import "./styles/themes/graphite.css";
import "./styles/themes/graphite-dark.css";
import "./styles/themes/editorial.css";
import "./styles/themes/midnight.css";
import "./styles/components/shell.css";
import "./styles/components/controls.css";
import "./styles/components/sidebar.css";
import "./styles/components/header.css";
import "./styles/components/composer.css";
import "./styles/components/empty.css";
import "./styles/components/login.css";
import "./styles/components/drawer.css";
import "./styles/components/message.css";
import "./styles/components/markdown.css";
import "./styles/components/code.css";
import "./styles/components/activity.css";
import "./styles/components/widget.css";
import "./styles/components/error.css";
import "./styles/components/attachment.css";
import "./styles/components/appearance.css";
import "./styles/components/connections.css";
import { App } from "./App";
import { api } from "./api/client";
import { onCaughtError } from "./plugins/Slot";
import { bootPrefs, watchPrefs } from "./state/appearance";

// First paint: the cached prefs and user CSS, before React renders, when the cache names its
// user (skipped with ?safe=1). The config and user aren't known yet: the cached gates stand in,
// and once the user is known (App) prefs owned by anyone else are dropped and the server's
// win. watchPrefs refetches whenever the page is shown again.
bootPrefs();

// onCaughtError: plugin errors caught by a PluginBoundary are logged once there, not again by React.
createRoot(document.getElementById("root")!, { onCaughtError }).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

watchPrefs(api);
