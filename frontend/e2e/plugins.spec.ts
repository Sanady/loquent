import { expect, test, type Page } from "@playwright/test";
import { PLUGIN_PORT } from "./ports";

// The server runs with --plugins-dir e2e/fixtures/plugins (copies of examples/plugins:
// header-badge.js and order-card.js) and the agent e2e/fixtures/plugin_agent.py.
test.use({ baseURL: `http://127.0.0.1:${PLUGIN_PORT}` });

const log = (page: Page) => page.getByRole("log", { name: "Conversation" });
const card = (page: Page) => log(page).locator("order-card").last();

async function send(page: Page, text: string) {
  const box = page.getByRole("textbox", { name: "Message" });
  await box.fill(text);
  await expect(page.getByRole("button", { name: "Send message" })).toBeEnabled();
  await box.press("Enter");
}

const threadId = (page: Page) => new URL(page.url()).hash.match(/t=([^&]+)/)?.[1] ?? "";

/** The order_card call still waiting for an answer in the open thread. */
async function pendingCallId(page: Page): Promise<string> {
  const r = await page.request.get(`/api/threads/${threadId(page)}`);
  expect(r.ok()).toBe(true);
  const { events } = (await r.json()) as { events: { type: string; toolCallId?: string; toolCallName?: string }[] };
  const answered = new Set(events.filter((e) => e.type === "TOOL_CALL_RESULT").map((e) => e.toolCallId));
  const calls = events.filter((e) => e.type === "TOOL_CALL_START" && e.toolCallName === "order_card" && !answered.has(e.toolCallId));
  expect(calls.length).toBeGreaterThan(0);
  return calls[calls.length - 1].toolCallId!;
}

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();
});

test("the header badge plugin wraps the header and keeps its buttons", async ({ page }) => {
  const badge = page.locator('[data-lq-part~="header"] .hb-badge');
  await expect(badge).toBeVisible();
  // "Demo" on screen; the app and theme as visually hidden text for screen readers.
  await expect(badge).toHaveText(/^Demo: Chat, \w[\w-]* theme$/);
  await expect(badge.locator(".hb-visually-hidden")).toHaveText(": Chat, graphite theme");
  expect(await badge.locator(".hb-visually-hidden").evaluate((el) => el.getBoundingClientRect().width)).toBeLessThanOrEqual(1);
  expect(await badge.getAttribute("aria-label")).toBeNull();
  // props.actions passed on: the built-in Appearance button is still there, after the badge.
  await expect(page.getByRole("button", { name: "Appearance" })).toBeVisible();
  // Its stylesheet (header-badge.css) was linked.
  await expect(page.locator('link[data-lq-plugin-css="header-badge.css"]')).toHaveCount(1);
  expect(await badge.evaluate((el) => getComputedStyle(el).borderRadius)).not.toBe("0px");
});

test("the header badge plugin's Say hello action appears and fires", async ({ page }) => {
  const header = page.locator('[data-lq-part~="header"]');
  const hello = header.getByRole("button", { name: "Say hello" });
  await expect(hello).toBeVisible();
  // A plugin action comes before the built-in Appearance button.
  const labels = await header.locator('[data-lq-part~="header-actions"] button').evaluateAll((bs) => bs.map((b) => b.getAttribute("aria-label")));
  expect(labels.indexOf("Say hello")).toBeLessThan(labels.indexOf("Appearance"));
  const notice = page.locator(".hb-hello");
  await expect(notice).toHaveRole("status");
  await expect(notice).toHaveText("");
  await hello.click();
  await expect(notice).toHaveText("Hello from a plugin");
  await expect(notice).toBeVisible();
  await hello.click();
  await expect(notice).toHaveText("");
});

