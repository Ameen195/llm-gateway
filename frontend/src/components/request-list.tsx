import type { ReactNode } from "react";
import { addressWith, follow, go, useReady } from "@/lib/browser";
import { ago, count, duration, exactMoney } from "@/lib/format";
import { isProvider, type Kind, kindOf, modelName, providerOf, type RequestSummary, storyOf } from "@/lib/requests";
import { KIND_NAMES, SmallRoute, Stop } from "./route";
import { Track } from "./track";

const PERIODS = [
  { days: "1", name: "Last 24 hours" },
  { days: "7", name: "Last 7 days" },
  { days: "30", name: "Last 30 days" },
];
const KINDS: Kind[] = ["direct", "fallback", "retry", "cached", "failed", "cancelled"];
/** How many are shown first, and how many each time after that. */
export const FIRST = 20;
export const MORE = 50;

export interface Filters {
  days: string;
  kind: Kind | null;
  project: string | null;
  /** From one provider to another, which can be the same. The Overview links to these. */
  way: { from: string; to: string } | null;
}

/** What the address asks for. Anything unknown in it counts as nothing. */
export function filtersOf(query: URLSearchParams): Filters {
  const [from, to] = [query.get("from"), query.get("to")];
  return {
    way: isProvider(from) && isProvider(to) ? { from, to } : null,
    days: PERIODS.find(({ days }) => days === query.get("days"))?.days ?? "1",
    kind: KINDS.find((name) => name === query.get("show")) ?? null,
    project: query.get("project"),
  };
}

export interface Page {
  rows: readonly RequestSummary[];
  /** How many there are of each kind, whichever kind is shown. */
  kinds: Partial<Record<Kind, number>>;
  projects: readonly string[];
}

