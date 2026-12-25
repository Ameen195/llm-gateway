import type { Attempt, RequestSummary } from "./requests";

/**
 * The gateway's mock models and its rules for trying again, copied so that they run in the browser.
 * Nothing is sent anywhere. tests/mock.spec.ts compares the answers with those of the real mock.
 *
 * Left out: the circuit breaker, which skips a model for a while after 5 failures.
 */
export type Model = "echo" | "triage" | "slow" | "rate-limit" | "error" | "stream-error";

export const MODELS: { model: Model; name: string; text: string }[] = [
  { model: "echo", name: "Repeats you", text: "Answers with your own words." },
  { model: "slow", name: "Slow", text: "Repeats you, with a pause before every word." },
  { model: "triage", name: "Sorts messages", text: "Follows the sorting rules below, and nothing else." },
  { model: "error", name: "Always down", text: "Fails every time." },
  { model: "rate-limit", name: "Always too busy", text: "Refuses, and asks to come back in a second." },
  { model: "stream-error", name: "Breaks off", text: "Starts to answer, then fails." },
];

/** What the model says, before it is cut into words. */
export function replyOf(model: Model, instructions: string, question: string): string {
  if (model !== "triage") return question.trim() ? question : "(no text)";
  const words = wordsOf(question);
  let category = "other";
  for (const [, name, triggers] of instructions.matchAll(/^- ([\p{L}\p{N}_]+): (.+)$/gmu)) {
    if ([...wordsOf(triggers!)].some((word) => words.has(word))) {
      category = name!;
      break;
    }
  }
  return instructions.toLowerCase().includes("only the category")
    ? category
    : `I think this belongs in ${category}.`;
}

function wordsOf(text: string): Set<string> {
  return new Set(text.toLowerCase().match(/[a-z]+/g) ?? []);
}

/** One token for each word, as in the real mock. */
export function tokensOf(text: string): number {
  return text.split(/\s+/).filter(Boolean).length;
}

export interface Run {
  /** The tries so far. The last one has no result while it is in progress. */
  attempts: Attempt[];
  /** The model that is being asked right now, or null. */
  asking: string | null;
  answer: string;
  /** Set when it is over. */
  result: RequestSummary | null;
}

export interface Order {
  model: Model;
  /** Asked if the first model fails. */
  fallback: Model | null;
  instructions: string;
  question: string;
}

const WORD_PAUSE = 500;

/** Plays one request and reports every step. Ends early, without a result, if `signal` is aborted. */
export async function play(order: Order, signal: AbortSignal, report: (run: Run) => void): Promise<void> {
  const started = performance.now();
  const run: Run = { attempts: [], asking: null, answer: "", result: null };
  const models = [order.model, ...(order.fallback && order.fallback !== order.model ? [order.fallback] : [])];

  for (const model of models) {
    let wait: number | null = 0;
    for (let round = 0; round < 2 && wait !== null; round++) {
      await pause(wait, signal);
      const asked = performance.now();
      const failure = await ask(model, order, signal, run, report);
      if (signal.aborted) return;
      const attempt: Attempt = {
        model: `mock/${model}`,
        status: failure === null ? "ok" : "error",
        error_code: failure,
        waited_ms: Math.round(wait),
        latency_ms: Math.round(performance.now() - asked),
        prompt_tokens: 0,
        output_tokens: tokensOf(run.answer),
        cost_usd: "0",
      };
      run.attempts = [...run.attempts, attempt];
      run.asking = null;
      // Once the app has part of an answer, nobody else may take over: it would not fit.
      if (failure === null || run.answer) {
        report({ ...run, result: summaryOf(order, run, started, failure) });
        return;
      }
      report({ ...run });
      wait = failure === "provider_rate_limited" ? 1_000 : 500 * (1 + Math.random());
    }
  }
  report({ ...run, result: summaryOf(order, run, started, run.attempts.at(-1)!.error_code) });
}

/** Returns what went wrong, or null. */
async function ask(
  model: Model,
  { instructions, question }: Order,
  signal: AbortSignal,
  run: Run,
  report: (run: Run) => void,
): Promise<string | null> {
  run.asking = `mock/${model}`;
  report({ ...run });
  // The real mock answers at once. A moment makes it possible to see what happens.
  await pause(350, signal);
  if (model === "error") return "provider_unavailable";
  if (model === "rate-limit") return "provider_rate_limited";
  const words = replyOf(model, instructions, question).match(/\s*\S+/g) ?? [];
  for (const [index, word] of words.entries()) {
    if (model === "slow") await pause(WORD_PAUSE, signal);
    if (signal.aborted) return null;
    if (model === "stream-error" && index === 1) return "provider_unavailable";
    run.answer += word;
    report({ ...run });
  }
  return model === "stream-error" ? "provider_unavailable" : null;
}

function pause(ms: number, signal: AbortSignal): Promise<void> {
  if (ms <= 0 || signal.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const timer = setTimeout(done, ms);
    signal.addEventListener("abort", done, { once: true });
    function done() {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    }
  });
}

function summaryOf(order: Order, run: Run, started: number, failure: string | null): RequestSummary {
  return {
    id: "",
    started_at: new Date().toISOString(),
    project: "You",
    requested_model: `mock/${order.model}`,
    model: run.attempts.at(-1)!.model,
    streamed: true,
    status: failure === null ? "ok" : "error",
    http_status: failure === null || run.answer ? 200 : 502,
    error_code: failure,
    cache_status: null,
    prompt_tokens: 0,
    output_tokens: tokensOf(run.answer),
    tokens_estimated: false,
    cost_usd: "0",
    saved_usd: null,
    latency_ms: Math.round(performance.now() - started),
    first_token_ms: null,
    attempts: run.attempts,
  };
}
