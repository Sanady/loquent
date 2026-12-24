# Loquent design system

Loquent's chat UI is a quiet instrument: a conversation column with room to breathe, a
sidebar that recedes, and one accent colour that marks what you can act on. It ships four
themes that share one structure and differ in colour, type and the physical feel of surfaces.
This file describes them, and the **styling contract** (named parts, tokens and states) that
your CSS can rely on.

The colour palette and the styling contract below are generated from `frontend/src/themes.ts`
and `frontend/src/parts.ts` (`npm --prefix frontend run gen:design`); a test fails when this
file is out of date. Everything else is written by hand.

## 1. Visual theme and atmosphere

**Graphite** (`graphite`, light, the default light theme). Precise and warm-neutral: chalk
white paper, stone greys that lean slightly brown, and a single indigo accent. Inter for text,
JetBrains Mono for code. Cards are white and sit on the page with a shadow that is barely
there, a warm grey haze rather than a drop. Nothing decorates; hierarchy comes from spacing
and weight.

**Graphite Dark** (`graphite-dark`, dark). The neutral twin: charcoal with surfaces that step
up in small increments, so depth reads as lightness, not as shadow. The indigo is lifted to a
pale periwinkle so dark ink sits on it at full contrast. Shadows are deep near-black falloff
with a faint highlight along the top edge, like light catching a bevel.

**Editorial** (`editorial`, light). Warm paper, all the way through. Ink black text on cream
stock with a terracotta accent, and Newsreader, a serif, for the app name and headings over
Inter body text. Corners are a little softer than elsewhere, shadows are sepia and so faint
the page reads flat, and the send button is a round terracotta seal.

**Midnight** (`midnight`, dark, the default dark theme). Deep navy, lit from within: surfaces
climb through blue-black steps, the accent is an electric teal that glows on focus and on the
send button only, and status dots carry a soft halo of their own colour. Geist for text,
JetBrains Mono for code. Shadows are navy-tinted with a cool highlight on the upper edge.

`default_theme: "system"` resolves to Graphite in a light OS scheme and Midnight in a dark one
(within the allowed `themes`).

## 2. Colour palette and roles

Every theme sets the same 21 colour tokens as `--lq-<token>` custom properties on
`[data-lq-theme="<id>"]`. Text roles meet WCAG AA (4.5:1) on the surfaces they sit on. Two
non-text roles are held to 3:1: `text-subtle` and `border-strong` (outlines that must be seen).
**`text-subtle` is for non-text decoration only** (chevrons, icons): any text, including
hints, list markers and notes, uses `text-muted` or stronger. `accent-soft` and `scrim` are translucent
(`#rrggbbaa`) and never used in contrast pairs.

<!-- gen:palette:start -->

### Graphite (`graphite`, light)

| Token | Name | Hex | Role |
|---|---|---|---|
| `--lq-bg` | Warm Chalk | `#fbfbfa` | page background |
| `--lq-bg-subtle` | Soft Stone | `#f4f4f2` | sidebar and quiet fills |
| `--lq-surface` | Clean White | `#ffffff` | cards, composer, widgets |
| `--lq-surface-raised` | Clean White | `#ffffff` | elevated surfaces, menus |
| `--lq-border` | Pale Pebble | `#e7e6e3` | hairlines and dividers |
| `--lq-border-strong` | Warm Slate | `#8a867f` | input outlines, meaningful borders (3:1 or better) |
| `--lq-text` | Near-Black Ink | `#18181b` | body text and headings |
| `--lq-text-muted` | Quiet Umber | `#5c5a55` | secondary text |
| `--lq-text-subtle` | Faded Pewter | `#85827b` | non-text decoration only: chevrons, icons (3:1, never text) |
| `--lq-accent` | Indigo Ink | `#4f46e5` | primary actions, links, active state |
| `--lq-accent-hover` | Deep Indigo | `#4338ca` | accent on hover or press |
| `--lq-accent-text` | Bright White | `#ffffff` | text on accent fills |
| `--lq-accent-soft` | Indigo Mist | `#4f46e51a` | translucent accent wash (selection, focus halo) |
| `--lq-user-bubble` | Pale Oat | `#f0efec` | the user's message bubble |
| `--lq-user-bubble-text` | Near-Black Ink | `#18181b` | text in the user's bubble |
| `--lq-code-bg` | Light Flint | `#f5f5f3` | code blocks and inline code |
| `--lq-focus-ring` | Indigo Ink | `#4f46e5` | keyboard focus outline |
| `--lq-success` | Forest Green | `#15803d` | completed, approved |
| `--lq-warning` | Burnt Amber | `#b45309` | caution |
| `--lq-danger` | Signal Red | `#c62828` | errors, destructive actions |
| `--lq-scrim` | Smoked Veil | `#18181b52` | overlay behind the drawer and dialogs |

### Graphite Dark (`graphite-dark`, dark)

| Token | Name | Hex | Role |
|---|---|---|---|
| `--lq-bg` | Charcoal | `#111113` | page background |
| `--lq-bg-subtle` | Coal | `#0d0d0f` | sidebar and quiet fills |
| `--lq-surface` | Graphite Slate | `#18181a` | cards, composer, widgets |
| `--lq-surface-raised` | Lifted Slate | `#1f1f22` | elevated surfaces, menus |
| `--lq-border` | Dark Seam | `#28282b` | hairlines and dividers |
| `--lq-border-strong` | Ash Grey | `#67666b` | input outlines, meaningful borders (3:1 or better) |
| `--lq-text` | Soft Bone | `#ededeb` | body text and headings |
| `--lq-text-muted` | Warm Fog | `#a3a19c` | secondary text |
| `--lq-text-subtle` | Dim Smoke | `#77756f` | non-text decoration only: chevrons, icons (3:1, never text) |
| `--lq-accent` | Lifted Periwinkle | `#818cf8` | primary actions, links, active state |
| `--lq-accent-hover` | Pale Periwinkle | `#a5b4fc` | accent on hover or press |
| `--lq-accent-text` | Charcoal Ink | `#111113` | text on accent fills |
| `--lq-accent-soft` | Periwinkle Haze | `#818cf824` | translucent accent wash (selection, focus halo) |
| `--lq-user-bubble` | Raised Basalt | `#232326` | the user's message bubble |
| `--lq-user-bubble-text` | Soft Bone | `#ededeb` | text in the user's bubble |
| `--lq-code-bg` | Coal | `#0d0d0f` | code blocks and inline code |
| `--lq-focus-ring` | Lifted Periwinkle | `#818cf8` | keyboard focus outline |
| `--lq-success` | Fresh Mint | `#4ade80` | completed, approved |
| `--lq-warning` | Warm Amber | `#fbbf24` | caution |
| `--lq-danger` | Coral Red | `#f87171` | errors, destructive actions |
| `--lq-scrim` | Black Veil | `#000000a6` | overlay behind the drawer and dialogs |

