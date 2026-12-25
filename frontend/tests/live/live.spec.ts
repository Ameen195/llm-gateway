import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { clashesIn, crossedLabelsIn, problemsOf } from "../help";
import { admin, API, BROKEN_RULES, evaluate, logged, newProject, PASSWORD } from "./gateway";

async function logIn(page: Page, address = "/admin") {
  await page.goto(address);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.getByRole("button", { name: "Log out" })).toBeVisible();
  await expect(page.getByText(/^Live\. Loaded at/)).toBeVisible();
}

/** Every question to the gateway from now on. */
function questionsOf(page: Page): string[] {
  const asked: string[] = [];
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (pathname.startsWith("/api/")) asked.push(`${request.method()} ${pathname}`);
  });
  return asked;
}

const sectionOf = (page: Page, name: string) => page.getByRole("region", { name, exact: true });

// --- Login ---------------------------------------------------------------------------------------

test.describe("the login", () => {
  test("refuses a wrong password, and says so", async ({ page }) => {
    await page.goto("/admin/settings");
    const field = page.getByLabel("Password");
    await expect(field).toBeFocused();
    await expect(field).toHaveAttribute("type", "password");
    await field.fill("not the password");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("alert").filter({ hasText: "That is not the password." })).toBeVisible();
    await expect(field).toHaveValue("");
    await expect(field).toBeFocused();
    await field.fill(PASSWORD);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  });

  test("survives a reload, and keeps the session away from JavaScript", async ({ page, context }) => {
    const problems = problemsOf(page);
    await logIn(page);
    await page.reload();
    await expect(page.getByRole("button", { name: "Log out" })).toBeVisible();
    await expect(page.getByLabel("Password")).toHaveCount(0);
    const [cookie] = await context.cookies();
    expect(cookie).toMatchObject({ name: "__Host-admin", httpOnly: true, secure: true, sameSite: "Strict" });
    const visible = await page.evaluate(() => document.cookie + JSON.stringify({ ...localStorage, ...sessionStorage }));
    expect(visible).not.toContain(cookie!.value.slice(0, 20));
    expect(problems.filter((text) => !text.includes("401"))).toEqual([]);
  });

  test("logging out ends the session on the server, not only here", async ({ page, context }) => {
    await logIn(page);
    const [cookie] = await context.cookies();
    const ask = () => fetch(`${API}/admin/session`, { headers: { Cookie: `${cookie!.name}=${cookie!.value}` } });
    expect((await ask()).status).toBe(200);
    await page.getByRole("button", { name: "Log out" }).click();
    await expect(page.getByLabel("Password")).toBeVisible();
    expect((await ask()).status).toBe(401);
    expect(await context.cookies()).toEqual([]);
    await page.reload();
    await expect(page.getByLabel("Password")).toBeVisible();
  });

  test("comes back when the session has ended in the meantime", async ({ page, context }) => {
    await logIn(page, "/admin/settings");
    await context.clearCookies();
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(page.getByLabel("Password")).toBeVisible();
    await expect(page.getByText("test-")).toHaveCount(0);
  });
});

// --- Reading -------------------------------------------------------------------------------------

test("Overview adds up what the apps sent, and leads to it", async ({ page }) => {
  const { send, name } = await newProject([{ fallbacks: [{ model: "mock/error", then: ["mock/echo"] }] }]);
  for (const model of ["mock/echo", "mock/error"]) expect(await send(model)).toBe(200);
  await logged(name, 2);
  await logIn(page);
  const total = Number((await page.locator(".statement strong").first().innerText()).replace(/\D/g, ""));
  expect(total).toBeGreaterThanOrEqual(2);
  expect(await clashesIn(page.locator(".network:visible"))).toEqual([]);
  expect(await crossedLabelsIn(page.locator(".network:visible"))).toEqual([]);
  await expect(page.getByRole("heading", { level: 3, name })).toBeVisible();
  await page.getByRole("link", { name }).click();
  await expect(page).toHaveURL(`/admin/requests?days=1&project=${name}`);
  await expect(page.locator("tbody tr")).toHaveCount(2);
});

