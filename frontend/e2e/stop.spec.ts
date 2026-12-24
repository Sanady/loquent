import { expect, test, type Page } from "@playwright/test";

// Stop and Send are in the same place: one press on Stop never sends, however it is made and
// whatever changes under it. Real input only: a scripted click() behaves differently.

const TOUCH = ["a tap", "a finger"];
const box = (page: Page) => page.getByRole("textbox", { name: "Message" });
const log = (page: Page) => page.getByRole("log", { name: "Conversation" });
const stop = (page: Page) => page.getByRole("button", { name: "Stop response" });
const send = (page: Page) => page.getByRole("button", { name: "Send message" });

/** Count the runs asked for; with `hold`, the first event of each comes that much later. */
async function countRuns(page: Page, hold = 0) {
  const runs = { n: 0 };
  await page.route("**/api/runs", async (route) => {
    runs.n++;
    await new Promise((r) => setTimeout(r, hold));
    await route.continue().catch(() => {}); // stopped meanwhile
  });
  return runs;
}

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await expect(box(page)).toBeVisible();
});

const presses: [string, (page: Page) => Promise<void>][] = [
  ["a click", (page) => stop(page).click()],
  ["a tap", (page) => stop(page).tap()],
  ["Enter", (page) => stop(page).press("Enter")],
  ["Space", (page) => stop(page).press("Space")],
  [
    "Enter held down",
    async (page) => {
      await stop(page).focus();
      for (let i = 0; i < 8; i++) await page.keyboard.down("Enter"); // all but the first are repeats
      await page.keyboard.up("Enter");
    },
  ],
];

for (const [name, press] of presses) {
  test.describe(() => {
    test.use({ hasTouch: TOUCH.includes(name) });
    test(`${name} on Stop before the reply has begun: the text is back, and is not sent again`, async ({ page }) => {
      const runs = await countRuns(page, 1200);
      await box(page).fill("hi");
      await send(page).click();
      await expect(stop(page)).toBeVisible();
      await press(page);
      await expect(box(page)).toHaveValue("hi");
      await expect(send(page)).toBeEnabled();
      // On a touch screen that would open the on-screen keyboard.
      if (!TOUCH.includes(name)) await expect(box(page)).toBeFocused();
      else await expect(box(page)).not.toBeFocused();
      await page.waitForTimeout(1600);
      expect(runs.n).toBe(1);
      await expect(box(page)).toHaveValue("hi");
      await expect(log(page).getByText("Hello from Loquent")).toHaveCount(0);
    });
  });
}

const middle = async (page: Page) => {
  const at = (await stop(page).boundingBox())!;
  return { x: at.x + at.width / 2, y: at.y + at.height / 2 };
};
/** Press down on Stop, and return what lets go. */
const holds: [string, (page: Page) => Promise<() => Promise<unknown>>][] = [
  [
    "the mouse button",
    async (page) => {
      const { x, y } = await middle(page);
      await page.mouse.move(x, y);
      await page.mouse.down();
      return () => page.mouse.up();
    },
  ],
  [
    "Space",
    async (page) => {
      await stop(page).focus();
      await page.keyboard.down("Space");
      return () => page.keyboard.up("Space");
    },
  ],
  [
    "a finger",
    async (page) => {
      const cdp = await page.context().newCDPSession(page);
      await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [await middle(page)] });
      return () => cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    },
  ],
];

for (const [name, down] of holds) {
  test.describe(() => {
    test.use({ hasTouch: TOUCH.includes(name) });
    test(`the reply ends while ${name} is down on Stop: what is written next is not sent`, async ({ page }) => {
      const runs = await countRuns(page);
      await box(page).fill("slow hold");
      await box(page).press("Enter");
      await expect(log(page).getByText(/part1 /)).toBeVisible();
      await box(page).fill("a follow-up");
      await expect(log(page).getByText(/part8 /)).toBeVisible();
      const up = await down(page);
      await expect(send(page)).toBeEnabled();
      await up();
      await page.waitForTimeout(300);
      expect(runs.n).toBe(1);
      await expect(box(page)).toHaveValue("a follow-up");
      // The next press is one on Send.
      await send(page).click();
      await expect(log(page).getByText("Hello from Loquent")).toBeVisible();
      expect(runs.n).toBe(2);
    });
  });
}

test("from the keyboard, the focus goes with the button, and on to the box when there is nothing to send", async ({ page }) => {
  await box(page).fill("slow focus");
  await send(page).press("Enter");
  await expect(log(page).getByText(/part1 /)).toBeVisible();
  await expect(page.locator(":focus")).toHaveCount(1); // on Stop, or in the box of the new thread
  await stop(page).press("Enter");
  await expect(log(page).getByText("Stopped")).toBeVisible();
  await expect(box(page)).toBeFocused();
});

for (const name of ["the mouse button", "a finger"])
  test.describe(() => {
    test.use({ hasTouch: TOUCH.includes(name) });
    test(`${name} let go outside Stop is no press: a later click without one sends`, async ({ page }) => {
      const runs = await countRuns(page);
      await box(page).fill("slow drag");
      await box(page).press("Enter");
      await expect(log(page).getByText(/part1 /)).toBeVisible();
      const { x, y } = await middle(page);
      if (name === "a finger") {
        const cdp = await page.context().newCDPSession(page);
        await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x, y }] });
        await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: x - 100, y }] });
        await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
      } else {
        await page.mouse.move(x, y);
        await page.mouse.down();
        await page.mouse.move(x - 100, y);
        await page.mouse.up();
      }
      await box(page).fill("a follow-up");
      await expect(send(page)).toBeEnabled({ timeout: 15_000 });
      await send(page).evaluate((b: HTMLElement) => b.click()); // as assistive technology does
      await expect(log(page).getByText("Hello from Loquent")).toBeVisible();
      expect(runs.n).toBe(2);
    });
  });