### Editorial (`editorial`, light)

| Token | Name | Hex | Role |
|---|---|---|---|
| `--lq-bg` | Warm Paper | `#faf7f2` | page background |
| `--lq-bg-subtle` | Aged Vellum | `#f3eee5` | sidebar and quiet fills |
| `--lq-surface` | Cream Stock | `#fffdf9` | cards, composer, widgets |
| `--lq-surface-raised` | Bright Cream | `#fffefb` | elevated surfaces, menus |
| `--lq-border` | Parchment Edge | `#e6dfd2` | hairlines and dividers |
| `--lq-border-strong` | Driftwood | `#918675` | input outlines, meaningful borders (3:1 or better) |
| `--lq-text` | Press Ink | `#1f1b16` | body text and headings |
| `--lq-text-muted` | Walnut Brown | `#6b6155` | secondary text |
| `--lq-text-subtle` | Weathered Tan | `#8f8474` | non-text decoration only: chevrons, icons (3:1, never text) |
| `--lq-accent` | Terracotta | `#c2410c` | primary actions, links, active state |
| `--lq-accent-hover` | Baked Clay | `#9a3412` | accent on hover or press |
| `--lq-accent-text` | Paper White | `#fffaf5` | text on accent fills |
| `--lq-accent-soft` | Terracotta Wash | `#c2410c1a` | translucent accent wash (selection, focus halo) |
| `--lq-user-bubble` | Oat Linen | `#efe8dc` | the user's message bubble |
| `--lq-user-bubble-text` | Press Ink | `#1f1b16` | text in the user's bubble |
| `--lq-code-bg` | Pale Sand | `#f4efe6` | code blocks and inline code |
| `--lq-focus-ring` | Terracotta | `#c2410c` | keyboard focus outline |
| `--lq-success` | Olive Green | `#3f6212` | completed, approved |
| `--lq-warning` | Ochre | `#a16207` | caution |
| `--lq-danger` | Brick Red | `#b91c1c` | errors, destructive actions |
| `--lq-scrim` | Sepia Veil | `#1f1b1652` | overlay behind the drawer and dialogs |

### Midnight (`midnight`, dark)

| Token | Name | Hex | Role |
|---|---|---|---|
| `--lq-bg` | Deep Navy | `#0b1020` | page background |
| `--lq-bg-subtle` | Abyss Blue | `#0e1428` | sidebar and quiet fills |
| `--lq-surface` | Night Slate | `#121a33` | cards, composer, widgets |
| `--lq-surface-raised` | Lifted Indigo Slate | `#17213d` | elevated surfaces, menus |
| `--lq-border` | Dusk Seam | `#1c2440` | hairlines and dividers |
| `--lq-border-strong` | Steel Lavender | `#5a6792` | input outlines, meaningful borders (3:1 or better) |
| `--lq-text` | Moonlit White | `#e6e9f2` | body text and headings |
| `--lq-text-muted` | Mist Blue | `#9aa3bd` | secondary text |
| `--lq-text-subtle` | Distant Haze | `#6e7896` | non-text decoration only: chevrons, icons (3:1, never text) |
| `--lq-accent` | Electric Teal | `#22d3ee` | primary actions, links, active state |
| `--lq-accent-hover` | Bright Aqua | `#67e8f9` | accent on hover or press |
| `--lq-accent-text` | Abyss Ink | `#04121a` | text on accent fills |
| `--lq-accent-soft` | Teal Glow | `#22d3ee1f` | translucent accent wash (selection, focus halo) |
| `--lq-user-bubble` | Midnight Indigo | `#172039` | the user's message bubble |
| `--lq-user-bubble-text` | Moonlit White | `#e6e9f2` | text in the user's bubble |
| `--lq-code-bg` | Void Navy | `#080c19` | code blocks and inline code |
| `--lq-focus-ring` | Electric Teal | `#22d3ee` | keyboard focus outline |
| `--lq-success` | Sea Green | `#34d399` | completed, approved |
| `--lq-warning` | Gold | `#fbbf24` | caution |
| `--lq-danger` | Rose | `#fb7185` | errors, destructive actions |
| `--lq-scrim` | Ink Veil | `#02040ab3` | overlay behind the drawer and dialogs |

<!-- gen:palette:end -->

## 3. Typography rules

- **Body** (`--lq-font-body`): Inter Variable in Graphite, Graphite Dark and Editorial; Geist
  Variable in Midnight. Each falls back to the system UI stack, so text stays visible while a
  font loads (`font-display: swap`). Fonts are self-hosted and loaded per theme, so a theme
  only downloads the faces it uses.
- **Display** (`--lq-font-display`): the same as body, except Editorial, which sets headings,
  the app name and widget titles in Newsreader (a serif, weight 500 to 600, slightly tightened).
- **Mono** (`--lq-font-mono`): JetBrains Mono Variable for code blocks and inline code.
- **Scale**: `text-xs` 12px, `text-sm` 13px, `text-base` 15px, `text-lg` 17px, `text-xl` 20px,
  `text-2xl` 24px, with `leading-tight` 1.25 and `leading-normal` 1.6. `data-lq-text="s|l"`
  on `<html>` rescales the whole ramp.
- **Weights**: `--lq-weight-normal` 400, `--lq-weight-medium` 500 (labels, buttons, the
  thread list) and `--lq-weight-semibold` 600 (headings, titles). Components use only these.

## 4. Component stylings

- **Radius.** Graphite, Graphite Dark and Midnight use a tight scale: small controls at 6px,
  inputs and buttons at 8px, cards at 12px, the composer at 16px, and fully round pills.
  Editorial softens each step to 8, 10, 14 and 20px. Read them as `--lq-radius-sm|md|lg|xl|pill`.
