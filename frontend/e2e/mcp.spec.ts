import { expect, test, type Page } from "@playwright/test";
import { MCP_PORT } from "./ports";

// The MCP cards against real MCP servers (e2e/fixtures/mcp_servers.py): approving a call,
// answering the server's questions, and connecting an account through a real sign-in redirect.
test.use({ baseURL: `http://127.0.0.1:${MCP_PORT}` });

const card = (page: Page, kind: string) => page.locator(`[data-lq-part~="widget-${kind}"]`);

async function send(page: Page, text: string) {
  await page.goto("/");
  await page.getByRole("textbox", { name: "Message" }).fill(text);
  await page.getByRole("button", { name: "Send message" }).click();
}

test("approve a call, answer the server's questions in any order, across a reload", async ({ page }) => {
  await send(page, "book");
  const approve = card(page, "approve");
  await expect(approve.locator("pre")).toHaveText('{\n  "hotel_id": 9007199254740993\n}');
  await expect(approve.getByRole("button", { name: "Approve" })).not.toBeFocused();
  await approve.getByRole("button", { name: "Approve" }).focus();
  await page.keyboard.press("Enter");
  await expect(approve.getByText("Approved")).toBeVisible();
  await expect(approve).toBeFocused();

  const [form, link] = [card(page, "elicit").nth(0), card(page, "elicit").nth(1)];
  await expect(form.locator("pre")).toHaveText("Where to?\n<b>Two lines.</b>");
  await expect(link.getByRole("link")).toHaveAttribute("href", /^http:\/\/127\.0\.0\.1:\d+\/terms$/);
  await link.getByRole("button", { name: "Done" }).click();
  await expect(link.getByText("Done")).toBeVisible();
  await expect(link.getByRole("button")).toHaveCount(0);

  await page.reload(); // cards come back from the stored events, and the first is still open
  await expect(link.getByText("Done")).toBeVisible();
  await form.getByRole("button", { name: "Send answer" }).click();
  await expect(form.getByText("This field is required.")).toHaveCount(2);
  await form.getByLabel("City").fill("Oslo");
  await form.getByLabel("Arrival").fill("2026-02-28T10:00");
  await form.getByLabel("Room").selectOption({ label: "Large" });
  await form.getByRole("button", { name: "Send answer" }).click();
  await expect(form.getByText("Answered")).toBeVisible();
  await expect(form.getByText("Large")).toBeVisible();

  const sure = card(page, "elicit").nth(2);
  await sure.getByRole("button", { name: "Accept" }).click();
  await expect(page.getByText(/Booked 9007199254740993/)).toBeVisible();
  await expect(page.locator('[data-lq-part~="activity-tool"]')).toHaveAttribute("data-lq-state", "done");
  await expect(page.locator(".lq-activity-label")).toHaveText("web · book");
});

test("reject a call", async ({ page }) => {
  await send(page, "book");
  await card(page, "approve").getByRole("button", { name: "Reject" }).click();
  await expect(page.getByText("Okay, I won't.")).toBeVisible();
  await expect(card(page, "approve").getByText("Rejected")).toBeVisible();
});

test("connect an account and come back", async ({ page }) => {
  await send(page, "hello");
  await card(page, "connect").getByRole("button", { name: "Connect gh" }).click();
  await expect(page.getByText("gh connected")).toBeVisible();
  await expect(card(page, "connect").getByText("Connected")).toBeVisible();
  await expect(page.getByText(/Result: Hello from GitHub/)).toBeVisible();
  expect(new URL(page.url()).hash).toMatch(/^#t=[^&]+$/);
});
