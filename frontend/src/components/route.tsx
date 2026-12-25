import { type Kind, kindOf, type Line, lineOf, type RequestSummary } from "@/lib/requests";

/**
 * A request as a route on a transit map. Each provider is a line and each try is a stop.
 *
 * The shapes carry the meaning, so it also works without colour: an empty ring is the app, a cross
 * is a try that failed, a dashed ring is a model that was skipped, a full stop is the answer.
 */
export function SmallRoute({
  request,
  drawn = false,
  lineFor = lineOf,
}: {
  request: RequestSummary;
  drawn?: boolean;
  /** Which line a model runs on, if not its provider's. */
  lineFor?: (model: string) => Line;
}) {
  const kind = kindOf(request);
  const stops = request.attempts;
  const models = [...new Set(stops.map((stop) => stop.model))];
  // One line runs through the middle. With two, the second one is below the first.
  const top = models.length > 1 ? 8 : 15;
  const lane = (model: string) => (models.indexOf(model) > 0 ? 22 : top);
  const size = kind === "direct" ? 4 : 5.5;
  const x = (index: number) => 8 + (124 / Math.max(stops.length, 1)) * (index + 1);

  return (
    <svg
      className={`route ${drawn ? "route-drawn" : ""} ${kind === "direct" ? "route-plain" : ""}`}
      viewBox="0 0 140 30"
      aria-hidden="true"
      focusable="false"
    >
      {kind === "cached" && <path className="line line-cache" d="M8 15H34" pathLength={1} />}
      {stops.map((stop, index) => {
        const from = index === 0 ? 8 : x(index - 1);
        const fromY = index === 0 ? top : lane(stops[index - 1]!.model);
        const toY = lane(stop.model);
        const turn = Math.abs(toY - fromY);
        return (
          <path
            key={index}
            className={`line line-${lineFor(stop.model)}`}
            d={`M${from} ${fromY}L${from + turn} ${toY}H${x(index)}`}
            pathLength={1}
          />
        );
      })}
      <circle className="stop-app" cx={8} cy={top} r={kind === "direct" ? 3.5 : 4.5} />
      {kind === "cached" && <circle className="stop-answer" cx={34} cy={15} r={5.5} />}
      {stops.map((stop, index) => (
        <Stop key={index} status={stop.status} x={x(index)} y={lane(stop.model)} size={size} />
      ))}
      {kind === "failed" && stops.length === 0 && (
        <>
          <path className="line line-none" d="M12.5 15H28" />
          <Stop status="error" x={32} y={15} size={5.5} />
        </>
      )}
    </svg>
  );
}

type StopStatus = RequestSummary["attempts"][number]["status"];

export function Stop({ status, x, y, size }: { status: StopStatus; x: number; y: number; size: number }) {
  const arm = size * 0.5;
  switch (status) {
    case "ok":
      return <circle className="stop-answer" cx={x} cy={y} r={size} />;
    case "error":
      return (
        <g className="stop-failed">
          <circle cx={x} cy={y} r={size} />
          <path d={`M${x - arm} ${y - arm}l${2 * arm} ${2 * arm}m0 ${-2 * arm}l${-2 * arm} ${2 * arm}`} />
        </g>
      );
    case "skipped":
      return <circle className="stop-skipped" cx={x} cy={y} r={size} />;
    case "cancelled":
      return <path className="stop-cancelled" d={`M${x} ${y - size * 1.3}v${size * 2.6}`} />;
  }
}

export const KIND_NAMES: Record<Kind, string> = {
  direct: "First try",
  fallback: "Fallbacks",
  retry: "Retries",
  cached: "Cached",
  failed: "Failed",
  cancelled: "Hung up",
};
