import type { ReactNode } from "react";
import { count } from "@/lib/format";
import { type Network, networkOf, type Overview } from "@/lib/overview";
import type { Line } from "@/lib/requests";
import { useBase } from "@/lib/site";

/**
 * All requests of a period as one map. Each line is as thick as the number of requests that took it.
 *
 * It is drawn twice, to the right for wide screens and downwards for phones, from the same numbers.
 * `along` is the direction of travel and `across` is the other one.
 */
interface Shape {
  className: string;
  size: [number, number];
  down: boolean;
  trunk: number; // where the common line runs
  cache: number; // where the cache's line runs
  gap: number; // between two providers
  thick: number; // all requests together
  start: number;
  refuse: number;
  split: number;
  switch: number;
  fail: number;
  turn: number; // how far a failure leaves the line
  end: number;
}

const WIDE: Shape = {
  className: "network network-wide",
  size: [1120, 400],
  down: false,
  trunk: 196,
  cache: 62,
  gap: 134,
  thick: 72,
  start: 24,
  refuse: 208,
  split: 250,
  switch: 520,
  fail: 640,
  turn: 34,
  end: 880,
};
const TALL: Shape = {
  className: "network network-tall",
  size: [354, 566],
  down: true,
  trunk: 158,
  cache: 44,
  gap: 124,
  thick: 52,
  start: 74,
  refuse: 112,
  split: 142,
  switch: 276,
  fail: 344,
  turn: 28,
  end: 482,
};

/** 1,234 becomes 1.2K, because there is little room between the lines of the narrow map. */
const short = (requests: number) =>
  requests.toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 1 });

type Point = [along: number, across: number];

export function NetworkMap({ overview }: { overview: Overview }) {
  const network = networkOf(overview);
  return (
    <>
      <Drawing shape={WIDE} network={network} days={overview.days} apps={overview.projects.length} />
      <Drawing shape={TALL} network={network} days={overview.days} apps={overview.projects.length} />
    </>
  );
}

