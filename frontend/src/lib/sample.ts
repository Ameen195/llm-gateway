import saved from "@/sample/requests.json";
import type { RequestDetail } from "./requests";

/** Requests, and the moment they were loaded. Ages count from there, not from the clock. */
export interface Loaded {
  requests: readonly RequestDetail[];
  asOf: number;
}

// A backend test checks this file against the API's own models.
export const SAMPLE: Loaded = {
  requests: saved.requests as unknown as RequestDetail[],
  asOf: Date.parse(saved.captured_at),
};

export const EXAMPLES = saved.examples;

/**
 * When this happened on the visitor's own clock. The sample is moved so that the moment it was
 * made becomes the moment the page was opened. It never looks old, however long ago that was.
 */
export function visitorsTime(startedAt: string, asOf: number, opened: number): number {
  return Date.parse(startedAt) + (opened - asOf);
}
