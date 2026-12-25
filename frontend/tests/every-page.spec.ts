import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { PAGES, problemsOf } from "./help";

for (const [name, address] of Object.entries(PAGES)) {
  test.describe(name, () => {
    test("opens without a backend, and asks no other site for anything", async ({ page, baseURL }) => {
      const problems = problemsOf(page);
      const asked: string[] = [];
      page.on("request", (request) => asked.push(request.url()));
      await page.goto(address);
      await page.waitForLoadState("networkidle");
      await expect(page.getByText("Sample data, not live.")).toBeVisible();
      await expect(page.getByText("simulated and say nothing about Gemini or Groq")).toBeVisible();
      expect(asked.filter((url) => !url.startsWith(baseURL!))).toEqual([]);
      expect(asked.filter((url) => new URL(url).pathname.startsWith("/api"))).toEqual([]);
      expect(await page.evaluate(() => document.fonts.check("16px overpass"))).toBe(true);
      expect(problems).toEqual([]);
    });

    test("can be read before any script has run", async ({ browser }) => {
      const context = await browser.newContext({ javaScriptEnabled: false });
      const page = await context.newPage();
      await page.goto(address);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await context.close();
    });

    test("shows the menu, the code and the theme without scrolling sideways", async ({ page }) => {
      await page.goto(address);
      const menu = page.getByRole("navigation", { name: "Pages" });
      for (const other of Object.keys(PAGES)) {
        await expect(menu.getByRole("link", { name: other })).toBeInViewport({ ratio: 1 });
      }
      await expect(menu.getByRole("link", { name })).toHaveAttribute("aria-current", "page");
      const code = page.getByRole("link", { name: "View code" });
      await expect(code).toBeInViewport({ ratio: 1 });
      await expect(code).toHaveAttribute("href", "https://github.com/Ameen195/llm-gateway");
    });

    for (const colorScheme of ["light", "dark"] as const) {
      test(`has no accessibility problems in ${colorScheme} mode`, async ({ page }) => {
        await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
        await page.goto(address);
        for (const details of await page.locator("summary").all()) await details.click();
        const { violations } = await new AxeBuilder({ page })
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"])
          .analyze();
        expect(violations.map(({ id, nodes }) => [id, nodes.map((node) => node.html.slice(0, 150))])).toEqual([]);
      });
    }

    test("is never wider than the screen", async ({ page }) => {
      for (const width of [320, 390, 768, 1024, 1440]) {
        await page.setViewportSize({ width, height: 800 });
        await page.goto(address);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        expect(await page.evaluate(() => document.documentElement.scrollWidth), `at ${width}`).toBe(width);
      }
    });
  });
}

test("the theme button names what it switches to, and is remembered", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  const colour = () => page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor);
  const light = await colour();
  await page.getByRole("button", { name: "Dark mode" }).click();
  await expect(page.getByRole("button", { name: "Light mode" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Dark mode" })).toHaveCount(0);
  const dark = await colour();
  expect(dark).not.toBe(light);

  await page.goto("/settings");
  expect(await colour()).toBe(dark);
  await page.getByRole("button", { name: "Light mode" }).click();
  expect(await colour()).toBe(light);

  await page.evaluate(() => localStorage.clear());
  await page.emulateMedia({ colorScheme: "dark" });
  await page.reload();
  await expect(page.getByRole("button", { name: "Light mode" })).toBeVisible();
});

test("a wrong address says so", async ({ page }) => {
  const response = await page.goto("/nothing-here");
  expect(response!.status()).toBe(404);
  await expect(page.getByRole("heading", { name: "This page does not exist" })).toBeVisible();
});
