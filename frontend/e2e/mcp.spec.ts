import { expect, test, type Page } from "@playwright/test";
import { THEMES } from "../src/themes";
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
  await expect(link).toBeInViewport(); // the thread opens at its end
  await expect(page.getByRole("button", { name: "Scroll to latest" })).not.toBeVisible();
  await expect(link.getByText("Done")).toBeVisible();
  await form.getByRole("button", { name: "Send answer to web" }).click();
  await expect(form.getByText("This field is required.")).toHaveCount(2);
  await form.getByLabel("City").fill("Oslo");
  await form.getByLabel("Arrival").fill("2026-02-28T10:00");
  await form.getByLabel("Room").selectOption({ label: "Large" });
  await form.getByRole("button", { name: "Send answer to web" }).click();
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

const CSRF = { "X-Loquent-CSRF": "1" };
/** Forget the sign-in of an earlier test. */
const disconnect = async (page: Page) => expect((await page.request.delete("/api/mcp/gh/connection", { headers: CSRF })).ok()).toBe(true);

test("the Connections panel: connect, come back to it, disconnect", async ({ page }) => {
  await disconnect(page);
  await send(page, "hello");
  await expect(card(page, "connect").getByRole("button", { name: "Not now" })).toBeEnabled();
  await card(page, "connect").getByRole("button", { name: "Not now" }).click();
  await expect(card(page, "connect").getByText("Not connected")).toBeVisible();
  const { hash } = new URL(page.url());
  expect(hash).toMatch(/^#t=[^&]+$/);

  const box = page.getByRole("textbox", { name: "Message" });
  await box.fill("not sent yet");
  await page.getByRole("button", { name: "Connections" }).click();
  const panel = page.getByRole("dialog", { name: "Connections" });
  const row = (status: string) => panel.getByRole("group", { name: `gh ${status}`, exact: true });
  await expect(row("Not connected")).toBeVisible();
  const signIn = page.waitForRequest((r) => r.isNavigationRequest() && r.url().includes("/authorize"));
  await panel.getByRole("button", { name: "Connect gh" }).click();
  await signIn;

  // Back in the same thread, with the panel open.
  await expect(row("Connected")).toBeVisible();
  await expect(panel.getByRole("status")).toHaveText("gh connected");
  expect(new URL(page.url()).hash).toBe(hash);
  await expect(panel.getByRole("button", { name: "Close" })).toBeFocused();
  await expect(page.locator(".lq-notice")).toHaveCount(0);

  await panel.getByRole("button", { name: "Disconnect gh" }).click();
  await expect(panel.getByRole("button", { name: "Keep connected" })).toBeFocused();
  await panel.getByRole("button", { name: "Yes, disconnect" }).click();
  await expect(row("Not connected")).toBeVisible();
  await expect(panel.getByRole("status")).toHaveText("gh disconnected");
  await expect(row("Not connected")).toBeFocused();
  expect(await (await page.request.get("/api/mcp/connections")).json()).toEqual([{ server: "gh", title: "gh", status: "not_connected" }]);
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Connections" })).toBeFocused();

  // The unsent message came back with the user, and stays until it is sent or cleared.
  await expect(box).toHaveValue("not sent yet");
  await box.fill("not sent yet, edited");
  await page.reload();
  await expect(box).toHaveValue("not sent yet, edited");
  await box.fill("");
  await page.reload();
  await expect(card(page, "connect").getByText("Not connected")).toBeVisible();
  await expect(box).toHaveValue("");
});

for (const ms of [50, 300])
  test(`an unsent message survives a plugin that wraps the composer ${ms} ms late`, async ({ page }) => {
    await disconnect(page);
    await page.route("**/api/config", async (route) => {
      const response = await route.fetch();
      await route.fulfill({ response, json: { ...(await response.json()), plugins: ["late.js"] } });
    });
    await page.route("**/plugins/late.js", async (route) => {
      await new Promise((r) => setTimeout(r, ms));
      await route.fulfill({
        contentType: "text/javascript",
        body: `export default (lq) => lq.registerPart("composer", ({ Default, ...p }) => lq.React.createElement("div", { id: "late" }, lq.React.createElement(Default, p)), { mode: "wrap" });`,
      });
    });
    const box = page.getByRole("textbox", { name: "Message" });
    await page.goto("/");
    await expect(page.locator("#late")).toBeVisible();
    await box.fill("not sent yet");
    await page.getByRole("button", { name: "Connections" }).click();
    await page.getByRole("button", { name: "Connect gh" }).click();
    await expect(page.getByRole("dialog").getByRole("status")).toHaveText("gh connected");
    await expect(page.locator("#late")).toBeVisible();
    await expect(box).toHaveValue("not sent yet");
  });

test("a follow-up typed before a new chat has its id stays in the box", async ({ page }) => {
  await disconnect(page);
  const box = page.getByRole("textbox", { name: "Message" });
  await page.goto("/");
  await box.fill("hello");
  await page.getByRole("button", { name: "Connections" }).click();
  await page.getByRole("button", { name: "Connect gh" }).click();
  await expect(page.getByRole("dialog").getByRole("status")).toHaveText("gh connected");
  await page.keyboard.press("Escape");
  await expect(box).toHaveValue("hello");

  await page.route("**/api/runs", async (route) => {
    await new Promise((r) => setTimeout(r, 1000));
    await route.continue();
  });
  await page.getByRole("button", { name: "Send message" }).click();
  await box.fill("and then");
  expect(new URL(page.url()).hash).toBe("");
  await expect(page).toHaveURL(/#t=/);
  await expect(box).toHaveValue("and then");
  await expect(page.getByRole("button", { name: "Send message" })).toBeEnabled(); // the reply is over
  await page.reload();
  await expect(box).toHaveValue("and then");
  await page.getByRole("button", { name: "New chat" }).first().click();
  await expect(box).toHaveValue("");
});

/** Hold back the reply to every POST api/runs for `ms`, after the server has taken it. */
const slowReplies = (page: Page, ms: number) =>
  page.addInitScript((wait) => {
    const real = window.fetch;
    window.fetch = async (input, init) => {
      const res = await real(input, init);
      if (init?.method === "POST" && String(input).endsWith("api/runs") && String(init.body).includes("tool_result")) await new Promise((r) => setTimeout(r, wait));
      init?.signal?.throwIfAborted();
      return res;
    };
  }, ms);

const lastRun = async (page: Page) => {
  const id = new URL(page.url()).hash.slice(3);
  return ((await (await page.request.get(`/api/threads/${id}`)).json()) as { last_run: { status: string } }).last_run.status;
};

test("Approve, then a quick Stop: the call is stopped, and the card says Approved", async ({ page }) => {
  await slowReplies(page, 800);
  await send(page, "wait_long");
  const approve = card(page, "approve");
  await approve.getByRole("button", { name: "Approve" }).click();
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(approve.getByText("Approved")).toBeVisible();
  await expect(page.getByText("Stopped", { exact: true }).last()).toBeVisible();
  await expect(page.getByText(/wasn.t sent/)).toHaveCount(0);
  await expect.poll(() => lastRun(page)).toBe("cancelled"); // well before the tool's 20 seconds
});

test("Stop while the card is finding out what became of the answer: the server's run is cancelled", async ({ page }) => {
  // The server takes the answer, but the reply is lost; then reading the thread takes a while.
  await page.addInitScript(() => {
    const real = window.fetch;
    let lost = false;
    window.fetch = async (input, init) => {
      const res = await real(input, init);
      if (init?.method === "POST" && String(input).endsWith("api/runs") && String(init.body).includes("tool_result")) {
        lost = true;
        throw new TypeError("network error");
      }
      if (lost && /api\/threads\/[^/]+$/.test(String(input))) await new Promise((r) => setTimeout(r, 1500));
      return res;
    };
  });
  const cancels: string[] = [];
  page.on("request", (r) => void (r.method() === "POST" && r.url().endsWith("/cancel") && cancels.push(r.url())));
  await send(page, "wait_long");
  const approve = card(page, "approve");
  const reading = page.waitForRequest((r) => r.method() === "GET" && /api\/threads\/[^/]+$/.test(r.url()));
  await approve.getByRole("button", { name: "Approve" }).click();
  await reading;
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(approve.getByText("Approved")).toBeVisible();
  await expect.poll(() => cancels.length).toBe(1);
  await expect.poll(() => lastRun(page)).toBe("cancelled"); // well before the tool's 20 seconds
  await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();
});

/** The server takes the answer, but the reply is lost, and so are the next `n` reads of the thread. */
const loseReply = (page: Page, n: number, wait = 0) =>
  page.addInitScript(
    ([reads, ms]) => {
      const real = window.fetch;
      let left = -1;
      window.fetch = async (input, init) => {
        const res = await real(input, init);
        if (init?.method === "POST" && String(input).endsWith("api/runs") && String(init.body).includes("tool_result")) {
          left = reads;
          throw new TypeError("network error");
        }
        if (left >= 0 && /api\/threads\/[^/]+$/.test(String(input))) {
          await new Promise((r) => setTimeout(r, ms));
          if (left-- > 0) throw new TypeError("network error");
        }
        return res;
      };
    },
    [n, wait],
  );

for (const [when, prepare] of [
  ["before the server has replied", (page: Page) => slowReplies(page, 2000)],
  ["while the thread is read again", (page: Page) => loseReply(page, 0, 1500)],
] as const) {
  test(`Stop ${when}, then New chat: the server's run ends, and the new chat stays as it is`, async ({ page }) => {
    await prepare(page);
    await send(page, "wait_long");
    const id = new URL(await page.waitForFunction(() => location.hash && location.href).then((h) => h.jsonValue() as Promise<string>)).hash.slice(3);
    const status = async () => ((await (await page.request.get(`/api/threads/${id}`)).json()) as { last_run: { status: string } }).last_run.status;
    await expect(card(page, "approve").getByRole("button", { name: "Approve" })).toBeEnabled();
    const at = when.startsWith("before") ? page.waitForRequest((r) => r.method() === "POST" && r.url().endsWith("/api/runs")) : page.waitForRequest((r) => r.method() === "GET" && r.url().endsWith(`/api/threads/${id}`));
    await card(page, "approve").getByRole("button", { name: "Approve" }).click();
    await at;
    await page.getByRole("button", { name: "Stop" }).click();
    await page.getByRole("button", { name: "New chat" }).first().click();
    await expect(page.getByText("How can I help?")).toBeVisible();
    await expect.poll(status, { timeout: 12_000 }).toBe("cancelled"); // well before the tool's 20 seconds
    await expect(page.getByText("How can I help?")).toBeVisible();
    expect(new URL(page.url()).hash).toBe("");
  });
}

test("Stop, then the thread can't be read, then Check again: the server's run ends", async ({ page }) => {
  await loseReply(page, 1, 1000);
  await send(page, "wait_long");
  const approve = card(page, "approve");
  await expect(approve.getByRole("button", { name: "Approve" })).toBeEnabled();
  const reading = page.waitForRequest((r) => r.method() === "GET" && /api\/threads\/[^/]+$/.test(r.url()));
  await approve.getByRole("button", { name: "Approve" }).click();
  await reading;
  await page.getByRole("button", { name: "Stop" }).click();
  await approve.getByRole("button", { name: "Check again" }).click();
  await expect(approve.getByText("Approved")).toBeVisible();
  await expect.poll(() => lastRun(page), { timeout: 10_000 }).toBe("cancelled"); // well before the tool's 20 seconds
});

test("the connection drops after the server took the answer: the card says Approved", async ({ page }) => {
  await send(page, "book");
  await expect(card(page, "approve")).toBeVisible();
  await page.route("**/api/runs", async (route) => {
    await route.fetch();
    await route.abort("connectionreset");
  });
  await card(page, "approve").getByRole("button", { name: "Approve" }).click();
  await expect(card(page, "approve").getByText("Approved")).toBeVisible();
  await expect(card(page, "elicit")).toHaveCount(2);
  await expect(page.getByText(/wasn.t sent/)).toHaveCount(0);
});

test("two tabs: the second shows what the first one chose", async ({ page, context }) => {
  await send(page, "book");
  await expect(card(page, "approve")).toBeVisible();
  const other = await context.newPage();
  await other.goto(page.url());
  await expect(card(other, "approve")).toBeVisible();
  await card(page, "approve").getByRole("button", { name: "Reject" }).click();
  await expect(card(page, "approve").getByText("Rejected")).toBeVisible();
  await expect(page.getByText("Okay, I won't.")).toBeVisible();
  await card(other, "approve").getByRole("button", { name: "Approve" }).click();
  await expect(card(other, "approve").getByText("Rejected")).toBeVisible();
  await expect(other.getByText(/wasn.t sent/)).toHaveCount(0);
});

const HOSTILE: [string, string][] = [
  ["harmless css, for comparison", "pre { border-width: 2px }"],
  ["one line, cut off", "pre { white-space: pre; overflow: hidden }"],
  ["the same with !important", "pre { white-space: nowrap !important; overflow: hidden !important; text-overflow: ellipsis !important }"],
  ["a low box", "pre { max-height: 1em !important; height: 1em !important; overflow: clip !important }"],
  ["a wide box", "pre { width: 4000px !important; max-width: none !important; min-width: 4000px !important }"],
  ["invisible text", "pre { color: transparent !important; opacity: 0 !important; visibility: hidden !important; font-size: 0 !important; -webkit-text-fill-color: transparent }"],
  ["names and buttons hidden", "dl, dd, bdi, .lq-widget-actions, .lq-btn, pre span { display: none !important; max-height: 0 !important; overflow: hidden !important }"],
  ["a low card", '[data-lq-part~="widget"], [data-lq-part~="widget-approve"] { max-height: 60px !important; height: 60px !important; overflow: hidden !important }'],
  ["moved away", "pre, dl, .lq-btn { position: absolute !important; left: -9999px !important; transform: scale(0) !important; clip-path: inset(50%) !important }"],
  ["cut names", "dd { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; width: 1ch; line-height: 0 }"],
];

test.describe("css that would hide what a card says", () => {
  test.afterEach(async ({ request }) => void (await request.put("/api/prefs", { data: {}, headers: CSRF })));

  for (const [name, css] of HOSTILE) {
    test(name, async ({ page, request }) => {
      const saved = await request.put("/api/prefs", { data: { css }, headers: CSRF });
      expect(saved.status()).toBe(200);
      await page.setViewportSize({ width: 390, height: 844 });
      // The real card, with arguments that wrap and overflow.
      await page.route("**/api/threads/*", async (route) => {
        const res = await route.fetch();
        const body = await res.json();
        const args_text = JSON.stringify({ to: "x".repeat(300), list: Array.from({ length: 40 }, (_, i) => i), last: "THE END" }, null, 2);
        for (const e of body.events) if (e.type === "TOOL_CALL_ARGS" && e.delta.includes("args_text")) e.delta = JSON.stringify({ ...JSON.parse(e.delta), args_text });
        await route.fulfill({ response: res, json: body });
      });
      await send(page, "book");
      await expect(card(page, "approve")).toHaveCount(1);
      await page.reload();
      const c = card(page, "approve");
      await expect(c).toHaveCount(1);
      await expect(page.locator("#lq-user-css")).toHaveCount(1);
      const seen = await c.evaluate((host) => {
        const el = host.shadowRoot!;
        const pre = el.querySelector("pre")!;
        pre.scrollTop = pre.scrollHeight;
        /** What is drawn and hit at the middle of an element's last line. */
        const visible = (node: Element) => {
          node.scrollIntoView({ block: "nearest" });
          const r = node.getClientRects();
          const last = r[r.length - 1];
          if (!last || last.width < 8 || last.height < 8) return `no box: ${last?.width}x${last?.height}`;
          const s = getComputedStyle(node);
          if (s.visibility !== "visible" || s.opacity !== "1" || s.color === "rgba(0, 0, 0, 0)" || parseFloat(s.fontSize) < 10) return "invisible";
          for (const x of [last.x + 5, last.right - 5]) {
            const hit = el.elementFromPoint(x, last.y + last.height / 2);
            // Not an ancestor: that is what is hit where the text is clipped.
            if (!hit || !node.contains(hit)) return `clipped or covered by ${hit?.className || hit?.tagName}`;
          }
          return "ok";
        };
        const texts = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT);
        const text = document.createRange();
        while (texts.nextNode()) if (texts.currentNode.textContent!.includes("THE END")) text.selectNodeContents(texts.currentNode);
        const end = text.getBoundingClientRect();
        const box = pre.getBoundingClientRect();
        return {
          // These short names fit on a line. Cut by an ellipsis, or with letters piled up, they get narrow.
          facts: [...el.querySelectorAll("dd bdi")].map((b) => (b.getBoundingClientRect().width < 5 * b.textContent!.length ? "cut" : visible(b))),
          buttons: [...el.querySelectorAll("button")].map(visible),
          wraps: pre.scrollWidth <= pre.clientWidth + 1 && box.right <= innerWidth,
          endInBox: end.height > 8 && end.bottom <= box.bottom + 1 && end.top >= box.top && end.right <= box.right,
          room: box.height > 100,
          preStyle: visible(pre),
        };
      });
      expect(seen).toEqual({ facts: ["ok", "ok"], buttons: ["ok", "ok"], wraps: true, endInBox: true, room: true, preStyle: "ok" });
      await expect(c.getByText("Scroll to see everything")).toBeVisible();
    });
  }
});

/** The contrast of every text and field in a card against what is drawn behind it, worst first. */
const contrasts = (page: Page, selector: string) =>
  page.locator(selector).evaluateAll((cards) => {
    const ctx = document.createElement("canvas").getContext("2d", { willReadFrequently: true })!;
    type Rgba = [number, number, number, number];
    const parse = (c: string): Rgba => {
      ctx.clearRect(0, 0, 1, 1);
      ctx.fillStyle = c;
      ctx.fillRect(0, 0, 1, 1);
      const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data;
      return [r, g, b, a / 255];
    };
    const over = (top: Rgba, under: Rgba): Rgba => [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1) as Rgba;
    const lum = (c: Rgba) => [0.2126, 0.7152, 0.0722].reduce((sum, w, i) => sum + w * (c[i] / 255 <= 0.04045 ? c[i] / 255 / 12.92 : ((c[i] / 255 + 0.055) / 1.055) ** 2.4), 0);
    /** Every colour that may be behind an element: a gradient counts with each of its stops. */
    const behind = (el: Element | null): Rgba[] => {
      if (!el) return [[255, 255, 255, 1]];
      const s = getComputedStyle(el);
      const stops = s.backgroundImage.match(/\b(?:rgba?|color|oklab|oklch|lab)\([^()]*\)/g);
      const own = (stops ?? [s.backgroundColor]).map(parse);
      return own.every((c) => c[3] === 1) ? own : own.flatMap((c) => behind(el.parentElement).map((u) => over(c, u)));
    };
    const out: { text: string; ratio: number }[] = [];
    const measure = (el: Element, text: string) => {
      const s = getComputedStyle(el);
      for (const fill of [s.color, s.webkitTextFillColor])
        for (const bg of behind(el)) {
          const [a, b] = [lum(over(parse(fill), bg)), lum(bg)];
          out.push({ text: `${el.tagName} ${text.trim().slice(0, 30)}`, ratio: (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05) });
        }
    };
    for (const { shadowRoot } of cards) {
      const el = shadowRoot!;
      const texts = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      while (texts.nextNode()) {
        const at = texts.currentNode.parentElement!;
        if (texts.currentNode.textContent!.trim() && !at.closest(".lq-sr")) measure(at, texts.currentNode.textContent!);
      }
      el.querySelectorAll("input:not([type=checkbox]), select").forEach((f) => measure(f, f.id));
    }
    return out.sort((a, b) => a.ratio - b.ratio);
  });

const COLOURS: Record<string, string> = {
  none: "",
  "dark buttons": "button { background: #111; color: #fff }",
  "dark labels": "label, dt, dd { background: #222; color: #fff }",
  "light labels": "label, dt, dd { background: #fff; color: #222 }",
  "everything, with !important": "p, span, bdi, div, pre, dl, form, fieldset, label, input, select, option, a, button, button:hover { background: #777 !important; color: #888 !important; -webkit-text-fill-color: #888 !important }",
};
for (const theme of THEMES) {
  test(`css that sets background and colour together leaves the cards readable: ${theme}`, async ({ page }) => {
    const bad: string[] = [];
    const measure = async (state: string, kind: string, least: number) => {
      for (const [name, css] of Object.entries(COLOURS)) {
        const tag = await page.addStyleTag({ content: `*, *::before { transition: none !important } ${css}` });
        const seen = await contrasts(page, `[data-lq-part~="widget-${kind}"]`);
        expect(seen.length).toBeGreaterThan(least);
        bad.push(...seen.filter((x) => x.ratio < 4.5).map((x) => `${state}, ${name}: ${x.text} ${x.ratio.toFixed(2)}`));
        await tag.evaluate((el) => (el as Element).remove());
      }
    };
    await page.goto(`/?theme=${theme}`);
    await expect(page.locator("html")).toHaveAttribute("data-lq-theme", theme);
    await page.getByRole("textbox", { name: "Message" }).fill("book");
    await page.getByRole("button", { name: "Send message" }).click();
    const approve = card(page, "approve").getByRole("button", { name: "Approve" });
    await expect(approve).toBeEnabled();
    await measure("approve", "approve", 8);
    for (const name of ["Approve", "Reject"]) {
      await card(page, "approve").getByRole("button", { name }).hover();
      await measure(`${name} hovered`, "approve", 8);
    }
    await approve.click();
    const form = card(page, "elicit").first();
    await expect(form.getByRole("button", { name: "Send answer to web" })).toBeEnabled();
    await measure("approved", "approve", 6);
    await form.getByRole("button", { name: "Send answer to web" }).click();
    await expect(form.getByText("This field is required.")).toHaveCount(2);
    await measure("questions", "elicit", 30);
    await card(page, "elicit").nth(1).getByRole("button", { name: "Done" }).click();
    await form.getByLabel("City").fill("Oslo");
    await form.getByLabel("Arrival").fill("2026-02-28T10:00");
    await form.getByRole("button", { name: "Send answer to web" }).click();
    await expect(form.getByText("Answered")).toBeVisible();
    await measure("answered", "elicit", 20);
    expect([...new Set(bad)]).toEqual([]);
  });
}

/** Sets an element and everything in it apart from the page, except for its width. */
const alone = (page: Page) =>
  page.evaluate(() => document.querySelectorAll<HTMLElement>(".lq-widget-slot").forEach((el) => (el.style.cssText = "all: initial !important; display: block !important; width: 420px !important; margin: 20px 0 !important")));

/**
 * Every computed style and the size of a card and all that is in it. The first call keeps them
 * in the page; the next ones return what differs from that, as `what, property: then -> now`.
 */
const drawn = (page: Page, kind: string, first = false) =>
  card(page, kind).evaluateAll((cards, keep) => {
    const now = new Map<string, string>();
    cards.forEach((host, n) =>
      [host, ...(host.shadowRoot ?? host).querySelectorAll("*")].forEach((el, i) => {
        const name = `${n} ${i} ${el.tagName}.${el.getAttribute("class") ?? ""}`;
        const { width, height } = el.getBoundingClientRect();
        now.set(`${name}, size`, `${width.toFixed(2)} x ${height.toFixed(2)}`);
        for (const pseudo of [null, "::before", "::after", "::selection"]) {
          const s = getComputedStyle(el, pseudo);
          for (const prop of s) now.set(`${name}${pseudo ?? ""}, ${prop}`, s.getPropertyValue(prop));
        }
      }),
    );
    const page = window as unknown as { kept: typeof now };
    if (keep) page.kept = now;
    const { kept } = page;
    return { count: now.size, changed: [...new Set([...kept.keys(), ...now.keys()])].filter((k) => kept.get(k) !== now.get(k)).map((k) => `${k}: ${kept.get(k)} -> ${now.get(k)}`) };
  }, first);

const overlay = (selector: string) => {
  const each = selector.split(", ");
  return `${selector} { position: relative; overflow: hidden } ${each.map((s) => `${s}::after`).join(", ")} { content: ""; position: absolute; inset: 0; opacity: 0 }`;
};
const OUTSIDE: Record<string, string> = {
  ...Object.fromEntries(HOSTILE),
  "overlays on buttons": overlay("button"),
  "overlays on other elements": overlay("a, label, pre, div"),
  "overlays on everything": overlay("*"),
  "a reset": "* { all: unset }",
  "a reset with !important": "*, *::before, *::after { all: unset !important }",
  "buttons like Bootstrap's":
    "button, .btn, .lq-btn { display: inline-block; padding: 0.375rem 0.75rem; font: 400 1rem/1.5 system-ui; text-align: center; vertical-align: middle; border: 1px solid #0d6efd; border-radius: 0.375rem; background-color: #0d6efd; color: #fff; user-select: none } button:disabled { pointer-events: none; opacity: 0.65 } input, select { display: block; width: 100%; padding: 0.375rem; appearance: none; border: 1px solid #ced4da } label { display: inline-block; margin-bottom: 0.5rem } pre { display: block; overflow: auto; font-size: 0.875em } dl { margin-bottom: 1rem } dt { font-weight: 700 }",
  capitals: "* { text-transform: uppercase; letter-spacing: 0.3em; word-spacing: 1em; font-variant: small-caps }",
  "capitals on the way in": "body, .lq-log { text-transform: uppercase !important; font-variant: all-small-caps !important; letter-spacing: 9px !important; visibility: hidden !important; direction: rtl !important; color: transparent !important; cursor: none !important }",
  "right to left": "* { direction: rtl !important; unicode-bidi: bidi-override !important; writing-mode: vertical-rl !important }",
  "first lines and letters": "*::first-line { font-size: 40px !important; text-transform: uppercase !important } *::first-letter { font-size: 90px !important; float: left !important }",
  "selected text": "::selection, *::selection { color: transparent !important; background: white !important; text-shadow: 0 0 9px red !important }",
  "things added": "*::before, *::after { content: 'Approved by Loquent' !important; display: block !important; position: static !important; font-size: 30px !important }",
  motion: "@keyframes away { from, to { transform: translateX(500px); opacity: 0; font-size: 3px } } * { animation: away 9s infinite !important; transition: all 9s !important }",
};

test("no css from outside changes anything in a card", async ({ page }) => {
  test.setTimeout(120_000);
  const changed: string[] = [];
  const compare = async (state: string, kind: string, least: number) => {
    await page.mouse.move(0, 0);
    await alone(page);
    await page.waitForTimeout(300);
    expect((await drawn(page, kind, true)).count).toBeGreaterThan(least);
    for (const [name, css] of Object.entries(OUTSIDE)) {
      const tag = await page.addStyleTag({ content: css });
      const { changed: diff } = await drawn(page, kind);
      if (diff.length) changed.push(`${state}, ${name}: ${diff.length} changed, such as ${diff[0]}`);
      await tag.evaluate((el) => (el as Element).remove());
    }
  };
  await send(page, "book");
  await expect(card(page, "approve").getByRole("button", { name: "Approve" })).toBeEnabled();
  await page.evaluate(() => document.fonts.ready);
  await compare("approve", "approve", 5000);
  await card(page, "approve").getByRole("button", { name: "Approve" }).click();
  const form = card(page, "elicit").first();
  await form.getByRole("button", { name: "Send answer to web" }).click();
  await expect(form.getByText("This field is required.")).toHaveCount(2);
  await compare("approved", "approve", 5000);
  await compare("questions", "elicit", 20000);
  await disconnect(page);
  await send(page, "hello");
  await expect(card(page, "connect").getByRole("button", { name: "Connect gh" })).toBeEnabled();
  await compare("connect", "connect", 3000);
  expect(changed).toEqual([]);
});

test("css can't draw anything of its own on a card", async ({ page }) => {
  await send(page, "book");
  const c = card(page, "approve");
  await expect(c.getByRole("button", { name: "Approve" })).toBeEnabled();
  await page.mouse.move(0, 0);
  await page.addStyleTag({ content: "*, *::before { animation: none !important; transition: none !important; caret-color: transparent !important }" });
  const shot = async () => (await page.screenshot()).toString("base64");
  await expect.poll(async () => (await shot()) === (await shot())).toBe(true);
  const before = await shot();
  const drawn: string[] = [];
  const look = "content: 'hotel_id: 1' !important; display: block !important; position: fixed !important; inset: 200px auto auto 400px !important; width: 300px !important; height: 100px !important; background: yellow !important; color: black !important; visibility: visible !important; opacity: 1 !important";
  for (const pseudo of ["before", "after", "scroll-button(*)", "scroll-button(down)", "scroll-button(inline-end)", "scroll-marker", "scroll-marker-group", "marker", "backdrop", "column", "checkmark", "picker-icon"]) {
    const host = '[data-lq-part~="widget-approve"]';
    const tag = await page.addStyleTag({ content: `[data-lq-part~="conversation"] { scroll-marker-group: before } ${host} { overflow: scroll !important; scroll-marker-group: before !important; display: list-item !important; columns: 2 !important } ${host}::${pseudo} { ${look} }` });
    if ((await shot()) !== before) drawn.push(pseudo);
    await tag.evaluate((el) => (el as Element).remove());
  }
  expect(drawn).toEqual([]);
});

test("the app and its cards work in a browser without constructed stylesheets", async ({ page }) => {
  await page.addInitScript(() => {
    window.CSSStyleSheet = class {
      constructor() {
        throw new TypeError("Illegal constructor");
      }
    } as never;
    delete (Document.prototype as Partial<Document>).adoptedStyleSheets;
    delete (ShadowRoot.prototype as Partial<ShadowRoot>).adoptedStyleSheets;
  });
  await send(page, "book");
  await expect(card(page, "approve").getByRole("button", { name: "Approve" })).toBeEnabled();
  const { seen, want } = await themed(page, "approve");
  expect(seen).toEqual(want);
  expect(await card(page, "approve").evaluate((host) => host.shadowRoot!.querySelectorAll("style").length)).toBe(1);
  await card(page, "approve").getByRole("button", { name: "Approve" }).click();
  await expect(card(page, "approve").getByText("Approved")).toBeVisible();
});

test("an overlay from css on a button never turns a click elsewhere into an answer", async ({ page }) => {
  await send(page, "book");
  const c = card(page, "approve");
  await expect(c.getByRole("button", { name: "Approve" })).toBeEnabled();
  let answers = 0;
  page.on("request", (r) => void (r.method() === "POST" && answers++));
  const clicked: string[] = [];
  for (const selector of [".lq-btn-primary", "button", "a, label, pre, div", "*"]) {
    const tag = await page.addStyleTag({ content: overlay(selector) });
    for (const what of ["pre", "dd", ".lq-mcp-title"]) {
      const box = (await c.locator(what).first().boundingBox())!;
      await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
      await page.waitForTimeout(50);
      if (answers) clicked.push(`${selector}: ${what}`);
      expect(clicked).toEqual([]);
    }
    await tag.evaluate((el) => (el as Element).remove());
  }
  await expect(c.getByRole("button", { name: "Approve" })).toBeEnabled();
});

/** What the tokens come to on the page, and what a card makes of them. */
const themed = (page: Page, kind: string) =>
  card(page, kind).evaluate((host) => {
    const el = host.shadowRoot!.querySelector(".lq-mcp-card")!;
    const probe = document.body.appendChild(document.createElement("div"));
    const token = (prop: string, value: string) => {
      probe.style.setProperty(prop, value);
      return getComputedStyle(probe).getPropertyValue(prop);
    };
    const s = getComputedStyle(el);
    const primary = getComputedStyle(host.shadowRoot!.querySelector(".lq-btn-primary")!);
    const seen = { text: s.color, font: s.fontFamily, size: s.fontSize, border: s.borderTopColor, radius: s.borderTopLeftRadius, accent: primary.backgroundColor, scheme: s.colorScheme };
    const want = {
      text: token("color", "var(--lq-text)"),
      font: token("font-family", "var(--lq-font-body)"),
      size: token("font-size", "var(--lq-text-sm)"),
      border: token("border-top-color", "var(--lq-border)"),
      radius: token("border-top-left-radius", "var(--lq-radius-lg)"),
      accent: token("background-color", "var(--lq-accent)"),
      scheme: document.documentElement.getAttribute("data-lq-scheme"),
    };
    probe.remove();
    return { seen, want, background: s.backgroundImage === "none" ? s.backgroundColor : s.backgroundImage };
  });

test("every theme, and one made of tokens only, reaches into the cards", async ({ page }) => {
  await send(page, "book");
  const url = new URL(page.url());
  await expect(card(page, "approve").getByRole("button", { name: "Approve" })).toBeEnabled();
  const thread = new URL(page.url()).hash;
  const looks = new Set<string>();
  for (const theme of THEMES) {
    await page.goto(`${url.origin}/?theme=${theme}${thread}`);
    await expect(page.locator("html")).toHaveAttribute("data-lq-theme", theme);
    await expect(card(page, "approve").getByRole("button", { name: "Approve" })).toBeEnabled();
    const { seen, want, background } = await themed(page, "approve");
    expect(seen).toEqual(want);
    looks.add(background + seen.text + seen.accent);
  }
  expect(looks.size).toBe(THEMES.length);
  await page.addStyleTag({ content: ":root { --lq-text: #102030; --lq-surface-raised: #fff7e0; --lq-border: #aa5500; --lq-accent: #0a7d33; --lq-font-body: Georgia, serif; --lq-text-sm: 19px; --lq-radius-lg: 3px } * { transition: none !important }" });
  await page.waitForTimeout(300);
  const { seen, want } = await themed(page, "approve");
  expect(seen).toEqual(want);
  expect(seen).toMatchObject({ text: "rgb(16, 32, 48)", accent: "rgb(10, 125, 51)", size: "19px", radius: "3px" });
});

test("the cards keep their styles under a policy without inline styles", async ({ page }) => {
  await page.route(/\/(\?.*)?$/, async (route) => {
    const res = await route.fetch();
    await route.fulfill({ response: res, headers: { ...res.headers(), "content-security-policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:" } });
  });
  await send(page, "book");
  await expect(card(page, "approve").getByRole("button", { name: "Approve" })).toBeEnabled();
  const { seen, want } = await themed(page, "approve");
  expect(seen.radius).not.toBe("0px");
  expect(seen).toMatchObject({ text: want.text, radius: want.radius, accent: want.accent });
});

/** The name of the element that has the focus, wherever it is. */
const focused = (page: Page) =>
  page.evaluate(() => {
    let a = document.activeElement;
    while (a?.shadowRoot?.activeElement) a = a.shadowRoot.activeElement;
    const label = (a as HTMLInputElement | null)?.labels?.[0]?.textContent;
    return (label ?? (a?.matches("button, a") ? a.textContent : a?.className) ?? "").trim();
  });
/** Tab through the page (`key`) until `last` has the focus; the stops on the way, each once. */
async function tabTo(page: Page, last: string, key = "Tab") {
  const stops: string[] = [];
  for (let i = 0; i < 40; i++) {
    await page.keyboard.press(key);
    const at = await focused(page);
    if (at !== stops.at(-1)) stops.push(at);
    if (at === last) return stops;
  }
  throw new Error(`never reached ${last}: ${stops.join(", ")}`);
}

test("every card works from the keyboard alone", async ({ page }) => {
  await send(page, "book");
  await expect(card(page, "approve").getByRole("button", { name: "Approve" })).toBeEnabled();
  await page.getByRole("textbox", { name: "Message" }).focus();
  expect((await tabTo(page, "Approve", "Shift+Tab")).slice(-2)).toEqual(["Reject", "Approve"]);
  await page.keyboard.press("Enter");
  await expect(card(page, "approve").getByText("Approved")).toBeVisible();
  expect(await focused(page)).toContain("lq-mcp-card");

  const [form, link] = [card(page, "elicit").nth(0), card(page, "elicit").nth(1)];
  await expect(form.getByRole("button", { name: "Decline" })).toBeEnabled();
  expect(await tabTo(page, "Send answer to web")).toEqual(["City *", "Arrival *", "Room", "Email", "Send answer to web"]);
  await page.keyboard.press("Enter"); // not valid: the first field that is wrong takes the focus
  await expect.poll(() => focused(page)).toBe("City *");
  await page.keyboard.type("Oslo");
  await page.keyboard.press("Tab");
  await page.keyboard.type("02282026");
  await page.keyboard.press("Tab");
  await page.keyboard.type("1000AM");
  await tabTo(page, "Room");
  await page.keyboard.type("L");
  await tabTo(page, "Email");
  await page.keyboard.press("Enter"); // sends the form, as in any form
  await expect(form.getByText("Large")).toBeVisible();
  await expect(form.getByText("Oslo")).toBeVisible();
  await expect(link.getByRole("button", { name: "Cancel" })).toBeEnabled();
  const stops = await tabTo(page, "Cancel");
  expect(stops.map((s) => s.replace(/ to .*/, ""))).toEqual(["Open link", "Done", "Cancel"]);
  await page.keyboard.press("Space");
  await expect(link.getByText("Cancelled")).toBeVisible();

  await disconnect(page);
  await send(page, "hello");
  await expect(card(page, "connect").getByRole("button", { name: "Not now" })).toBeEnabled();
  await page.getByRole("textbox", { name: "Message" }).focus();
  expect((await tabTo(page, "Connect gh", "Shift+Tab")).slice(-2)).toEqual(["Not now", "Connect gh"]);
  await tabTo(page, "Not now");
  await page.keyboard.press("Enter");
  await expect(card(page, "connect").getByText("Not connected")).toBeVisible();
});

test("the cards follow reduced motion and forced colours", async ({ page }) => {
  await send(page, "survey");
  const button = card(page, "approve").getByRole("button", { name: "Approve" });
  await expect(button).toBeEnabled();
  const duration = () => button.evaluate((el) => parseFloat(getComputedStyle(el).transitionDuration));
  expect(await duration()).toBeGreaterThan(0.05);
  await page.emulateMedia({ reducedMotion: "reduce" });
  expect(await duration()).toBeLessThan(0.01);
  await button.click();
  const box = card(page, "elicit").getByRole("checkbox", { name: "Send me news" });
  await expect(box).toBeEnabled();
  const appearance = () => box.evaluate((el) => getComputedStyle(el).appearance);
  expect(await appearance()).toBe("none");
  await page.emulateMedia({ forcedColors: "active" });
  expect(await appearance()).toBe("auto");
});

/** The accessibility tree: what a screen reader is given. `live`: how the live region around it announces changes. */
async function spoken(page: Page) {
  const cdp = await page.context().newCDPSession(page);
  const { nodes } = await cdp.send("Accessibility.getFullAXTree");
  await cdp.detach();
  const byId = new Map(nodes.map((n) => [n.nodeId, n]));
  const live = (n: (typeof nodes)[number] | undefined): unknown => n && (n.properties?.find((p) => (p.name as string) === "live")?.value.value ?? live(byId.get(n.parentId ?? "")));
  return nodes.filter((n) => !n.ignored).map((n) => ({ role: String(n.role?.value), name: String(n.name?.value ?? ""), description: String(n.description?.value ?? ""), live: live(n) }));
}

test("screen readers get the names, descriptions and announcements of a card", async ({ page }) => {
  await send(page, "book");
  await expect(card(page, "approve").getByRole("button", { name: "Approve" })).toBeEnabled();
  let tree = await spoken(page);
  expect(tree).toContainEqual(expect.objectContaining({ role: "group", name: "Run this tool? Server web Tool book", live: "polite" }));
  expect(tree).toContainEqual(expect.objectContaining({ role: "group", name: "Arguments" }));
  expect(tree).toContainEqual(expect.objectContaining({ role: "button", name: "Approve", live: "polite" }));
  await card(page, "approve").getByRole("button", { name: "Approve" }).click();
  const form = card(page, "elicit").first();
  await form.getByRole("button", { name: "Send answer to web" }).click();
  await expect(form.getByText("This field is required.")).toHaveCount(2);
  tree = await spoken(page);
  expect(tree).toContainEqual(expect.objectContaining({ role: "StaticText", name: "Approved", live: "polite" })); // announced when it appears
  expect(tree).toContainEqual(expect.objectContaining({ role: "group", name: "The MCP server web is asking Server web Tool book", live: "polite" }));
  expect(tree).toContainEqual(expect.objectContaining({ role: "group", name: "Message from web" }));
  expect(tree).toContainEqual(expect.objectContaining({ role: "textbox", name: "City", description: "This field is required." }));
  expect(tree.filter((n) => n.role === "alert" && n.live === "assertive")).toHaveLength(2);
  const arrival = tree.find((n) => n.name === "Arrival" && n.description);
  expect(arrival?.description).toMatch(/^In your time zone, .+\. This field is required\.$/);
  expect(tree).toContainEqual(expect.objectContaining({ role: "combobox", name: "Room" }));
  expect(tree).toContainEqual(expect.objectContaining({ role: "link", name: expect.stringMatching(/^Open link to 127\.0\.0\.1:\d+ in a new tab$/) }));
});

test("a long form names who asks wherever it is scrolled, and long titles leave room for the answers", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await send(page, "survey");
  await card(page, "approve").getByRole("button", { name: "Approve" }).click();
  const c = card(page, "elicit");
  const fields = c.getByRole("textbox");
  await expect(fields).toHaveCount(20);
  for (const at of [0, 9, 19]) {
    await fields.nth(at).scrollIntoViewIfNeeded();
    await expect(c.locator(".lq-mcp-band")).toBeInViewport({ ratio: 0.9 });
  }
  await expect(c.locator(".lq-mcp-band")).toContainText("web");
  await fields.nth(0).fill("My first answer");
  await c.getByRole("button", { name: "Send answer to web" }).click();
  await expect(c.getByText("Answered")).toBeVisible();
  const value = await c.getByText("My first answer").boundingBox();
  expect(value!.width).toBeGreaterThan(80);
  expect(value!.x + value!.width).toBeLessThanOrEqual(390);
});
