"use client";

import { useEffect, useRef } from "react";
import { follow, useOpened, useQuery } from "@/lib/browser";
import type { RequestDetail as Detail } from "@/lib/requests";
import saved from "@/sample/requests.json";
import { RequestDetail } from "./request-detail";
import { RequestList } from "./request-list";
import { Shell } from "./shell";

// A backend test checks this file against the API's own models.
const requests = saved.requests as unknown as Detail[];
const asOf = Date.parse(saved.captured_at);

export function RequestsPage() {
  const query = useQuery();
  const opened = useOpened();
  const wanted = query.get("request");
  const request = requests.find(({ id }) => id === wanted);

  // Back in the list, go on from the row that was open.
  const last = useRef<string | null>(null);
  useEffect(() => {
    if (wanted === null && last.current !== null) {
      document.getElementById(`request-${last.current}`)?.focus();
    }
    last.current = wanted;
  }, [wanted]);

  return (
    <Shell current="Requests">
      {wanted === null ? (
        <RequestList requests={requests} asOf={asOf} query={query} />
      ) : request ? (
        <RequestDetail request={request} asOf={asOf} opened={opened} query={query} />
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
    </Shell>
  );
}