test("Overview says when a model was replaced by another one of the same provider", async ({ page }) => {
  // The mock is one provider, so every fallback here stays on its line and the map cannot show it.
  const { send, name } = await newProject([{ fallbacks: [{ model: "mock/error", then: ["mock/fake-price"] }] }]);
  for (const model of ["mock/echo", "mock/error"]) expect(await send(model)).toBe(200);
  await logged(name, 2);
  await logIn(page);
  const note = page.locator(".switched-inside");
  await expect(note).toHaveText(
    /^[\d,]+ switched to another model of Mock when the first one failed\. That is no change of line here/,
  );
  await note.getByRole("link", { name: /^[\d,]+ switched to another model$/ }).click();
  await expect(page).toHaveURL("/admin/requests?days=1&show=fallback&from=mock&to=mock");
  await expect(page.getByText("Only requests that began and ended with Mock.")).toBeVisible();

  // Only this test's own requests, because others are running at the same time.
  await page.getByLabel("Project").selectOption(name);
  await expect(page.locator("tbody tr")).toHaveCount(1);
  await expect(page.locator(".cell-story a")).toHaveText(/^error (failed|was skipped), so fake-price answered$/);
  await expect(page.locator(".kind[aria-current] .kind-count")).toHaveText("1");
  await page.getByRole("link", { name: "Show the others too" }).click();
  await expect(page).toHaveURL(`/admin/requests?days=1&show=fallback&project=${name}`);
});

test("nothing reloads by itself, because that would keep the database awake", async ({ page }) => {
  await logIn(page);
  const asked = questionsOf(page);
  await page.waitForTimeout(3_500);
  await page.evaluate(() => {
    window.dispatchEvent(new Event("focus"));
    document.dispatchEvent(new Event("visibilitychange"));
    window.dispatchEvent(new Event("online"));
  });
  await page.waitForTimeout(500);
  expect(asked).toEqual([]);
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(page.getByRole("button", { name: "Refresh" })).toBeEnabled();
  expect(asked).toEqual(["GET /api/admin/overview"]);
});

test("Requests finds a fallback, and going back asks nothing again", async ({ page }) => {
  const { send, name } = await newProject([{ fallbacks: [{ model: "mock/error", then: ["mock/fake-price"] }] }, { saves_text: true }]);
  const unsafe = "<script>document.title=1</script><img src=x onerror=alert(1)>";
  for (const model of ["mock/echo", "mock/error", "mock/echo"]) await send(model, unsafe);
  await logged(name, 3);
  await logIn(page, `/admin/requests?project=${name}`);
  await expect(page.locator("tbody tr")).toHaveCount(3);
  await page.getByRole("link", { name: "Fallbacks 1" }).click();
  await expect(page.locator("tbody tr")).toHaveCount(1);
  const asked = questionsOf(page);
  await page.locator(".cell-story a").click();
  await expect(page.locator(".step").last()).toContainText("cost $0.");
  // Two failed tries, or none if other tests have made the gateway skip this model by now.
  expect(await page.locator(".step").count()).toBeGreaterThanOrEqual(3);
  // What an app wrote is shown as it is, and does nothing.
  await expect(page.getByTestId("prompt")).toHaveText(`user: ${unsafe}`);
  expect(await page.locator("main img, main script").count()).toBe(0);
  expect(await page.title()).toBe("Requests, live, LLM Gateway");
  expect(asked).toHaveLength(1);
  await page.getByRole("link", { name: "All requests" }).click();
  await expect(page.locator(".cell-story a")).toBeFocused();
  expect(asked).toHaveLength(1);
  // The same address opens it directly.
  await page.goBack();
  await page.reload();
  await expect(page.locator(".step").last()).toContainText("cost $0.");
});

test("Requests shows 20 first and then goes on, each one once", async ({ page }) => {
  const { send, name } = await newProject();
  await Promise.all(Array.from({ length: 27 }, (_, n) => send("mock/echo", `Number ${n}`)));
  await logged(name, 27);
  await logIn(page, `/admin/requests?project=${name}`);
  await expect(page.locator("tbody tr")).toHaveCount(20);
  await page.getByRole("button", { name: "Show 7 older requests" }).click();
  await expect(page.locator("tbody tr")).toHaveCount(27);
  await expect(page.getByRole("button", { name: /older/ })).toHaveCount(0);
  const ids = await page.locator(".cell-story a").evaluateAll((all) => all.map((link) => link.id));
  expect(new Set(ids).size).toBe(27);
});

