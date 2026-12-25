import { expect, type Page, test } from "@playwright/test";
import { problemsOf } from "./help";

// Neither quotes nor backslashes, so that it fits into any script unchanged.
const CODE = "<script>document.title=1</script><img src=x onerror=alert(1)><b>bold</b>";
const ANSWER = "Please check with your neighbours first.";
const MODEL = "gemini/gemini-3.5-flash-light";

/** The sample is harmless, so put the code into it on its way to the browser. */
async function withUnsafeText(page: Page) {
  const alerts: string[] = [];
  page.on("dialog", (dialog) => {
    alerts.push(dialog.message());
    void dialog.dismiss();
  });
  let changed = 0;
  await page.route(/\/requests(\?.*)?$|\.js$/, async (route) => {
    const response = await route.fetch();
    const text = await response.text();
    const isPage = route.request().resourceType() === "document";
    const code = isPage ? CODE.replaceAll("<", "&lt;").replaceAll(">", "&gt;") : CODE;
    changed += text.split(ANSWER).length + text.split(MODEL).length - 2;
    await route.fulfill({ response, body: text.replaceAll(ANSWER, code).replaceAll(MODEL, `gemini/${code}`) });
  });
  return { alerts, changes: () => changed };
}

test("in an answer it is shown and never run", async ({ page }) => {
  const problems = problemsOf(page);
  const { alerts, changes } = await withUnsafeText(page);
  await page.goto("/requests");
  await page.getByRole("link", { name: "Gemini failed, so Groq answered" }).first().click();
  const reply = page.getByTestId("reply");
  await expect(reply).toContainText(CODE);
  expect(await reply.evaluate((element) => element.childElementCount)).toBe(0);
  expect(changes()).toBeGreaterThan(1);
  expect(await page.title()).toBe("Requests, LLM Gateway");
  expect(alerts).toEqual([]);
  expect(problems).toEqual([]);
});

test("in a model's name it is shown and never run", async ({ page }) => {
  const problems = problemsOf(page);
  const { alerts } = await withUnsafeText(page);
  await page.goto("/requests");
  await page.getByRole("link", { name: "There is no model with this name" }).first().click();
  await expect(page.getByRole("article").getByText(`gemini/${CODE}`).first()).toBeVisible();
  expect(await page.locator("main img, main script, main b").count()).toBe(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(alerts).toEqual([]);
  expect(problems).toEqual([]);
});

test("in the playground it is shown and never run", async ({ page }) => {
  const problems = problemsOf(page);
  await page.goto("/playground");
  await page.getByLabel("Your message").fill(CODE);
  await page.getByRole("button", { name: "Send to both" }).click();
  await expect(page.getByTestId("answer-0")).toHaveText(CODE);
  expect(await page.getByTestId("answer-0").evaluate((element) => element.childElementCount)).toBe(0);
  expect(problems).toEqual([]);
});

test("it would still not run if a page made a mistake", async ({ page }) => {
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

test("no other site can put a page in a frame", async ({ page, baseURL }) => {
  const response = await page.goto("/");
  expect(response!.headers()["content-security-policy"]).toContain("frame-ancestors 'none'");
  expect(response!.headers()["x-frame-options"]).toBe("DENY");
  const policy = await page.locator('meta[http-equiv="Content-Security-Policy"]').getAttribute("content");
  expect(policy).toContain("default-src 'none'");
  expect(policy).not.toContain("unsafe");

  await page.route("http://other.test/", (route) =>
    route.fulfill({ contentType: "text/html", body: `<iframe src="${baseURL}/"></iframe>` }),
  );
  await page.goto("http://other.test/");
  await page.waitForTimeout(500);
  await expect(page.frameLocator("iframe").getByText("Sample data")).toHaveCount(0);
});
