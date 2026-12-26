import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import type { Overview } from "../src/lib/overview";
import { clashesIn, crossedLabelsIn, crossingsIn, problemsOf } from "./help";

const { periods } = JSON.parse(readFileSync("src/sample/overview.json", "utf8")) as { periods: Overview[] };
const day = periods[0]!;

type Route = Overview["routes"][number];
const went = (asked: string | null, ended_at: string | null, kind: Route["kind"], requests: number): Route => ({ asked, ended_at, kind, requests });

/** What the gateway would say about these requests. */
function overviewOf(routes: Route[]): Overview {
  const lines = new Map<string, Overview["lines"][number]>();
  for (const { ended_at, kind, requests } of routes) {
    const cached = kind === "cached";
    const provider = cached ? null : ended_at;
    const line = lines.get(`${cached} ${provider}`) ?? { cached, provider, requests: 0, cost_usd: "0.001000", p50_ms: 900, p95_ms: 2100 };
    lines.set(`${cached} ${provider}`, { ...line, requests: line.requests + requests });
  }
  return { ...day, requests: routes.reduce((sum, { requests }) => sum + requests, 0), routes, lines: [...lines.values()] };
}

/** The live page, with a gateway that says this. */
async function open(page: Page, overview: Overview) {
  await page.route("**/api/admin/overview*", (route) => route.fulfill({ json: overview }));
  await page.goto("/admin");
  await expect(page.locator(".network:visible")).toBeVisible();
}

// --- The first screen ----------------------------------------------------------------------------

for (const width of [1440, 1920]) {
  for (const [name, address] of [["demo", "/"], ["live page", "/admin"]] as const) {
    test(`the key numbers and the whole map are on the first screen of the ${name} at ${width}x900`, async ({ page, isMobile }) => {
      test.skip(isMobile);
      await page.setViewportSize({ width, height: 900 });
      await page.route("**/api/admin/overview*", (route) => route.fulfill({ json: day }));
      await page.goto(address);
      for (const part of [".figures", ".network:visible", ".lines"]) {
        await expect(page.locator(part)).toBeInViewport({ ratio: 1 });
      }
      expect(await page.evaluate(() => window.scrollY)).toBe(0);
    });
  }
}

test("only the introduction has large words", async ({ page }) => {
  await page.goto("/");
  const size = (selector: string) => page.locator(selector).first().evaluate((one) => Number.parseFloat(getComputedStyle(one).fontSize));
  expect(await size("h1")).toBeLessThanOrEqual(30);
  expect(await size(".statement")).toBe(18);
  expect(await size("h2")).toBe(20);
});

// --- The key numbers -----------------------------------------------------------------------------

test("each key number is compared with the period before", async ({ page }) => {
  await page.goto("/");
  const figure = (name: string) => page.locator(".figures dl > div").filter({ has: page.getByText(name, { exact: true }) });
  await expect(figure("Requests")).toHaveText("Requests93up from 11");
  await expect(figure("Failed")).toHaveText("Failed4.3%up from 0%");
  await expect(figure("Cost")).toHaveText("Cost$0.013003up from $0.003095");
  await expect(figure("Saved by the cache")).toHaveText("Saved by the cache$0.006387up from $0");
  await expect(figure("95% took at most")).toHaveText("95% took at most2.29 sup from 1.93 s");
  await expect(page.getByText("Compared with the 24 hours before")).toBeVisible();

  // Before the oldest request there is nothing to compare with, and the page says so.
  const top = (await page.locator(".network-band").boundingBox())!.y;
  await page.getByLabel("Period").selectOption("30");
  await expect(page.getByText("No requests in the 30 days before")).toBeVisible();
  await expect(figure("Requests")).toHaveText("Requests360");
  expect(Math.abs((await page.locator(".network-band").boundingBox())!.y - top)).toBeLessThanOrEqual(1);
});

// --- The map -------------------------------------------------------------------------------------

