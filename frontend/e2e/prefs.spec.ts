import { expect, test, type APIRequestContext } from "@playwright/test";

// Stored prefs in a real browser (auth "none": the prefs belong to the local user). The
// Appearance panel flow is Task 10's appearance.spec.ts; this checks the load path: cache,
// server wins, DOM order of the user CSS, the lq.prefs layer and ?safe=1.

const CSRF = { "X-Loquent-CSRF": "1" };
const put = (request: APIRequestContext, data: object) => request.put("/api/prefs", { data, headers: CSRF });

const PREFS = {
  theme: "editorial",
  accent: "#0a7d5a",
  text: "l",
  density: "compact",
  css: '[data-lq-part~="header"] { outline: 3px solid rgb(1, 2, 3); }',
};

test.afterEach(async ({ request }) => {
  await put(request, {});
});

test("stored prefs and user css apply, after the developer stylesheet", async ({ page, request }) => {
  const saved = await put(request, PREFS);
  expect(saved.status()).toBe(200);
  const owner = saved.headers()["x-loquent-user"];
  expect(owner).toBeTruthy();
  await page.goto("/");
  const html = page.locator("html");
  await expect(html).toHaveAttribute("data-lq-theme", "editorial");
  await expect(html).toHaveAttribute("data-lq-text", "l");
  await expect(html).toHaveAttribute("data-lq-density", "compact");
  await expect(page.locator('[data-lq-part~="header"]')).toHaveCSS("outline-color", "rgb(1, 2, 3)");

  const order = await page.evaluate(() => {
    const style = document.getElementById("lq-user-css")!;
    const link = document.querySelector('link[href="branding/custom.css"]')!;
    return {
      last: document.body.lastElementChild === style,
      afterLink: !!(link.compareDocumentPosition(style) & Node.DOCUMENT_POSITION_FOLLOWING),
      accent: getComputedStyle(document.documentElement).getPropertyValue("--lq-accent").trim(),
      prefsSheet: document.getElementById("lq-prefs")?.textContent ?? "",
      cache: localStorage.getItem("lq-prefs"),
    };
  });
  expect(order.last).toBe(true);
  expect(order.afterLink).toBe(true);
  expect(order.accent).toBe("#0a7d5a");
  expect(order.prefsSheet).toContain("@layer lq.prefs");
  // Cached per user: the local user's id, the prefs, and the gates seen in the config.
  const entry = JSON.parse(order.cache!);
  expect(entry.prefs).toEqual(PREFS);
  expect(entry.userId).toBe(owner); // the id the server scopes prefs by
  expect(entry.gates).toEqual({ allow_user_prefs: true, allow_user_css: true, lock_tokens: [] });

  // Another device changed the prefs: on the next load the server wins over the cache.
  await put(request, { text: "s" });
  await page.reload();
  await expect(html).toHaveAttribute("data-lq-text", "s");
  await expect(page.locator("#lq-user-css")).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("lq-prefs") ?? "{}").prefs)).toEqual({ text: "s" });
});

test("?safe=1 skips user prefs and css and keeps the cache", async ({ page, request }) => {
  await put(request, PREFS);
  await page.goto("/");
  await expect(page.locator("#lq-user-css")).toHaveCount(1);
  await page.goto("/?safe=1");
  await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();
  const html = page.locator("html");
  await expect(html).not.toHaveAttribute("data-lq-theme", "editorial");
  await expect(html).toHaveAttribute("data-lq-text", "m");
  await expect(page.locator("#lq-user-css")).toHaveCount(0);
  await expect(page.locator("#lq-prefs")).toHaveCount(0);
  const cache = await page.evaluate(() => localStorage.getItem("lq-prefs"));
  expect(JSON.parse(cache!).prefs).toEqual(PREFS);
  // The developer stylesheet still loads.
  await expect(page.locator('link[href="branding/custom.css"]')).toHaveCount(1);
});

test("a cache owned by someone else is dropped once the user is known", async ({ page, request }) => {
  await put(request, { text: "s" });
  await page.goto("/");
  await expect(page.locator("html")).toHaveAttribute("data-lq-text", "s");
  await page.evaluate(() =>
    localStorage.setItem(
      "lq-prefs",
      JSON.stringify({ userId: "someone-else", prefs: { css: "html { outline: 9px solid red }", text: "l" }, gates: { allow_user_prefs: true, allow_user_css: true, lock_tokens: [] } }),
    ),
  );
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-lq-text", "s");
  await expect(page.locator("#lq-user-css")).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("lq-prefs") ?? "{}").prefs)).toEqual({ text: "s" });
});

test("the server refuses user css that could beat the locks", async ({ request }) => {
  for (const css of [
    "@import url(x.css);",
    "@\\69mport url(x.css);",
    "@layer lq.lock { :root { --lq-accent: red !important } }",
    "@property --lq-accent { syntax: 'red'; inherits: true; initial-value: red }",
  ]) {
    const r = await put(request, { css });
    expect(r.status()).toBe(400);
    expect(await r.json()).toEqual({ error: "invalid_prefs", reason: "css_forbidden" });
  }
});