test("Evaluations compares two runs that can be picked", async ({ page }) => {
  const { key, name } = await newProject([], true);
  const good = await evaluate(key, "mock/triage");
  const bad = await evaluate(key, "mock/triage", BROKEN_RULES);
  await logIn(page, `/admin/evaluations?new=${bad}`);
  const [now, old] = [page.getByLabel("New run"), page.getByLabel("Compared with")];
  await expect(now).toHaveValue(bad);
  await expect(old).toHaveValue(good);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("The new run broke 2 of 4 test messages");
  await expect(page.locator(".broken blockquote")).toHaveText(["Where is my parcel?", "The courier was rude."]);
  await expect(page.locator(".diff-removed")).toHaveCount(1);

  await now.selectOption(good);
  await expect(old).toHaveValue(bad);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "The new run fixed 2 of 4 test messages, and broke none",
  );
  await expect(page).toHaveURL(new RegExp(`new=${good}`));
  // Only runs of the same project and the same messages are offered.
  for (const text of await old.locator("option").allInnerTexts()) expect(text).toContain(name);
});

test("a run in progress updates by itself, and then it stops", async ({ page }) => {
  const { key } = await newProject([], true);
  const running = await evaluate(key, "mock/slow", "Answer.", 4, false);
  await logIn(page, "/admin/evaluations");
  const mine = async () => ((await admin("/evals/runs")) as { id: string; status: string }[]).find(({ id }) => id === running)!;
  await expect(page.getByText(/^Running: \d of 4$/).first()).toBeVisible();
  await expect.poll(async () => (await mine()).status, { timeout: 20_000 }).toBe("finished");
  await expect.poll(async () => page.getByText(/^Running:/).count(), { timeout: 20_000 }).toBe(0);
  const asked = questionsOf(page);
  await page.waitForTimeout(3_000);
  expect(asked).toEqual([]);
});

// --- Settings ------------------------------------------------------------------------------------