const MIXES: Record<string, { routes: Route[]; crossings: number }> = {
  "one provider and nothing else": { routes: [went("mock", "mock", "direct", 4)], crossings: 0 },
  "one provider with everything that can go wrong": {
    routes: [went("mock", "mock", "direct", 40), went("mock", "mock", "failed", 9), went("mock", "mock", "cancelled", 3), went(null, null, "failed", 2), went("mock", "mock", "cached", 12)],
    crossings: 0,
  },
  "providers that only exchange requests with the far one": {
    // In the order of their names, Groq would be between these two.
    routes: [went("gemini", "gemini", "direct", 50), went("groq", "groq", "direct", 30), went("mock", "mock", "direct", 10), went("gemini", "mock", "fallback", 12), went("mock", "mock", "failed", 2)],
    crossings: 0,
  },
  "a chain of three": {
    routes: [went("gemini", "gemini", "direct", 50), went("gemini", "groq", "fallback", 12), went("groq", "groq", "direct", 30), went("groq", "mock", "fallback", 7), went("mock", "mock", "direct", 9), went("groq", "groq", "failed", 3), went("gemini", "gemini", "failed", 4)],
    crossings: 0,
  },
  // Two that take over from each other have to cross once. Nothing in the plane can avoid it.
  "two that take over from each other": {
    routes: [went("gemini", "gemini", "direct", 50), went("gemini", "groq", "fallback", 12), went("groq", "groq", "direct", 30), went("groq", "gemini", "fallback", 8), went("groq", "groq", "failed", 3)],
    crossings: 1,
  },
  "very many next to very few": {
    routes: [went("gemini", "gemini", "direct", 123_456), went("gemini", "groq", "fallback", 1), went("groq", "groq", "direct", 2), went("gemini", "gemini", "cached", 98_765), went("groq", "groq", "failed", 1)],
    crossings: 0,
  },
  "a provider that only ever takes over": {
    routes: [went("gemini", "gemini", "direct", 20), went("gemini", "groq", "fallback", 15), went("gemini", "gemini", "failed", 1)],
    crossings: 0,
  },
};

for (const [name, { routes, crossings }] of Object.entries(MIXES)) {
  test(`the map can be read with ${name}`, async ({ page, isMobile }) => {
    await open(page, overviewOf(routes));
    const map = page.locator(".network:visible");
    expect(await clashesIn(map)).toEqual([]);
    expect(await crossedLabelsIn(map)).toEqual([]);
    expect((await crossingsIn(map)).length).toBeLessThanOrEqual(crossings);
    // It is as high as what is on it: the last thing is close to its lower edge.
    const gap = await map.evaluate((svg) => {
      const lowest = Math.max(...[...svg.querySelectorAll("text, .pill, .strand")].map((one) => one.getBoundingClientRect().bottom));
      return svg.getBoundingClientRect().bottom - lowest;
    });
    expect(gap).toBeLessThan(isMobile ? 24 : 20);
    expect(gap).toBeGreaterThan(-2);
  });
}

test("the sample's lines do not cross", async ({ page }) => {
  for (const { days } of periods) {
    await page.goto(`/?days=${days}`);
    expect(await crossingsIn(page.locator(".network:visible"))).toEqual([]);
  }
});

test("pointing at a line shows it alone, with its requests, cost and time", async ({ page, isMobile }) => {
  test.skip(isMobile);
  await page.goto("/");
  const map = page.locator(".network:visible");
  const story = page.locator(".line-story");
  await expect(map.locator(".faded")).toHaveCount(0);
  const groq = map.getByRole("button", { name: /^Follow Groq: 23 requests, \$0\.001177$/ });
  const box = (await map.boundingBox())!;
  const spot = await groq.evaluate((path: SVGPathElement) => {
    const { x, y } = path.getPointAtLength(path.getTotalLength() * 0.75).matrixTransform(path.getScreenCTM()!);
    return { x, y };
  });
  await page.mouse.move(spot.x, spot.y);
  await expect(story).toHaveText("Groq: 23 requests for $0.001177. Half were done within 1.43 s, and 95% within 2.82 s.");
  await expect(page.locator(".line-chosen")).toContainText("Groq");
  expect(await map.locator("g:not(.faded) > .strand").evaluateAll((all) => [...new Set(all.map((one) => (one as SVGElement).dataset.line))])).toEqual(["groq"]);
  await page.mouse.move(box.x + 5, box.y - 30);
  await expect(map.locator(".faded")).toHaveCount(0);

  // The same from the table.
  await page.getByRole("row", { name: /^Cache/ }).hover();
  await expect(story).toHaveText(/^Cache: 32 requests, which cost nothing and saved \$0\.006387\. Half were done within 9 ms/);
});

