import { expect, test, type Page } from "@playwright/test";
import { FIXED_IN_MCP_CARDS } from "../src/parts";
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

test.describe("css that would hide what a card says", () => {
  const CSRF = { "X-Loquent-CSRF": "1" };
  test.afterEach(async ({ request }) => void (await request.put("/api/prefs", { data: {}, headers: CSRF })));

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
      const seen = await c.evaluate((el) => {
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
            const hit = document.elementFromPoint(x, last.y + last.height / 2);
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
    for (const el of cards) {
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

/** For each fixed property a value that would show if it took effect. */
const OTHER: Record<string, string> = {
  "-webkit-line-clamp": "1", "-webkit-text-fill-color": "red", background: "red", "box-sizing": "content-box", "clip-path": "inset(50%)", color: "red",
  "content-visibility": "hidden", display: "inline-table", filter: "blur(3px)", "flex-wrap": "wrap-reverse", float: "right", "font-size": "3px",
  "grid-template-columns": "1px 1px 1px", height: "7px", "letter-spacing": "-1em", "line-height": "1px", mask: "linear-gradient(red, blue)", "max-height": "5px",
  "max-width": "5px", "min-width": "999px", opacity: "0.1", overflow: "clip", "overflow-wrap": "break-word", "pointer-events": "none", position: "relative",
  rotate: "9deg", scale: "0.1", "text-indent": "-999px", "text-overflow": "ellipsis", top: "33px", transform: "scale(0.1)", translate: "99px",
  visibility: "hidden", "white-space": "pre", width: "9px", "word-break": "break-all", "z-index": "-7", zoom: "0.2",
};
test("every property the contract calls fixed is fixed on every element of the cards", async ({ page }) => {
  expect(Object.keys(OTHER).sort()).toEqual([...FIXED_IN_MCP_CARDS]);
  await send(page, "book");
  await card(page, "approve").getByRole("button", { name: "Approve" }).click();
  await expect(card(page, "elicit").first().getByRole("button", { name: "Send answer to web" })).toBeEnabled();
  await page.evaluate(() => document.fonts.ready);
  const changed = await page.evaluate((other) => {
    const cards = '[data-lq-part~="widget-approve"], [data-lq-part~="widget-elicit"]';
    const els = [...document.querySelectorAll(cards)].flatMap((c) => [c, ...c.querySelectorAll(":not(.lq-sr, option, svg, svg *)")]);
    const read = (prop: string) => els.map((e) => getComputedStyle(e).getPropertyValue(prop));
    const style = document.head.appendChild(document.createElement("style"));
    const out: string[] = [];
    for (const [prop, value] of Object.entries(other)) {
      style.textContent = "* { transition: none !important }";
      const before = read(prop);
      style.textContent += `:is(${cards}), :is(${cards}) * { ${prop}: ${value} !important }`;
      read(prop).forEach((v, i) => v !== before[i] && out.push(`${prop} on ${els[i].tagName}.${els[i].className}`));
    }
    return [...new Set(out)];
  }, OTHER);
  expect(changed).toEqual([]);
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
