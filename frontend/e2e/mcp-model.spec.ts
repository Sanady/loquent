import { expect, test, type Browser, type Page, type Response } from "@playwright/test";
import { MCP_MODEL_PORT, MCP_SERVERS_PORT } from "./ports";

// A model that calls MCP tools, in an app with sign-in (e2e/fixtures/mcp_model_app.py): what runs
// by itself, what asks first, and accounts that belong to one user. What the model answers is
// what the tool result it got says.
test.use({ baseURL: `http://127.0.0.1:${MCP_MODEL_PORT}` });

const SERVERS = `http://127.0.0.1:${MCP_SERVERS_PORT + 5}`;
const card = (page: Page, kind: string) => page.locator(`[data-lq-part~="widget-${kind}"]`);
const rows = (page: Page) => page.locator('[data-lq-part~="activity-tool"]');
/** What the servers know: how often `create` ran, and every token the provider gave out. */
const state = async (page: Page): Promise<{ created: number; tokens: string[]; accounts: string[] }> =>
  (await page.request.get(`${SERVERS}/state`)).json();

async function signIn(page: Page, user: string) {
  await page.goto("/");
  await page.getByLabel("Username").fill(user);
  await page.getByLabel("Password").fill(`${user}-password`);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();
}

async function say(page: Page, text: string) {
  await page.getByRole("textbox", { name: "Message" }).fill(text);
  await page.getByRole("button", { name: "Send message" }).click();
}

/** From a Connect button to the provider's page, and back with `account`. */
async function connectAs(page: Page, account: string) {
  await expect(page.getByRole("heading", { name: "Allow access?" })).toBeVisible();
  await page.getByLabel("Account").fill(account);
  await page.getByRole("button", { name: "Allow" }).click();
}

/** Forget the account an earlier test connected. */
async function disconnect(page: Page) {
  const csrf = (await (await page.request.get("/api/auth/me")).json()).csrf as string;
  const r = await page.request.delete("/api/mcp/tracker/connection", { headers: { "X-Loquent-CSRF": csrf } });
  expect(r.ok()).toBe(true);
}

test("a read-only tool runs by itself, and the reply uses its result", async ({ page }) => {
  await signIn(page, "alice");
  await say(page, "search");
  await expect(page.getByText("The tool said: 3 results for otters")).toBeVisible();
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page).locator(".lq-activity-label")).toHaveText("web · search");
  await expect(rows(page)).toHaveAttribute("data-lq-state", "done");
  await expect(card(page, "approve")).toHaveCount(0);
});

test("the model hears that a call was rejected; asked again and approved, it runs once", async ({ page }) => {
  await signIn(page, "alice");
  const before = (await state(page)).created;
  await say(page, "create");
  await expect(card(page, "approve").locator("pre")).toHaveText('{\n  "title": "Otter issue"\n}');
  await card(page, "approve").getByRole("button", { name: "Reject" }).click();
  await expect(page.getByText("The tool said: The user declined to run this tool.")).toBeVisible();
  expect((await state(page)).created).toBe(before);

  await say(page, "create");
  await expect(card(page, "approve")).toHaveCount(2); // the first answer covers one call only
  expect((await state(page)).created).toBe(before);
  await card(page, "approve").nth(1).getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("The tool said: Created Otter issue")).toBeVisible();
  await page.reload();
  await expect(page.getByText("The tool said: Created Otter issue")).toBeVisible();
  expect((await state(page)).created).toBe(before + 1);
});

async function newUser(browser: Browser, user: string) {
  const context = await browser.newContext({ baseURL: `http://127.0.0.1:${MCP_MODEL_PORT}` });
  const page = await context.newPage();
  await signIn(page, user);
  return page;
}

