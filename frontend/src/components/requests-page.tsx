"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";
import { follow, useOpened, useQuery } from "@/lib/browser";
import { type Kind, kindOf, type RequestDetail as Detail } from "@/lib/requests";
import saved from "@/sample/requests.json";
import { RequestDetail } from "./request-detail";
import { filtersOf, FIRST, MORE, RequestList } from "./request-list";
import { Shell } from "./shell";

// A backend test checks this file against the API's own models.
const requests = saved.requests as unknown as Detail[];
const asOf = Date.parse(saved.captured_at);
const projects = [...new Set(requests.map((request) => request.project))].sort();

export function RequestsPage() {
  const query = useQuery();
  const opened = useOpened();
  return (
    <Shell current="Requests">
      <ListOrDetail list={<SampleList query={query} />}>
        {(wanted) => {
          const request = requests.find(({ id }) => id === wanted);
          return request ? (
            <RequestDetail request={request} asOf={asOf} opened={opened} query={query} />
          ) : (
            <NoSuchRequest />
          );
        }}
      </ListOrDetail>
    </Shell>
  );
}

/** Does what the gateway does for live data: filters, counts and pages. */
function SampleList({ query }: { query: URLSearchParams }) {
  const { days, kind, project, way } = filtersOf(query);
  const since = asOf - Number(days) * 86_400_000;
  const inPeriod = requests.filter(
    (request) =>
      Date.parse(request.started_at) >= since &&
      (!project || request.project === project) &&
      (!way ||
        (request.requested_model.startsWith(`${way.from}/`) && request.model?.startsWith(`${way.to}/`))),
  );
  const kinds: Partial<Record<Kind, number>> = {};
  for (const request of inPeriod) kinds[kindOf(request)] = (kinds[kindOf(request)] ?? 0) + 1;
  const found = kind ? inPeriod.filter((request) => kindOf(request) === kind) : inPeriod;

  // A new filter starts at the top again.
  const filters = `${days} ${kind} ${project} ${way?.from} ${way?.to}`;
  const [shown, setShown] = useState({ filters, rows: FIRST });
  const rows = shown.filters === filters ? shown.rows : FIRST;
  const page = { rows: found.slice(0, rows), kinds, projects };
  return (
    <RequestList page={page} asOf={asOf} query={query} onMore={() => setShown({ filters, rows: rows + MORE })} />
  );
}

/** One request if the address names one, and otherwise the list. */
export function ListOrDetail({
  list,
  children,
}: {
  list: ReactNode;
  children: (wanted: string) => ReactNode;
}) {
  const wanted = useQuery().get("request");
  // Back in the list, go on from the row that was open.
  const last = useRef<string | null>(null);
  useEffect(() => {
    if (wanted === null && last.current !== null) {
      document.getElementById(`request-${last.current}`)?.focus();
    }
    last.current = wanted;
  }, [wanted]);
  // The list stays, only hidden. So going back shows the same rows at once, without asking again.
  return (
    <>
      <div hidden={wanted !== null}>{list}</div>
      {wanted !== null && children(wanted)}
    </>
  );
}

export function NoSuchRequest() {
  return (
    <div className="page py-16">
      <h1 className="title">There is no such request</h1>
      <p className="mt-4">
        The link may be old: requests are deleted after 90 days.{" "}
        <a href="?" onClick={follow}>
          Show all requests
        </a>
      </p>
    </div>
  );
}
