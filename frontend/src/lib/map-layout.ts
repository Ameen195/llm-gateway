import { count } from "./format";
import type { Lane, Network } from "./overview";
import type { Line } from "./requests";

/**
 * Where everything on the network map goes. It is worked out twice from the same numbers: to the
 * right for wide screens, and downwards for phones. `along` is the direction of travel, and `across`
 * is the other one.
 *
 * Nothing here has a fixed height. A line gets the room that its own labels need, so there is no gap
 * for a failure that did not happen.
 */
export type Point = [along: number, across: number];

/** One line of the map: the cache, a provider, or the requests that never got to one. */
export type LineKey = string;
export const CACHE = "cache";
export const REFUSED = "refused";

export interface Strand {
  id: string;
  key: LineKey;
  line: Line | "cache" | "none";
  points: Point[];
  width: number;
  /** It passes over another line, so it gets an edge in the colour of the ground, like a bridge. */
  bridge?: boolean;
}

export interface Label {
  id: string;
  text: string;
  x: number;
  y: number;
  anchor: "start" | "middle" | "end";
  look: "number" | "note" | "name";
  /** A big number just above the text. */
  number?: string;
  /** What the link asks the request list for. */
  link?: Record<string, string>;
}

export interface Mark {
  id: string;
  kind: "failed" | "cancelled" | "end" | "start";
  x: number;
  y: number;
  /** How thick the lines are that stop here. */
  width?: number;
}

export interface MapLayout {
  down: boolean;
  size: [width: number, height: number];
  strands: Strand[];
  labels: Label[];
  marks: Mark[];
  /** The whole way of each line, to point at. */
  ways: { key: LineKey; name: string; points: Point[]; width: number }[];
}

/** From a number to the words under it. */
export const LINE = 22;

/** 1,234 becomes 1.2K, because there is little room between the lines of the narrow map. */
const short = (requests: number) =>
  requests.toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 1 });

/**
 * Lines that exchange requests lie next to each other, so that nothing has to cross a third one. With
 * at most a handful of providers, trying every order is the simplest way to find the best.
 */
export function inOrder(lanes: Lane[]): Lane[] {
  const crossed = (order: Lane[]) =>
    order.reduce(
      (total, lane, index) =>
        total +
        lane.left.reduce((sum, { provider, requests }) => {
          const target = order.findIndex((other) => other.provider === provider);
          return sum + requests * (Math.abs(target - index) - 1);
        }, 0),
      0,
    );
  const orders = (rest: Lane[]): Lane[][] =>
    rest.length < 2 ? [rest] : rest.flatMap((one, index) => orders(rest.toSpliced(index, 1)).map((more) => [one, ...more]));
  if (lanes.length > 5) return lanes;
  return orders(lanes).reduce((best, order) => (crossed(order) < crossed(best) ? order : best));
}

