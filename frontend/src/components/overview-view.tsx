import { addressWith, go, useQuery, useReady } from "@/lib/browser";
import { count, exactMoney } from "@/lib/format";
import { networkOf, type Overview } from "@/lib/overview";
import { useBase } from "@/lib/site";
import { Activity } from "./activity";
import { NetworkMap } from "./network-map";
import { Speed } from "./speed";

const PERIODS = [1, 7, 30] as const;
const NAMES = { 1: "Last 24 hours", 7: "Last 7 days", 30: "Last 30 days" };

/** The period in the address, or the last day. */
export function daysOf(query: URLSearchParams): Overview["days"] {
  return PERIODS.find((days) => String(days) === query.get("days")) ?? 1;
}

/** Everything below the introduction, for the sample and for live data. */
export function OverviewView({ overview }: { overview: Overview }) {
  const query = useQuery();
  const ready = useReady();
  const failed = overview.routes.reduce((sum, { kind, requests }) => sum + (kind === "failed" ? requests : 0), 0);
  const apps = overview.projects.length;

  return (
    <>
      <div className="page page-top">
        <div className="title-row">
          <h1 className="title">Overview</h1>
          <label className="field">
            <span className="sr-only">Period</span>
            <select
              disabled={!ready}
              value={daysOf(query)}
              onChange={(event) => go(addressWith(query, { days: event.target.value }), { replace: true })}
            >
              {PERIODS.map((days) => (
                <option key={days} value={days}>
                  {NAMES[days]}
                </option>
              ))}
            </select>
          </label>
        </div>
        {overview.requests === 0 ? (
          <p className="statement">
            No app sent a request in this time. As soon as one does, its route appears here.
          </p>
        ) : (
          <>
            <p className="statement">
              {apps} {apps === 1 ? "app" : "apps"} sent{" "}
              <strong>
                {count(overview.requests)} {overview.requests === 1 ? "request" : "requests"}
              </strong> for{" "}
              <strong>{exactMoney(overview.cost_usd)}</strong>. The cache saved{" "}
              <strong>{exactMoney(overview.saved_usd)}</strong>, and{" "}
              <strong>
                {count(failed)}&nbsp;failed&nbsp;({((failed / Math.max(overview.requests, 1)) * 100).toFixed(1)}%)
              </strong>
              .
            </p>
            {overview.unknown_costs > 0 && (
              <p className="mt-2 text-muted">{count(overview.unknown_costs)} more have an unknown price and are not in the cost.</p>
            )}
          </>
        )}
      </div>

      {overview.requests > 0 && (
        <>
          <section className="map-band map-band-always" aria-labelledby="network-title">
            <div className="page">
              <h2 id="network-title" className="heading">
                Where they went
              </h2>
              <NetworkMap overview={overview} />
              <SwitchedInside overview={overview} />
              <p className="map-scale">A thicker line carried more requests. The underlined numbers open those requests.</p>
            </div>
          </section>

          <div className="page two-columns">
            <section aria-labelledby="speed-title">
              <h2 id="speed-title" className="heading">
                How long they took
              </h2>
              <Speed overview={overview} />
            </section>
            <section aria-labelledby="activity-title">
              <h2 id="activity-title" className="heading">
                When they came
              </h2>
              <Activity key={overview.days} overview={overview} />
            </section>
          </div>

          <section className="page pb-20 pt-14" aria-labelledby="apps-title">
            <h2 id="apps-title" className="heading">
              Which app they came from
            </h2>
            <Apps overview={overview} />
          </section>
        </>
      )}
    </>
  );
}

/** A model that is replaced by another one of the same provider stays on its line, so the map is silent. */
function SwitchedInside({ overview }: { overview: Overview }) {
  const base = useBase();
  return networkOf(overview)
    .lanes.filter(({ switchedInside }) => switchedInside > 0)
    .map(({ provider, name, switchedInside }) => (
      <p key={provider} className="switched-inside">
        <a href={`${base}/requests?days=${overview.days}&show=fallback&from=${provider}&to=${provider}`}>
          {count(switchedInside)} switched to another model
        </a>{" "}
        of {name} when the first one failed. That is no change of line here, because each provider has one line.
      </p>
    ));
}

function Apps({ overview: { projects, days } }: { overview: Overview }) {
  const base = useBase();
  const most = Math.max(...projects.map(({ requests }) => requests), 1);
  return (
    <ul className="apps">
      {projects.map((project) => {
        const share = (requests: number) => (requests / most) * 100;
        const called = project.requests - project.cached - project.failed;
        return (
          <li key={project.name}>
            <h3>
              <a href={`${base}/requests?days=${days}&project=${encodeURIComponent(project.name)}`}>{project.name}</a>
            </h3>
            <svg className="app-line" aria-hidden="true" focusable="false">
              <rect className="bar-called" x="0" y="3" height="10" width={`${share(called)}%`} rx="2" />
              <rect className="bar-cached" x={`${share(called) + 0.4}%`} y="3" height="10" width={`${share(project.cached)}%`} rx="2" />
              <rect className="bar-failed" x={`${share(called + project.cached) + 0.8}%`} y="3" height="10" width={`${share(project.failed)}%`} rx="2" />
            </svg>
            <p>
              {count(project.requests)} {project.requests === 1 ? "request" : "requests"}
              {project.cached > 0 && `, ${count(project.cached)} from the cache`}
              {project.failed > 0 && `, ${count(project.failed)} failed`}
            </p>
            <p className="app-cost">
              <strong>{exactMoney(project.cost_usd)}</strong>
              {Number(project.saved_usd) > 0 && <span>{exactMoney(project.saved_usd)} saved</span>}
            </p>
          </li>
        );
      })}
    </ul>
  );
}