test("two users: each connects and uses only their own account", async ({ browser }) => {
  const [alice, bob] = [await newUser(browser, "alice"), await newUser(browser, "bob")];
  await disconnect(alice);
  await disconnect(bob);
  const status = async (page: Page) => (await (await page.request.get("/api/mcp/connections")).json())[0].status;
  const row = async (page: Page, text: string) => {
    await page.getByRole("button", { name: "Connections" }).click();
    const panel = page.getByRole("dialog", { name: "Connections" });
    await expect(panel.getByRole("group", { name: `tracker ${text}`, exact: true })).toBeVisible();
    await page.keyboard.press("Escape");
  };

  await say(alice, "who");
  await card(alice, "connect").getByRole("button", { name: "Connect tracker" }).click();
  await connectAs(alice, "alice-at-tracker");
  await expect(alice.getByText("tracker connected")).toBeVisible();
  await expect(alice.getByText("The tool said: account alice-at-tracker")).toBeVisible();
  await row(alice, "Connected");
  await row(bob, "Not connected");
  expect([await status(alice), await status(bob)]).toEqual(["connected", "not_connected"]);

  await say(bob, "who"); // not with the account of the other user
  await card(bob, "connect").getByRole("button", { name: "Connect tracker" }).click();
  await connectAs(bob, "bob-at-tracker");
  await expect(bob.getByText("The tool said: account bob-at-tracker")).toBeVisible();

  await disconnect(bob);
  expect([await status(alice), await status(bob)]).toEqual(["connected", "not_connected"]);
  await say(alice, "who");
  await expect(alice.getByText("The tool said: account alice-at-tracker")).toHaveCount(2);
  await alice.context().close();
  await bob.context().close();
});

