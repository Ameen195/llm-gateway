import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import type { RequestDetail } from "../src/lib/requests";

const sample = JSON.parse(readFileSync("src/sample/requests.json", "utf8")) as {
  captured_at: string;
  examples: Record<"fallback" | "retry" | "cached", string>;
  requests: RequestDetail[];
};
const unsafe = sample.requests.find((request) => request.text?.reply.includes("<script>"))!;
const unsafeModel = sample.requests.find((request) => request.requested_model.includes("<img"))!;

/** Everything that went wrong in the browser, blocked scripts and styles included. */
function problemsOf(page: Page): string[] {
  const problems: string[] = [];
  page.on("console", (message) => {
    if (["error", "warning"].includes(message.type())) problems.push(message.text());
  });
  page.on("pageerror", (error) => problems.push(String(error)));
  return problems;
}

test.describe("first visit", () => {
  test("says what it is and asks no other site for anything", async ({ page, baseURL }) => {
    const problems = problemsOf(page);
    const asked: string[] = [];
    page.on("request", (request) => asked.push(request.url()));
    await page.goto("/");
    await page.waitForLoadState("networkidle");

    await expect(page.getByText("This gateway sits between an app and its AI models")).toBeVisible();
    await expect(page.getByText("Sample data, not live.")).toBeVisible();
    await expect(page.getByText("simulated and say nothing about Gemini or Groq")).toBeVisible();
    expect(asked.filter((url) => !url.startsWith(baseURL!))).toEqual([]);
    expect(asked.filter((url) => new URL(url).pathname.startsWith("/api"))).toEqual([]);
    expect(await page.evaluate(() => document.fonts.check("16px overpass"))).toBe(true);
    expect(problems).toEqual([]);
  });

  test("is readable before any script has run", async ({ browser }) => {
    const context = await browser.newContext({ javaScriptEnabled: false });
    const page = await context.newPage();
    await page.goto("/");
    await expect(page.getByText("This gateway sits between an app and its AI models")).toBeVisible();
    await expect(page.getByRole("link", { name: "Gemini failed, so Groq answered" }).first()).toBeVisible();
    await context.close();
  });

  for (const [link, title] of [
    ["See a fallback", "Gemini failed, so Groq answered"],
    ["See a retry", "Gemini answered on the second try"],
    ["See a cached reply", "Answered from the cache"],
  ] as const) {
    test(`${link} opens a ready example`, async ({ page }) => {
      await page.goto("/");
      await page.getByRole("link", { name: link }).click();
      await expect(page.getByRole("heading", { level: 1 })).toHaveText(title);
    });
  }
});

test.describe("dates", () => {
  test("are moved to the visitor's time, even years later", async ({ page }) => {
    const now = new Date("2029-06-15T12:00:00Z");
    await page.clock.setFixedTime(now);
    await page.goto("/");
    await expect(page.getByRole("row").nth(1)).toContainText("4 min ago");
    const recent = sample.requests.filter(
      (request) => Date.parse(sample.captured_at) - Date.parse(request.started_at) <= 86_400_000,
    ).length;
    expect(recent).toBeGreaterThan(50);
    await expect(page.getByRole("link", { name: `All ${recent}` })).toBeVisible();

    await page.getByRole("link", { name: "See a fallback" }).click();
    const shown = await page.evaluate(
      (time) => new Date(time).toLocaleString("en-GB", { weekday: "long", day: "numeric", month: "long" }),
      now.getTime() - 4 * 60_000,
    );
    await expect(page.getByText(`4 min ago, on ${shown}`)).toBeVisible();
  });
});

test.describe("text that is not safe", () => {
  test("in an answer is shown and never run", async ({ page }) => {
    const problems = problemsOf(page);
    await page.goto(`/?request=${unsafe.id}`);
    // Exactly the characters that were saved, tags included.
    await expect(page.getByTestId("reply")).toHaveText(unsafe.text!.reply, { useInnerText: true });
    await expect(page.getByTestId("prompt")).toContainText("<b>website</b>");
    expect(await page.getByTestId("reply").evaluate((element) => element.childElementCount)).toBe(0);
    expect(await page.title()).toBe("LLM Gateway");
    expect(problems).toEqual([]);
  });

  test("in a model name is shown and never run", async ({ page }) => {
    let alerts = 0;
    page.on("dialog", (dialog) => {
      alerts += 1;
      void dialog.dismiss();
    });
    await page.goto(`/?request=${unsafeModel.id}`);
    await expect(page.getByText("gemini/<img src=x onerror=alert(1)>").first()).toBeVisible();
    expect(alerts).toBe(0);
    expect(await page.locator("img").count()).toBe(0);
  });

  test("would still not run if the page made a mistake", async ({ page }) => {
    await page.goto("/");
    await page.evaluate(() => {
      const script = document.createElement("script");
      script.textContent = 'document.title = "This ran"';
      document.body.append(script);
      const holder = document.createElement("div");
      holder.innerHTML = '<img src="x" onerror="document.title = \'This ran\'">';
      document.body.append(holder);
      const other = document.createElement("script");
      other.src = "https://example.com/x.js";
      document.body.append(other);
    });
    await page.waitForTimeout(300);
    expect(await page.title()).toBe("LLM Gateway");
  });

  test("cannot be framed by another site", async ({ page, baseURL }) => {
    const response = await page.goto("/");
    expect(response!.headers()["content-security-policy"]).toContain("frame-ancestors 'none'");
    expect(response!.headers()["x-frame-options"]).toBe("DENY");
    const policy = await page.locator('meta[http-equiv="Content-Security-Policy"]').getAttribute("content");
    expect(policy).toContain("default-src 'none'");
    expect(policy).not.toContain("unsafe");

    // Another address, so another site, that tries it.
    await page.route("http://other.test/", (route) =>
      route.fulfill({ contentType: "text/html", body: `<iframe src="${baseURL}/"></iframe>` }),
    );
    await page.goto("http://other.test/");
    await page.waitForTimeout(500);
    await expect(page.frameLocator("iframe").getByText("Sample data")).toHaveCount(0);
  });
});

