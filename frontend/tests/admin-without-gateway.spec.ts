import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { readFileSync } from "node:fs";

// In these tests nothing listens where the gateway should be. See playwright.config.ts.

const TITLE = { level: 1 } as const;

/** The pages try for 100 seconds before they give up. The clock is the test's own, so that is quick. */
async function openAndGiveUp(page: Page, path: string) {
  await page.clock.install();
  await page.goto(path);
  await expect(page.getByText("The gateway is waking up")).toBeVisible();
  await page.clock.fastForward(101_000);
  await expect(page.getByRole("heading", TITLE)).toHaveText("The gateway does not answer");
}

test("the live pages say that the gateway does not answer, and lead to the sample", async ({ page }) => {
  await openAndGiveUp(page, "/admin");
  await expect(page.getByRole("button", { name: "Log out" })).toBeVisible();
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect(violations).toEqual([]);
  await page.getByRole("link", { name: "Go to the sample data" }).click();
  await expect(page.getByText("Sample data, not live.")).toBeVisible();
});

test("they explain a gateway that is waking up, and go on by themselves", async ({ page }) => {
  let wake = () => {};
  const awake = new Promise<void>((resolve) => (wake = resolve));
  await page.route("**/api/admin/projects", async (route) => {
    await awake;
    await route.fulfill({ status: 401, json: { error: { code: "login_required", message: "Log in first." } } });
  });
  await page.goto("/admin/settings");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Loading");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("The gateway is waking up", { timeout: 6_000 });
  await expect(page.getByText("needs about a minute to start")).toBeVisible();
  wake();
  await expect(page.getByLabel("Password")).toBeVisible();
});

test("trying again works once the gateway is back", async ({ page }) => {
  await openAndGiveUp(page, "/admin/settings");
  await page.route("**/api/admin/projects", (route) => route.fulfill({ json: [] }));
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("There is no project yet.")).toBeVisible();
});

test("only the admin API can be reached through this address", async ({ request }) => {
  for (const path of ["/api/v1/models", "/api/health", "/api/docs", "/api/admin"]) {
    expect((await request.get(path)).status(), path).toBe(404);
  }
  expect((await request.get("/api/admin/session")).status()).toBe(502);
});

// What can come back while Render starts the gateway. None of it is from the gateway.
const PAGE = "<!DOCTYPE html><html><head><title>Render</title></head><body>SERVICE WAKING UP</body></html>";
const ASLEEP = [
  { status: 200, contentType: "text/html", body: PAGE },
  { status: 503, contentType: "text/html; charset=utf-8", body: PAGE },
  { status: 502, contentType: "text/plain", body: "Bad Gateway" },
  // Vercel's own errors can be JSON that looks like ours.
  {
    status: 502,
    headers: { "x-vercel-error": "ROUTER_EXTERNAL_TARGET_ERROR" },
    json: { error: { code: "502", message: "An error occurred with this application." } },
  },
];
const LOG_IN_FIRST = { status: 401, json: { error: { code: "login_required", message: "Log in first." } } };

for (const path of ["/admin", "/admin/requests", "/admin/requests?id=x", "/admin/evaluations", "/admin/settings", "/admin/playground"]) {
  test(`${path} says that the gateway is waking up, whatever Render or Vercel answers`, async ({ page }) => {
    const broken: Error[] = [];
    page.on("pageerror", (error) => broken.push(error));
    const asked = new Map<string, number>();
    let awake = false;
    await page.route("**/api/admin/**", (route) => {
      const url = route.request().url();
      const count = asked.get(url) ?? 0;
      asked.set(url, count + 1);
      return route.fulfill(awake ? LOG_IN_FIRST : ASLEEP[count % ASLEEP.length]);
    });
    await page.clock.install();
    await page.goto(path);
    await expect(page.getByText("The gateway is waking up").first()).toBeVisible();
    for (let i = 1; i < ASLEEP.length; i++) {
      await page.clock.fastForward(3_000);
      await expect.poll(() => Math.max(...asked.values())).toBeGreaterThan(i);
      await expect(page.getByText("The gateway is waking up").first()).toBeVisible();
    }
    await expect(page.getByText("SERVICE WAKING UP")).toHaveCount(0);
    await expect(page.getByText("does not answer")).toHaveCount(0);
    awake = true;
    await page.clock.fastForward(3_000);
    await expect(page.getByLabel("Password")).toBeVisible();
    expect(broken).toEqual([]);
  });
}

test("a login after a long break wakes the gateway first, and is sent once", async ({ page }) => {
  let awake = true;
  const sent: string[] = [];
  await page.route("**/api/admin/**", (route) => {
    const { pathname } = new URL(route.request().url());
    sent.push(`${route.request().method()} ${pathname}`);
    if (!awake) return route.fulfill(ASLEEP[0]);
    if (pathname.endsWith("/login")) return route.fulfill({ json: { ends_at: "2030-01-01T00:00:00Z" } });
    return route.fulfill(LOG_IN_FIRST);
  });
  await page.clock.install();
  await page.goto("/admin/settings");
  await page.getByLabel("Password").fill("not a real password");
  await page.clock.fastForward(16 * 60_000);
  awake = false;
  sent.length = 0;
  await page.getByRole("button", { name: "Log in" }).click();
  const note = page.getByText("The gateway is waking up");
  await expect(note).toBeVisible();
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect(violations).toEqual([]);
  expect(sent).not.toContain("POST /api/admin/login");
  awake = true;
  await page.clock.fastForward(3_000);
  await expect.poll(() => sent.filter((one) => one === "POST /api/admin/login")).toHaveLength(1);
  await expect(note).toHaveCount(0);
});

test("a change that gets no answer is not sent again", async ({ page }) => {
  let logins = 0;
  await page.route("**/api/admin/**", (route) => {
    if (!route.request().url().endsWith("/login")) return route.fulfill(LOG_IN_FIRST);
    logins += 1;
    return route.fulfill(ASLEEP[2]);
  });
  await page.clock.install();
  await page.goto("/admin/settings");
  await page.getByLabel("Password").fill("not a real password");
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.locator("#login-problem")).toHaveText("The gateway does not answer.");
  await page.clock.fastForward(60_000);
  expect(logins).toBe(1);
});

test("Vercel passes on only the admin API, encrypted, and keeps none of its answers", () => {
  const { rewrites, headers } = JSON.parse(readFileSync("vercel.json", "utf8"));
  expect(rewrites).toHaveLength(1);
  const [{ source, destination }] = rewrites;
  expect(source).toBe("/api/admin/:path*");
  expect(destination).toMatch(/^https:\/\/[a-z0-9-]+\.onrender\.com\/admin\/:path\*$/);
  const caching = headers.find((rule: { source: string }) => rule.source === source);
  expect(caching.headers).toEqual([{ key: "x-vercel-enable-rewrite-caching", value: "0" }]);
});
