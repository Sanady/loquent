import { expect, test, type Page } from "@playwright/test";
import { USERS_PORT } from "./ports";

// One page, two users (e2e/fixtures/users_app.py): what a user leaves on the page when their
// session ends is never the next user's, with or without a login screen in between.
test.use({ baseURL: `http://127.0.0.1:${USERS_PORT}` });

const box = (page: Page) => page.getByRole("textbox", { name: "Message" });
const log = (page: Page) => page.getByRole("log", { name: "Conversation" });

async function signIn(page: Page, user: string) {
  await page.getByLabel("Username").fill(user);
  await page.getByLabel("Password").fill(`${user}-password`);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(box(page)).toBeVisible();
}

async function say(page: Page, text: string) {
  await box(page).fill(text);
  await page.getByRole("button", { name: "Send message" }).click();
}

const attach = (page: Page) => page.locator("input[type=file]").setInputFiles({ name: "alice.txt", mimeType: "text/plain", buffer: Buffer.from("x") });

/** Nothing of Alice's on the page, in the address or kept in the tab. */
async function nothingOfAlices(page: Page) {
  const left = await page.evaluate(() => document.documentElement.outerHTML + location.href + JSON.stringify({ ...sessionStorage }));
  expect(left).not.toMatch(/otters|alice|part\d|#t=/i);
  await expect(box(page)).toHaveValue("");
}

for (const next of ["bob", "alice"])
  test(`the session ends, a send is refused, and ${next} signs in`, async ({ page, context }) => {
    await page.goto("/");
    await signIn(page, "alice");
    await say(page, "all about otters");
    await expect(log(page).getByText("Noted: all about otters")).toBeVisible();
    await expect(page).toHaveURL(/#t=/);
    const { hash } = new URL(page.url());
    await context.clearCookies();
    await attach(page);
    await say(page, "more otters");
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();

    await signIn(page, next);
    if (next === "bob") {
      await nothingOfAlices(page);
      await say(page, "hello");
      await expect(log(page).getByText("Noted: hello")).toBeVisible();
      await expect(page.getByText(/otters/)).toHaveCount(0);
    } else {
      await expect(log(page).getByText("Noted: all about otters")).toBeVisible();
      await expect(box(page)).toHaveValue("more otters");
      await expect(page.getByRole("list", { name: "Files to send" })).toContainText("alice.txt");
      expect(new URL(page.url()).hash).toBe(hash);
    }
  });

test("another tab signs in as somebody else, while a reply is streaming here", async ({ page, context }) => {
  await page.goto("/");
  await signIn(page, "alice");
  await say(page, "slow otters");
  await expect(log(page).getByText(/part3/)).toBeVisible();
  await attach(page);
  await box(page).fill("unsent otters");

  const other = await context.newPage();
  await other.goto("/");
  await other.getByRole("button", { name: "Sign out" }).click();
  await signIn(other, "bob");
  await say(other, "hi there");
  await expect(log(other).getByText("Noted: hi there")).toBeVisible();

  await expect(log(page).getByText(/part20/)).toBeVisible(); // still running, still Alice's page
  await page.bringToFront();
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page.getByRole("navigation", { name: "Chats" }).getByRole("button", { name: "hi there", exact: true })).toBeVisible();
  await nothingOfAlices(page);
  await page.waitForTimeout(500); // and nothing more of the reply arrives
  await nothingOfAlices(page);
  await expect(page.getByRole("button", { name: "Stop response" })).toHaveCount(0);
});