test.describe("the list", () => {
  test("filters, and keeps the filter in the address", async ({ page }) => {
    await page.goto("/");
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
    await page.goto("/", { waitUntil: "commit" });
    const period = page.getByLabel("Period");
    await expect(period).toBeDisabled();
    await period.selectOption("30"); // Waits until it can be used, as a person has to.
    await expect(page.getByRole("link", { name: `All ${sample.requests.length}` })).toBeVisible();
  });

  test("says so when nothing matches, and offers a way out", async ({ page }) => {
    await page.goto("/?show=failed&project=no-such-project");
    await expect(page.getByText("No requests match.")).toBeVisible();
    await page.getByRole("link", { name: "Show all of the last 30 days" }).click();
    await expect(page.getByRole("link", { name: `All ${sample.requests.length}` })).toBeVisible();
  });

  test("shows 50 at a time", async ({ page }) => {
    await page.goto("/?days=30");
    const rows = page.locator("tbody tr");
    await expect(rows).toHaveCount(50);
    await page.getByRole("button", { name: "Show 50 older requests" }).click();
    await expect(rows).toHaveCount(100);
  });

  test("works with only a keyboard", async ({ page }) => {
    await page.goto("/");
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "Skip to the content" })).toBeFocused();
    await page.keyboard.press("Enter");
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "See a fallback" })).toBeFocused();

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
    await page.goto(`/?request=${sample.examples.fallback}`);
    const steps = page.locator(".step");
    await expect(steps).toHaveCount(4);
    await expect(steps.nth(1)).toContainText("Gemini was unavailable");
    await expect(steps.nth(2)).toContainText("asked after a pause of");
    await expect(steps.nth(3)).toContainText("Groq answered");
    await expect(steps.nth(3)).toContainText("cost $0.0000");
  });

  test("explains why there is no text", async ({ page }) => {
    const old = sample.requests.find((request) => request.saves_text && !request.text)!;
    await page.goto(`/?request=${old.id}`);
    await expect(page.getByText("saved text is deleted after 7 days")).toBeVisible();
    const never = sample.requests.find((request) => !request.saves_text)!;
    await page.goto(`/?request=${never.id}`);
    await expect(page.getByText("were not saved. That is the default")).toBeVisible();
  });

  test("says so if it does not exist", async ({ page }) => {
    await page.goto("/?request=nonsense");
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
      await page.goto(`/?request=${id}`);
      await expect(page.locator(".route-map")).toBeVisible();
      const clashes = await page.locator(".route-map").evaluate((map) => {
        const labels = [...map.querySelectorAll("text")].map((text) => ({
          text: text.textContent,
          box: text.getBoundingClientRect(),
        }));
        const edge = map.getBoundingClientRect();
        return labels.flatMap(({ text, box }, index) => [
          ...(box.left < edge.left - 1 || box.right > edge.right + 1 ? [`${text} is cut off`] : []),
          ...labels
            .slice(index + 1)
            .filter(
              (other) =>
                box.left < other.box.right &&
                other.box.left < box.right &&
                box.top + 3 < other.box.bottom &&
                other.box.top + 3 < box.bottom,
            )
            .map((other) => `${text} / ${other.text}`),
        ]);
      });
      expect(clashes, id).toEqual([]);
    }
  });
});

test.describe("for everyone", () => {
  const pages = { list: "/?days=30", fallback: `/?request=${sample.examples.fallback}` };
  for (const colorScheme of ["light", "dark"] as const) {
    for (const [name, address] of Object.entries(pages)) {
      test(`${name} in ${colorScheme} mode has no accessibility problems`, async ({ page }) => {
        await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
        await page.goto(address);
        const { violations } = await new AxeBuilder({ page })
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"])
          .analyze();
        expect(violations.map(({ id, nodes }) => [id, nodes.map((node) => node.html.slice(0, 150))])).toEqual([]);
      });
    }
  }

  test("nothing is wider than the screen", async ({ page }) => {
    for (const width of [320, 390, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 800 });
      for (const address of [...Object.values(pages), `/?request=${unsafe.id}`, `/?request=${unsafeModel.id}`]) {
        await page.goto(address);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        expect(await page.evaluate(() => document.documentElement.scrollWidth), `${address} at ${width}`).toBe(width);
      }
    }
  });

  test("dark mode can be chosen, and is remembered", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/");
    const colour = () => page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor);
    const light = await colour();
    await page.getByRole("button", { name: "Dark mode" }).click();
    const dark = await colour();
    expect(dark).not.toBe(light);
    await page.reload();
    expect(await colour()).toBe(dark);
    await expect(page.getByRole("button", { name: "Dark mode" })).toHaveAttribute("aria-pressed", "true");
  });
});
