import { expect, type Page, test } from "@playwright/test";
import { problemsOf } from "../help";
import { admin, call, PASSWORD } from "./gateway";

async function open(page: Page) {
  await page.goto("/admin/playground");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.getByLabel("Your message")).toBeVisible();
}

const receivers = (page: Page) => page.getByRole("group", { name: "Who receives it" });

test("compares two answers, and leads to both requests", async ({ page }) => {
  const problems = problemsOf(page);
  await open(page);
  await page.getByLabel("First model").selectOption("mock/echo");
  await page.getByLabel("Second model").selectOption("mock/rate-limit");
  // An answer can contain anything. It is shown as it is, and does nothing.
  const unsafe = "<script>document.title=1</script><img src=x onerror=alert(1)>";
  await page.getByLabel("Your message").fill(unsafe);
  await page.getByRole("button", { name: "Send to both" }).click();

  const [first, second] = ["First answer", "Second answer"].map((name) => page.getByRole("region", { name }));
  await expect(first!.getByRole("heading", { level: 2 })).toHaveText("echo answered");
  await expect(first!.getByTestId("answer")).toHaveText(unsafe);
  expect(await page.locator("main img, main script").count()).toBe(0);
  await expect(second!.getByRole("heading", { level: 2 })).toHaveText("rate-limit did not answer");
  await expect(second!.getByText("mock is rate limiting requests.")).toBeVisible();
  await expect(second!.locator(".step")).toHaveCount(3); // The question and two tries.
  expect(await page.title()).toBe("Playground, live, LLM Gateway");
  expect(problems.filter((text) => !text.includes("401"))).toEqual([]);

  await first!.getByRole("link", { name: "Open it in Requests" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Mock answered" })).toBeVisible();
  await expect(page.getByText("none, sent by the admin")).toBeVisible();
  // The text itself is not kept.
  await expect(page.getByText("The question and answer were not saved.")).toBeVisible();
});

test("says who receives the text before it is sent", async ({ page }) => {
  // This gateway has no provider keys, so pretend that it has. Nothing reaches the real gateway.
  const sent: unknown[] = [];
  await page.route("**/api/admin/playground", async (route) => {
    if (route.request().method() === "POST") {
      sent.push(route.request().postDataJSON());
      return route.fulfill({
        status: 429,
        json: { error: { code: "budget_exceeded", message: "The budget is used up." } },
      });
    }
    const response = await route.fetch();
    if (!response.ok()) return route.fulfill({ response });
    const state = await response.json();
    const real = [
      { model: "gemini/some-model", sent_to: "Google" },
      { model: "gemini/other-model", sent_to: "Google" },
      { model: "groq/openai/some-model", sent_to: "Groq" },
    ];
    return route.fulfill({ response, json: { ...state, models: [...real, ...state.models] } });
  });
  await open(page);
  const [first, second] = [page.getByLabel("First model"), page.getByLabel("Second model")];
  // One of each to begin with, and nothing is sent by choosing.
  await expect(first).toHaveValue("gemini/some-model");
  await expect(second).toHaveValue("groq/openai/some-model");
  await expect(first).toHaveAccessibleDescription("Goes to Google");
  await expect(second).toHaveAccessibleDescription("Goes to Groq");
  await expect(receivers(page)).toContainText("Your message goes to Google and Groq, and to no other provider.");
  await expect(receivers(page)).toContainText("Google may use it to improve its products, and people may read it");
  await expect(receivers(page)).toContainText("Your gateway logs the time and cost, but not the text.");
  await expect(page.getByText(/of \$0\.50 spent this month\. An answer stops after 1,000 tokens/)).toBeVisible();

  await second.selectOption("gemini/other-model");
  await expect(page.getByRole("button", { name: "Send to Google", exact: true })).toBeVisible();
  await expect(receivers(page)).not.toContainText("Groq");
  await second.selectOption("mock/echo");
  await expect(second).toHaveAccessibleDescription("Stays in your gateway");
  await first.selectOption("mock/slow");
  await expect(receivers(page)).toContainText("Your message goes to no provider.");
  await second.selectOption("groq/openai/some-model");
  await expect(receivers(page)).toContainText("Your message goes to Groq, and to no other provider.");

  // Without a message nothing is sent.
  await page.getByRole("button", { name: "Send to Groq" }).click();
  await expect(page.getByLabel("Your message")).toBeFocused();
  expect(sent).toEqual([]);

  // Then each side sends exactly what was chosen, once, and says why it was refused.
  await page.getByLabel("Your message").fill("Hello");
  await page.getByRole("button", { name: "Send to Groq" }).click();
  await expect(page.getByRole("heading", { name: "some-model was not asked" })).toBeVisible();
  await expect(page.getByText("The budget is used up.")).toHaveCount(2);
  expect(sent).toEqual([
    { model: "mock/slow", message: "Hello" },
    { model: "groq/openai/some-model", message: "Hello" },
  ]);
  // What is spent loads again after that. Let it finish.
  await page.unrouteAll({ behavior: "wait" });
});

test("cannot be sent twice by accident", async ({ page }) => {
  await open(page);
  for (const side of ["First model", "Second model"]) await page.getByLabel(side).selectOption("mock/slow");
  let sent = 0;
  page.on("request", (request) => (sent += request.method() === "POST" && request.url().endsWith("/playground") ? 1 : 0));
  await page.getByLabel("Your message").fill("Hello");
  await page.getByRole("button", { name: "Send to both" }).click();
  const waiting = page.getByRole("button", { name: "Waiting for the answers" });
  await waiting.click({ force: true });
  await page.keyboard.press("Enter");
  await expect(page.getByRole("link", { name: "Open it in Requests" })).toHaveCount(2);
  expect(sent).toBe(2);
});

test("the server refuses it without a login, whatever the page does", async ({ page }) => {
  await page.goto("/admin/playground");
  await expect(page.getByLabel("Password")).toBeVisible();
  await expect(page.getByLabel("Your message")).toHaveCount(0);
  // From the page itself, so that everything except the session is right.
  const status = await page.evaluate(async () => {
    const response = await fetch("/api/admin/playground", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: "gemini/gemini-3.5-flash-lite", message: "Hello" }),
    });
    return response.status;
  });
  expect(status).toBe(401);
  const direct = await call("/admin/playground", { method: "POST", body: { model: "mock/echo", message: "Hello" } });
  expect([direct.status, direct.body.error.code]).toEqual([401, "login_required"]);
});

