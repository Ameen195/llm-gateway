import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { JUDGE } from "../src/lib/judge";
import type { Overview } from "../src/lib/overview";
import { clashesIn, crossedLabelsIn, problemsOf } from "./help";

const { periods } = JSON.parse(readFileSync("src/sample/overview.json", "utf8")) as { periods: Overview[] };

test.describe("Overview", () => {
  test("says what the gateway does in two sentences", async ({ page }) => {
    await page.goto("/");
    const text = await page.locator(".intro-sentence").innerText();
    expect(text.match(/\./g)).toHaveLength(2);
    expect(text).toContain("sits between an app and its AI models");
    expect(text).toContain("what every request costs");
    expect(text).toContain("tests prompts before they go live");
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

  test("the examples need little room on a phone", async ({ page, isMobile }) => {
    test.skip(!isMobile);
    await page.goto("/");
    const title = await page.getByRole("heading", { level: 1 }).boundingBox();
    expect(title!.y).toBeLessThan(page.viewportSize()!.height);
  });

  for (const { days, requests } of periods) {
    test(`the map of ${days} days can be read, and agrees with the requests`, async ({ page }) => {
      await page.goto(`/?days=${days}`);
      await expect(page.getByText(`${requests} requests`, { exact: true }).first()).toBeVisible();
      const map = page.locator(".network:visible");
      expect(await clashesIn(map)).toEqual([]);
      expect(await crossedLabelsIn(map)).toEqual([]);

      // Every number that is a link opens exactly that many requests.
      const links = await map.locator("a").evaluateAll((all) =>
        all.map((link) => [link.getAttribute("href")!, link.closest("g")!.textContent!]),
      );
      expect(links.length).toBeGreaterThan(3);
      const totals = new Map<string, number>();
      for (const [href, text] of links) {
        if (!href!.includes("fallback")) totals.set(href!, (totals.get(href!) ?? 0) + Number(text!.match(/\d+/)![0]));
      }
      for (const [href, total] of totals) {
        await page.goto(href);
        await expect(page.locator(".kind[aria-current] .kind-count")).toHaveText(String(total));
      }
    });
  }

  test("says that the times include cached answers", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByText("This counts every request, including those answered from the cache")).toBeVisible();
  });

  test("each hour can be chosen with the keyboard", async ({ page }) => {
    await page.goto("/");
    const slider = page.getByRole("slider", { name: "Hour" });
    await expect(slider).toBeEnabled();
    await slider.focus();
    await page.keyboard.press("Home");
    await expect(page.locator(".activity-readout")).toContainText("23 to 24 hours ago:");
    await page.keyboard.press("End");
    await page.keyboard.press("ArrowLeft");
    await expect(page.locator(".activity-readout")).toContainText("1 to 2 hours ago:");
    await expect(slider).toHaveAttribute("aria-valuetext", /^1 to 2 hours ago: \d+ request/);
  });

  test("the chart is also there as a table", async ({ page }) => {
    await page.goto("/?days=7");
    await page.getByText("Show as a table").click();
    await expect(page.locator(".as-table tbody tr")).toHaveCount(7);
  });
});

test.describe("Evaluations", () => {
  test("shows the bad prompt being caught, with the broken cases first", async ({ page }) => {
    await page.goto("/evaluations");
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
      "A changed prompt broke 3 of 30 test messages, so it was blocked",
    );
    const broken = page.locator(".broken > li");
    await expect(broken).toHaveCount(3);
    await expect(broken.first()).toContainText("My parcel has not arrived.");
    for (const one of await broken.all()) {
      await expect(one.locator("dd").nth(0)).toHaveText("delivery, which is right");
      await expect(one.locator("dd").nth(1)).toHaveText("other, which is wrong");
    }
    await expect(page.locator(".diff-removed")).toHaveText(["- delivery: parcel, shipping, courier, deliveredremoved"]);
    await expect(page.locator(".diff-added")).toHaveCount(0);
    expect(await clashesIn(page.locator(".two-lines"))).toEqual([]);
  });

  test("links to the real pull request", async ({ page }) => {
    await page.goto("/evaluations");
    await expect(page.getByRole("link", { name: "See the real pull request" })).toHaveAttribute(
      "href",
      "https://github.com/Ameen195/llm-gateway/pull/1",
    );
  });

  test("says what CI really checks, and what the judge really got", async ({ page }) => {
    const workflow = readFileSync("../.github/workflows/prompts.yml", "utf8");
    expect(workflow).toContain("--fail-below 0.85 --max-worse 0");
    const results = readFileSync("../backend/evals/judge/RESULTS.md", "utf8");
    expect(results).toContain(`${JUDGE.agreed} of ${JUDGE.answers} (82.5%)`);
    expect(results).toContain(`at least ${JUDGE.needed}`);
    expect(results).toContain(`${JUDGE.passedBad} of 20`);
    expect(results).toContain(`at most ${JUDGE.passedBadAllowed}`);
    await page.goto("/evaluations");
    await expect(page.getByText("Real result, not sample data")).toBeVisible();
    await expect(page.getByRole("heading", { name: /not reliably enough/ })).toBeVisible();
    expect(await clashesIn(page.locator(".judge-line"))).toEqual([]);
  });
});

