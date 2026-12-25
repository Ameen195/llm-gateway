import { duration } from "@/lib/format";
import type { Overview } from "@/lib/overview";

/** How long requests took, as distances on one line. Positions are shares, so text never shrinks. */
export function Speed({ overview }: { overview: Overview }) {
  const { p50_ms: half, p95_ms: most, slowest_ms: slowest, cached_p50_ms: cached } = overview;
  if (half === null || most === null || slowest === null) return null;
  // At the ends of the line, labels stay inside it.
  const anchor = (ms: number) => (ms / slowest < 0.08 ? "start" : ms / slowest > 0.92 ? "end" : "middle");
  const at = (ms: number) => `${2 + (ms / Math.max(slowest, 1)) * 96}%`;
  return (
    <>
      <svg className="speed" aria-hidden="true" focusable="false">
        <line className="line line-ink" x1="2%" x2="98%" y1="62" y2="62" />
        {cached !== null && <circle className="speed-cache" cx={at(cached)} cy="62" r="8" />}
        <circle className="stop-app" cx={at(half)} cy="62" r="8" />
        <circle className="stop-app" cx={at(most)} cy="62" r="8" />
        <text className="map-label" x={at(half)} y="20" textAnchor={anchor(half)}>
          {duration(half)}
        </text>
        <text className="map-note" x={at(half)} y="41" textAnchor={anchor(half)}>
          half
        </text>
        <text className="map-label" x={at(most)} y="98" textAnchor={anchor(most)}>
          {duration(most)}
        </text>
        <text className="map-note" x={at(most)} y="119" textAnchor={anchor(most)}>
          95%
        </text>
        {cached !== null && (
          <>
            <text className="map-label" x="0" y="98">
              {duration(cached)}
            </text>
            <text className="map-note" x="0" y="119">
              cache
            </text>
          </>
        )}
      </svg>
      <p className="mt-4 text-muted">
        Half of the requests were done within {duration(half)}, and 95% within {duration(most)}. The slowest took{" "}
        {duration(slowest)}.{" "}
        {cached === null
          ? "This counts every request. None was answered from the cache."
          : `This counts every request, including those answered from the cache, which typically took ${duration(cached)}.`}
      </p>
    </>
  );
}
