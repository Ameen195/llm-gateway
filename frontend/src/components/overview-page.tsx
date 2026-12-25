"use client";

import { useQuery } from "@/lib/browser";
import type { Overview } from "@/lib/overview";
import type { RequestSummary } from "@/lib/requests";
import savedExamples from "@/sample/examples.json";
import saved from "@/sample/overview.json";
import { type Example, Intro } from "./intro";
import { daysOf, OverviewView } from "./overview-view";
import { Shell } from "./shell";

// Backend tests check these files against the API's own models.
const periods = saved.periods as unknown as Overview[];
const request = savedExamples as unknown as Record<"fallback" | "retry" | "cached", RequestSummary>;

const examples: Example[] = [
  { request: request.fallback, title: "See a fallback", text: "Gemini failed twice, so Groq answered instead." },
  { request: request.retry, title: "See a retry", text: "The first try failed and the second one worked." },
  { request: request.cached, title: "See a cached reply", text: "The answer was already there, so nobody was paid." },
];

export function OverviewPage() {
  const query = useQuery();
  const overview = periods.find(({ days }) => days === daysOf(query)) ?? periods[0]!;
  return (
    <Shell current="Overview">
      <Intro examples={examples} />
      <OverviewView overview={overview} />
    </Shell>
  );
}