- **Shadow.** Light themes use layered, low-opacity shadows tinted to the theme (warm stone in
  Graphite, sepia in Editorial): a hairline contact shadow plus a wide, soft fall. Dark themes
  add a 1px inner highlight on the top edge and a deeper, near-black fall. Three steps,
  `--lq-shadow-1` (resting), `-2` (composer, cards) and `-3` (menus, drawer).
  **The only px allowed in a component shadow is the focus halo**: a 3px `accent-soft` ring
  around a focused field. Every other shadow is a `--lq-shadow-*` token.
- **Messages.** The user's text sits in a `user-bubble` pill; the assistant's reply is unboxed
  prose in the conversation column. Finished assistant messages show an action bar.
- **Activity and widgets.** Steps and tool calls are small pills with a status dot (running,
  done, failed, stopped); an MCP tool's pill puts the server's name before the tool's. Widgets
  (confirm, select, form) are cards on `surface`; Midnight lets them fall from `surface-raised`
  into `surface`.
- **MCP cards.** Approve, Connect and a server's question reuse the widget card. Text from a
  server or a model sits in a bordered `code-bg` box of its own that wraps, scrolls and says
  "Scroll to see everything" when it does; server and tool names, a link's host and the buttons
  stay outside it, and names and hosts wrap, never cut. A question also has a `warning`-tinted
  band across the top that names the server and stays in view while a long form scrolls, so it
  can't be taken for an approval; the server's own labels and descriptions carry a line in the
  same tint, Loquent's hints and errors don't. What a card shows is in a shadow root, so tokens
  restyle it and other CSS doesn't.
- **Composer.** A single `surface` card holding pending files, the textarea and the attach and
  send buttons. It gains an accent focus halo while the textarea is focused.
- **Appearance panel.** A modal sheet from the right edge (full width on narrow screens) on
  `surface` with `--lq-shadow-3`, over the `scrim`. Each theme card holds a tiny chat window
  (sidebar, user bubble, reply lines, composer and send button) drawn with that theme's own
  tokens, so the cards stay true whatever theme the page is in; "System" shows its light and
  dark pair split on a diagonal. The chosen card takes the `accent` border and `accent-soft`
  wash; accent swatches are rings in `text` colour; text size and density are segmented
  controls whose chosen segment carries an `accent` border; custom CSS is a `code-bg`
  monospace editor with a byte counter.
- **Connections panel.** The same sheet, with one bordered list of services. A row holds the
  service's name over a status chip, and its button on the right (Needs reconnect has two:
  Reconnect over Disconnect). The chip always says the status in words with an icon of its own
  (check, warning triangle, empty circle); its tint is `success`, `warning` or `border-strong`.
  Questions and errors open inside the row; what worked is said in a `success` box above the
  list. Dividers and outlined buttons use `border-strong`, to show on dark surfaces.
- **Motion.** `--lq-duration-fast` 120ms and `--lq-duration-normal` 200ms on
  `cubic-bezier(0.2, 0, 0, 1)`; both drop to 0 under `prefers-reduced-motion: reduce`.

## 5. Layout principles

- A 4px spacing base (`--lq-space-1` to `-10`: 4, 8, 12, 16, 20, 24, 32, 40, 48, 64px).
  `data-lq-density="compact"` tightens the whole scale.
- The conversation is a single centred column, `--lq-content-width` (700px); the sidebar is
  `--lq-sidebar-width` (264px). Below the narrow breakpoint the sidebar becomes a drawer over a
  `scrim`.
- The header is a slim bar: title on the left, actions on the right. The composer is docked
  under the conversation, never floating over it.
- Themes never set `space-*` or `text-*`, so density and text size apply to every theme.

## 6. Styling contract