test("a line can be followed with the keyboard, and stays until it is chosen again", async ({ page, isMobile }) => {
  test.skip(isMobile);
  await page.goto("/");
  await expect(page.getByLabel("Period")).toBeEnabled();
  await page.getByLabel("Period").focus();
  const map = page.locator(".network:visible");
  await page.keyboard.press("Tab");
  await expect(map.getByRole("button", { name: /^Follow Cache/ })).toBeFocused();
  await expect(page.locator(".line-chosen")).toContainText("Cache");
  await page.keyboard.press("Tab");
  const gemini = map.getByRole("button", { name: /^Follow Gemini/ });
  await expect(gemini).toBeFocused();
  await expect(page.locator(".line-story")).toContainText("5 more began here and went on to Groq.");
  await page.keyboard.press("Enter");
  await expect(gemini).toHaveAttribute("aria-pressed", "true");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Space");
  await expect(gemini).toHaveAttribute("aria-pressed", "false");
});

test("a line can be chosen with a finger", async ({ page, isMobile }) => {
  test.skip(!isMobile);
  await page.goto("/");
  const gemini = page.locator(".network:visible").getByRole("button", { name: /^Follow Gemini/ });
  const spot = await gemini.evaluate((path: SVGPathElement) => {
    path.scrollIntoView({ block: "center" });
    const { x, y } = path.getPointAtLength(path.getTotalLength() * 0.5).matrixTransform(path.getScreenCTM()!);
    return { x, y };
  });
  await page.touchscreen.tap(spot.x, spot.y);
  await expect(gemini).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".line-story")).toContainText("Gemini: 37 requests");
});

// --- Before there are numbers ----------------------------------------------------------------------

test("nothing jumps when the numbers arrive, also after waking up", async ({ page, isMobile }) => {
  let wake = () => {};
  const awake = new Promise<void>((resolve) => (wake = resolve));
  await page.route("**/api/admin/overview*", async (route) => {
    await awake;
    await route.fulfill({ json: day });
  });
  const problems = problemsOf(page);
  await page.goto("/admin");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Overview");
  await expect(page.getByRole("status")).toHaveText("Loading");
  await expect(page.getByRole("status")).toContainText("The gateway is waking up.", { timeout: 6_000 });
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  const places = async () =>
    Promise.all(["h1", ".field", ".figures", ".network-band", ".network:visible", ".lines"].map(async (part) => (await page.locator(part).first().boundingBox())!));
  const before = await places();
  wake();
  await expect(page.locator(".network:visible text").first()).toBeVisible();
  const after = await places();
  // On a phone the sentence about waking up is longer than the one that follows.
  if (!isMobile) {
    for (const [at, { x, y, width }] of before.entries()) {
      expect(Math.abs(after[at]!.x - x)).toBeLessThanOrEqual(2);
      expect(Math.abs(after[at]!.y - y)).toBeLessThanOrEqual(6);
      expect(Math.abs(after[at]!.width - width)).toBeLessThanOrEqual(2);
    }
  }
  expect(problems).toEqual([]);
});

test("a gateway without requests says what to do next", async ({ page }) => {
  await page.route("**/api/admin/overview*", (route) =>
    route.fulfill({ json: { ...day, requests: 0, routes: [], lines: [], projects: [], before: null, p50_ms: null, p95_ms: null, slowest_ms: null, cached_p50_ms: null } }),
  );
  await page.goto("/admin");
  await expect(page.getByText("No app sent a request in this time.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Look at the last 30 days" })).toHaveAttribute("href", "/admin?days=30");
  await expect(page.getByRole("link", { name: "Make a key for an app" })).toHaveAttribute("href", "/admin/settings");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

// --- Motion --------------------------------------------------------------------------------------

test("only the fallback draws itself, once, and not for people who want no motion", async ({ page }) => {
  const moving = () =>
    page.evaluate(() =>
      document.getAnimations().map((one) => ({
        where: (one.effect as KeyframeEffect).target!.closest("a")?.textContent ?? "elsewhere",
        times: one.effect!.getTiming().iterations,
      })),
    );
  await page.goto("/");
  const found = await moving();
  expect(found.length).toBeGreaterThan(0);
  for (const { where, times } of found) {
    expect(where).toContain("See a fallback");
    expect(times).toBe(1);
  }
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.reload();
  expect(await moving()).toEqual([]);
});
