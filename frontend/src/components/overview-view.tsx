import type { ReactNode } from "react";
import { addressWith, go, useQuery, useReady } from "@/lib/browser";
import { count, exactMoney } from "@/lib/format";
import { networkOf, type Overview } from "@/lib/overview";
import { providerOf } from "@/lib/requests";
import { useBase } from "@/lib/site";
import { Activity } from "./activity";
import { KeyFigures } from "./key-figures";
import { NetworkMap } from "./network-map";
import { Speed } from "./speed";
import { Track } from "./track";

const PERIODS = [1, 7, 30] as const;
const NAMES = { 1: "Last 24 hours", 7: "Last 7 days", 30: "Last 30 days" };
const BEFORE = { 1: "the 24 hours before", 7: "the 7 days before", 30: "the 30 days before" };

/** The period in the address, or the last day. */
export function daysOf(query: URLSearchParams): Overview["days"] {
  return PERIODS.find((days) => String(days) === query.get("days")) ?? 1;
}

/** The title and the period. The same while the numbers are still on their way, so nothing jumps. */
export function OverviewTop({ note, children }: { note: string; children: ReactNode }) {
  const query = useQuery();
  const ready = useReady();
  return (
    <div className="page overview-top">
      <div className="title-row">
        <h1 className="title">Overview</h1>
        <p className="period">
          <span>{note}</span>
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
        </p>
      </div>
      {children}
    </div>
  );
}

/** Everything below the introduction, for the sample and for live data. */
export function OverviewView({ overview }: { overview: Overview }) {
  if (overview.requests === 0) return <NoRequests days={overview.days} />;
  return (
    <>
      <OverviewTop note={overview.before ? `Compared with ${BEFORE[overview.days]}` : `No requests in ${BEFORE[overview.days]}`}>
        <Summary overview={overview} />
        <KeyFigures overview={overview} />
      </OverviewTop>

      <section className="map-band map-band-always network-band" aria-labelledby="network-title">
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
  );
}

/** What the numbers below do not say: how often the gateway had to help, and whether it did. */
function Summary({ overview }: { overview: Overview }) {
  const { routes, unknown_costs } = overview;
  const helped = (kind: string) => routes.reduce((sum, route) => sum + (route.kind === kind ? route.requests : 0), 0);
  const [another, again] = [helped("fallback"), helped("retry")];
  const ways = [
    another > 0 && `${count(another)} by switching to another model`,
    again > 0 && `${count(again)} by trying again`,
  ].filter(Boolean);
  // They switched as well, which is why the map counts more of them than were rescued.
  const lost = routes.filter(({ asked, ended_at, kind }) => kind === "failed" && asked !== ended_at);
  const more = lost.reduce((sum, { requests }) => sum + requests, 0);
  const second = new Set(lost.map(({ ended_at }) => ended_at)).size === 1 ? providerOf(`${lost[0]!.ended_at}/`) : "the second one";
  return (
    <p className="statement">
      {ways.length > 0 ? (
        <>
          The gateway rescued <strong>{count(another + again)}</strong> that would have failed: {ways.join(", and ")}.
        </>
      ) : (
        "None was rescued by a second try or another model."
      )}
      {more > 0 && ` ${count(more)} more switched, but ${second} failed as well.`}
      {unknown_costs > 0 && ` ${count(unknown_costs)} have an unknown price and are not in the cost.`}
    </p>
  );
}

function NoRequests({ days }: { days: Overview["days"] }) {
  const base = useBase();
  return (
    <>
      <OverviewTop note="">
        <p className="statement">No app sent a request in this time. As soon as one does, its route appears here.</p>
      </OverviewTop>
      <section className="map-band map-band-always network-band" aria-label="What to do next">
        <div className="page">
          <Track end="waiting" />
          <p className="state-actions">
            {days !== 30 && <a href={`${base || "/"}?days=30`}>Look at the last 30 days</a>}
            <a href={`${base}/settings`}>Make a key for an app</a>
          </p>
        </div>
      </section>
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
