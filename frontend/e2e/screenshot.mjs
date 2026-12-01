// Takes the README screenshots:
//   - docs/assets/loquent-chat.png, the hero (1280x800, graphite theme)
//   - docs/assets/theme-<id>.png, one per built-in theme (960x720) for the "Themes" grid
//
// Run with `npm run screenshot` after `npm run build` (both sets), or pass `hero` or `themes`
// to take only one set (`npm run screenshot -- themes`). Like the e2e tests (see
// playwright.config.ts) it serves the fixture agent, e2e/fixtures/shot_agent.py, from the built
// UI with a fresh store under the OS temp dir, and each shot uses the `?theme=` preview. Not
// part of CI.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";
import { THEMES } from "../src/themes.ts";

const frontend = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const assets = resolve(frontend, "..", "docs", "assets");
const which = process.argv[2] ?? "all";
if (!["all", "hero", "themes"].includes(which)) throw new Error(`unknown set ${which}: use hero or themes`);
const PORT = 8766;
const base = `http://127.0.0.1:${PORT}`;
const dir = mkdtempSync(join(tmpdir(), "loquent-shot-"));

const server = spawn(
  "uv",
  ["run", "loquent", "serve", "e2e/fixtures/shot_agent.py:agent", "--port", String(PORT), "--store", `sqlite:///${join(dir, "shot.db")}`],
  {
    cwd: frontend,
    env: { ...process.env, LOQUENT_FILES_DIR: join(dir, "files"), LOQUENT_APP_NAME: "Support" },
    stdio: ["ignore", "ignore", "inherit"],
  },
);

async function waitForServer() {
  const deadline = Date.now() + 60_000;
  while (Date.now() < deadline) {
    try {
      if ((await fetch(`${base}/healthz`)).ok) return;
    } catch {
      // not up yet
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error("server did not start within 60 s");
}

async function send(page, text) {
  const box = page.getByRole("textbox", { name: "Message" });
  await box.fill(text);
  await box.press("Enter");
}

/** A fresh conversation in `theme`: a tool step, a markdown reply, then a Confirm widget. */
async function conversation(page, theme) {
  // An empty chat list, so earlier shots never show in the sidebar.
  const list = await page.request.get(`${base}/api/threads`);
  for (const t of await list.json()) await page.request.delete(`${base}/api/threads/${t.id}`, { headers: { "X-Loquent-CSRF": "1" } });
  await page.goto(`${base}/?theme=${theme}`);
  const log = page.getByRole("log", { name: "Conversation" });

  await send(page, "Hi there! I think I was billed twice for order #1042.");
  await log.getByText("I can refund the duplicate for you.").waitFor();
  await page.getByRole("button", { name: "Send message" }).waitFor();

  await send(page, "Yes, please refund the duplicate.");
  await log.getByRole("button", { name: "Approve" }).waitFor();
  await page.evaluate(() => document.fonts.ready);
  await page.mouse.move(0, 0); // no hover styles in the shot
  await page.waitForTimeout(500); // let entry animations settle
}

async function shot(page, name) {
  const out = resolve(assets, name);
  await page.screenshot({ path: out });
  console.log(`wrote ${out} (${Math.round(statSync(out).size / 1024)} KB)`);
}

let browser;
try {
  await waitForServer();
  // Greyscale text antialiasing: no coloured fringes in the shots.
  browser = await chromium.launch({ args: ["--disable-lcd-text"] });
  if (which !== "themes") {
    const page = await browser.newPage({ viewport: { width: 1280, height: 800 }, colorScheme: "light" });
    await conversation(page, "graphite");
    await shot(page, "loquent-chat.png");
    await page.close();
  }
  if (which !== "hero") {
    // 960 px wide at a device scale factor of 1: two fit side by side in the README grid, and
    // the four stay small (about 50 to 55 KB each).
    const page = await browser.newPage({ viewport: { width: 960, height: 720 }, deviceScaleFactor: 1 });
    for (const theme of THEMES) {
      await conversation(page, theme);
      await shot(page, `theme-${theme}.png`);
    }
    await page.close();
  }
} finally {
  await browser?.close();
  server.kill();
  rmSync(dir, { recursive: true, force: true });
}
