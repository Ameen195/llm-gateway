"use client";

import { useEffect, useMemo, useState } from "react";
import { addressWith, go, useQuery, useWide } from "@/lib/browser";
import type { components } from "@/lib/api-types";
import type { Comparison, RunSummary } from "@/lib/evals";
import { ago } from "@/lib/format";
import { type Live, type Problem, useAsk, useLive } from "@/lib/live";
import type { Overview } from "@/lib/overview";
import type { RequestDetail as Detail, RequestSummary } from "@/lib/requests";
import { AdminShell, WhenLoaded } from "./admin-shell";
import { ComparisonView, nameOf, resultOf, Runs } from "./comparison";
import { HowToRun } from "./evaluations-page";
import { daysOf, OverviewView } from "./overview-view";
import { OverviewWaiting } from "./overview-waiting";
import { RequestDetail } from "./request-detail";
import { filtersOf, FIRST, MORE, RequestList } from "./request-list";
import { ListAndDetail, NoSuchRequest } from "./requests-page";
import { SettingsEditor } from "./settings-editor";
import { Track } from "./track";
import { Alone, ComparisonWaiting, EvaluationsWaiting, PanelWaiting, RequestsWaiting, SettingsWaiting } from "./waiting";

type RequestPage = components["schemas"]["RequestPage"];
type ProjectSettings = components["schemas"]["ProjectSettings"];

// --- Overview ------------------------------------------------------------------------------------

export function LiveOverview() {
  return (
    <AdminShell current="Overview" waiting={<OverviewWaiting />}>
      <OverviewNow />
    </AdminShell>
  );
}

function OverviewNow() {
  const live = useLive<Overview>(`/overview?days=${daysOf(useQuery())}`);
  return (
    <WhenLoaded live={live} waiting={<OverviewWaiting />}>
      {(overview) => <OverviewView overview={overview} />}
    </WhenLoaded>
  );
}

// --- Requests ------------------------------------------------------------------------------------

export function LiveRequests() {
  const query = useQuery();
  return (
    <AdminShell current="Requests" waiting={<Alone><RequestsWaiting /></Alone>}>
      <ListAndDetail list={<ListNow query={query} />}>
        {(wanted) => <DetailNow key={wanted} id={wanted} query={query} />}
      </ListAndDetail>
    </AdminShell>
  );
}

function ListNow({ query }: { query: URLSearchParams }) {
  const { days, kind, project, way } = filtersOf(query);
  const wanted = new URLSearchParams({ days });
  if (kind) wanted.set("kind", kind);
  if (project) wanted.set("project", project);
  if (way) {
    wanted.set("asked", way.from);
    wanted.set("ended_at", way.to);
  }
  // Hidden on a phone while one request is open. If the page was opened like that, it waits.
  const wide = useWide();
  const shown = wide || query.get("request") === null;
  const [needed, setNeeded] = useState(shown);
  if (shown && !needed) setNeeded(true);
  const live = useLive<RequestPage>(needed ? `/requests?${wanted}&limit=${FIRST}` : null, shown);
  return (
    <WhenLoaded live={live} waiting={<RequestsWaiting />}>
      {/* A new first page starts over, so the older rows that were added to the last one go. */}
      {(page, at) => <Rows key={at} first={page} at={at} query={query} wanted={wanted} />}
    </WhenLoaded>
  );
}

function Rows({
  first,
  at,
  query,
  wanted,
}: {
  first: RequestPage;
  at: number;
  query: URLSearchParams;
  wanted: URLSearchParams;
}) {
  const ask = useAsk();
  const [older, setOlder] = useState<{ rows: RequestSummary[]; next: string | null }>({ rows: [], next: first.next });
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const more = async () => {
    if (older.next === null) return;
    setBusy(true);
    setProblem(null);
    try {
      const page = await ask<RequestPage>("GET", `/requests?${wanted}&limit=${MORE}&before=${encodeURIComponent(older.next)}`);
      setOlder((before) => ({ rows: [...before.rows, ...page.requests], next: page.next }));
    } catch (error) {
      setProblem((error as Problem).message);
    }
    setBusy(false);
  };
  const page = { rows: [...first.requests, ...older.rows], kinds: first.kinds ?? {}, projects: first.projects ?? [] };
  return (
    <>
      <RequestList page={page} asOf={at} query={query} busy={busy} onMore={more} />
      {problem && (
        <p className="problem pb-10" role="alert">
          {problem}
        </p>
      )}
    </>
  );
}

function DetailNow({ id, query }: { id: string; query: URLSearchParams }) {
  const live = useLive<Detail>(`/requests/${encodeURIComponent(id)}`);
  if (live.problem && live.problem.code !== "unreachable") return <NoSuchRequest />;
  return (
    <WhenLoaded live={live} waiting={<PanelWaiting />}>
      {(request, at) => <RequestDetail request={request} asOf={at} opened={at} query={query} />}
    </WhenLoaded>
  );
}

// --- Evaluations ---------------------------------------------------------------------------------

export function LiveEvaluations() {
  return (
    <AdminShell current="Evaluations" waiting={<EvaluationsWaiting />}>
      <EvaluationsNow />
    </AdminShell>
  );
}

function EvaluationsNow() {
  const live = useLive<RunSummary[]>("/evals/runs");
  useWhileRunning(live);
  return <WhenLoaded live={live} waiting={<EvaluationsWaiting />}>{(runs, at) => <Compare runs={runs} at={at} />}</WhenLoaded>;
}

