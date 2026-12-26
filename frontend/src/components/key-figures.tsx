import { count, duration, exactMoney } from "@/lib/format";
import type { Overview } from "@/lib/overview";

export const failedIn = ({ routes }: Overview) =>
  routes.reduce((sum, { kind, requests }) => sum + (kind === "failed" ? requests : 0), 0);

const percent = (part: number, whole: number) =>
  part === 0 ? "0%" : `${((part / Math.max(whole, 1)) * 100).toFixed(1)}%`;

/**
 * Five numbers in three groups, because they answer three questions: how many, how much, how fast.
 * The line above a group shows what its numbers are parts of, so each one looks different.
 */
export function KeyFigures({ overview }: { overview: Overview }) {
  const { requests, cost_usd, saved_usd, p50_ms, p95_ms, slowest_ms, before } = overview;
  const failed = failedIn(overview);
  const spent = Number(cost_usd);
  const saved = Number(saved_usd);
  return (
    <div className="figures">
      <div>
        <Parts of={requests} first={{ name: "answered", part: requests - failed }} second={{ name: "failed", part: failed }} />
        <dl>
          <Figure name="Requests" value={count(requests)} was={before && count(before.requests)} change={before && requests - before.requests} />
          <Figure
            name="Failed"
            value={percent(failed, requests)}
            was={before && percent(before.failed, before.requests)}
            change={before && failed / Math.max(requests, 1) - before.failed / before.requests}
          />
        </dl>
      </div>
      <div>
        <Parts of={spent + saved} first={{ name: "spent", part: spent }} second={{ name: "saved", part: saved }} />
        <dl>
          <Figure name="Cost" value={exactMoney(cost_usd)} was={before && exactMoney(before.cost_usd)} change={before && spent - Number(before.cost_usd)} />
          <Figure
            name="Saved by the cache"
            value={exactMoney(saved_usd)}
            was={before && exactMoney(before.saved_usd)}
            change={before && saved - Number(before.saved_usd)}
          />
        </dl>
      </div>
      {p50_ms !== null && p95_ms !== null && slowest_ms !== null && (
        <div>
          <Reach half={p50_ms} most={p95_ms} />
          <dl>
            <Figure name="95% took at most" value={duration(p95_ms)} was={before && duration(before.p95_ms)} change={before && p95_ms - before.p95_ms} />
          </dl>
        </div>
      )}
    </div>
  );
}

/** The value of the period before says more than a percentage, above all when there were few requests. */
function Figure({ name, value, was, change }: { name: string; value: string; was: string | null; change: number | null }) {
  return (
    <div>
      <dt>{name}</dt>
      <dd>{value}</dd>
      <dd className="figure-before">
        {was === null || change === null ? "" : was === value ? "same as before" : `${change > 0 ? "up" : "down"} from ${was}`}
      </dd>
    </div>
  );
}

interface Part {
  name: string;
  part: number;
}

/** A line cut in two: the first number is all of it, or the rest of it. */
function Parts({ of, first, second }: { of: number; first: Part; second: Part }) {
  const share = (part: number) => (part / Math.max(of, Number.MIN_VALUE)) * 100;
  // Very little is still something, so it stays visible.
  const other = second.part > 0 ? Math.max(share(second.part), 1.5) : 0;
  return (
    <svg className="figure-line" aria-hidden="true" focusable="false">
      <rect className={`part-${first.name}`} width={`${100 - other}%`} height="4" rx="2" />
      {other > 0 && <rect className={`part-${second.name}`} x={`${100 - other + 0.4}%`} width={`${other - 0.4}%`} height="4" rx="2" />}
    </svg>
  );
}

/** From the start to where 95% were done, with a stop where half were. */
function Reach({ half, most }: { half: number; most: number }) {
  return (
    <svg className="figure-line" aria-hidden="true" focusable="false">
      <rect className="part-answered" width="100%" height="4" rx="2" />
      <rect className="figure-stop" x={`${(half / Math.max(most, 1)) * 100}%`} y="-3" width="4" height="10" rx="2" />
    </svg>
  );
}