test.describe("Settings", () => {
  test("can only be looked at", async ({ page }) => {
    await page.goto("/settings");
    await expect(page.getByText("View only:")).toBeVisible();
    await expect(page.locator("main").locator("input, select, textarea, button")).toHaveCount(0);
    await expect(page.getByRole("heading", { level: 2 })).toHaveText(["newsletter", "shop-search", "support-chat"]);
    await expect(page.getByText(/^Revoked \d+ days ago$/)).toBeVisible();
  });

  test("shows only the beginning of a key", async ({ page }) => {
    await page.goto("/settings");
    for (const key of await page.locator(".key-prefix").allTextContents()) expect(key).toMatch(/^gw_.{8}…$/);
    expect(await page.content()).not.toMatch(/gw_[A-Za-z0-9_-]{9,}/);
  });
});

test.describe("Playground", () => {
  test("switches when a model fails, and sends nothing", async ({ page }) => {
    const problems = problemsOf(page);
    await page.goto("/playground");
    await page.waitForLoadState("networkidle");
    const asked: string[] = [];
    page.on("request", (request) => asked.push(request.url()));
    await page.getByLabel("Your message").fill("One two three");
    await page.getByRole("button", { name: "Send to both" }).click();

    const first = page.getByRole("region", { name: "First route" });
    const second = page.getByRole("region", { name: "Second route" });
    await expect(first.getByRole("heading", { level: 2 })).toHaveText("“Always down” failed, so “Repeats you” answered");
    await expect(first.locator(".step")).toHaveCount(4);
    await expect(first.locator(".step").nth(2)).toContainText("Asked after a pause of");
    // The backup has a line of its own.
    const colours = await first.locator(".route .line").evaluateAll((all) => all.map((line) => getComputedStyle(line).stroke));
    expect(colours[0]).toBe(colours[1]);
    expect(colours[2]).not.toBe(colours[1]);
    await expect(second.getByTestId("answer-1")).toHaveText("One two three");
    await expect(second.getByRole("heading", { level: 2 })).toHaveText("Answered on the first try");
    expect(asked).toEqual([]);
    expect(problems).toEqual([]);
  });

  test("never switches in the middle of an answer", async ({ page }) => {
    await page.goto("/playground");
    await page.getByLabel("First model").selectOption("Breaks off");
    await page.getByRole("button", { name: "Send to both" }).click();
    const first = page.getByRole("region", { name: "First route" });
    await expect(first.getByRole("heading", { level: 2 })).toHaveText("It broke off, and it was too late to switch");
    await expect(first.getByTestId("answer-0")).toHaveText("My");
    await expect(first.locator(".step")).toHaveCount(2);
  });

  test("tries twice, then gives up without a backup", async ({ page }) => {
    await page.goto("/playground");
    await page.getByLabel("First model").selectOption("Always too busy");
    await page.getByLabel("If it fails, ask").first().uncheck();
    await page.getByRole("button", { name: "Send to both" }).click();
    const first = page.getByRole("region", { name: "First route" });
    await expect(first.getByRole("heading", { level: 2 })).toHaveText("No answer: every try failed");
    await expect(first.locator(".step")).toHaveCount(3);
    await expect(first.locator(".step").nth(2)).toContainText("pause of 1.00 s");
  });

  test("sorts a message by the rules, which can be changed", async ({ page }) => {
    await page.goto("/playground");
    await page.getByLabel("Second model").selectOption("Sorts messages");
    await page.getByRole("button", { name: "Send to both" }).click();
    await expect(page.getByTestId("answer-1")).toHaveText("delivery");
    // The same change that CI refused.
    const rules = page.getByLabel("Sorting rules");
    await rules.fill((await rules.inputValue()).replace(/^- delivery.*\n/m, ""));
    await page.getByRole("button", { name: "Send to both" }).click();
    await expect(page.getByTestId("answer-1")).toHaveText("other");
  });

  test("starting again forgets the old run", async ({ page }) => {
    await page.goto("/playground");
    await page.getByLabel("Your message").fill("old ".repeat(20));
    await page.getByRole("button", { name: "Send to both" }).click();
    await expect(page.getByTestId("answer-1")).toContainText("old");
    await page.getByLabel("Your message").fill("new");
    await page.getByRole("button", { name: "Start again" }).click();
    await expect(page.getByTestId("answer-1")).toHaveText("new");
    await page.waitForTimeout(700);
    await expect(page.getByTestId("answer-1")).toHaveText("new");
  });
});