test("its project in Settings offers only what makes sense", async ({ page }) => {
  await admin("/playground", "POST", { model: "mock/echo", message: "Hello" });
  await page.goto("/admin/settings");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  const project = page.getByRole("region", { name: "admin-playground", exact: true });
  await expect(project.getByText("No app can use it.")).toBeVisible();
  await expect(project.getByText(/of \$0\.50 spent this month/)).toBeVisible();
  await expect(project.getByText("None. Only the admin login opens it.")).toBeVisible();
  await expect(project.getByRole("button")).toHaveCount(2); // Its budget, and saving text.
  await project.getByRole("button", { name: "Change the budget of admin-playground" }).click();
  await expect(project.getByLabel("No limit")).toHaveCount(0);
});

test("works with the keyboard alone, from the login on", async ({ page }) => {
  await page.goto("/admin/playground");
  await expect(page.getByLabel("Password")).toBeFocused();
  await page.keyboard.type(PASSWORD);
  await page.keyboard.press("Enter");
  const message = page.getByLabel("Your message");
  await expect(message).toBeVisible();
  const tabTo = async (what: ReturnType<Page["getByRole"]>) => {
    for (let presses = 0; presses < 30; presses++) {
      if (await what.evaluate((element) => element === document.activeElement)) return;
      await page.keyboard.press("Tab");
    }
    throw new Error("It cannot be reached");
  };
  await tabTo(message);
  await page.keyboard.type("Hello");
  await tabTo(page.getByLabel("Second model"));
  await page.keyboard.type("Mock: echo");
  await expect(page.getByLabel("Second model")).toHaveValue("mock/echo");
  const button = page.locator("form button");
  await tabTo(button);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("link", { name: "Open it in Requests" })).toHaveCount(2);
  await expect(button).toBeFocused(); // Not lost while it was waiting.
  await tabTo(page.getByRole("link", { name: "Open it in Requests" }).first());
});