function Drawing({ shape, network, days, apps }: { shape: Shape; network: Network; days: number; apps: number }) {
  const base = useBase();
  const { down } = shape;
  const thick = (requests: number) =>
    requests === 0 ? 0 : Math.max(3, (requests / Math.max(network.total, 1)) * shape.thick);
  const at = ([along, across]: Point) => (down ? `${across} ${along}` : `${along} ${across}`);
  const path = (points: Point[]) => `M${points.map(at).join("L")}`;
  const place = (along: number, across: number) => (down ? { x: across, y: along } : { x: along, y: across });
  const link = (kind: string) => `${base}/requests?days=${days}&show=${kind}`;

  // Next to each other in the common line, with a small gap, as lines share a track on a real map.
  const strands: { key: string; line: Line | "cache" | "none"; requests: number; lane?: number }[] = [
    { key: "cache", line: "cache" as const, requests: network.cached },
    ...network.lanes.map((lane, index) => ({
      key: lane.name,
      line: lane.line,
      requests: lane.asked,
      lane: index,
    })),
    { key: "refused", line: "none" as const, requests: network.refused },
  ].filter(({ requests }) => requests > 0);
  const width = strands.reduce((total, { requests }) => total + thick(requests) + 2, -2);
  let edge = shape.trunk - width / 2;
  const placed = strands.map((strand) => {
    const middle = edge + thick(strand.requests) / 2;
    edge += thick(strand.requests) + 2;
    return { ...strand, middle };
  });

  // The first provider's line goes straight on, and the others turn away from it.
  const firstLane = placed.find(({ lane }) => lane !== undefined);
  const laneAt = (index: number) =>
    (firstLane ? firstLane.middle - firstLane.lane! * shape.gap : shape.trunk) + index * shape.gap;

  const drawn: ReactNode[] = [];
  const stops: ReactNode[] = [];
  const cacheEnd = shape.split + Math.abs(shape.trunk - shape.cache) + (down ? 12 : 40);

  for (const { key, line, requests, lane, middle } of placed) {
    if (key === "refused") {
      const stop = shape.refuse;
      drawn.push(<path key={key} className="strand line-none" d={path([[shape.start, middle], [stop, middle]])} strokeWidth={thick(requests)} />);
      const { x, y } = place(stop, middle);
      stops.push(
        <g key={key}>
          <Cross x={x} y={y} />
          <a href={link("failed")}>
            <text className="map-note" x={down ? x + 16 : x} y={down ? y + 5 : y + 30} textAnchor={down ? "start" : "middle"}>
              {count(requests)} refused
            </text>
          </a>
        </g>,
      );
      continue;
    }
    const to = lane === undefined ? shape.cache : laneAt(lane);
    const turned = shape.split + Math.abs(to - middle);
    const until = key === "cache" ? cacheEnd : shape.switch;
    drawn.push(
      <path
        key={key}
        className={`strand line-${line}`}
        d={path([[shape.start, middle], [shape.split, middle], [turned, to], [until, to]])}
        strokeWidth={thick(requests)}
      />,
    );
    if (key === "cache") {
      stops.push(
        <Ending key={key} shape={shape} along={cacheEnd} across={to} width={thick(requests)} requests={requests}>
          <a href={link("cached")}>{down ? "cached" : "from the cache"}</a>
        </Ending>,
      );
    }
  }

  network.lanes.forEach((lane, index) => {
    const across = laneAt(index);
    const top = across - thick(lane.asked) / 2;
    const gone = lane.left.reduce((total, { requests }) => total + requests, 0);
    const own = lane.asked - gone;
    // What stays keeps to the far side, so that whoever leaves does not have to cross it.
    const mine = lane.asked > 0 ? top + thick(own) / 2 : across;
    if (own > 0) {
      drawn.push(
        <path key={`${lane.name}-own`} className={`strand line-${lane.line}`} d={path([[shape.switch - 1, mine], [shape.end, mine]])} strokeWidth={thick(own)} />,
      );
    }

    let leaving = top + thick(lane.asked);
    for (const { to, provider, requests } of lane.left) {
      const target = network.lanes.findIndex(({ name }) => name === to);
      const other = network.lanes[target]!;
      const from = leaving - thick(requests) / 2;
      leaving -= thick(requests);
      const side = target > index ? -1 : 1;
      const into = laneAt(target) + side * (thick(other.asked) / 2 + thick(requests) / 2 + 2);
      const drop = Math.abs(into - from);
      drawn.push(
        <path
          key={`${lane.name}-${to}`}
          className={`strand line-${other.line}`}
          d={path([[shape.switch, from], [shape.switch + drop, into], [shape.end, into]])}
          strokeWidth={thick(requests)}
        />,
      );
      const change = place(shape.switch, from);
      const label = down
        ? place(shape.switch + drop + 20, from + 7)
        : place(shape.switch + drop / 2 + 18, from + drop / 2 + 2);
      stops.push(
        <g key={`${lane.name}-${to}`}>
          <Cross {...change} />
          {/* Not only fallbacks: the other provider can fail as well. */}
          <a href={`${base}/requests?days=${days}&from=${lane.provider}&to=${provider}`}>
            <text className="map-note" {...label}>
              {down ? (
                `${short(requests)} switched`
              ) : (
                `${count(requests)} switched when ${lane.name} failed`
              )}
            </text>
          </a>
        </g>,
      );
    }

    // Failures leave the line on the outer side: up from the first line, down from the last.
    const outward = index === network.lanes.length - 1 && index > 0 ? 1 : -1;
    const outer = mine + (outward * thick(own)) / 2;
    [
      { requests: lane.failed, label: "failed", kind: "failed", status: "error" as const },
      { requests: lane.cancelled, label: "hung up", kind: "cancelled", status: "cancelled" as const },
    ]
      .filter(({ requests }) => requests > 0)
      .forEach(({ requests, label, kind, status }, position) => {
        const along = shape.fail + position * (down ? 58 : 118);
        const tip = place(along + shape.turn, outer + outward * shape.turn);
        drawn.push(
          <path
            key={`${lane.name}-${kind}`}
            className={`strand line-${lane.line}`}
            d={path([[along, outer - outward], [along + shape.turn, outer + outward * shape.turn]])}
            strokeWidth={Math.min(thick(requests), 8)}
          />,
        );
        stops.push(
          <g key={`${lane.name}-${kind}`}>
            {status === "error" ? <Cross {...tip} /> : <path className="stop-cancelled" d={`M${tip.x - 7} ${tip.y}h14`} />}
            <a href={link(kind)}>
              <text
                className="map-note"
                x={down ? tip.x - outward * 18 : tip.x + 16}
                y={down ? tip.y + 26 : tip.y + 5}
                textAnchor={down && outward < 0 ? "end" : "start"}
              >
                {down ? short(requests) : count(requests)} {label}
              </text>
            </a>
          </g>,
        );
      });

    const total = thick(own) + (lane.arrived > 0 ? thick(lane.arrived) + 2 : 0);
    const centre = lane.arrived > 0 && index > 0 ? mine - (thick(lane.arrived) + 2) / 2 : mine;
    stops.push(
      <Ending key={`${lane.name}-end`} shape={shape} along={shape.end} across={centre} width={total} requests={lane.answered}>
        {down ? "by" : "answered by"} {lane.name}
      </Ending>,
    );
  });

  const origin = place(shape.start, shape.trunk);
  // As big as it needs to be for this many providers.
  const more = (network.lanes.length - 2) * shape.gap;
  const [wide, high] = [shape.size[0] + (down ? Math.max(0, more) : 0), shape.size[1] + (down ? 0 : Math.max(-shape.gap, more))];
  return (
    <svg className={shape.className} viewBox={`0 0 ${wide} ${high}`} role="group" aria-label="Where the requests went">
      {drawn}
      <Pill shape={shape} along={shape.start} across={shape.trunk} width={width} open />
      <text className="map-number" x={down ? origin.x : origin.x - 12} y={down ? 26 : shape.trunk - width / 2 - 46} textAnchor={down ? "middle" : "start"}>
        {count(network.total)} {network.total === 1 ? "request" : "requests"}
      </text>
      <text className="map-note" x={down ? origin.x : origin.x - 12} y={down ? 51 : shape.trunk - width / 2 - 23} textAnchor={down ? "middle" : "start"}>
        from {apps} {apps === 1 ? "app" : "apps"}
      </text>
      {stops}
    </svg>
  );
}