The contract is what your CSS and plugins may depend on: part names, tokens, state attributes,
root attributes and the plugin API. It is versioned with semver in `STYLE_CONTRACT_VERSION`
(the plugin API's `lq.version` is the same number): removing or renaming anything is a major
bump, adding is a minor bump. Snapshot tests (`src/__snapshots__/contract.json` and
`plugin-api.json`) fail on any change until the snapshot and the version are updated
(CONTRIBUTING.md, "Styling contract").

### Selecting a part

Parts are marked with `data-lq-part`, a **space-separated token list**, like `class`. One
element can carry several tokens (`data-lq-part="activity activity-tool"`), so always use the
token-list selector `[data-lq-part~="name"]`, never `=`:

```css
/* Style a part: rounder, flatter assistant code blocks. */
[data-lq-part~="code-block"] {
  border-radius: var(--lq-radius-xl);
  box-shadow: none;
}
/* States are attributes on the same element. */
[data-lq-part~="activity"][data-lq-state="stopped"] {
  border-color: var(--lq-danger);
}
/* Re-colour with tokens, in one theme only. Unlayered CSS beats the brand layer too, so this
   wins over `theme.accent` without !important. Only a locked token (`lock_tokens`) holds. */
[data-lq-theme="midnight"] {
  --lq-accent: #a78bfa;
  --lq-accent-text: #0b0618;
}
```

### Where each part lands, and its states

`PART_TARGETS` in `parts.ts` names the element each part lands on; the table below is
generated from it, including the **conditional parts** (those present only in some situations:
`empty-state`, `message-user`, `message-actions`, `composer-attach`, `appearance-panel`,
`connections-panel`, `login`, `drawer`). The states a part may carry are listed with it.

- `data-lq-state` is one of `streaming` (assistant message while it arrives), `running`,
  `done`, `error`, `stopped`. It appears on `message` (assistant), `activity` (`running`,
  `done`, `error` when an MCP tool call failed, or `stopped` when its run ended before it
  finished), `error`, `attachment` (`error`)
  and the `composer-send` button (`running` while a run is active).
- `data-lq-theme`, `data-lq-scheme`, `data-lq-density` and `data-lq-text` sit on `<html>` and
  are part of the contract, with the values listed below: scope a rule to one theme with
  `[data-lq-theme="midnight"]`, or to dark themes and dark brand palettes with
  `[data-lq-scheme="dark"]`.
- `data-lq-role` is `user` or `assistant`, on `message`.
- `data-lq-active="true"` marks the current `thread-item`.

<!-- gen:contract:start -->

Contract version: **1.1.0**. Select a part with `[data-lq-part~="<name>"]`.

#### Parts

| Part | Lands on |
|---|---|
| `app` | The root element of the whole UI, including the login screen. |
| `sidebar` | The chats nav. |
| `sidebar-header` | The top of the sidebar: the brand (logo and app name, plus the close button when narrow) above new-chat. |
| `new-chat` | The New chat button in the sidebar. |
| `thread-list` | The scrolling container of thread groups. Also holds the empty hint. |
| `thread-item` | One thread row (viewing, renaming or confirming delete). data-lq-active=true on the current thread. |
| `main` | The column holding header, conversation and composer. |
| `header` | The top bar. |
| `header-title` | The header title: the open thread's title, or the app name when no thread is open or it has no title. |
| `header-actions` | The group of header buttons. |
| `conversation` | The scrolling conversation region. |
| `empty-state` | The greeting shown when the thread has no items. Absent otherwise. |
| `message` | A message row, user or assistant. data-lq-role=user\|assistant; assistant rows carry data-lq-state=streaming\|done. |
| `message-user` | The user's text bubble inside a user message row. Absent for attachments-only messages. |
| `message-assistant` | The assistant's body (markdown, or the typing indicator) inside an assistant message row. |
| `message-actions` | The action bar under a finished assistant message. Absent while streaming or empty. |
| `markdown` | The rendered markdown container of an assistant message. |
| `code-block` | A fenced code block, including its header bar. |
| `activity` | One step or tool row (same element as activity-step or activity-tool). data-lq-state=running\|done\|error\|stopped (error: an MCP tool call that failed; stopped: it was still running when its run ended, so it will not finish). |
| `activity-step` | Kind token on the activity row for a step. |
| `activity-tool` | Kind token on the activity row for a tool call. |
| `widget` | Every widget element, including the pending and fallback placeholders. Kind tokens widget-confirm\|widget-select\|widget-form\|widget-approve\|widget-connect\|widget-elicit sit on the same element once rendered. |
| `widget-confirm` | Kind token on the widget element for a confirm widget. |
| `widget-select` | Kind token on the widget element for a select widget. |
| `widget-form` | Kind token on the widget element for a form widget. |
| `widget-approve` | Kind token on the widget element for the card that asks to approve an MCP tool call. Its content is in a shadow root: only tokens reach it. |
| `widget-connect` | Kind token on the widget element for the card that asks the user to connect an account to an MCP server. Its content is in a shadow root: only tokens reach it. |
| `widget-elicit` | Kind token on the widget element for a question an MCP server asks in the middle of a tool call. Its content is in a shadow root: only tokens reach it. |
| `error` | An error item in the conversation. data-lq-state=error. |
| `composer` | The composer card: the visible box around the pending files, the input and its buttons (inside the message form). |
| `composer-input` | The message textarea. |
| `composer-attach` | The attach button. Absent when attachments are disabled. |
| `composer-send` | The send button, or the stop button while a run is active (then data-lq-state=running). |
| `attachment` | An attachment chip in a message. data-lq-state=error when it could not be opened. |
| `appearance-panel` | The appearance settings region. Conditional: only while the panel is open. |
| `connections-panel` | The list of MCP servers that take the user's own account, with their status. Conditional: only while the panel is open. |
| `login` | The sign-in screen. Conditional: only in password mode without a user. |
| `drawer` | Alias on the sidebar wrapper (the element around sidebar). Conditional: only on narrow screens with the drawer open. |

#### Scale tokens

`--lq-font-body`, `--lq-font-display`, `--lq-font-mono`, `--lq-text-xs`, `--lq-text-sm`, `--lq-text-base`, `--lq-text-lg`, `--lq-text-xl`, `--lq-text-2xl`, `--lq-leading-tight`, `--lq-leading-normal`, `--lq-weight-normal`, `--lq-weight-medium`, `--lq-weight-semibold`, `--lq-space-1`, `--lq-space-2`, `--lq-space-3`, `--lq-space-4`, `--lq-space-5`, `--lq-space-6`, `--lq-space-7`, `--lq-space-8`, `--lq-space-9`, `--lq-space-10`, `--lq-radius-sm`, `--lq-radius-md`, `--lq-radius-lg`, `--lq-radius-xl`, `--lq-radius-pill`, `--lq-shadow-1`, `--lq-shadow-2`, `--lq-shadow-3`, `--lq-duration-fast`, `--lq-duration-normal`, `--lq-ease`, `--lq-content-width`, `--lq-sidebar-width`

#### States

`data-lq-state=streaming`, `data-lq-state=running`, `data-lq-state=done`, `data-lq-state=error`, `data-lq-state=stopped`, `data-lq-role=user`, `data-lq-role=assistant`, `data-lq-active=true`

#### Root attributes (on `<html>`)

| Attribute | Values |
|---|---|
| `data-lq-theme` | `graphite`, `graphite-dark`, `editorial`, `midnight` |
| `data-lq-scheme` | `light`, `dark` |
| `data-lq-density` | `comfortable`, `compact` |
| `data-lq-text` | `s`, `m`, `l` |

#### Theme ids

`graphite`, `graphite-dark`, `editorial`, `midnight`

#### The MCP cards

`widget-approve`, `widget-connect` and `widget-elicit` ask the user to approve something, so CSS
rules from outside don't match anything in them: what they show is in a shadow root, and the
element that carries the part fixes its own properties too. Style the inside of these cards with
tokens only. To place a card, style what is around it.

This guards against CSS that breaks a card by accident. It is no protection against CSS written
to deceive. CSS outside a card can still:

- cover all or part of it, also with false text, or hide, move or cut off the whole card;
- redefine a font by its name with `@font-face`, so that letters look like other letters;
- register a token again with `@property`, so that its value is ignored in the cards.

So take developer, plugin and personal CSS only from a source you trust.

The tokens are the theme author's trusted choice: nothing stops tokens that don't contrast, and
with those these cards can be unreadable. If you set colour tokens, check that `text` and
`text-muted` have a contrast of at least 4.5:1 on `surface`, `surface-raised` and `code-bg`,
`danger` on `surface-raised`, and `accent-text` on `accent` and `accent-hover`.

<!-- gen:contract:end -->

### Cascade layers

Loquent's own CSS lives in cascade layers, declared in this order:

```css
@layer lq.lock, lq.reset, lq.base, lq.components, lq.themes, lq.brand, lq.prefs, lq.utilities;
```

**Developer CSS (`custom_css_path`) and user CSS are unlayered, so they beat every Loquent
layer** regardless of selector specificity: a plain `[data-lq-part~="composer"] { ... }` is
enough, and so is `:root { --lq-accent: ... }`. The full precedence, strongest first:

1. `lq.lock`: `lock_tokens`, written at runtime into `<style id="lq-lock">` as `!important`
   rules on `:root`, every element below it and their `::before`, `::after`, `::marker` and
   `::placeholder`. `!important` reverses layer order, so the
   first layer's `!important` beats every later layer and all unlayered CSS, `!important` or
   not. A locked token (and the tokens derived from it) keeps its brand or theme value.
2. Unlayered developer and user CSS. It doesn't reach the inside of the MCP cards, which are
   drawn in a shadow root: a rule like `pre { white-space: pre; overflow: hidden }` would
   otherwise cut off the arguments a user approves, and an overlay on every button could turn a
   click on them into an approval. Restyle these cards with tokens.
3. `lq.utilities`.
4. `lq.prefs`: the user's appearance prefs (the accent family), written at runtime into
   `<style id="lq-prefs">`.
5. `lq.brand`: the `theme` brand keys, written at runtime into `<style id="lq-brand">` as
   `:root` rules.
6. `lq.themes`: the four theme palettes.
7. `lq.components`, `lq.base` (scale tokens), `lq.reset`.

### User CSS and what locks hold

A chat user's own stylesheet (`allow_user_css`, at most `max_user_css_kb`) only ever affects
their own page. It is applied as the text of `<style id="lq-user-css">`, the last element of
`<body>`, after your `branding/custom.css`, so on equal specificity the user's rule wins on
their screen. `?safe=1` skips the user's prefs and CSS for that page load (your brand, locks
and `custom.css` still apply).