test("after a disconnect the next call asks to connect; a sign-in that ended says Reconnect", async ({ page }) => {
  await signIn(page, "alice");
  await disconnect(page);
  await say(page, "who");
  await card(page, "connect").getByRole("button", { name: "Connect tracker" }).click();
  await connectAs(page, "first");
  await expect(page.getByText("The tool said: account first")).toBeVisible();

  const panel = page.getByRole("dialog", { name: "Connections" });
  await page.getByRole("button", { name: "Connections" }).click();
  await panel.getByRole("button", { name: "Disconnect tracker" }).click();
  await panel.getByRole("button", { name: "Yes, disconnect" }).click();
  await expect(panel.getByRole("group", { name: "tracker Not connected", exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await say(page, "who");
  await card(page, "connect").nth(1).getByRole("button", { name: "Connect tracker" }).click();
  await connectAs(page, "second");
  await expect(page.getByText("The tool said: account second")).toBeVisible();

  // The provider ends the session. The next call finds out, and the one after asks to connect.
  await page.request.post(`${SERVERS}/forget`);
  await say(page, "who");
  await expect(page.getByText("The tool said: The MCP server 'tracker' is not connected.")).toBeVisible();
  await say(page, "who");
  await expect(card(page, "connect").nth(2).getByRole("button", { name: "Connect tracker" })).toBeVisible();
  await page.getByRole("button", { name: "Connections" }).click();
  await panel.getByRole("button", { name: "Reconnect tracker" }).click();
  await connectAs(page, "third");
  await expect(panel.getByRole("group", { name: "tracker Connected", exact: true })).toBeVisible();
});

/**
 * Every string the page can get at: the document, cookies, storage, caches, the history state,
 * the URLs it loaded, and all that hangs off `window` and the React tree (state, props, stores).
 */
const readable = (page: Page) =>
  page.evaluate(async () => {
    const out: string[] = [document.documentElement.outerHTML, document.cookie, location.href];
    for (const s of [localStorage, sessionStorage]) out.push(JSON.stringify({ ...s }));
    out.push(...performance.getEntries().map((e) => e.name));
    for (const name of await caches.keys()) {
      const cache = await caches.open(name);
      for (const r of await cache.matchAll()) out.push(await r.text());
    }
    out.push(JSON.stringify(await indexedDB.databases()));
    const seen = new Set<unknown>();
    const queue: unknown[] = [history.state];
    const own = (o: object) => {
      for (const key of Reflect.ownKeys(o)) {
        if (typeof key === "string") out.push(key);
        const d = Object.getOwnPropertyDescriptor(o, key);
        if (d && "value" in d) queue.push(d.value);
      }
    };
    own(window);
    // React keeps its tree under a key of its own on the element it draws in.
    for (const el of document.querySelectorAll("*")) for (const k of Object.keys(el)) queue.push((el as never)[k]);
    while (queue.length) {
      const v = queue.pop();
      if (typeof v === "string") out.push(v);
      if ((typeof v !== "object" && typeof v !== "function") || v === null || seen.has(v)) continue;
      seen.add(v);
      if (v instanceof Map) queue.push(...v.keys(), ...v.values());
      else if (v instanceof Set) queue.push(...v);
      if (ArrayBuffer.isView(v) || v instanceof Window) continue;
      own(v);
    }
    return out.join("\n");
  });

/** What `s` looks like inside base64, for each place in a group of three bytes it can start at. */
const inBase64 = (s: string) =>
  [0, 1, 2].map((before) => {
    const whole = Math.floor((before + s.length) / 3) * 3; // the last group may hold other text too
    return btoa("\0".repeat(before) + s).slice(before && before + 1, (whole / 3) * 4);
  });

test("no token reaches the browser", async ({ page }) => {
  const APP = `http://127.0.0.1:${MCP_MODEL_PORT}`;
  const recorded: string[] = [];
  const authorization: string[] = [];
  const seen: Promise<void>[] = [];
  page.on("response", (r: Response) => {
    const record = async () => {
      const headers = [...(await r.request().headersArray()), ...(await r.headersArray())];
      recorded.push(r.url(), r.request().postData() ?? "", ...headers.map((h) => `${h.name}: ${h.value}`));
      authorization.push(...headers.filter((h) => /^(proxy-)?authorization$/i.test(h.name)).map((h) => `${r.url()} ${h.name}`));
    };
    seen.push(record());
  });
  // Bodies are read here and not from the response: a page that is left takes them with it.
  let pages = 0;
  await page.route("**", async (route) => {
    const response = await route.fetch({ maxRedirects: 0 });
    recorded.push(await response.text(), ...response.headersArray().map((h) => `${h.name}: ${h.value}`)); // with Set-Cookie
    if (route.request().isNavigationRequest()) pages++;
    await route.fulfill({ response }).catch(() => {}); // the page may be gone by now
  });

  await signIn(page, "alice");
  await disconnect(page);
  await say(page, "who");
  await card(page, "connect").getByRole("button", { name: "Connect tracker" }).click();
  await connectAs(page, "alice-at-tracker");
  await expect(page.getByText("The tool said: account alice-at-tracker")).toBeVisible();
  const reads = [await readable(page)];
  await say(page, "leak"); // a tool that answers with the request headers it got
  await expect(page.getByText(/The tool said: .*"authorization": ?"(Bearer )?\*\*\*"/i)).toBeVisible();
  await rows(page).last().getByRole("button").click();
  await say(page, "search");
  await expect(page.getByText("The tool said: 3 results for otters")).toBeVisible();
  await page.getByRole("button", { name: "Connections" }).click();
  await expect(page.getByRole("dialog", { name: "Connections" }).getByRole("group", { name: "tracker Connected", exact: true })).toBeVisible();
  reads.push(await readable(page));
  await page.reload();
  await expect(page.getByText("The tool said: 3 results for otters")).toBeVisible();
  reads.push(await readable(page));
  await Promise.all(seen);
  expect(pages).toBeGreaterThan(3); // the sign-in there and back went through here too

  const { tokens, accounts } = await state(page);
  expect(accounts).toContain("alice-at-tracker");
  expect(tokens.length).toBeGreaterThanOrEqual(2); // an access and a refresh token
  const secrets = [...tokens, "e2e-web-header-token", "e2e-model-api-key", "e2e-only-not-a-secret"];
  const forms = secrets.flatMap((s) => [s, ...inBase64(s)]);
  expect(inBase64("secret-token").every((s, i) => btoa(`${"xy".slice(0, i)}secret-token!`).includes(s))).toBe(true);
  const network = recorded.join("\n");
  // The recordings do hold what the page got: else finding no secret in them means nothing.
  for (const all of [network, ...reads]) expect(all).toContain("alice-at-tracker");
  expect(network).toMatch(/^set-cookie: \S/im);
  expect(network).toContain(`${APP}/api/runs`);
  const me = (await (await page.request.get("/api/auth/me")).json()).user.id as string; // only in the page's state
  expect(await page.content()).not.toContain(me);
  for (const all of reads) expect(all).toContain(me);
  for (const [where, all] of Object.entries({ network, before: reads[0]!, after: reads[1]!, reloaded: reads[2]! })) {
    expect(forms.filter((s) => all.includes(s)), where).toEqual([]);
  }
  expect(authorization).toEqual([]);
});