export function layOut(network: Network, apps: number, down: boolean): MapLayout {
  const lanes = inOrder(network.lanes);
  const thickest = down ? 52 : 104; // all requests together
  const thick = (requests: number) =>
    requests === 0 ? 0 : Math.max(3, (requests / Math.max(network.total, 1)) * thickest);
  const place = ([along, across]: Point) => (down ? { x: across, y: along } : { x: along, y: across });

  const strands: Strand[] = [];
  const labels: Label[] = [];
  const marks: Mark[] = [];
  const ways: MapLayout["ways"] = [];

  // --- Across: the common line, then one lane for each provider, as close as their labels allow ---

  const cache = thick(network.cached);
  const switches = (lane: Lane | undefined, other: Lane | undefined) =>
    !!lane && !!other && [lane, other].some((one, i) => one.left.some(({ provider }) => provider === [other, lane][i]!.provider));
  const arriving = lanes.map((lane, index) => {
    const from = (above: boolean) =>
      lanes.reduce((sum, other, at) => {
        const requests = other.left.find(({ provider }) => provider === lane.provider)?.requests ?? 0;
        return requests > 0 && at < index === above ? sum + thick(requests) + 2 : sum;
      }, 0);
    return { above: from(true), below: from(false) };
  });
  const troubled = (lane: Lane) => lane.failed + lane.cancelled > 0;

  const tops: number[] = [];
  const middleOf = (index: number) => tops[index]! + thick(lanes[index]!.asked) / 2;
  const cacheAt = down ? 44 : 32 + cache / 2;
  let next = down ? 0 : (cache > 0 ? cache + 2 : 0) + 64;
  lanes.forEach((lane, index) => {
    if (down) {
      // The labels stand between the columns, so what arrives there pushes the next one away.
      const strandsWidth = cache + thick(network.refused) + lanes.reduce((sum, one) => sum + thick(one.asked) + 2, 0);
      const first = 158 - strandsWidth / 2 + (cache > 0 ? cache + 2 : 0);
      const between = 124 + arriving[index]!.above + (arriving[index - 1]?.below ?? 0);
      tops.push(index === 0 ? first : middleOf(index - 1) + between - thick(lane.asked) / 2);
      return;
    }
    next += arriving[index]!.above;
    tops.push(next);
    const bottom = next + thick(lane.asked) + arriving[index]!.below;
    const room = switches(lane, lanes[index + 1]) || (index > 0 && troubled(lane)) ? 76 : 44;
    next = Math.max(bottom + room, next + thick(lane.asked) / 2 + 60);
  });

  // --- Along: only as far as something happens ---

  const farthest = Math.max(0, ...lanes.map((_, index) => Math.abs(middleOf(index) - middleOf(0))));
  const anySwitch = network.switched > 0;
  const both = lanes.some((lane, index) => lane.left.some(({ provider }) => lanes.findIndex((one) => one.provider === provider) < index)) &&
    lanes.some((lane, index) => lane.left.some(({ provider }) => lanes.findIndex((one) => one.provider === provider) > index));
  const anyTrouble = lanes.some(troubled);
  // Then a line has two things below it, and the failures have to stand after the switch.
  const crowded = both || lanes.some((lane, index) => index > 0 && troubled(lane) && lane.left.length > 0);
  const start = down ? 74 : 14;
  const refuse = down ? 112 : 176;
  const split = down ? (network.refused > 0 ? 142 : 104) : 216;
  const turnedOff = split + farthest;
  const change = down ? turnedOff + 34 : 470;
  const changeBack = down ? change + 34 : 616;
  const trouble = down ? (anySwitch ? change + (both ? 236 : crowded ? 184 : 72) : change) : crowded ? 776 : 660;
  const end = down ? (anyTrouble ? trouble + 100 : anySwitch ? change + 150 : turnedOff + 60) : 890;
  const turn = down ? 28 : 34; // how far a failure leaves the line

  // --- The common line, in the order in which the lines leave it ---

  let edge = (tops[0] ?? (down ? 158 : next)) - (cache > 0 ? cache + 2 : 0);
  const trunkTop = edge;
  if (cache > 0) {
    const middle = edge + cache / 2;
    const turned = split + Math.abs(cacheAt - middle);
    const until = turned + (down ? 12 : 128);
    const points: Point[] = [[start, middle], [split, middle], [turned, cacheAt], [until, cacheAt]];
    strands.push({ id: "cache", key: CACHE, line: "cache", points, width: cache });
    ways.push({ key: CACHE, name: "Cache", points, width: cache });
    ending("cache", [until, cacheAt], cache, network.cached, down ? "cached" : "from the cache", { show: "cached" });
    if (!down) labels.push({ id: "cache-name", text: "Cache", ...place([turned + 12, cacheAt - cache / 2 - 8]), anchor: "start", look: "name" });
    edge += cache + 2;
  }
  const inTrunk = lanes.map((lane) => {
    const middle = edge + thick(lane.asked) / 2;
    if (lane.asked > 0) edge += thick(lane.asked) + 2;
    return middle;
  });
  if (network.refused > 0) {
    const width = thick(network.refused);
    const middle = edge + width / 2;
    edge += width + 2;
    const points: Point[] = [[start, middle], [refuse, middle]];
    const tip = place([refuse, middle]);
    strands.push({ id: "refused", key: REFUSED, line: "none", points, width });
    ways.push({ key: REFUSED, name: "Refused", points, width });
    marks.push({ id: "refused", kind: "failed", ...tip });
    labels.push({
      id: "refused",
      text: `${count(network.refused)} refused`,
      x: down ? tip.x + 16 : tip.x,
      y: down ? tip.y + 5 : tip.y + 29,
      anchor: down ? "start" : "middle",
      look: "note",
      link: { show: "failed" },
    });
  }
  const trunk = Math.max(edge - 2 - trunkTop, 3);
  const origin = place([start, trunkTop + trunk / 2]);
  marks.push({ id: "start", kind: "start", ...origin, width: trunk });
  labels.push(
    {
      id: "total",
      text: `${count(network.total)} ${network.total === 1 ? "request" : "requests"}`,
      x: down ? origin.x : 2,
      y: down ? 26 : trunkTop - 38,
      anchor: down ? "middle" : "start",
      look: "number",
    },
    {
      id: "apps",
      text: `from ${apps} ${apps === 1 ? "app" : "apps"}`,
      x: down ? origin.x : 2,
      y: down ? 51 : trunkTop - 16,
      anchor: down ? "middle" : "start",
      look: "note",
    },
  );

  // --- Each provider's line ---

  const arrivedAbove = lanes.map(() => 0);
  const arrivedBelow = lanes.map(() => 0);
  const moves: { from: number; to: number; requests: number; at: number }[] = [];
  const own = lanes.map((lane, index) => {
    // Who goes up leaves from the upper edge, and who goes down from the lower one. What stays is
    // between them. Whoever goes farthest is on the outside, so that the others are not in the way.
    const targets = lane.left.map(({ provider, requests }) => ({
      to: lanes.findIndex((other) => other.provider === provider),
      requests,
    }));
    let top = tops[index]!;
    for (const { to, requests } of targets.filter((one) => one.to < index).sort((a, b) => a.to - b.to)) {
      moves.push({ from: index, to, requests, at: top + thick(requests) / 2 });
      top += thick(requests);
    }
    let bottom = tops[index]! + thick(lane.asked);
    for (const { to, requests } of targets.filter((one) => one.to > index).sort((a, b) => b.to - a.to)) {
      moves.push({ from: index, to, requests, at: bottom - thick(requests) / 2 });
      bottom -= thick(requests);
    }
    return { top, bottom: Math.max(top, bottom) };
  });
  // All that ends on a line's place, with who arrived above and below it.
  const spanOf = (index: number) => ({
    top: arriving[index]!.above > 0 ? tops[index]! - arriving[index]!.above : own[index]!.top,
    bottom: arriving[index]!.below > 0 ? tops[index]! + thick(lanes[index]!.asked) + arriving[index]!.below : own[index]!.bottom,
  });

  lanes.forEach((lane, index) => {
    const lies = middleOf(index);
    const turned = split + Math.abs(lies - inTrunk[index]!);
    const points: Point[] = [];
    if (lane.asked > 0) {
      points.push([start, inTrunk[index]!], [split, inTrunk[index]!], [turned, lies]);
      // It gets thinner exactly where requests leave it: first those that go down, then those that go up.
      const { top, bottom } = own[index]!;
      const full = { top: tops[index]!, bottom: tops[index]! + thick(lane.asked) };
      const cuts = [
        { at: turned, ...full },
        ...(bottom < full.bottom ? [{ at: change, top: full.top, bottom }] : []),
        ...(top > full.top ? [{ at: changeBack, top, bottom }] : []),
      ];
      cuts.forEach((cut, part) => {
        const width = cut.bottom - cut.top;
        if (width < 0.5) return;
        const middle = (cut.top + cut.bottom) / 2;
        const until = cuts[part + 1]?.at ?? end;
        strands.push({
          id: `${lane.provider}-${part}`,
          key: lane.provider,
          line: lane.line,
          points: part === 0 ? [...points, [until, middle]] : [[cut.at - 1, middle], [until, middle]],
          width,
        });
      });
      points.push([end, lies]);
    }
    ways.push({
      key: lane.provider,
      name: lane.name,
      points: points.length > 0 ? points : [[change + 90, lies], [end, lies]],
      width: Math.max(thick(lane.asked), thick(lane.arrived)),
    });
    if (lane.asked === 0) return; // Its line begins where another one ends, and gets its name there.
    // On a phone the lines for the others pass on the right at first. The name waits until they have.
    const beside = tops[index]! + thick(lane.asked) + 9;
    const passing = lanes.findIndex((other, at) => at > index && other.asked > 0);
    const clear =
      passing < 0
        ? turned + 24
        : Math.max(turned + 24, split + beside + lane.name.length * 10 + 26 + thick(lanes[passing]!.asked) * 0.75 - inTrunk[passing]!);
    labels.push({
      id: `${lane.provider}-name`,
      text: lane.name,
      ...(down
        ? place([clear, beside])
        : place([Math.max(turned, split + 32) + 14, tops[index]! - 8])),
      anchor: "start",
      look: "name",
    });
  });

  // The nearest neighbour arrives on the inside, for the same reason.
  const named = new Set<number>();
  moves.sort((a, b) => Math.abs(a.to - a.from) - Math.abs(b.to - b.from));
  for (const { from, to, requests, at } of moves) {
    const lane = lanes[from]!;
    const target = lanes[to]!;
    const width = thick(requests);
    const fromAbove = from < to;
    const taken = fromAbove ? arrivedAbove : arrivedBelow;
    const into = fromAbove ? tops[to]! - 2 - taken[to]! - width / 2 : tops[to]! + thick(target.asked) + 2 + taken[to]! + width / 2;
    taken[to]! += width + 2;
    const leaves = fromAbove ? change : changeBack;
    const drop = Math.abs(into - at);
    strands.push({
      id: `${lane.provider}-${target.provider}`,
      key: target.provider,
      line: target.line,
      points: [[leaves, at], [leaves + drop, into], [end, into]],
      width,
      bridge: Math.abs(to - from) > 1 || both,
    });
    marks.push({ id: `${lane.provider}-${target.provider}`, kind: "failed", ...place([leaves, at]) });
    const half = fromAbove ? drop / 2 : -drop / 2;
    if (target.asked === 0 && !named.has(to)) {
      named.add(to);
      const upper = into - width / 2;
      labels.push({
        id: `${target.provider}-name`,
        text: target.name,
        ...(down ? place([leaves + drop + 44, into + width / 2 + 9]) : place([leaves + drop + width / 2 + 14, upper - 8])),
        anchor: "start",
        look: "name",
      });
    }
    labels.push({
      id: `${lane.provider}-${target.provider}`,
      text: down ? `${short(requests)} switched` : both ? `${count(requests)} switched` : `${count(requests)} switched when ${lane.name} failed`,
      ...(down
        ? // Below both slanted lines, and beside everything that runs along the left one.
          place([
            (both ? changeBack : change) + drop + 20 + (fromAbove ? 0 : 24),
            Math.max(tops[Math.min(from, to)]! + thick(lanes[Math.min(from, to)]!.asked) + arriving[Math.min(from, to)]!.below, 0) + 8,
          ])
        : place([leaves + drop / 2 + width * 0.75 + 16, at + half + (fromAbove ? 2 : 12)])),
      anchor: "start",
      look: "note",
      // Not only fallbacks: the other provider can fail as well.
      link: { from: lane.provider, to: target.provider },
    });
  }

  lanes.forEach((lane, index) => {
    // Failures leave on the outer side: up from the first line, and down from the others.
    const outward = index === 0 ? -1 : 1;
    const span = spanOf(index);
    const anchorAt = outward < 0 ? span.top : span.bottom;
    [
      { requests: lane.failed, label: "failed", kind: "failed" as const },
      { requests: lane.cancelled, label: "hung up", kind: "cancelled" as const },
    ]
      .filter(({ requests }) => requests > 0)
      .forEach(({ requests, label, kind }, position) => {
        const along = trouble + position * (down ? 58 : 104);
        const tip = place([along + turn, anchorAt + outward * turn]);
        strands.push({
          id: `${lane.provider}-${kind}`,
          key: lane.provider,
          line: lane.line,
          points: [[along, anchorAt - outward], [along + turn, anchorAt + outward * turn]],
          width: Math.min(thick(requests), 8),
        });
        marks.push({ id: `${lane.provider}-${kind}`, kind, ...tip });
        labels.push({
          id: `${lane.provider}-${kind}`,
          text: `${down ? short(requests) : count(requests)} ${label}`,
          x: down ? tip.x - outward * 18 : tip.x + 16,
          y: down ? tip.y + 26 : tip.y + 5,
          anchor: down && outward < 0 ? "end" : "start",
          look: "note",
          link: { show: kind },
        });
      });

    ending(lane.provider, [end, (span.top + span.bottom) / 2], Math.max(span.bottom - span.top, 3), lane.answered, "answered");
  });

  /** Where a line ends, with how many requests got there. */
  function ending(id: string, at: Point, width: number, requests: number, text: string, link?: Record<string, string>) {
    const { x, y } = place(at);
    const [textX, textY] = down ? [x, y + 42] : [x + 26, y + 2];
    marks.push({ id: `${id}-end`, kind: "end", x, y, width });
    const anchor = down ? "middle" : "start";
    labels.push({ id: `${id}-end`, text, x: textX, y: textY + LINE, anchor, look: "note", link, number: count(requests) });
  }

  // In the table and for the keyboard, what never got on a line comes last.
  ways.sort((a, b) => Number(a.key === REFUSED) - Number(b.key === REFUSED));

  // --- As big as what is on it ---

  const lowest = Math.max(
    ...strands.flatMap((one) => one.points.map((point) => place(point).y + (down ? 0 : one.width / 2))),
    ...labels.map(({ y }) => y),
    ...marks.map(({ y, width = 0 }) => y + (down ? 10 : width / 2 + 7)),
  );
  // Text has no size before it is drawn, so its width is estimated, a little too large.
  const farRight = Math.max(
    ...labels.map(({ x, text, anchor, look, number = "" }) => {
      const wide = Math.max(text.length * (look === "note" ? 8.6 : look === "name" ? 10 : 14.5), number.length * 15);
      return x + (anchor === "start" ? wide : anchor === "middle" ? wide / 2 : 0);
    }),
  );
  const width = Math.max(down ? 354 : 1000, Math.ceil(farRight + 4));
  return { down, size: [width, Math.ceil(lowest + 10)], strands, labels, marks, ways };
}