The server refuses, and the UI never applies, user CSS that contains:

- `@import` or `@layer`, which could put rules into the `lq.lock` layer;
- `@property`, which could register a locked token with a syntax its locked value fails, so
  the token falls back to the user's `initial-value`;
- `</style`, or a NUL character.

The check reads the CSS as a browser does (escapes such as `@\69mport` count, comments and
strings don't), so a commented-out `@import` is fine.

**What the CSP still lets user CSS do.** The page's Content-Security-Policy
(`default-src 'self'`, `img-src 'self' data: blob:`) blocks every off-site request, so user CSS
can't load from, or leak anything to, another origin. A `url()` can still make a same-origin
`GET`, which carries the user's own cookies (Loquent's `GET` routes never change state), and
show `data:` images.

**Stored CSS that stops passing is hidden, not deleted.** Lowering `max_user_css_kb`, or an
upgrade that tightens the rules above (it bumps `RULES_VERSION` in `loquent.prefs`), stops
serving stored CSS that no longer passes. It stays stored, and a `PUT` that can't see it keeps
it, until the user saves new CSS or resets (`DELETE`). The server records the rules version
each stylesheet was checked under, so a `GET` skips the scan for CSS already checked under the
current rules; CSS checked under an older version is scanned on every `GET` until the user's
next save rewrites it (a `GET` never writes). That scan is bounded by `max_user_css_kb` and
runs off the event loop.

**Locks bind the token, not the visuals.** `lock_tokens` guarantees that `--lq-accent` (and
the tokens derived from it) keeps your value on every element and its `::before`, `::after`,
`::marker` and `::placeholder`. Other pseudo-elements (`::selection`, `::first-line`,
`::backdrop`, ...) and the inside of a plugin web component's `::part()` are not covered. User
CSS can also still restyle a part directly, for example `[data-lq-part~="composer"] button { background: hotpink }`. Use locks
to keep brand tokens consistent, not as a way to stop users changing how their own page
looks.

### The Appearance panel and recovery

Chat users change their own look from the **Appearance** button in `header-actions`, which
opens the `appearance-panel` part: theme (System first, then the allowed `themes`), accent
(hidden when `accent` is locked), text size (`data-lq-text`), density (`data-lq-density`),
custom CSS (hidden when `allow_user_css` is off) and Reset. With `allow_user_prefs` off the
button and the panel are not rendered.

- **Draft, preview, Save.** Every change previews on the page at once (custom CSS 300 ms after
  typing stops) and is stored only on Save. Closing the panel without saving returns to the
  saved prefs; Escape or a scrim click with unsaved changes first asks "Discard unsaved
  changes?" inside the panel (Cancel and × close at once).
- **Where prefs land.** Theme, text size and density are the root attributes above; the
  accent family is written into `<style id="lq-prefs">` (`@layer lq.prefs`); user CSS is the
  text of `<style id="lq-user-css">`, the last element of `<body>`.
- **The theme cards** put `data-lq-theme` on each thumbnail. Every theme's tokens are scoped
  to `[data-lq-theme="<id>"]`, not `:root`, so any element can carry one; that is also how
  your CSS can render a themed island. The thumbnails show the stock themes (the brand layer
  is written to `:root`); the page previews the brand-adjusted result.
- **A `?theme=` preview** disables the theme cards ("Previewing *Theme* from the link"); the
  other sections still work.
- **Recovery.** **Ctrl+Shift+.** (**Cmd+Shift+.** on a Mac, matched by key position so any
  layout works) opens the panel scrolled to Reset from anywhere, even when user CSS hides the
  header. Opened that way (and in safe mode) the user CSS is paused while the panel is open,
  with the note "Your custom CSS is paused while this panel is open from the shortcut.", so CSS
  that blanks the page or hides `appearance-panel` can't hide Reset. It resumes on close, or
  once the user edits the CSS; nothing stored changes. `?safe=1` skips the user's prefs and CSS for one page load and shows a banner, "Safe
  mode: your custom appearance is off for this page", with **Reset appearance**.
- **First paint.** Before React renders, the last prefs this browser cached (with the
  settings seen then) are applied, so a returning user doesn't see the stock look flash. That
  happens before the signed-in user is known: the boot screen, and the "Can't reach the
  server" screen when the config can't load, show the cached prefs of whoever last used this
  browser. The chat and the login screen never do: once the user is known, prefs cached for
  anyone else are dropped in the same render, and the server's copy wins.
- **API.** `GET /api/prefs`, `PUT /api/prefs` (replaces the keys the user can see, keeps
  stored ones the settings hide, such as a locked accent or CSS over today's size limit) and `DELETE /api/prefs` (Reset,
  never rate-limited). The panel maps the server's refusal reasons (`css_too_large`,
  `css_forbidden`, `theme_not_allowed`, `prefs_disabled`, `accent_invalid`, `accent_locked`,
  `invalid`, and a `429`) to plain messages, and checks size and forbidden at-rules itself
  before sending.