test.describe("Settings", () => {
  test("lowering a budget below what is spent has to be confirmed", async ({ page }) => {
    const { send, name } = await newProject([{ monthly_budget_usd: "5" }]);
    expect(await send("mock/fake-price", "Hello", { max_tokens: 10 })).toBe(200);
    await logged(name, 1);
    await logIn(page, "/admin/settings");
    const project = sectionOf(page, name);
    await expect(project.getByText(/of \$5\.00 spent this month/)).toBeVisible();

    const lower = async () => {
      await project.getByRole("button", { name: `Change the budget of ${name}` }).click();
      await project.getByLabel("Dollars a month").fill("$0.0001");
      await project.getByRole("button", { name: "Save" }).click();
    };
    await lower();
    const dialog = page.getByRole("dialog", { name: "Lower the budget?" });
    await expect(dialog).toContainText(`${name} has already spent $0.0`);
    await expect(dialog).toContainText("Requests that need a paid model are refused at once");
    // Cancel has the focus, so Enter breaks nothing.
    await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(dialog).toHaveCount(0);
    expect(await send("mock/fake-price", "Hello", { max_tokens: 10 })).toBe(200);

    await expect(project.getByRole("button", { name: "Save" })).toBeFocused();
    await project.getByRole("button", { name: "Save" }).click();
    await dialog.getByRole("button", { name: "Lower the budget" }).click();
    await expect(page.getByRole("status").filter({ hasText: `${name} may now spend $0.0001 a month.` })).toBeVisible();
    await expect(project.getByText(/\(100%\)/)).toBeVisible();
    expect(await send("mock/fake-price", "Hello", { max_tokens: 10 })).toBe(429);

    // Raising it is harmless, so nothing is asked.
    await project.getByRole("button", { name: `Change the budget of ${name}` }).click();
    await project.getByLabel("Dollars a month").fill("7");
    await project.getByRole("button", { name: "Save" }).click();
    await expect(project.getByText(/of \$7\.00 spent this month/)).toBeVisible();
    expect(await send("mock/fake-price", "Hello", { max_tokens: 10 })).toBe(200);
  });

  test("removing a budget has to be confirmed", async ({ page }) => {
    const { name } = await newProject([{ monthly_budget_usd: "5" }]);
    await logIn(page, "/admin/settings");
    const project = sectionOf(page, name);
    await project.getByRole("button", { name: `Change the budget of ${name}` }).click();
    await project.getByLabel("No limit").check();
    await project.getByRole("button", { name: "Save" }).click();
    const dialog = page.getByRole("dialog", { name: "Remove the budget?" });
    await expect(dialog).toContainText(`${name} may spend $5 a month now, and has spent $0.000000 of it.`);
    await expect(dialog).toContainText("Without a budget its spending has no limit");
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await project.getByRole("button", { name: "Cancel" }).click();
    await expect(project.getByText(/of \$5\.00 spent this month/)).toBeVisible();

    await project.getByRole("button", { name: `Change the budget of ${name}` }).click();
    await project.getByLabel("No limit").check();
    await project.getByRole("button", { name: "Save" }).click();
    await dialog.getByRole("button", { name: "Remove the budget" }).click();
    await expect(project.getByText("There is no limit.")).toBeVisible();
  });

  test("saving questions and answers has to be confirmed", async ({ page }) => {
    const { name } = await newProject();
    await logIn(page, "/admin/settings");
    const project = sectionOf(page, name);
    const start = project.getByRole("button", { name: `Start saving questions and answers of ${name}` });
    await start.click();
    const dialog = page.getByRole("dialog", { name: "Save questions and answers?" });
    await expect(dialog).toContainText(`the gateway stores what ${name} sends to a model`);
    await expect(dialog).toContainText("can include private data of your users");
    await expect(dialog).toContainText("deleted after 7 days");
    await page.keyboard.press("Enter"); // Cancel has the focus.
    await expect(dialog).toHaveCount(0);
    await expect(start).toBeFocused();
    await expect(project.getByText("Does not save questions or answers")).toBeVisible();

    await start.click();
    await dialog.getByRole("button", { name: "Save questions and answers" }).click();
    await expect(project.getByText("Saves questions and answers for 7 days")).toBeVisible();
    // Turning it off is always safe.
    await project.getByRole("button", { name: `Stop saving questions and answers of ${name}` }).click();
    await expect(project.getByText("Does not save questions or answers")).toBeVisible();
  });

  test("revoking a key has to be confirmed", async ({ page }) => {
    const { send, name, prefix } = await newProject();
    await send("mock/echo");
    await logged(name, 1);
    await logIn(page, "/admin/settings");
    const project = sectionOf(page, name);
    const revoke = project.getByRole("button", { name: `Revoke ${prefix}` });
    await revoke.click();
    const dialog = page.getByRole("dialog", { name: `Revoke ${prefix}?` });
    await expect(dialog).toContainText(`Every app that uses ${prefix} is refused from its next request on.`);
    await expect(dialog).toContainText("It made 1 request in the last 24 hours.");
    await expect(dialog).toContainText("This cannot be undone");
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(revoke).toBeFocused();
    expect(await send("mock/echo")).toBe(200);

    await revoke.click();
    await dialog.getByRole("button", { name: `Revoke ${prefix}` }).click();
    await expect(project.getByText("Revoked just now")).toBeVisible();
    await expect(revoke).toHaveCount(0);
    expect(await send("mock/echo")).toBe(401);
  });

  test("a new key is shown once, and is nowhere afterwards", async ({ page, context }) => {
    const { name } = await newProject();
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await logIn(page, "/admin/settings");
    const project = sectionOf(page, name);
    await project.getByRole("button", { name: `Create a key for ${name}` }).click();
    await project.getByLabel("Requests a minute").fill("7");
    await project.getByRole("button", { name: "Create", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Copy the new key now" });
    const key = await dialog.locator("output").innerText();
    expect(key).toMatch(/^gw_[A-Za-z0-9_-]{43}$/);
    await dialog.getByRole("button", { name: "Copy" }).click();
    await expect(dialog.getByRole("button", { name: "Copied" })).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(key);
    // Escape must not throw it away by accident.
    await page.keyboard.press("Escape");
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "I have saved it" }).click();
    await expect(project.getByText(`${key.slice(0, 11)}…`)).toBeVisible();
    await expect(project.getByText("7 requests a minute")).toBeVisible();

    const everywhere = async () =>
      (await page.content()) +
      JSON.stringify(await context.storageState({ indexedDB: true })) +
      (await page.evaluate(() => JSON.stringify([{ ...sessionStorage }, history.state, location.href])));
    expect(await everywhere()).not.toContain(key);
    await page.reload();
    await expect(project.getByText(`${key.slice(0, 11)}…`)).toBeVisible();
    expect(await everywhere()).not.toContain(key);
    const reply = await fetch(`${API}/v1/models`, { headers: { Authorization: `Bearer ${key}` } });
    expect(reply.status).toBe(200);
  });

  test("everything else can be changed too", async ({ page }) => {
    const { send, name, prefix } = await newProject();
    await logIn(page, "/admin/settings");
    const project = sectionOf(page, name);

    await project.getByRole("button", { name: `Change what ${name} does if a model fails` }).click();
    await project.getByLabel("If this model fails").selectOption("mock/error");
    await project.getByLabel("ask this one").selectOption("mock/rate-limit");
    await project.getByLabel("and if that fails").first().selectOption("mock/echo");
    await project.getByRole("button", { name: "Save" }).click();
    await expect(project.locator(".chains li")).toHaveCount(1);
    await expect(project.locator(".chain-next")).toHaveCount(2);
    expect(await send("mock/error")).toBe(200);

    await project.getByRole("button", { name: `Change how long ${name} reuses answers` }).click();
    await project.getByLabel("Do not reuse answers").uncheck();
    await project.getByLabel("Hours, from 1 to 168").fill("5");
    await project.getByRole("button", { name: "Save" }).click();
    await expect(project.getByText("Reuses answers for 5 hours")).toBeVisible();

    await project.getByRole("button", { name: `Allow evaluations with ${prefix}` }).click();
    await expect(project.getByText("6,000 requests a minute, may run evaluations")).toBeVisible();
    await project.getByRole("button", { name: `Change limit of ${prefix}` }).click();
    await project.getByLabel("Requests a minute").fill("3");
    await page.keyboard.press("Enter");
    await expect(project.getByText("3 requests a minute, may run evaluations")).toBeVisible();
  });

  test("a new project, and a mistake that the gateway explains", async ({ page }) => {
    const { name } = await newProject();
    await logIn(page, "/admin/settings");
    const form = sectionOf(page, "New project");
    await form.getByRole("button", { name: "Create a project" }).click();
    await form.getByLabel("Name").fill(`${name}-second`);
    await form.getByRole("button", { name: "Create", exact: true }).click();
    await page.getByRole("button", { name: "I have saved it" }).click();
    await expect(sectionOf(page, `${name}-second`)).toBeVisible();

    // Someone else revokes the key while this page is open.
    const { prefix, name: other } = await newProject();
    await page.getByRole("button", { name: "Refresh" }).click();
    const project = sectionOf(page, other);
    await expect(project).toBeVisible();
    await admin(`/keys/${prefix}/revoke`, "POST", { confirmed: true });
    await project.getByRole("button", { name: `Allow evaluations with ${prefix}` }).click();
    await expect(project.getByRole("alert")).toHaveText(`No working key starts with '${prefix}'.`);
  });
});