/** The filters and the rows. Where these come from is not its business. */
export function RequestList({
  page: { rows, kinds, projects },
  asOf,
  query,
  busy = false,
  onMore,
}: {
  page: Page;
  asOf: number;
  query: URLSearchParams;
  busy?: boolean;
  onMore: () => void;
}) {
  const { days, kind, project, way } = filtersOf(query);
  const ready = useReady();
  const everything = Object.values(kinds).reduce((sum, requests) => sum + requests, 0);
  const total = kind ? (kinds[kind] ?? 0) : everything;
  const counts = KINDS.map((name) => ({ name, requests: kinds[name] ?? 0 })).filter(
    ({ name, requests }) => requests > 0 || name === kind,
  );
  const older = total - rows.length;
  // Next to an open request, that one is what the page is about.
  const open = query.get("request");
  const Title = open === null ? "h1" : "p";

  const change = (changes: Record<string, string | null>) =>
    go(addressWith(query, changes), { replace: true });

  return (
    <section className="request-list" aria-labelledby="requests-title">
      <div className="title-row">
        <Title id="requests-title" className="title">
          Requests
        </Title>
        <div className="flex flex-wrap gap-3">
          <label className="field">
            <span className="sr-only">Period</span>
            <select disabled={!ready} value={days} onChange={(event) => change({ days: event.target.value })}>
              {PERIODS.map(({ days: value, name }) => (
                <option key={value} value={value}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span className="sr-only">Project</span>
            <select
              disabled={!ready}
              value={project ?? ""}
              onChange={(event) => change({ project: event.target.value || null })}
            >
              <option value="">All projects</option>
              {projects.map((name) => (
                <option key={name}>{name}</option>
              ))}
            </select>
          </label>
        </div>
      </div>

      <ul className="kinds" aria-label="What happened">
        <li>
          <a
            className="kind"
            href={addressWith(query, { show: null })}
            aria-current={kind === null ? "true" : undefined}
            onClick={follow}
          >
            All <span className="kind-count">{count(everything)}</span>
          </a>
        </li>
        {counts.map(({ name, requests: number }) => (
          <li key={name}>
            <a
              className="kind"
              href={addressWith(query, { show: name })}
              aria-current={kind === name ? "true" : undefined}
              onClick={follow}
            >
              {KIND_NAMES[name]}{" "}
              <span className="kind-count">{count(number)}</span>
            </a>
          </li>
        ))}
      </ul>

      {way && (
        <p className="way">
          {way.from === way.to
            ? `Only requests that began and ended with ${providerOf(way.from)}.`
            : `Only requests that began with ${providerOf(way.from)} and ended with ${providerOf(way.to)}.`}{" "}
          <a href={addressWith(query, { from: null, to: null })} onClick={follow}>
            Show the others too
          </a>
        </p>
      )}

      <Legend />

      {rows.length === 0 ? (
        <div className="empty">
          <Track end="waiting" />
          <p className="statement">No requests match.</p>
          <p className="state-actions">
            <a href="?days=30" onClick={follow}>
              Show all of the last 30 days
            </a>
          </p>
        </div>
      ) : (
        <table className="requests" role="table">
          <caption className="sr-only">
            {count(total)} requests, newest first. Open one to see every try.
          </caption>
          <thead role="rowgroup">
            <tr role="row">
              <th role="columnheader" scope="col">
                Route
              </th>
              <th role="columnheader" scope="col">
                What happened
              </th>
              <th role="columnheader" scope="col" className="cell-project">
                Project
              </th>
              <th role="columnheader" scope="col" className="cell-model">
                Asked for
              </th>
              <th role="columnheader" scope="col">
                When
              </th>
              <th role="columnheader" scope="col" className="number">
                Time
              </th>
              <th role="columnheader" scope="col" className="number">
                Cost
              </th>
            </tr>
          </thead>
          <tbody role="rowgroup">
            {rows.map((request) => (
              <Row key={request.id} request={request} asOf={asOf} query={query} />
            ))}
          </tbody>
        </table>
      )}

      {older > 0 && (
        <button type="button" className="more" disabled={!ready || busy} onClick={onMore}>
          {busy ? "Loading" : `Show ${Math.min(MORE, older)} older ${older === 1 ? "request" : "requests"}`}
        </button>
      )}
    </section>
  );
}

function Row({ request, asOf, query }: { request: RequestSummary; asOf: number; query: URLSearchParams }) {
  const known = request.model !== null;
  const open = query.get("request");
  const isOpen = open === request.id;
  return (
    <tr role="row" className={`request request-${kindOf(request)} ${isOpen ? "request-open" : ""}`}>
      <td role="cell" className="cell-route">
        <SmallRoute request={request} />
      </td>
      <td role="cell" className="cell-story">
        <a
          id={`request-${request.id}`}
          href={addressWith(query, { request: request.id })}
          aria-current={isOpen ? "true" : undefined}
          // From one open request to the next is one step back to the list, not two.
          onClick={(event) => follow(event, { replace: open !== null })}
        >
          {storyOf(request)}
        </a>
      </td>
      <td role="cell" className="cell-project">
        {request.project}
      </td>
      <td role="cell" className="cell-model">
        {known ? modelName(request.requested_model) : request.requested_model}
      </td>
      <td role="cell" className="cell-when">
        {ago(asOf - Date.parse(request.started_at))}
      </td>
      <td role="cell" className="number cell-took">
        {duration(request.latency_ms)}
      </td>
      <td role="cell" className="number cell-cost">
        {exactMoney(request.cost_usd)}
      </td>
    </tr>
  );
}

/** Short, because it stands between the filters and the list. */
function Legend() {
  return (
    <div className="legend" role="group" aria-label="How to read a route">
      <ul>
        <li aria-hidden="true">Lines:</li>
        <Sign name="Gemini" wide>
          <path className="line line-gemini" d="M1 7H25" />
        </Sign>
        <Sign name="Groq" wide>
          <path className="line line-groq" d="M1 7H25" />
        </Sign>
        <Sign name="cache" wide>
          <path className="line line-cache" d="M1 7H25" />
        </Sign>
      </ul>
      <ul>
        <li aria-hidden="true">Stops:</li>
        <Sign name="app asks">
          <circle className="stop-app" cx="7" cy="7" r="4.5" />
        </Sign>
        <Sign name="failed">
          <Stop status="error" x={7} y={7} size={5.5} />
        </Sign>
        <Sign name="skipped">
          <Stop status="skipped" x={7} y={7} size={5.5} />
        </Sign>
        <Sign name="answered">
          <Stop status="ok" x={7} y={7} size={5.5} />
        </Sign>
      </ul>
    </div>
  );
}

function Sign({ name, wide = false, children }: { name: string; wide?: boolean; children: ReactNode }) {
  return (
    <li>
      <svg viewBox={wide ? "0 0 26 14" : "0 0 14 14"} aria-hidden="true" focusable="false">
        {children}
      </svg>
      {name}
    </li>
  );
}