/** Where a line ends, with how many requests got there. */
function Ending({
  shape,
  along,
  across,
  width,
  requests,
  children,
}: {
  shape: Shape;
  along: number;
  across: number;
  width: number;
  requests: number;
  children: ReactNode;
}) {
  const x = shape.down ? across : along + 26;
  const y = shape.down ? along + 42 : across + 2;
  const anchor = shape.down ? "middle" : "start";
  return (
    <g>
      <Pill shape={shape} along={along} across={across} width={width} />
      <text className="map-number" x={x} y={y} textAnchor={anchor}>
        {count(requests)}
      </text>
      <text className="map-note" x={x} y={y + (shape.down ? 25 : 21)} textAnchor={anchor}>
        {children}
      </text>
    </g>
  );
}

/** The sign for a station where several lines stop. */
function Pill({ shape, along, across, width, open = false }: { shape: Shape; along: number; across: number; width: number; open?: boolean }) {
  const long = width + 14;
  const [w, h] = shape.down ? [long, 20] : [20, long];
  const [x, y] = shape.down ? [across, along] : [along, across];
  return <rect className={open ? "pill pill-open" : "pill"} x={x - w / 2} y={y - h / 2} width={w} height={h} rx={10} />;
}

function Cross({ x, y }: { x: number; y: number }) {
  return (
    <g className="stop-failed">
      <circle cx={x} cy={y} r={9} />
      <path d={`M${x - 4} ${y - 4}l8 8m0 -8l-8 8`} />
    </g>
  );
}