/**
 * The one thing that reloads by itself: a run in progress, while someone looks at it. The run uses
 * the database anyway. It ends when the run ends or waits, and pauses when the tab is hidden.
 */
function useWhileRunning({ data, at, busy, problem, refresh }: Live<RunSummary[]>) {
  const running = data?.some((run) => run.status === "running") ?? false;
  useEffect(() => {
    if (!running || busy || problem) return;
    const look = () => document.visibilityState === "visible" && refresh();
    const timer = setTimeout(look, 2_000);
    document.addEventListener("visibilitychange", look);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", look);
    };
  }, [running, busy, problem, at, refresh]);
}

/** Only runs of the same test messages can be compared, and only finished ones. */
function canCompare(run: RunSummary, other: RunSummary): boolean {
  return (
    run.id !== other.id &&
    run.project === other.project &&
    run.dataset === other.dataset &&
    run.dataset_version === other.dataset_version
  );
}

function Compare({ runs, at }: { runs: RunSummary[]; at: number }) {
  const query = useQuery();
  const finished = useMemo(() => runs.filter((run) => run.status === "finished" && run.prompt !== null), [runs]);
  const partnersOf = (run: RunSummary) => finished.filter((other) => canCompare(run, other));
  const pairable = finished.filter((run) => partnersOf(run).length > 0);
  const now = pairable.find(({ id }) => id === query.get("new")) ?? pairable[0];
  const partners = now ? partnersOf(now) : [];
  const old =
    partners.find(({ id }) => id === query.get("old")) ??
    partners.find((run) => Date.parse(run.created_at) < Date.parse(now!.created_at)) ??
    partners[0];
  const label = (run: RunSummary) =>
    `${nameOf(run)}: ${resultOf(run)}, ${ago(at - Date.parse(run.created_at))} (${run.project})`;

  return (
    <>
      {now && old ? (
        <>
          <div className="page pickers">
            <label>
              New run
              <span className="field field-wide">
                <select
                  value={now.id}
                  onChange={(event) => go(addressWith(query, { new: event.target.value, old: null }), { replace: true })}
                >
                  {pairable.map((run) => (
                    <option key={run.id} value={run.id}>
                      {label(run)}
                    </option>
                  ))}
                </select>
              </span>
            </label>
            <label>
              Compared with
              <span className="field field-wide">
                <select
                  value={old.id}
                  onChange={(event) =>
                    go(addressWith(query, { new: now.id, old: event.target.value }), { replace: true })
                  }
                >
                  {partners.map((run) => (
                    <option key={run.id} value={run.id}>
                      {label(run)}
                    </option>
                  ))}
                </select>
              </span>
            </label>
          </div>
          <Compared old={old.id} now={now.id} />
        </>
      ) : (
        <div className="page state">
          <Track end="waiting" />
          <h1 className="title">Evaluations</h1>
          <p className="statement">
            {runs.length === 0
              ? "No prompt has been tested yet. Run the same test messages with two versions of a prompt, and they appear here side by side."
              : "Nothing can be compared yet. That needs two finished runs of the same test messages."}
          </p>
        </div>
      )}
      <section className="page pb-16 pt-10" aria-labelledby="runs-title">
        <h2 id="runs-title" className="heading">
          All runs
        </h2>
        {runs.length === 0 ? <p className="mt-3 text-muted">None yet.</p> : <Runs runs={runs} asOf={at} />}
        <HowToRun />
        <p className="mt-3">
          <a href="/evaluations">
            See an example in the sample data
          </a>
        </p>
      </section>
    </>
  );
}

function Compared({ old, now }: { old: string; now: string }) {
  const ask = useAsk();
  const [found, setFound] = useState<{ for: string; comparison: Comparison | null; problem: string | null }>({
    for: "",
    comparison: null,
    problem: null,
  });
  // Finished runs never change, so a refresh of the list does not load this again.
  const wanted = `old=${old}&new=${now}`;
  useEffect(() => {
    let current = true;
    ask<Comparison>("GET", `/evals/compare?${wanted}`).then(
      (comparison) => current && setFound({ for: wanted, comparison, problem: null }),
      (problem: Problem) => current && setFound({ for: wanted, comparison: null, problem: problem.message }),
    );
    return () => {
      current = false;
    };
  }, [wanted, ask]);
  const [opened] = useState(() => Date.now());
  if (found.problem && found.for === wanted) {
    return (
      <p className="page problem page-top" role="alert">
        {found.problem}
      </p>
    );
  }
  if (!found.comparison) return <ComparisonWaiting />;
  return (
    <div className={found.for === wanted ? undefined : "loading-again"}>
      <ComparisonView comparison={found.comparison} asOf={opened} />
    </div>
  );
}

// --- Settings ------------------------------------------------------------------------------------

export function LiveSettings() {
  return (
    <AdminShell current="Settings" waiting={<SettingsWaiting />}>
      <SettingsNow />
    </AdminShell>
  );
}

function SettingsNow() {
  const live = useLive<ProjectSettings[]>("/projects");
  return (
    <WhenLoaded live={live} waiting={<SettingsWaiting />}>
      {(projects, at) => <SettingsEditor projects={projects} asOf={at} onChanged={live.refresh} />}
    </WhenLoaded>
  );
}
