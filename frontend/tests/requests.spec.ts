import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import type { RequestDetail } from "../src/lib/requests";
import { clashesIn } from "./help";

const sample = JSON.parse(readFileSync("src/sample/requests.json", "utf8")) as {
  captured_at: string;
  examples: Record<"fallback" | "retry" | "cached", string>;
  requests: RequestDetail[];
};
test.describe("dates", () => {
  test("are moved to the visitor's time, even years later", async ({ page }) => {
    const now = new Date("2029-06-15T12:00:00Z");
    await page.clock.setFixedTime(now);
    await page.goto("/requests");
    await expect(page.getByRole("row").nth(1)).toContainText("4 min ago");
    const recent = sample.requests.filter(
      (request) => Date.parse(sample.captured_at) - Date.parse(request.started_at) <= 86_400_000,
    ).length;
    expect(recent).toBeGreaterThan(50);
    await expect(page.getByRole("link", { name: `All ${recent}` })).toBeVisible();

    await page.getByRole("link", { name: "Gemini failed, so Groq answered" }).first().click();
    const shown = await page.evaluate(
      (time) => new Date(time).toLocaleString("en-GB", { weekday: "long", day: "numeric", month: "long" }),
      now.getTime() - 4 * 60_000,
    );
    await expect(page.getByText(`4 min ago, on ${shown}`)).toBeVisible();
  });
});

test.describe("the list", () => {
  test("filters, and keeps the filter in the address", async ({ page }) => {
    await page.goto("/requests");
    await page.getByLabel("Period").selectOption("30");
    await page.getByRole("link", { name: /^Fallbacks/ }).click();
    const rows = page.getByRole("row");
    expect(await rows.count()).toBeGreaterThan(5);
    for (const story of await page.locator(".cell-story a").allTextContents()) {
      expect(story).toMatch(/, so Groq answered$/);
    }
    await page.getByLabel("Project").selectOption("newsletter");
    await expect(page).toHaveURL(/days=30/);
    await expect(page).toHaveURL(/show=fallback/);
    const before = await rows.count();
    await page.reload();
    await expect(rows).toHaveCount(before);
    await expect(page.getByLabel("Project")).toHaveValue("newsletter");
  });

  test("loses no choice while the page's code is still loading", async ({ page }) => {
    await page.route("**/*.js", async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 700));
      await route.continue();
    });
    await page.goto("/requests", { waitUntil: "commit" });
    const period = page.getByLabel("Period");
    await expect(period).toBeDisabled();
    await period.selectOption("30"); // Waits until it can be used, as a person has to.
    await expect(page.getByRole("link", { name: `All ${sample.requests.length}` })).toBeVisible();
  });

  test("says so when nothing matches, and offers a way out", async ({ page }) => {
    await page.goto("/requests?show=failed&project=no-such-project");
    await expect(page.getByText("No requests match.")).toBeVisible();
    await page.getByRole("link", { name: "Show all of the last 30 days" }).click();
    await expect(page.getByRole("link", { name: `All ${sample.requests.length}` })).toBeVisible();
  });

  test("shows 20 first, then 50 more", async ({ page }) => {
    await page.goto("/requests?days=30");
    const rows = page.locator("tbody tr");
    await expect(rows).toHaveCount(20);
    await page.getByRole("button", { name: "Show 50 older requests" }).click();
    await expect(rows).toHaveCount(70);
  });

  test("offers no filter without results, except the one in use", async ({ page }) => {
    await page.goto("/requests");
    const filters = page.getByRole("list", { name: "What happened" });
    await expect(filters.getByRole("link", { name: /^Fallbacks/ })).toBeVisible();
    await expect(filters.getByRole("link", { name: /^Hung up/ })).toHaveCount(0);
    for (const text of await filters.getByRole("link").allTextContents()) expect(text).not.toMatch(/ 0$/);
    await page.goto("/requests?show=cancelled");
    await expect(filters.getByRole("link", { name: "Hung up 0" })).toHaveAttribute("aria-current", "true");
  });

  test("shows nothing as $0, and everything else exactly", async ({ page }) => {
    await page.goto("/requests?show=cached");
    await expect(page.locator(".cell-cost").first()).toHaveText("$0");
    await page.goto("/requests?show=direct");
    for (const cost of await page.locator(".cell-cost").allTextContents()) expect(cost).toMatch(/^\$0\.\d{6}$/);
  });

  test("works with only a keyboard", async ({ page }) => {
    await page.goto("/requests");
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "Skip to the content" })).toBeFocused();
    await page.keyboard.press("Enter");
    await page.keyboard.press("Tab");
    await expect(page.getByLabel("Period")).toBeFocused();

    const row = page.locator(".cell-story a").nth(1);
    await row.focus();
    const id = await row.getAttribute("id");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("article")).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "All requests" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.locator(`#${id}`)).toBeFocused();

    // The browser's own Back button does the same.
    await page.keyboard.press("Enter");
    await expect(page.getByRole("article")).toBeFocused();
    await page.goBack();
    await expect(page.locator(`#${id}`)).toBeFocused();
  });
});

test.describe("one request", () => {
  test("shows every try, its wait and its cost", async ({ page }) => {
    await page.goto(`/requests?request=${sample.examples.fallback}`);
    const steps = page.locator(".step");
    await expect(steps).toHaveCount(4);
    await expect(steps.nth(1)).toContainText("Gemini was unavailable");
    await expect(steps.nth(2)).toContainText("asked after a pause of");
    await expect(steps.nth(3)).toContainText("Groq answered");
    await expect(steps.nth(3)).toContainText("cost $0.0000");
  });

  test("explains why there is no text", async ({ page }) => {
    const old = sample.requests.find((request) => request.saves_text && !request.text)!;
    await page.goto(`/requests?request=${old.id}`);
    await expect(page.getByText("saved text is deleted after 7 days")).toBeVisible();
    const never = sample.requests.find((request) => !request.saves_text)!;
    await page.goto(`/requests?request=${never.id}`);
    await expect(page.getByText("were not saved. That is the default")).toBeVisible();
  });

  test("says so if it does not exist", async ({ page }) => {
    await page.goto("/requests?request=nonsense");
    await expect(page.getByRole("heading", { name: "There is no such request" })).toBeVisible();
  });

  test("has a map on which no labels overlap", async ({ page, isMobile }) => {
    test.skip(isMobile, "Phones show the steps instead.");
    const kinds = new Map<string, string>();
    for (const { id, attempts, status, cache_status } of sample.requests) {
      kinds.set(JSON.stringify([attempts.map((a) => [a.model, a.status]), status, cache_status]), id);
    }
    expect(kinds.size).toBeGreaterThan(10);
    for (const id of kinds.values()) {
      await page.goto(`/requests?request=${id}`);
      await expect(page.locator(".route-map")).toBeVisible();
      const clashes = await clashesIn(page.locator(".route-map"));
      expect(clashes, id).toEqual([]);
    }
  });
});