test("a custom element header at 390px gets the chat list toggle in el.actions", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  // A late registration through window.lq: a header element that renders el.actions as buttons.
  await page.evaluate(() => {
    class E2eHeader extends HTMLElement {
      constructor() {
        super();
        this.attachShadow({ mode: "open" }).innerHTML =
          "<style>:host{display:flex;gap:8px;align-items:center;padding:8px 16px;border-bottom:1px solid var(--lq-border);color:var(--lq-text);font-family:var(--lq-font-body)}" +
          "h2{flex:1;margin:0;font-size:var(--lq-text-base)}button{font:inherit;color:inherit;background:var(--lq-surface);border:1px solid var(--lq-border-strong);border-radius:var(--lq-radius-md);padding:4px 10px}</style>" +
          "<h2>Custom header</h2><div class=actions></div>";
      }
      #onClick = new Map<string, () => void>();
      // Updated in place, keyed by id, so a focused button keeps focus when the actions change.
      set actions(list: { id: string; label: string; expanded?: boolean; onClick(): void }[]) {
        const box = this.shadowRoot!.querySelector(".actions")!;
        const old = new Map(Array.from(box.querySelectorAll("button"), (b) => [b.dataset.id!, b]));
        const buttons = list.map((a) => {
          let b = old.get(a.id);
          if (!b) {
            b = document.createElement("button");
            b.type = "button";
            b.dataset.id = a.id;
            b.addEventListener("click", () => this.#onClick.get(a.id)?.());
          }
          this.#onClick.set(a.id, a.onClick);
          b.textContent = a.label;
          if (a.expanded !== undefined) b.setAttribute("aria-expanded", String(a.expanded));
          return b;
        });
        buttons.forEach((b, i) => box.children[i] !== b && box.insertBefore(b, box.children[i] ?? null));
        while (box.children.length > buttons.length) box.lastElementChild!.remove();
      }
    }
    customElements.define("e2e-header", E2eHeader);
    (window as unknown as { lq: { registerPart(p: string, c: string): void } }).lq.registerPart("header", "e2e-header");
  });
  const toggle = page.locator("e2e-header").getByRole("button", { name: "Show chats" });
  await expect(toggle).toBeVisible();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(page.locator("e2e-header").getByRole("button", { name: "Appearance" })).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await expect(page.locator('[data-lq-part~="drawer"]')).toBeVisible();
  await expect(page.locator("e2e-header").getByRole("button", { name: "Hide chats" })).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Escape");
  const closed = page.locator("e2e-header").getByRole("button", { name: "Show chats" });
  await expect(closed).toHaveAttribute("aria-expanded", "false");
  // Focus returns to the element's own toggle, inside its shadow root.
  await expect(closed).toBeFocused();
});

test("the order card renders in its shadow root and answers with lq-answer", async ({ page }) => {
  await send(page, "order");
  await expect(log(page).getByText("Here is the order.")).toBeVisible();
  const el = card(page);
  await expect(el).toBeVisible();
  // Inside the element's shadow root, with part="card".
  const shadow = await el.evaluate((node) => {
    const root = node.shadowRoot;
    const part = root?.querySelector('[part="card"]');
    const approve = root?.querySelector<HTMLButtonElement>("button.approve");
    // The theme token inherits into the shadow root: the button's fill is the page's --lq-accent.
    const probe = document.createElement("div");
    probe.style.background = "var(--lq-accent)";
    document.body.append(probe);
    const accent = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return {
      inShadow: !!part && !node.querySelector('[part="card"]'),
      summary: root?.querySelector(".summary")?.textContent,
      approveBg: approve ? getComputedStyle(approve).backgroundColor : null,
      accent,
    };
  });
  expect(shadow.inShadow).toBe(true);
  expect(shadow.summary).toBe("2 x Widget, $18.00");
  expect(shadow.approveBg).toBe(shadow.accent);
  await expect(el.locator("xpath=..")).toHaveAttribute("data-widget", "order_card");
  await expect(el.locator("xpath=..")).toHaveClass(/lq-widget/);

  // The status region is there (empty) before any decision, so the decision is announced.
  await expect(el.getByRole("status")).toHaveText("");
  expect(await el.getByRole("button", { name: "Approve" }).getAttribute("aria-pressed")).toBeNull();

  // Approve (by keyboard): the agent continues with the answer, and the card shows it, disabled.
  await el.getByRole("button", { name: "Approve" }).focus();
  await page.keyboard.press("Enter");
  await expect(log(page).getByText("Order approved.")).toBeVisible();
  await expect(el.getByRole("status")).toHaveText("Approved");
  // Focus stayed in the card (on it), not lost to the page when the buttons were disabled.
  expect(await el.evaluate((node) => node.shadowRoot?.activeElement?.getAttribute("part"))).toBe("card");
  // The card is a group named by its eyebrow, so focus landing on it is announced as "Order".
  await expect(el.getByRole("group", { name: "Order", exact: true })).toBeFocused();
  await expect(el.getByRole("button", { name: "Approve" })).toBeDisabled();
  await expect(el.getByRole("button", { name: "Reject" })).toBeDisabled();
});