### The Connections panel

With MCP servers that take the user's own account, a **Connections** button (a plug) in
`header-actions` opens the `connections-panel` part. It lists those servers as Connected, Needs
reconnect or Not connected, with Connect, Reconnect and Disconnect as they apply. Connecting leaves
the page to sign in; the page then comes back with the panel open and says how it went. An unsent
message is kept over that, in this tab's `sessionStorage`, until it is sent or cleared or the user
signs out; attached files can't be kept, so the user is asked first. A disconnect goes on when the
panel is closed, and a notice then tells the same user how it ended. The panel is an ordinary
part of the page: style it with your CSS like the Appearance panel. Like that panel, it can't be
replaced by a plugin.

### Plugins

A developer can ship JavaScript plugins in `plugins_dir` (`loquent serve --plugins-dir`). The
README's Plugins guide walks through both flavours, the `<stem>.tools.json` format and asking
a plugin widget from a Python agent (`ui.ask(PluginWidget("order_card", message, key=...))`);
this is the API reference. Each `.js` / `.mjs` file default-exports
`function setup(lq)`. Plugins load after the first render, one at a time in name order, from
`plugins/<file>` relative to the page's base (so sub-path hosting works). `lq` is also on
`window.lq`. Examples, with no build step, are in `examples/plugins/`: `header-badge.js` (React:
a header wrapper and a "Say hello" header action) and `order-card.js` (a Web Component
widget), plus `jsx/`, a Vite library-mode setup for plugins written in JSX (`npm install`,
`npm run build`), whose two shims (`lq-react-shim.js`, `lq-react-dom-shim.js`) map
`react`, the JSX runtime, `react-dom` and `react-dom/client` to `lq.React` and `lq.ReactDOM`.

**Plugins are trusted code.** A plugin runs in the page with the same access as Loquent itself:
it can read everything the user sees, make requests as the user, block keyboard shortcuts
(even Ctrl/Cmd+Shift+.) and hide or cover any part of the UI. Install only plugins you would
ship in Loquent, and never put secrets in `plugins_dir`: it is served publicly. **`?safe=1`
is the recovery path**: it loads the page with no plugin JS or CSS at all.

**Model output is untrusted.** A widget's `args` (`el.args`), a message part's `props.item`
and `useThread().items` come from the model, and a prompt injection can put anything in them.
Render them as text: React's escaping (`{item.text}`) or `textContent`, never `innerHTML`,
`dangerouslySetInnerHTML` or `insertAdjacentHTML`. A plugin that must render markup from them
owns sanitising it. The page CSP limits the damage when one gets this wrong (no off-site
scripts, requests or form posts, no `<base>` change) but cannot stop markup drawn in the page:

```
default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; form-action 'self'; base-uri 'self'; frame-ancestors 'none'
```

(`frame-ancestors` lists the `frame_ancestors` setting when it is set.)

| `lq.` | What it does |
|---|---|
| `version` | `"1.1.0"`, semver'd with the styling contract. The plugin API surface is pinned in `src/__snapshots__/plugin-api.json`: the parts and the modes each allows, the keys of `lq`, the widget props, the `PluginItem` keys, its kinds and each kind's states, the `el.actions` entry keys, the custom element property names (`args`, `answer`, `interactive`, `props`, `actions`) and the `lq-answer` event. Changing any of it means bumping `lq.version`. |
| `React`, `ReactDOM` | The app's own instances: use these, never a second copy. `ReactDOM` is react-dom plus `createRoot` and `hydrateRoot` from react-dom/client (for a plugin that renders React into its own element's shadow root). |
| `registerPart(name, C, {mode})` | Replace (`mode: "replace"`, the default) or wrap (`"wrap"`) a part. Parts: `header`, `sidebar` and `message` (replace or wrap), and `empty-state`, `composer` and `login`, which are **wrap-only in 1.x so far** (their built-ins hold the sending, signing in and suggestions, with no props API yet): replacing one throws an error that says to pass `{mode: "wrap"}`. A replacement gets the part's props (below); a wrapper also gets `Default`, the built-in component, to render inside. `C` is a React component or a custom element tag (below). Registering a part twice: the last wins, with a console warning. Any other name throws, listing these. `appearance-panel` can never be replaced. |
| `registerWidget(tool, C)` | Draw the widget for a tool call, looked up by tool name before the built-ins. Plugin tools are declared in a `<stem>.tools.json` beside the plugin and validated on the server. A React `C` gets `{args, answer, interactive, submit}`; `args` come from the model (render them as text). `interactive` is false while a run is starting or running, or once answered, and only widgets the last run left waiting are interactive. `submit(value)` resolves `true` when the server accepted the answer (after the run it started ends; if the connection dropped, when the stored thread holds that answer) and `false` when refused (busy, invalid, a 400) or when nobody can tell; it never throws. A plugin tool answers `{values: {...}}`, like the Form. Loquent's own MCP cards (`loquent_approve`, `loquent_connect`, `loquent_elicit`) can't be replaced: style them through their parts. A tool the server does not offer (not in `.tools.json`, not a built-in) logs a one-time console warning: its widget would never show. Give plugin tools distinctive, prefixed names (`acme_order_card`, not `confirm` or `search`): the agent sees them beside its own backend tools, and a clash confuses the model and which widget draws the call. |
| `addHeaderAction({id, label, icon?, onClick})` | Add a button to the header, before Appearance. `label` is its accessible name and tooltip; `icon` is a React node or a string (a custom element header only gets a string icon). A repeated `id` replaces the earlier action. An action has no pressed state yet: a toggle shows its state in what it changes, not on the button. |
| `useThread()` | Read-only: `{id, title, items, run, busy}` for the open thread. `items` are `PluginItem`s (below). |
| `useConfig()` | Read-only: `{config, user}`. `user` is `undefined` while not yet known and `null` when nobody is signed in. |
| `useTheme()` | `{id, scheme, tokens}` for the theme the page shows, following the Appearance panel, and re-read when `branding/custom.css` or a plugin stylesheet finishes loading and when plugin loading ends. |
| `tokens()` | The computed `--lq-*` values now, keyed by contract token name (`accent`, `space-4`). |

