import { expect, test, type Locator, type Page } from "@playwright/test";
import { MCP_PORT } from "./ports";

// What can't be undone takes two presses: one that is held down, a double click or a double tap
// at most asks (its second half may already say no). Real input only: a scripted click() behaves differently.

const presses: [string, (page: Page, button: Locator, at: { x: number; y: number }) => Promise<void>][] = [
  [
    "Enter held down",
    async (page, button) => {
      await button.focus();
      for (let i = 0; i < 9; i++) await page.keyboard.down("Enter"); // all but the first are repeats
      await page.keyboard.up("Enter");
    },
  ],
  [
    "a double click",
    async (page, button, { x, y }) => {
      const at = (await button.boundingBox())!;
      for (let i = 0; i < 2; i++) {
        await page.mouse.click(at.x + x, at.y + y);
        await page.waitForTimeout(100);
      }
    },
  ],
  [
    "a double tap",
    async (page, button, { x, y }) => {
      const at = (await button.boundingBox())!;
      for (let i = 0; i < 2; i++) {
        await page.touchscreen.tap(at.x + x, at.y + y);
        await page.waitForTimeout(100);
      }
    },
  ],
];
/** Back to the button, if the second half of the press hasn't said no already. */
async function sayNo(ask: Locator, button: Locator, name: string) {
  if (name === "Enter held down") await expect(ask).toBeVisible();
  if (await ask.isVisible()) await ask.getByRole("button", { name: /^(Cancel|Keep)/ }).click();
  await expect(button).toBeVisible();
}
/** Do something with the middle and the ends of a button. */
async function everywhere(button: Locator, fn: (at: { x: number; y: number }) => Promise<void>) {
  const { width, height } = (await button.boundingBox())!;
  for (const x of [2, width / 2, width - 2]) await fn({ x, y: height / 2 });
}

for (const width of [1280, 390])
  for (const [name, press] of presses)
    test.describe(`${name}, ${width} px wide`, () => {
      test.use({ viewport: { width, height: 800 }, hasTouch: name === "a double tap" });

      test("on a chat's Delete never does it", async ({ page }) => {
        const threads = ["one", "two", "three"].map((id) => ({ id, title: `Chat ${id}`, updated_at: new Date().toISOString() }));
        await page.route("**/api/threads", (route) => route.fulfill({ json: threads }));
        const deleted: string[] = [];
        await page.route("**/api/threads/*", (route) => {
          if (route.request().method() === "DELETE") deleted.push(route.request().url());
          return route.fulfill({ status: 204 });
        });
        await page.goto("/");
        await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();
        if (width < 700) await page.getByRole("button", { name: "Show chats" }).click();
        const row = page.getByRole("listitem").filter({ hasText: "Chat two" });
        await row.hover();
        const button = page.getByRole("button", { name: "Delete Chat two" });
        const ask = page.getByRole("group", { name: "Delete Chat two?" });
        await everywhere(button, async (at) => {
          await press(page, button, at);
          await page.waitForTimeout(50);
          expect(deleted).toEqual([]);
          await sayNo(ask, button, name);
        });
        await button.click();
        await ask.getByRole("button", { name: "Confirm delete" }).click();
        await expect.poll(() => deleted.length).toBe(1);
      });

      test.describe(() => {
        test.use({ baseURL: `http://127.0.0.1:${MCP_PORT}` });
        test("on Disconnect never does it", async ({ page }) => {
          const rows = [
            { server: "gh", title: "gh", status: "connected" },
            { server: "crm", title: "Customer relations", status: "needs_reconnect" },
          ];
          let disconnects = 0;
          await page.route("**/api/mcp/connections", (route) => route.fulfill({ json: rows }));
          await page.route("**/api/mcp/*/connection", (route) => {
            disconnects++;
            return route.fulfill({ status: 204 });
          });
          await page.goto("/");
          await page.getByRole("button", { name: "Connections" }).click();
          const panel = page.getByRole("dialog", { name: "Connections" });
          for (const { title } of rows) {
            const button = panel.getByRole("button", { name: `Disconnect ${title}` });
            const ask = panel.getByRole("group", { name: `Disconnect ${title}?` });
            await everywhere(button, async (at) => {
              await press(page, button, at);
              await page.waitForTimeout(50);
              expect(disconnects).toBe(0);
              await sayNo(ask, button, name);
            });
          }
        });
      });

      test.describe(() => {
        test.use({ baseURL: `http://127.0.0.1:${MCP_PORT}` });
        test("on Connect never leaves with a file attached", async ({ page }) => {
          let connects = 0;
          await page.route("**/api/mcp/connections", (route) => route.fulfill({ json: [{ server: "gh", title: "gh", status: "not_connected" }] }));
          await page.route("**/api/mcp/*/connect", (route) => {
            connects++;
            return route.fulfill({ status: 502, json: {} });
          });
          await page.goto("/");
          await page.getByRole("textbox", { name: "Message" }).fill("hello");
          await page.getByRole("button", { name: "Send message" }).click();
          const card = page.locator('[data-lq-part~="widget-connect"]');
          const inCard = card.getByRole("button", { name: /^Connect / });
          await expect(inCard).toBeEnabled();
          await page.locator('input[type="file"]').setInputFiles({ name: "a.txt", mimeType: "text/plain", buffer: Buffer.from("a") });
          await expect(page.getByText("a.txt")).toBeVisible();
          const tryAll = (button: Locator, ask: Locator, long = "") =>
            everywhere(button, async ({ x, y }) => {
              if (long) await button.locator("bdi").evaluate((el, name) => (el.textContent = name), long);
              await press(page, button, { x: long && x > 2 ? x + 60 : x, y });
              await page.waitForTimeout(50);
              expect(connects).toBe(0);
              if (await ask.isVisible()) await ask.click();
              await expect(button).toBeVisible();
            });
          const stay = page.getByRole("button", { name: "Stay here" });
          await tryAll(inCard, stay);
          await tryAll(inCard, stay, "Customer relations");
          await page.getByRole("button", { name: "Connections" }).click();
          await tryAll(page.getByRole("dialog", { name: "Connections" }).getByRole("button", { name: "Connect gh" }), stay);
        });
      });

      test("on Reset appearance never does it", async ({ page }) => {
        let resets = 0;
        await page.route("**/api/prefs", (route) => {
          if (route.request().method() === "DELETE") resets++;
          return route.continue();
        });
        await page.goto("/");
        await page.getByRole("button", { name: "Appearance" }).click();
        const panel = page.getByRole("dialog", { name: "Appearance" });
        const button = panel.getByRole("button", { name: "Reset appearance" });
        await button.scrollIntoViewIfNeeded();
        const ask = panel.getByRole("group", { name: "Confirm reset" });
        await everywhere(button, async (at) => {
          await press(page, button, at);
          await page.waitForTimeout(50);
          expect(resets).toBe(0);
          await sayNo(ask, button, name);
        });
      });
    });
