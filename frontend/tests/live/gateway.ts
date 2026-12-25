import { randomUUID } from "node:crypto";

export const API = "http://127.0.0.1:8100";
/** The same as in .github/scripts/test-gateway.sh. It opens nothing else. */
export const PASSWORD = "throwaway password for tests";

/** Talks to the gateway directly, to prepare what a test needs. */
export async function call(path: string, { method = "GET", body, headers = {} }: { method?: string; body?: unknown; headers?: Record<string, string> } = {}) {
  const response = await fetch(`${API}${path}`, {
    method,
    headers: { "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  return { status: response.status, headers: response.headers, body: text ? JSON.parse(text) : null };
}

let session: Promise<string> | null = null;

/** One for each worker, so that it does not depend on what the browser does. */
export async function admin(path: string, method = "GET", body?: unknown) {
  session ??= call("/admin/login", { method: "POST", body: { password: PASSWORD } }).then(
    (reply) => reply.headers.get("set-cookie")!.split(";")[0]!,
  );
  const reply = await call(`/admin${path}`, { method, body, headers: { Cookie: await session } });
  if (reply.status >= 400) throw new Error(`${method} ${path}: ${reply.status} ${JSON.stringify(reply.body)}`);
  return reply.body;
}

/** A project of its own for each test, so that they cannot disturb each other. */
export async function newProject(changes: object[] = [], evals = false) {
  const name = `test-${randomUUID().slice(0, 8)}`;
  const { key } = (await admin("/keys", "POST", { project: name, requests_per_minute: 6000, evals })) as { key: string };
  for (const change of changes) await admin(`/projects/${name}`, "PATCH", { ...change, confirmed: true });
  const send = async (model: string, content = "Hello", more: object = {}) =>
    (
      await call("/v1/chat/completions", {
        method: "POST",
        headers: { Authorization: `Bearer ${key}` },
        body: { model, messages: [{ role: "user", content }], ...more },
      })
    ).status;
  return { name, key, prefix: key.slice(0, 11), send };
}

/** The log is written in the background, so wait for it. */
export async function logged(project: string, requests: number) {
  for (let i = 0; i < 100; i++) {
    const page = (await admin(`/requests?days=1&project=${project}`)) as { requests: { id: string }[] };
    if (page.requests.length >= requests) return page.requests;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`${project} has fewer than ${requests} requests in the log`);
}

const RULES = "- billing: invoice, refund\n- delivery: parcel, courier\nReply with only the category.";

/** Runs one prompt on a few test messages, and waits for the end. */
export async function evaluate(key: string, model: string, rules = RULES, cases = 4, wait = true) {
  const headers = { Authorization: `Bearer ${key}` };
  const send = async (path: string, body?: unknown) => {
    const reply = await call(`/v1/evals${path}`, { method: body ? "POST" : "GET", headers, body });
    if (reply.status >= 400) throw new Error(`${path}: ${JSON.stringify(reply.body)}`);
    return reply.body;
  };
  const messages = ["My invoice is wrong.", "Where is my parcel?", "The courier was rude.", "Hello there."];
  const wanted = ["billing", "delivery", "delivery", "other"];
  const dataset = await send("/datasets", {
    name: "sorting",
    cases: messages.slice(0, cases).map((input, n) => ({
      name: `case-${n}`,
      input,
      checks: [{ type: "exact", value: wanted[n] }],
    })),
  });
  const prompt = await send("/prompts", {
    name: "sorter",
    model,
    messages: [
      { role: "system", content: rules },
      { role: "user", content: "{{input}}" },
    ],
    settings: {},
  });
  const { id } = await send("/runs", {
    prompt: { name: prompt.name, version: prompt.version },
    dataset: { name: dataset.name, version: dataset.version },
  });
  while (wait && (await send(`/runs/${id}`)).status !== "finished") {
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  return id as string;
}

export const BROKEN_RULES = RULES.replace(/- delivery.*\n/, "");
