import type { components } from "./api-types";
import { type Line, lineOf, providerOf } from "./requests";

export type Overview = components["schemas"]["Overview"];
export type Bar = components["schemas"]["Bar"];
export type LineUse = components["schemas"]["LineUse"];

/** One provider's line: who came here first, who arrived from another line, and how it ended. */
export interface Lane {
  /** As in the names of its models: "gemini". */
  provider: string;
  line: Line;
  name: string;
  /** Requests that asked for this provider and were not answered from the cache. */
  asked: number;
  /** Of those, the ones that went on to another provider. */
  left: { to: string; provider: string; requests: number }[];
  /** Answered by another model of the same provider. The map cannot show that, so words have to. */
  switchedInside: number;
  /** Requests that came from another provider. */
  arrived: number;
  answered: number;
  failed: number;
  cancelled: number;
}

export interface Network {
  total: number;
  cached: number;
  /** Refused before any provider was asked, for example because of a wrong model name. */
  refused: number;
  switched: number;
  lanes: Lane[];
}

export function networkOf({ requests, routes }: Overview): Network {
  const sum = (fits: (route: Overview["routes"][number]) => boolean) =>
    routes.reduce((total, route) => total + (fits(route) ? route.requests : 0), 0);
  const called = routes.filter((route) => route.kind !== "cached" && route.asked !== null);
  const names = [...new Set(called.flatMap((route) => [route.asked!, route.ended_at!]))].sort();

  const lanes = names.map((name): Lane => {
    const here = (kinds: string[]) => sum((r) => r.ended_at === name && kinds.includes(r.kind));
    return {
      provider: name,
      line: lineOf(`${name}/`),
      name: providerOf(`${name}/`),
      asked: sum((r) => r.asked === name && r.kind !== "cached"),
      left: names
        .filter((other) => other !== name)
        .map((to) => ({
          to: providerOf(`${to}/`),
          provider: to,
          requests: sum((r) => r.asked === name && r.ended_at === to && r.kind !== "cached"),
        }))
        .filter((other) => other.requests > 0),
      switchedInside: sum((r) => r.asked === name && r.ended_at === name && r.kind === "fallback"),
      arrived: sum((r) => r.asked !== name && r.ended_at === name && r.kind !== "cached"),
      answered: here(["direct", "retry", "fallback"]),
      failed: here(["failed"]),
      cancelled: here(["cancelled"]),
    };
  });
  return {
    total: requests,
    cached: sum((r) => r.kind === "cached"),
    refused: sum((r) => r.asked === null),
    switched: lanes.reduce((total, lane) => total + lane.arrived, 0),
    lanes,
  };
}
