import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

// The Appearance panel end to end (auth "none": the prefs belong to the local user): pick a
// theme, hide the header with personal CSS, reload (it persists), recover with the shortcut
// (Review Focus 1) and with ?safe=1, then Reset.

const CSRF = { "X-Loquent-CSRF": "1" };
const HIDE_HEADER = '[data-lq-part~="header"]{display:none}';

const clear = (request: APIRequestContext) => request.delete("/api/prefs", { headers: CSRF });
const ready = (page: Page) => expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();
const panel = (page: Page) => page.getByRole("dialog", { name: "Appearance" });
const header = (page: Page) => page.locator('[data-lq-part~="header"]');
/** Pick a radio the way a user does: click its card or segment (the input itself is visually hidden). */
async function choose(page: Page, name: string) {
  // `has` is matched inside each label, so it starts from page, not from the panel.
  await panel(page).locator("label").filter({ has: page.getByRole("radio", { name, exact: true }) }).click();
  await expect(panel(page).getByRole("radio", { name, exact: true })).toBeChecked();
}

test.beforeEach(async ({ request }) => {
  await clear(request);
});
test.afterEach(async ({ request }) => {
  await clear(request);
});

test("theme and personal css persist; the shortcut and ?safe=1 recover; Reset clears", async ({ page }) => {
  await page.goto("/");
  await ready(page);
  const html = page.locator("html");

  // 1. Open the panel from the header.
  await page.getByRole("button", { name: "Appearance" }).click();
  await expect(panel(page)).toBeVisible();

  // 2. Midnight previews at once.
  await choose(page, "Midnight");
  await expect(html).toHaveAttribute("data-lq-theme", "midnight");

  // 3. CSS that hides the header, then Save.
  await panel(page).getByRole("textbox", { name: "Custom CSS" }).fill(HIDE_HEADER);
  await expect(header(page)).toBeHidden(); // the live preview
  await panel(page).getByRole("button", { name: "Save" }).click();
  await expect(panel(page).getByText("Saved.")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(panel(page)).toHaveCount(0);

  // 4. Reload: both persist, and the Appearance button is gone with the header.
  await page.reload();
  await ready(page);
  await expect(html).toHaveAttribute("data-lq-theme", "midnight");
  await expect(header(page)).toBeHidden();
  await expect(page.getByRole("button", { name: "Appearance" })).toBeHidden();

  // 5. The shortcut still opens the panel, at Reset (Review Focus 1).
  await page.getByRole("textbox", { name: "Message" }).focus();
  await page.keyboard.press("Control+Shift+Period");
  await expect(panel(page)).toBeVisible();
  await expect(panel(page).getByRole("button", { name: "Reset appearance" })).toBeFocused();
  await expect(panel(page).getByRole("button", { name: "Reset appearance" })).toBeInViewport();
  await page.keyboard.press("Escape");
  await expect(panel(page)).toHaveCount(0);
  // The Appearance button is hidden, so focus goes back where it was.
  await expect(page.getByRole("textbox", { name: "Message" })).toBeFocused();

  // 6. ?safe=1: the header is back and the banner shows.
  await page.goto("/?safe=1");
  await ready(page);
  await expect(header(page)).toBeVisible();
  await expect(html).not.toHaveAttribute("data-lq-theme", "midnight");
  const banner = page.getByRole("region", { name: "Safe mode" });
  await expect(banner).toContainText("Safe mode: your custom appearance is off for this page");

  // 7. Reset from the banner, reload: the default theme and no user CSS.
  await banner.getByRole("button", { name: "Reset appearance" }).click();
  await expect(banner.getByText("Appearance reset.")).toBeVisible();
  await page.goto("/");
  await ready(page);
  await expect(html).toHaveAttribute("data-lq-theme", "graphite"); // "system" in a light browser
  await expect(page.locator("#lq-user-css")).toHaveCount(0);
  await expect(header(page)).toBeVisible();
  expect(await (await page.request.get("/api/prefs")).json()).toEqual({});
});

test("closing without saving reverts the preview; nothing is stored", async ({ page, request }) => {
  await page.goto("/");
  await ready(page);
  await page.getByRole("button", { name: "Appearance" }).click();
  await choose(page, "Editorial");
  await choose(page, "Large");
  await expect(page.locator("html")).toHaveAttribute("data-lq-theme", "editorial");
  await expect(page.locator("html")).toHaveAttribute("data-lq-text", "l");
  // Escape with unsaved changes asks first, inside the panel.
  await page.keyboard.press("Escape");
  const ask = panel(page).getByRole("group", { name: "Discard unsaved changes?" });
  await expect(ask.getByRole("button", { name: "Keep editing" })).toBeFocused();
  await ask.getByRole("button", { name: "Keep editing" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-lq-theme", "editorial");
  await panel(page).getByRole("button", { name: "Cancel" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-lq-theme", "graphite");
  await expect(page.locator("html")).toHaveAttribute("data-lq-text", "m");
  await expect(page.getByRole("button", { name: "Appearance" })).toBeFocused();
  expect(await (await request.get("/api/prefs")).json()).toEqual({});
});

test("forbidden css is refused inline before anything is sent", async ({ page }) => {
  await page.goto("/");
  await ready(page);
  await page.getByRole("button", { name: "Appearance" }).click();
  // Client-side check first: nothing reaches the server.
  await panel(page).getByRole("textbox", { name: "Custom CSS" }).fill("@import url(x.css);");
  await panel(page).getByRole("button", { name: "Save" }).click();
  await expect(panel(page).getByRole("alert")).toHaveText("Custom CSS can't use @import, @layer, @property or a closing </style> tag.");
});
