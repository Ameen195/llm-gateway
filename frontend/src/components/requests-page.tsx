"use client";

import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import { addressWith, follow, go, useOpened, useQuery, useWide } from "@/lib/browser";
import { type Kind, kindOf, type RequestDetail as Detail } from "@/lib/requests";
import saved from "@/sample/requests.json";
import { RequestDetail } from "./request-detail";
import { filtersOf, FIRST, MORE, RequestList } from "./request-list";
import { Shell } from "./shell";
import { Track } from "./track";

// A backend test checks this file against the API's own models.
const requests = saved.requests as unknown as Detail[];
const asOf = Date.parse(saved.captured_at);
const projects = [...new Set(requests.map((request) => request.project))].sort();

export function RequestsPage() {
  const query = useQuery();
  const opened = useOpened();
  return (
    <Shell current="Requests">
      <ListAndDetail list={<SampleList query={query} />}>
        {(wanted) => {
          const request = requests.find(({ id }) => id === wanted);
          return request ? (
            <RequestDetail request={request} asOf={asOf} opened={opened} query={query} />
          ) : (
            <NoSuchRequest />
          );
        }}
      </ListAndDetail>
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

/**
 * The list, and one request if the address names one. On a wide screen it opens in a panel next to
 * the list, and otherwise in its place. The list is never taken away, only hidden, so closing the
 * request shows the same rows at the same place, without asking again.
 */
export function ListAndDetail({ list, children }: { list: ReactNode; children: (wanted: string) => ReactNode }) {
  const query = useQuery();
  const wide = useWide();
  const wanted = query.get("request");
  const last = useRef<string | null>(null);
  const place = useRef(0);

  // Where the list was, for a phone, where the request takes its place.
  useEffect(() => {
    if (wanted !== null) return;
    const note = () => (place.current = window.scrollY);
    window.addEventListener("scroll", note, { passive: true });
    return () => window.removeEventListener("scroll", note);
  }, [wanted]);

  useLayoutEffect(() => {
    if (wanted === null && last.current !== null) {
      if (!wide) window.scrollTo(0, place.current);
      const row = document.getElementById(`request-${last.current}`);
      row?.focus({ preventScroll: true });
      // Only if it was opened by its address, and never seen in the list.
      row?.scrollIntoView({ block: "nearest" });
    }
    last.current = wanted;
  }, [wanted, wide]);

  useEffect(() => {
    if (wanted === null) return;
    const close = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) go(addressWith(query, { request: null }));
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  });

  return (
    <div className={wanted === null ? "page page-top" : "page page-top with-panel"}>
      <div className="behind-panel">{list}</div>
      {wanted !== null && <div className="panel">{children(wanted)}</div>}
    </div>
  );
}

export function NoSuchRequest() {
  return (
    <div className="state">
      <Track end="broken" />
      <h1 className="title">There is no such request</h1>
      <p className="statement">The link may be old: requests are deleted after 90 days.</p>
      <p className="state-actions">
        <a href="?" onClick={follow}>
          Show all requests
        </a>
      </p>
    </div>
  );
}