// --- Every live page -----------------------------------------------------------------------------

for (const [name, address] of Object.entries({
  Overview: "/admin",
  Requests: "/admin/requests?days=30",
  Evaluations: "/admin/evaluations",
  Settings: "/admin/settings",
  Playground: "/admin/playground",
})) {
  test(`${name}: accessible, and never wider than the screen`, async ({ page }) => {
    test.slow();
    const { send, name: project, key } = await newProject([{ monthly_budget_usd: "5" }], true);
    await send("mock/echo");
    await logged(project, 1);
    if (name === "Evaluations") for (const rules of [undefined, BROKEN_RULES]) await evaluate(key, "mock/triage", rules);
    await logIn(page, address);
    if (name === "Settings") {
      await page.getByRole("button", { name: `Change the budget of ${project}` }).click();
      await page.getByRole("button", { name: `Create a key for ${project}` }).click();
    }
    if (name === "Playground") {
      await page.getByLabel("Your message").fill("word ".repeat(60));
      await page.getByLabel("Second model").selectOption("mock/rate-limit");
      await page.getByRole("button", { name: "Send to both" }).click();
      await expect(page.getByRole("link", { name: "Open it in Requests" })).toHaveCount(2);
    }
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    if (name === "Evaluations") await expect(page.locator(".two-lines").first()).toBeVisible();
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
      const { violations } = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"])
        .analyze();
      expect(violations.map(({ id, nodes }) => [id, nodes.map((node) => node.html.slice(0, 150))])).toEqual([]);
    }
    for (const width of [320, 390, 768, 1440]) {
      await page.setViewportSize({ width, height: 800 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `at ${width}`).toBe(width);
    }
  });
}
