import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

// What has to be in sight without scrolling, and what the live pages look like before they have data.

test.describe("the first screen", () => {
  test.skip(({ isMobile }) => isMobile);

  for (const width of [1440, 1920]) {
    test(`shows the blocked prompt, what broke and the removed line at ${width}x900`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/evaluations");
      await expect(page.getByRole("heading", { level: 1 })).toBeInViewport({ ratio: 1 });
      const broken = page.locator(".broken > li");
      await expect(broken).toHaveCount(3);
      for (const one of await broken.all()) await expect(one).toBeInViewport({ ratio: 1 });
      await expect(page.locator(".diff-removed")).toBeInViewport({ ratio: 1 });
      await expect(page.getByRole("link", { name: "See the real pull request" })).toBeInViewport({ ratio: 1 });
    });

    test(`shows both routes next to what was asked at ${width}x900`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/playground");
      await expect(page.getByRole("button", { name: "Send to both" })).toBeInViewport({ ratio: 1 });
      await page.getByRole("button", { name: "Send to both" }).click();
      await expect(page.getByTestId("answer-0")).toBeInViewport({ ratio: 1 });
      await expect(page.getByTestId("answer-1")).toBeInViewport({ ratio: 1 });
      await expect(page.getByLabel("Your message")).toBeInViewport({ ratio: 1 });
      const [form, result] = [await page.locator("form").boundingBox(), await page.locator(".result").first().boundingBox()];
      expect(result!.x).toBeGreaterThan(form!.x + form!.width);
      expect(await page.evaluate(() => window.scrollY)).toBe(0);
    });
  }
});

const LIVE = { Requests: "/admin/requests", Evaluations: "/admin/evaluations", Playground: "/admin/playground", Settings: "/admin/settings" };

/** The gateway only answers when this is called, and then without a session. */
async function asleep(page: Page) {
  let wake = () => {};
  const awake = new Promise<void>((resolve) => (wake = resolve));
  await page.route("**/api/admin/**", async (route) => {
    await awake;
    await route.fulfill({ status: 401, json: { error: { code: "login_required", message: "Log in first." } } });
  });
  return () => wake();
}

for (const [name, address] of Object.entries(LIVE)) {
  test(`${name} has the shape of the page while the gateway wakes up`, async ({ page }) => {
    const wake = await asleep(page);
    await page.goto(address);
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
    await expect(page.locator(".ghost-block, .ghost-rows").first()).toBeVisible();
    const title = await page.getByRole("heading", { level: 1 }).boundingBox();
    await expect(page.getByText("The gateway is waking up")).toBeVisible({ timeout: 6_000 });
    await expect(page.getByText("needs about a minute to start")).toBeVisible();
    expect((await page.getByRole("heading", { level: 1 }).boundingBox())!.y).toBe(title!.y);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    for (const width of [320, 1440]) {
      await page.setViewportSize({ width, height: 800 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `at ${width}`).toBe(width);
    }
    wake();
    await expect(page.getByLabel("Password")).toBeVisible();
  });
}

const EMPTY = {
  Requests: { answer: { requests: [], next: null, kinds: {}, projects: [] }, says: "No requests match." },
  Evaluations: { answer: [], says: "No prompt has been tested yet." },
  Settings: { answer: [], says: "There is no project yet." },
};
for (const [name, { answer, says }] of Object.entries(EMPTY)) {
  test(`${name} without anything in it says what to do`, async ({ page }) => {
    await page.route("**/api/admin/**", (route) => route.fulfill({ json: answer }));
    await page.goto(LIVE[name as keyof typeof LIVE]);
    await expect(page.getByText(says)).toBeVisible();
    await expect(page.locator("main .track").first()).toBeVisible();
    await expect(page.locator("main").locator("a, button").first()).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

test("a page that breaks says so in its own words", async ({ page }) => {
  await page.route("**/api/admin/overview*", (route) => route.fulfill({ json: { nonsense: true } }));
  await page.goto("/admin");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("This page broke");
  await expect(page.getByRole("button", { name: "Load it again" })).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("Settings with many projects can be searched, and Revoke does not look like the other changes", async ({ page }) => {
  const key = (n: number) => ({ prefix: `gw_key${String(n).padStart(5, "0")}`, created_at: "2026-12-01T00:00:00Z", revoked_at: null, requests_per_minute: 60, evals: false });
  const projects = Array.from({ length: 40 }, (_, n) => ({
    name: `app-${n}`, created_at: "2026-12-01T00:00:00Z", monthly_budget_usd: "5", spent_usd: "1.5", fallbacks: [], cache_ttl_seconds: null, saves_text: false, playground: false, keys: [key(n)],
  }));
  await page.route("**/api/admin/projects", (route) => route.fulfill({ json: projects }));
  await page.goto("/admin/settings");
  await expect(page.getByText("40 projects", { exact: true })).toBeVisible();
  await page.getByLabel("Find a project").fill("APP-3");
  await expect(page.getByText("11 of 40 projects")).toBeVisible();
  await expect(page.locator("section.project")).toHaveCount(11);
  await page.getByLabel("Find a project").fill("app-39");
  await expect(page.locator("section.project")).toHaveCount(1);

  const look = (name: RegExp) =>
    page.getByRole("button", { name }).evaluate((button) => {
      const { color, borderTopWidth, borderTopColor } = getComputedStyle(button);
      return { color, borderTopWidth, borderTopColor, signs: button.querySelectorAll(".stop-failed").length };
    });
  const [revoke, limit] = [await look(/^Revoke/), await look(/^Change limit/)];
  expect(revoke.color).not.toBe(limit.color);
  expect(revoke.borderTopWidth).toBe("1px");
  expect(revoke.borderTopColor).toBe(revoke.color);
  expect([revoke.signs, limit.signs]).toEqual([1, 0]);
});
