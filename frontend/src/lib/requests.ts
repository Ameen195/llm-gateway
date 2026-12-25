import type { components } from "./api-types";

export type Attempt = components["schemas"]["Attempt"];
export type RequestSummary = components["schemas"]["RequestSummary"];
export type RequestDetail = components["schemas"]["RequestDetail"];

/** What happened, from the most to the least unusual. Every request is exactly one of these. */
export type Kind = "failed" | "cancelled" | "cached" | "fallback" | "retry" | "direct";

/** Providers that have a line of their own on the map. */
export type Line = "gemini" | "groq" | "mock" | "backup" | "other";

const PROVIDERS: Record<string, string> = { gemini: "Gemini", groq: "Groq", mock: "Mock" };

/** Whether the gateway knows a provider with this name, for example from an address. */
export const isProvider = (name: string | null): name is string => name !== null && Object.hasOwn(PROVIDERS, name);

export function lineOf(model: string): Line {
  const provider = model.split("/", 1)[0];
  return provider === "gemini" || provider === "groq" || provider === "mock" ? provider : "other";
}

export function providerOf(model: string): string {
  const provider = model.split("/", 1)[0] ?? "";
  return PROVIDERS[provider] ?? "The provider";
}

/** groq/openai/gpt-oss-20b becomes gpt-oss-20b. Only for models that the gateway knows. */
export function modelName(model: string): string {
  return model.split("/").at(-1) ?? model;
}

export function kindOf(request: RequestSummary): Kind {
  if (request.status === "error") return "failed";
  if (request.status === "cancelled") return "cancelled";
  if (request.cache_status === "hit" || request.cache_status === "joined") return "cached";
  if (new Set(request.attempts.map((attempt) => attempt.model)).size > 1) return "fallback";
  return request.attempts.length > 1 ? "retry" : "direct";
}

/** The request in one plain sentence. */
export function storyOf(request: RequestSummary): string {
  const { attempts } = request;
  const first = attempts[0];
  const last = attempts.at(-1);
  switch (kindOf(request)) {
    case "cached":
      return request.cache_status === "hit"
        ? "Answered from the cache"
        : "Shared the answer to an identical request";
    case "cancelled":
      return "The app hung up before the answer was complete";
    case "failed": {
      if (!first || !last) return problem(request.error_code, "The gateway");
      const names = [...new Set(attempts.map((attempt) => providerOf(attempt.model)))];
      return names.length > 1 ? `${names.join(" and ")} both failed` : problem(last.error_code, names[0]!);
    }
    case "fallback": {
      // Within one provider, its name alone would say "Gemini failed, so Gemini answered".
      const nameOf = lineOf(first!.model) === lineOf(last!.model) ? modelName : providerOf;
      return `${nameOf(first!.model)} ${first!.status === "skipped" ? "was skipped" : "failed"}, so ${nameOf(last!.model)} answered`;
    }
    case "retry":
      return `${providerOf(last!.model)} answered on the ${attempts.length === 2 ? "second" : "third"} try`;
    case "direct":
      return `${providerOf(request.model ?? request.requested_model)} answered`;
  }
}

/** What went wrong, for a person. The gateway only stores codes, never a provider's own words. */
export function problem(code: string | null, who: string): string {
  switch (code) {
    case "provider_unavailable":
      return `${who} was unavailable`;
    case "provider_timeout":
      return `${who} did not answer in time`;
    case "provider_rate_limited":
      return `${who} had too many requests`;
    case "provider_bad_request":
      return `${who} rejected the request`;
    case "provider_rejected":
      return `${who} rejected the gateway's key`;
    case "circuit_open":
      return `${who} kept failing, so it was not asked`;
    case "model_not_found":
      return "There is no model with this name";
    case "budget_exceeded":
      return "The project's budget was used up";
    default:
      return `${who} failed (${code ?? "no reason given"})`;
  }
}

/** The same in a word or two, for a stop on the map. */
export function shortProblem(code: string | null): string {
  switch (code) {
    case "provider_unavailable":
      return "Unavailable";
    case "provider_timeout":
      return "Timed out";
    case "provider_rate_limited":
      return "Too busy";
    case "provider_bad_request":
      return "Rejected";
    case "circuit_open":
      return "Skipped";
    default:
      return "Failed";
  }
}