test("a forged answer to the order card is refused with 400", async ({ page }) => {
  await send(page, "order");
  await expect(card(page).getByRole("button", { name: "Approve" })).toBeEnabled();
  const toolCallId = await pendingCallId(page);
  for (const answer of [
    { values: { decision: "maybe" } }, // not in the schema's enum
    { values: { decision: "approve", refund: true } }, // a field the schema does not have
    { values: {} }, // the required decision is missing
    { decision: "approve" }, // not {values: {...}}
  ]) {
    const r = await page.request.post("/api/runs", {
      headers: { "X-Loquent-CSRF": "1" },
      data: { thread_id: threadId(page), input: { type: "tool_result", tool_call_id: toolCallId, answer }, page_query: {} },
    });
    expect(r.status(), JSON.stringify(answer)).toBe(400);
    expect(await r.json()).toMatchObject({ error: "invalid_answer" });
  }
  // Nothing was answered: the real card still works.
  await card(page).getByRole("button", { name: "Reject" }).click();
  await expect(log(page).getByText("Order rejected.")).toBeVisible();
});

test("safe mode: no badge, and the order card shows the built-in fallback", async ({ page }) => {
  await send(page, "order");
  await expect(card(page)).toBeVisible();
  const id = threadId(page);
  await page.goto(`/?safe=1#t=${id}`);
  await expect(page.getByRole("region", { name: "Safe mode" })).toBeVisible();
  await expect(log(page).getByText("Here is the order.")).toBeVisible();
  const fallback = log(page).locator(".lq-widget-fallback");
  await expect(fallback).toBeVisible();
  await expect(fallback).toContainText("2 x Widget, $18.00");
  await expect(fallback).toContainText("This plugin widget is off in safe mode.");
  await expect(page.locator(".hb-badge")).toHaveCount(0);
  await expect(page.locator("order-card")).toHaveCount(0);
  await expect(page.locator("link[data-lq-plugin-css]")).toHaveCount(0);
  expect(await page.evaluate(() => "lq" in window)).toBe(false);
});

test("the reset shortcut still opens the Appearance panel with plugins loaded", async ({ page }) => {
  await expect(page.locator(".hb-badge")).toBeVisible();
  await page.keyboard.press("Control+Shift+Period");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Reset appearance" })).toBeFocused();
});

test("an error nothing else catches shows the app error screen, not a blank page", async ({ page }) => {
  // A config the built-in chat cannot render (hide must be a list): a broken built-in.
  await page.route("**/api/config", async (route) => {
    const res = await route.fetch();
    await route.fulfill({ response: res, json: { ...(await res.json()), hide: 5 } });
  });
  await page.goto("/");
  const alert = page.getByRole("alert");
  await expect(alert.getByRole("heading", { name: "Something went wrong." })).toBeVisible();
  await expect(alert.getByRole("button", { name: "Reload" })).toBeVisible();
  const safe = alert.getByRole("link", { name: "Open in safe mode" });
  await expect(safe).toHaveAttribute("href", "/?safe=1");
  // Themed by the tokens: the page background is the theme's, not the browser default.
  const bg = await page.locator(".lq-fatal").evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(bg).not.toBe("rgba(0, 0, 0, 0)");
  await page.unroute("**/api/config");
  await safe.click();
  await expect(page.getByRole("region", { name: "Safe mode" })).toBeVisible();
});