- **Read-only state.** `useThread().items` are frozen `PluginItem`s; `useConfig().config` is
  the app's live object, shared with the rest of the UI. Read them; never mutate them.
  Development builds deep-freeze them, so a mutation throws there instead of corrupting the
  UI in production.
- **`PluginItem`.** A stable, minimal view of one thread item, never the app's internal
  state: `{id, kind, role?, text?, tool?, server?, args?, answer?, state?}`. `kind` is `"message"`,
  `"activity"` (a step, or a tool call the agent ran), `"widget"` or `"error"`. `id` is the
  message or tool call id (`step-<n>` and `error-<n>` otherwise). `role` (`"user"` or
  `"assistant"`) is set on messages. `text` is a message's text, a step's name or an error's
  message. `tool` is a tool call's or widget's tool name (`loquent_confirm` for a built-in).
  `server` (since 1.1.0) is the MCP server of a tool call, as its row shows it; `tool` stays the
  full name. It may be guessed from a `<server>__<tool>` name, which an agent's own tool can
  have too.
  `args` is the parsed arguments object; it is `null` while they stream, and when they are not
  a JSON object (malformed JSON, a string, an array). Empty arguments (`""` or `{}`) are `{}`.
  `answer` is a widget's stored answer. A widget's `args` and `answer` are copies, never the
  app's own objects. `state` is one of `PLUGIN_ITEM_STATES[kind]`: `"streaming"` or `"done"`
  for a message, `"running"` or `"done"` for an activity, `"streaming"`, `"pending"` or
  `"answered"` for a widget, and absent for an error. An unchanged item keeps the same object.
  Everything but `id`, `kind` and `state` comes from the model: render it as text.
- **Part props.** What a replacement gets (a wrapper gets the same plus `Default`; a custom
  element gets them as `el.props`):

  | Part | Modes | Props |
  |---|---|---|
  | `header` | replace, wrap | `title` (the open thread's title, or the app name); `actions` (the header's buttons: the built-in New chat, Appearance and Sign out that apply, and the plugin actions); `navToggle` (the show/hide chats button, or null when the chat list is hidden). |
  | `sidebar` | replace, wrap | `id` (put it on the root element: the toggle's `aria-controls`); `onNavigate()` (call after opening a chat: closes the narrow drawer); `onClose` (closes the narrow drawer; undefined when wide). |
  | `message` | replace, wrap | `item` (a `PluginItem`, `kind: "message"`); `actions` (the Regenerate button on the last assistant message, else undefined). A wrapper may pass `Default` a changed copy of `item` (other text, say). |
  | `empty-state` | wrap | none |
  | `composer` | wrap | none |
  | `login` | wrap | none |

  A plugin that replaces `header` must render `props.actions`, or the Appearance button is
  gone. The **Ctrl/Cmd+Shift+.** shortcut still opens the panel at Reset, because it never
  depends on plugin DOM.
- **Plugin CSS.** A `<stem>.css` beside a plugin is linked unlayered, like `custom.css`, after
  the app CSS and `branding/custom.css` and before `<style id="lq-user-css">`. User CSS
  stays last in `<body>` and wins.
- **Safe mode.** With `?safe=1`, no plugin JS or CSS loads at all, and `window.lq` is not set.
  The banner says "Safe mode: your custom appearance and plugins are off for this page", and
  a plugin widget's tool call shows the built-in fallback with "This plugin widget is off in
  safe mode."
- **Error isolation.** A plugin whose import fails (a 404, a syntax error), whose default export
  is not a function, or whose `setup` throws is logged as
  `[loquent] plugin <file> failed` and skipped; the others still load. A replacement or
  wrapper that throws while rendering gives way to the built-in part, a widget to the
  built-in fallback, and a header action to nothing; each is logged once, and React does not
  log it again. Registering again (a fixed component) starts over with a fresh boundary. A
  throwing `onClick` is logged.
- **Errors inside a wrapped `Default`.** An error thrown inside the `Default` a wrapper renders
  may be the built-in's, or come from plugin content passed into it (a badge in
  `props.actions`). Either way the plain built-in is rendered with the original props. If that
  renders, the plugin was to blame and it is logged as the plugin's. If it throws again, the
  built-in itself is broken: that is never logged as a plugin failure, and it goes on as it
  would without plugins.
- **The app error screen.** An error nothing else catches (a broken built-in part, say) shows a
  plain, themed "Something went wrong." screen with **Reload** and **Open in safe mode**
  (`?safe=1`), never a blank page.
- **Late registration.** Registering from async code after `setup` returns still works: the UI
  re-renders whenever a plugin registers something.

#### The Web Component flavour

`registerPart` and `registerWidget` also take a custom element tag name instead of a
component. The plugin defines the element itself with `customElements.define`. The tag must be
a valid custom element name: lowercase, starting with a letter and containing a hyphen, such
as `order-card`; anything else throws a clear error. Until the element is defined (Loquent
waits with `customElements.whenDefined`), a part shows its built-in `Default` and a widget
shows "Preparing…". A tag still undefined once plugins have loaded logs a one-time console
warning. Errors are isolated as above.

- **Widgets.** Loquent renders `<tag>` inside the widget wrapper (`class="lq-widget"`,
  `data-lq-part="widget"`, `data-widget="<tool>"`) and assigns three **properties** (not
  attributes), assigning each again whenever it changes: `el.args` (the call's arguments,
  `{message, key?}`, from the model: set it with `textContent`, never `innerHTML`), `el.answer`
  (the stored answer, or `undefined`) and `el.interactive` (false while a run is going or once
  answered, and only the latest unanswered widget is interactive; render the controls
  disabled then). To answer,
  the element dispatches an **`lq-answer`** `CustomEvent` whose `detail` is the answer, such as
  `{values: {decision: "approve"}}`. It may be dispatched from inside the shadow root with
  `bubbles: true, composed: true`. Loquent submits it like `submit(value)`; an answer while
  not interactive is ignored, and the server validates it against the tool's schema. A tag
  still undefined once plugins have loaded shows the built-in fallback, with a one-time console
  warning, until it is defined.
- **When properties arrive.** Loquent assigns the properties after React has created and
  connected the element, so `connectedCallback` runs before `args` is set: render from
  property setters (as `order-card.js` does), not from `connectedCallback`. A property no
  longer passed is set to `undefined`.
