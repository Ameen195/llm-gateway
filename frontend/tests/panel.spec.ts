import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import type { RequestDetail } from "../src/lib/requests";

const sample = JSON.parse(readFileSync("src/sample/requests.json", "utf8")) as {
  examples: Record<"fallback" | "retry" | "cached", string>;
  requests: RequestDetail[];
};
const inView = (page: Page, selector: string) => expect(page.locator(selector)).toBeInViewport({ ratio: 1 });

test.describe("a request on a wide screen", () => {
  test.skip(({ isMobile }) => isMobile);
  test.use({ viewport: { width: 1440, height: 900 } });

  test("rows are 52 pixels high, so that a dozen can be seen", async ({ page }) => {
    await page.goto("/requests?days=30");
    const heights = await page.locator("tbody tr").evaluateAll((all) => all.map((row) => row.getBoundingClientRect().height));
    for (const height of heights) expect(height).toBeCloseTo(52, 0);
    await expect(page.locator("tbody tr").nth(11)).toBeInViewport({ ratio: 1 });
  });

  test("rows keep their height next to an open request, however wide the window is", async ({ page }) => {
    for (const width of [1280, 1360, 1440, 1600, 1920]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(`/requests?days=30&request=${sample.examples.fallback}`);
      await expect(page.locator(".panel")).toBeVisible();
      const high = await page.locator("tbody tr").evaluateAll((all) => all.filter((row) => row.getBoundingClientRect().height > 53).map((row) => row.textContent));
      expect(high, `at ${width}`).toEqual([]);
    }
  });

  test("opens next to the list, which stays where it was", async ({ page }) => {
    await page.goto("/requests?days=30&show=fallback&project=support-chat");
    await expect(page.getByLabel("Project")).toHaveValue("support-chat"); // The address has been read.
    const row = page.locator(".cell-story a").nth(14);
    await row.scrollIntoViewIfNeeded();
    await page.mouse.wheel(0, 120);
    await page.waitForTimeout(200);
    const before = await page.evaluate(() => window.scrollY);
    expect(before).toBeGreaterThan(50);
    await row.click();

    await expect(page.getByRole("article")).toBeFocused();
    await expect(page.locator(".request-open")).toHaveCount(1);
    await expect(row).toBeInViewport();
    await inView(page, ".detail .back");
    await expect(page.locator(".detail .step").first()).toBeInViewport();
    expect(await page.evaluate(() => window.scrollY)).toBe(before);
    // One heading for the whole page: the request that is open.
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
    // The filters are still in the address, so it can be sent to someone.
    await expect(page).toHaveURL(/days=30&show=fallback&project=support-chat&request=/);

    await page.keyboard.press("Escape");
    await expect(page.locator(".panel")).toHaveCount(0);
    await expect(row).toBeFocused();
    expect(await page.evaluate(() => window.scrollY)).toBe(before);
    await expect(page).toHaveURL("/requests?days=30&show=fallback&project=support-chat");
  });

  test("another row changes the panel, and Back leads to the list", async ({ page }) => {
    await page.goto("/requests");
    await page.locator(".cell-story a").nth(0).click();
    const first = await page.getByRole("article").getByRole("heading", { level: 1 }).innerText();
    await page.locator(".cell-story a").nth(2).click();
    await expect(page.getByRole("article").getByRole("heading", { level: 1 })).not.toHaveText(first);
    await expect(page.locator("tbody tr").nth(2)).toHaveClass(/request-open/);
    await page.goBack();
    await expect(page.locator(".panel")).toHaveCount(0);
    await expect(page.getByRole("heading", { level: 1, name: "Requests" })).toBeVisible();
  });

  test("filters can be changed while a request is open", async ({ page }) => {
    await page.goto(`/requests?request=${sample.examples.cached}`);
    await expect(page.getByRole("article")).toBeVisible();
    await page.getByRole("link", { name: /^Cached/ }).click();
    await expect(page.getByRole("article")).toBeVisible();
    for (const story of await page.locator(".cell-story a").allTextContents()) expect(story).toMatch(/cache|identical/);
    await page.getByRole("link", { name: "Close" }).click();
    await expect(page).toHaveURL("/requests?show=cached");
  });

  test("a long request scrolls inside the panel, up to its end", async ({ page }) => {
    const longest = sample.requests.reduce((a, b) => ((b.text?.reply?.length ?? 0) + b.attempts.length * 200 > (a.text?.reply?.length ?? 0) + a.attempts.length * 200 ? b : a));
    await page.goto(`/requests?days=30&request=${longest.id}`);
    await page.locator(".panel").hover();
    await page.mouse.wheel(0, 5_000);
    await expect(page.getByText(longest.request_id)).toBeInViewport();
    expect(await page.evaluate(() => window.scrollY)).toBe(0);
  });
});

test("on a tablet the request takes the list's place as well", async ({ page, isMobile }) => {
  test.skip(isMobile);
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.goto("/requests");
  await page.locator(".cell-story a").first().click();
  await expect(page.getByRole("article")).toBeFocused();
  await expect(page.locator("tbody")).toBeHidden();
  await page.keyboard.press("Escape");
  await expect(page.locator(".cell-story a").first()).toBeFocused();
});

test("on a phone the request takes the list's place, and closing goes back to the same row", async ({ page, isMobile }) => {
  test.skip(!isMobile);
  await page.goto("/requests?days=30");
  await expect(page.getByLabel("Period")).toHaveValue("30");
  const row = page.locator(".cell-story a").nth(12);
  await row.scrollIntoViewIfNeeded();
  await page.waitForTimeout(200);
  const before = await page.evaluate(() => window.scrollY);
  expect(before).toBeGreaterThan(300);
  await row.tap();
  await expect(page.getByRole("article")).toBeFocused();
  await expect(page.locator("tbody")).toBeHidden();
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  await page.getByRole("link", { name: "All requests" }).tap();
  await expect(row).toBeFocused();
  expect(Math.abs((await page.evaluate(() => window.scrollY)) - before)).toBeLessThanOrEqual(2);
});

for (const colorScheme of ["light", "dark"] as const) {
  test(`an open request has no accessibility problems in ${colorScheme} mode`, async ({ page }) => {
    await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
    for (const width of [390, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(`/requests?request=${sample.examples.fallback}`);
      await expect(page.getByRole("article")).toBeFocused();
      const { violations } = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"])
        .analyze();
      expect(violations.map(({ id, nodes }) => [id, nodes.map((node) => node.html.slice(0, 150))])).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    }
  });
}
