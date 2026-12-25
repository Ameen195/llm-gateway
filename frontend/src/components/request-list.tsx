import { useState } from "react";
import { addressWith, follow, go, useReady } from "@/lib/browser";
import { ago, count, duration, exactMoney } from "@/lib/format";
import { type Kind, kindOf, lineOf, modelName, providerOf, type RequestSummary, storyOf } from "@/lib/requests";
import { KIND_NAMES, SmallRoute } from "./route";

const PERIODS = [
  { days: "1", name: "Last 24 hours" },
  { days: "7", name: "Last 7 days" },
  { days: "30", name: "Last 30 days" },
];
const KINDS: Kind[] = ["direct", "fallback", "retry", "cached", "failed", "cancelled"];
const PAGE_SIZE = 50;

export function RequestList({
  requests,
  asOf,
  query,
}: {
  requests: readonly RequestSummary[];
  asOf: number;
  query: URLSearchParams;
}) {
  const period = PERIODS.find(({ days }) => days === query.get("days")) ?? PERIODS[0]!;
  const kind = KINDS.find((name) => name === query.get("show")) ?? null;
  const project = query.get("project");
  const ready = useReady();

  const since = asOf - Number(period.days) * 86_400_000;
  const projects = [...new Set(requests.map((request) => request.project))].sort();
  const inPeriod = requests.filter(
    (request) => Date.parse(request.started_at) >= since && (!project || request.project === project),
  );
  const found = kind ? inPeriod.filter((request) => kindOf(request) === kind) : inPeriod;

  // A new filter starts at the top again.
  const filters = `${period.days} ${kind} ${project}`;
  const [shown, setShown] = useState({ filters, rows: PAGE_SIZE });
  const rows = shown.filters === filters ? shown.rows : PAGE_SIZE;

  const change = (changes: Record<string, string | null>) =>
    go(addressWith(query, changes), { replace: true });

  return (
    <section className="page pb-20 pt-10" aria-labelledby="requests-title">
      <div className="flex flex-wrap items-end justify-between gap-x-8 gap-y-4">
        <h1 id="requests-title" className="title">
          Requests
        </h1>
        <div className="flex flex-wrap gap-3">
          <label className="field">
            <span className="sr-only">Period</span>
            <select disabled={!ready} value={period.days} onChange={(event) => change({ days: event.target.value })}>
              {PERIODS.map(({ days, name }) => (
                <option key={days} value={days}>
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
            All <span className="kind-count">{count(inPeriod.length)}</span>
          </a>
        </li>
        {KINDS.map((name) => (
          <li key={name}>
            <a
              className="kind"
              href={addressWith(query, { show: name })}
              aria-current={kind === name ? "true" : undefined}
              onClick={follow}
            >
              {KIND_NAMES[name]}{" "}
              <span className="kind-count">
                {count(inPeriod.filter((request) => kindOf(request) === name).length)}
              </span>
            </a>
          </li>
        ))}
      </ul>

      {found.length === 0 ? (
        <p className="empty">
          No requests match.{" "}
          <a href="?days=30" onClick={follow}>
            Show all of the last 30 days
          </a>
        </p>
      ) : (
        <table className="requests" role="table">
          <caption className="sr-only">
            {count(found.length)} requests, newest first. Open one to see every try.
          </caption>
          <thead role="rowgroup">
            <tr role="row">
              <th role="columnheader" scope="col">
                Route
              </th>
              <th role="columnheader" scope="col">
                What happened
              </th>
              <th role="columnheader" scope="col">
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
            {found.slice(0, rows).map((request) => (
              <Row key={request.id} request={request} asOf={asOf} query={query} />
            ))}
          </tbody>
        </table>
      )}

      {found.length > rows && (
        <button
          type="button"
          className="more"
          disabled={!ready}
          onClick={() => setShown({ filters, rows: rows + PAGE_SIZE })}
        >
          Show {Math.min(PAGE_SIZE, found.length - rows)} older requests
        </button>
      )}
      <Legend />
    </section>
  );
}

function Row({ request, asOf, query }: { request: RequestSummary; asOf: number; query: URLSearchParams }) {
  const known = request.model !== null;
  return (
    <tr role="row" className={`request request-${kindOf(request)}`}>
      <td role="cell" className="cell-route">
        <SmallRoute request={request} />
      </td>
      <td role="cell" className="cell-story">
        <a
          id={`request-${request.id}`}
          href={addressWith(query, { request: request.id })}
          onClick={follow}
        >
          {storyOf(request)}
        </a>
        <span className="cell-project">{request.project}</span>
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

function Legend() {
  return (
    <div className="legend">
      <h2>How to read a route</h2>
      <ul>
        <li>
          <svg viewBox="0 0 34 14" aria-hidden="true">
            <path className="line line-gemini" d="M2 7H32" />
          </svg>
          {providerOf("gemini/")}
        </li>
        <li>
          <svg viewBox="0 0 34 14" aria-hidden="true">
            <path className={`line line-${lineOf("groq/")}`} d="M2 7H32" />
          </svg>
          {providerOf("groq/")}
        </li>
        <li>
          <svg viewBox="0 0 34 14" aria-hidden="true">
            <path className="line line-cache" d="M2 7H32" />
          </svg>
          Cache
        </li>
        <li>
          <svg viewBox="0 0 14 14" aria-hidden="true">
            <circle className="stop-app" cx="7" cy="7" r="4.5" />
          </svg>
          The app asks
        </li>
        <li>
          <svg viewBox="0 0 14 14" aria-hidden="true">
            <g className="stop-failed">
              <circle cx="7" cy="7" r="5.5" />
              <path d="M4.2 4.2l5.6 5.6m0 -5.6l-5.6 5.6" />
            </g>
          </svg>
          This try failed
        </li>
        <li>
          <svg viewBox="0 0 14 14" aria-hidden="true">
            <circle className="stop-skipped" cx="7" cy="7" r="5.5" />
          </svg>
          Skipped, because it kept failing
        </li>
        <li>
          <svg viewBox="0 0 14 14" aria-hidden="true">
            <circle className="stop-answer" cx="7" cy="7" r="5.5" />
          </svg>
          Answered
        </li>
      </ul>
    </div>
  );
}
