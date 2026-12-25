import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

// In these tests nothing listens where the gateway should be. See playwright.config.ts.

test("the live pages say that the gateway does not answer, and lead to the sample", async ({ page }) => {
  await page.goto("/admin");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("The gateway does not answer");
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
  await page.goto("/admin/settings");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("The gateway does not answer");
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