- **Parts.** A replacement element gets `el.props`, the part's props object (above). For
  `header` it also gets `el.actions`: the header's buttons as data,
  `[{id, label, icon?, expanded?, onClick}]` in order, since an element cannot render React
  nodes. The array keeps its identity until a button changes (not on every streamed token). They are the built-in `toggle-nav` (when the chat list is shown: its `label` is
  "Show chats" or "Hide chats" and `expanded` says whether the list is open; render it with
  `aria-expanded`, or a narrow screen has no way to open the chat list), `new-chat` (when it
  is hidden), the plugin actions (with `icon` when it is a string), `connections` and
  `appearance` (with `expanded` while the panel is open; `connections` since 1.1.0) and `sign-out`, those that apply. Each `onClick` logs a
  failure instead of throwing into the element's code. Update the buttons in place, keyed by
  `id`, when `el.actions` changes: focus returns to the button that opened the chat drawer or
  a panel when it closes (the composer when that button is gone). In wrap mode
  the built-in part is rendered as the element's light-DOM children: show it with a `<slot>`.
- **Theme tokens.** `--lq-*` tokens are CSS custom properties, which inherit into shadow DOM:
  `var(--lq-accent)`, `var(--lq-surface)`, `var(--lq-font-body)` and the rest work inside the
  shadow root with no extra step, and follow every theme, the user's accent and text size.
  Page CSS cannot reach inside the shadow root otherwise; an element exposes what may be
  styled with `part="…"`. The example's `part="card"` is reachable as
  `order-card::part(card)`.

### Internal variables are not API

Variables that start with `--lqi-` (for example `--lqi-glow` or `--lqi-new-chat-bg`) are
**internal and outside semver**. Themes use them as private knobs, and they can change or
disappear in any release. Do not depend on them; use the `--lq-*` tokens and the parts.

### The legacy `theme` keys: a brand layer

The `theme` setting (`accent`, `background`, `surface`, `text`, `muted`, `radius`, `font`) is
a **brand layer** on top of the active theme: it sets the matching `--lq-*` tokens in the
`lq.brand` cascade layer, so it beats the theme but not your unlayered CSS or the user's
(see the precedence above). `font` sets both `--lq-font-body` and `--lq-font-display`.
Text on accent fills is black or white, whichever contrasts more, and `focus-ring` follows the
accent, stepped to at least **3:1** on the background and surfaces when the accent is too
faint.

When you set `background`, the palette is yours in every theme and the remaining surfaces are
derived from it. With the default `system` theme, Loquent then picks the theme that matches
your background's scheme (Graphite for a light one, Midnight for a dark one). In any theme,
the roles a theme would otherwise supply for its own scheme are derived for your surfaces:

- `focus-ring` at least **3:1** on the background and surfaces;
- without an `accent`, the theme's accent, stepped to **4.5:1** (it is also link text);
- `success`, `warning` and `danger` from Graphite's values on a light background (Graphite
  Dark's on a dark one), stepped to at least **4.5:1**;
- code keeps the theme's syntax colours only while each holds 4.5:1 on the derived `code-bg`;
  otherwise code blocks fall back to `text` and `text-muted`.

Readable text is enforced for derived colours: `text` and `text-muted` are stepped to at least
**4.5:1** on the background, `bg-subtle`, the surfaces and `code-bg`, and `text-subtle` to at
least **3:1**. A colour you set explicitly is kept, with a console warning if it falls below
its floor.

### Previewing a theme

`/?theme=<id>` previews a theme without changing any setting. It is honoured only when the id
is in the server's allowed `themes`, it is never stored, and reloading without it returns to
the normal choice. It is meant for previews and screenshots.

### Upgrading from 0.1

Release 0.1 had one stylesheet, a light/dark toggle and a handful of `--lq-*` variables. The
redesign replaces them with four themes, the token set above and the parts contract.

**Token map.** The names marked *alias* still read the new token through a deprecated alias
(`styles/legacy.css`, layer `lq.base`, on `:root` and the `app` part). Aliases are read-only,
not part of the contract or its snapshot, never read by Loquent itself, and will be removed in
a future major release. Setting an old name changes nothing: set the new token.

| 0.1 name | Now | Alias |
|---|---|---|
| `--lq-background` | `--lq-bg` | alias |
| `--lq-muted` | `--lq-text-muted` | alias |
| `--lq-radius` | `--lq-radius-lg` (the `theme.radius` value; `-sm`, `-md`, `-xl` scale from it) | alias |
| `--lq-font` | `--lq-font-body` (`theme.font` also sets `--lq-font-display`) | alias |
| `--lq-on-accent` | `--lq-accent-text` | alias |
| `--lq-elevated` | `--lq-surface-raised` | alias |
| `--lq-accent`, `--lq-surface`, `--lq-text`, `--lq-border`, `--lq-border-strong`, `--lq-accent-soft`, `--lq-danger`, `--lq-font-display`, `--lq-font-mono`, `--lq-radius-sm` | same name | (unchanged) |
| `--lq-shadow` | `--lq-shadow-1` / `-2` / `-3` | none |
| `--lq-hover` | none: use `color-mix(in srgb, var(--lq-text) 6%, transparent)` | none |
| `--lq-danger-soft` | none: use `color-mix(in srgb, var(--lq-danger) 9%, transparent)` | none |

**Other changes.**

- **Markup.** Elements carry `data-lq-part` and `data-lq-state`; target those. The `lq-*`
  class names are internal and changed throughout. `.lq-root[data-mode]` is gone: scope dark
  rules with `[data-lq-scheme="dark"]` on `<html>`.
- **Light/dark toggle.** Replaced by theme selection in the Appearance panel. The `lq-color-mode` localStorage key is
  no longer read. `system` follows the device, or the brand background's scheme when
  `theme.background` is set.
- **Brand background.** It used to hide the toggle and force its scheme. Now it keeps the
  brand palette in every theme (R25) with the derived roles described in
  [the brand layer](#the-legacy-theme-keys-a-brand-layer).
- **Precedence.** `theme` keys used to be inline styles on `<html>` that beat plain CSS.
  They are now the `lq.brand` layer, so your unlayered CSS wins without `!important`;
  only `lock_tokens` holds against it.
- **`custom_css_path`.** Unset serves an empty stylesheet; set to a missing file is a 404
  with a startup warning.
