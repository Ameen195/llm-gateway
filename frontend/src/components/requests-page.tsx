"use client";

import { useEffect, useRef } from "react";
import { follow, useOpened, useQuery } from "@/lib/browser";
import { EXAMPLES, SAMPLE } from "@/lib/sample";
import { Header } from "./header";
import { type Example, Intro } from "./intro";
import { RequestDetail } from "./request-detail";
import { RequestList } from "./request-list";

const examples: Example[] = [
  {
    request: find(EXAMPLES.fallback)!,
    title: "See a fallback",
    text: "Gemini failed twice, so Groq answered instead.",
  },
  {
    request: find(EXAMPLES.retry)!,
    title: "See a retry",
    text: "The first try failed and the second one worked.",
  },
  {
    request: find(EXAMPLES.cached)!,
    title: "See a cached reply",
    text: "The answer was already there, so nobody was paid.",
  },
];

function find(id: string | null) {
  return SAMPLE.requests.find((request) => request.id === id);
}

export function RequestsPage() {
  const query = useQuery();
  const opened = useOpened();
  const wanted = query.get("request");
  const request = find(wanted);

  // Back in the list, go on from the row that was open.
  const last = useRef<string | null>(null);
  useEffect(() => {
    if (wanted === null && last.current !== null) {
      document.getElementById(`request-${last.current}`)?.focus();
    }
    last.current = wanted;
  }, [wanted]);

  return (
    <>
      <Header current="Requests" />
      <main id="content" tabIndex={-1} className="outline-none">
        {wanted === null ? (
          <>
            <Intro examples={examples} />
            <RequestList requests={SAMPLE.requests} asOf={SAMPLE.asOf} query={query} />
          </>
        ) : request ? (
          <RequestDetail request={request} asOf={SAMPLE.asOf} opened={opened} query={query} />
        ) : (
          <div className="page py-16">
            <h1 className="title">There is no such request</h1>
            <p className="mt-4">
              The link may be old: requests are deleted after 90 days.{" "}
              <a href="?" onClick={follow}>
                Show all requests
              </a>
            </p>
          </div>
        )}
      </main>
    </>
  );
}
