import { type KeyboardEvent, useMemo, useState } from "react";
import { count, duration, exactMoney } from "@/lib/format";
import { CACHE, type Label, layOut, LINE, type LineKey, type MapLayout, type Mark, type Point, REFUSED } from "@/lib/map-layout";
import { type LineUse, networkOf, type Overview } from "@/lib/overview";
import { useBase } from "@/lib/site";

/**
 * All requests of a period as one map, with a table of its lines next to it. Each line is as thick
 * as the number of requests that took it. Pointing at a line, in either of them, shows it alone.
 */
export function NetworkMap({ overview }: { overview: Overview }) {
  const network = useMemo(() => networkOf(overview), [overview]);
  const apps = overview.projects.length;
  const wide = useMemo(() => layOut(network, apps, false), [network, apps]);
  const tall = useMemo(() => layOut(network, apps, true), [network, apps]);
  const [pointed, setPointed] = useState<LineKey | null>(null);
  const [kept, setKept] = useState<LineKey | null>(null);
  const shown = pointed ?? kept;
  const choice: Choice = {
    shown,
    kept,
    point: setPointed,
    keep: (key) => setKept((before) => (before === key ? null : key)),
  };
  const lines = wide.ways.map(({ key, name }) => ({ key, name, use: useOf(overview, key) }));

  return (
    <div className="network-parts">
      <Drawing layout={wide} days={overview.days} choice={choice} lines={lines} />
      <Drawing layout={tall} days={overview.days} choice={choice} lines={lines} />
      <div className="lines">
        <table>
          <caption className="sr-only">Every line of the map</caption>
          <thead>
            <tr>
              <th scope="col">Ended at</th>
              <th scope="col">Requests</th>
              <th scope="col">Cost</th>
              <th scope="col">Half within</th>
            </tr>
          </thead>
          <tbody onPointerLeave={() => setPointed(null)}>
            {lines.map(({ key, name, use }) => (
              <tr key={key} className={key === shown ? "line-chosen" : undefined} onPointerEnter={() => setPointed(key)}>
                <th scope="row">
                  <svg viewBox="0 0 24 8" aria-hidden="true" focusable="false">
                    <path className={`line line-${lineClass(key)}`} d="M0 4H24" />
                  </svg>
                  {name}
                </th>
                <td>{count(use?.requests ?? 0)}</td>
                <td>{exactMoney(use?.cost_usd ?? "0")}</td>
                <td>{use && key !== REFUSED ? duration(use.p50_ms) : "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="line-story" aria-live="polite">
          {shown === null ? "Choose a line to follow it alone." : storyOf(shown, overview, lines)}
        </p>
      </div>
    </div>
  );
}

interface Choice {
  shown: LineKey | null;
  kept: LineKey | null;
  point: (key: LineKey | null) => void;
  keep: (key: LineKey) => void;
}

interface OneLine {
  key: LineKey;
  name: string;
  use: LineUse | undefined;
}

const useOf = ({ lines }: Overview, key: LineKey) =>
  lines.find(({ cached, provider }) => (key === CACHE ? cached : !cached && provider === (key === REFUSED ? null : key)));

const KNOWN = ["gemini", "groq", "mock", CACHE];
const lineClass = (key: LineKey) => (key === REFUSED ? "none" : KNOWN.includes(key) ? key : "other");

/** What happened on one line, in a sentence or two. */
function storyOf(key: LineKey, overview: Overview, lines: OneLine[]): string {
  const one = lines.find((line) => line.key === key);
  if (!one?.use) return "No request ended here in this time.";
  const { requests, cost_usd, p50_ms, p95_ms } = one.use;
  const many = (value: number) => `${count(value)} ${value === 1 ? "request" : "requests"}`;
  const time = `Half were done within ${duration(p50_ms)}, and 95% within ${duration(p95_ms)}.`;
  if (key === REFUSED) return `Refused: ${many(requests)}, before any provider was asked. That cost nothing.`;
  if (key === CACHE) return `Cache: ${many(requests)}, which cost nothing and saved ${exactMoney(overview.saved_usd)}. ${time}`;
  const lane = networkOf(overview).lanes.find(({ provider }) => provider === key);
  const came = overview.routes.filter((route) => route.ended_at === key && route.asked !== key && route.kind !== "cached");
  const saved = came.reduce((sum, route) => sum + (route.kind === "fallback" ? route.requests : 0), 0);
  const switched = lane?.arrived ?? 0;
  const arrived =
    switched > 0 ? ` ${count(switched)} of them switched to it, and it answered ${saved === switched ? "all" : count(saved)} of those.` : "";
  const gone = lane?.left.map(({ to, requests }) => ` ${count(requests)} more began here and went on to ${to}.`).join("") ?? "";
  return `${one.name}: ${many(requests)} for ${exactMoney(cost_usd)}. ${time}${arrived}${gone}`;
}

function Drawing({ layout, days, choice, lines }: { layout: MapLayout; days: number; choice: Choice; lines: OneLine[] }) {
  const { down, strands, labels, marks, ways } = layout;
  const at = ([along, across]: Point) => (down ? `${round(across)} ${round(along)}` : `${round(along)} ${round(across)}`);
  const path = (points: Point[]) => `M${points.map(at).join("L")}`;
  const { shown, kept, point, keep } = choice;

  return (
    <svg
      className={down ? "network network-tall" : "network network-wide"}
      viewBox={`0 0 ${layout.size[0]} ${layout.size[1]}`}
      role="group"
      aria-label="Where the requests went"
    >
      {strands.map(({ id, key, line, points, width, bridge }) => (
        <g key={id} className={shown !== null && shown !== key ? "faded" : undefined}>
          {bridge && <path className="bridge" d={path(points)} strokeWidth={round(width + 5)} />}
          <path className={`strand line-${line}`} data-line={key} d={path(points)} strokeWidth={round(width)} />
        </g>
      ))}
      {ways.map(({ key, name, points, width }) => {
        const use = lines.find((line) => line.key === key)?.use;
        return (
          <path
            key={key}
            className="way"
            d={path(points)}
            strokeWidth={round(Math.max(width + 10, 26))}
            role="button"
            tabIndex={0}
            aria-pressed={kept === key}
            aria-label={`Follow ${name}: ${count(use?.requests ?? 0)} requests, ${exactMoney(use?.cost_usd ?? "0")}`}
            onPointerEnter={(event) => event.pointerType === "mouse" && point(key)}
            onPointerLeave={() => point(null)}
            onFocus={(event) => event.currentTarget.matches(":focus-visible") && point(key)}
            onBlur={() => point(null)}
            onClick={() => keep(key)}
            onKeyDown={(event: KeyboardEvent) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                keep(key);
              }
            }}
          />
        );
      })}
      {marks.map((mark) => (
        <OneMark key={mark.id} mark={mark} down={down} />
      ))}
      {labels.map((label) => (
        <OneLabel key={label.id} label={label} days={days} />
      ))}
    </svg>
  );
}

const round = (value: number) => Math.round(value * 10) / 10;

function OneLabel({ label: { text, x, y, anchor, look, link, number }, days }: { label: Label; days: number }) {
  const base = useBase();
  const words = (
    <text className={`map-${look}`} x={round(x)} y={round(y)} textAnchor={anchor}>
      {text}
    </text>
  );
  return (
    <g>
      {number !== undefined && (
        <text className="map-number" x={round(x)} y={round(y - LINE)} textAnchor={anchor}>
          {number}
        </text>
      )}
      {link ? <a href={`${base}/requests?${new URLSearchParams({ days: String(days), ...link })}`}>{words}</a> : words}
    </g>
  );
}

function OneMark({ mark: { kind, x, y, width = 0 }, down }: { mark: Mark; down: boolean }) {
  switch (kind) {
    case "failed":
      return (
        <g className="stop-failed">
          <circle cx={round(x)} cy={round(y)} r={9} />
          <path d={`M${round(x - 4)} ${round(y - 4)}l8 8m0 -8l-8 8`} />
        </g>
      );
    case "cancelled":
      return <path className="stop-cancelled" d={`M${round(x - 7)} ${round(y)}h14`} />;
    default: {
      // The sign for a station where several lines stop.
      const [w, h] = down ? [width + 14, 20] : [20, width + 14];
      return (
        <rect
          className={kind === "start" ? "pill pill-open" : "pill"}
          x={round(x - w / 2)}
          y={round(y - h / 2)}
          width={round(w)}
          height={round(h)}
          rx={10}
        />
      );
    }
  }
}
