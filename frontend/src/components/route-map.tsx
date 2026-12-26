import { duration, money } from "@/lib/format";
import { lineOf, modelName, providerOf, type RequestSummary, shortProblem } from "@/lib/requests";
import { Stop } from "./route";

const START = 24;
/** As wide as the panel that it stands in, so that its text has the size of the other text. */
const ROOM = 580;
const TOP = 84;
const LANE = 92;
const SHORTEST_TRY = 118;
const SHORTEST_WAIT = 104;
// A change of line runs down at 45 degrees, so it needs as much width as height.
const SHORTEST_CHANGE = LANE + 112;

interface Leg {
  from: number;
  to: number;
  /** Where the try starts, after the wait. */
  asked: number;
  y: number;
}

/**
 * The large map. A line is as long as the try took, except that very short ones are stretched to
 * leave room for their label. The list below it says the same in words, so this is a picture.
 */
export function RouteMap({ request }: { request: RequestSummary }) {
  const { attempts } = request;
  if (attempts.length === 0) return <ShortMap request={request} />;

  const models = [...new Set(attempts.map((attempt) => attempt.model))];
  const legs = layOut(request, models);
  const bottom = TOP + (models.length - 1) * LANE;
  const height = bottom + 112;
  const end = legs.at(-1)!.to;
  const width = Math.max(ROOM, end + 24);
  const middle = (START + end) / 2;

  return (
    <svg className="route-map" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="The route of this request, described in the list below">
      {attempts.map((attempt, index) => {
        const leg = legs[index]!;
        const before = legs[index - 1];
        const line = lineOf(attempt.model);
        const fromY = before?.y ?? TOP;
        const waits = attempt.waited_ms > 0;
        const turn = Math.abs(leg.y - fromY);
        return (
          <g key={index}>
            {waits && <path className={`line line-wait line-${line}`} d={`M${leg.from} ${fromY}H${leg.asked}`} />}
            <path
              className={`line line-${line}`}
              d={`M${leg.asked} ${fromY}L${leg.asked + turn} ${leg.y}H${leg.to}`}
            />
            {waits && (
              <text className="map-note" x={(leg.from + leg.asked) / 2} y={leg.y + 30} textAnchor="middle">
                waited {duration(attempt.waited_ms)}
              </text>
            )}
          </g>
        );
      })}

      {models.map((model) => {
        const index = attempts.findIndex((attempt) => attempt.model === model);
        const leg = legs[index]!;
        const name = providerOf(model);
        const sign = name.length * 9.6 + 22;
        const all = sign + 10 + modelName(model).length * 8.6;
        // Under its own line, or as near to it as the whole name fits.
        const left = Math.min(index === 0 ? START - 10 : leg.asked + LANE, Math.max(START - 10, width - all - 6));
        return (
          <g key={model}>
            <rect className={`sign sign-${lineOf(model)}`} x={left} y={leg.y + 44} width={sign} height={27} rx={3} />
            <text className="sign-text" x={left + sign / 2} y={leg.y + 63} textAnchor="middle">
              {name}
            </text>
            <text className="map-note" x={left + sign + 10} y={leg.y + 63}>
              {modelName(model)}
            </text>
          </g>
        );
      })}

      <circle className="stop-app" cx={START} cy={TOP} r={10} />
      <text className="map-label" x={START - 10} y={TOP - 44}>
        {appName(request)}
      </text>
      <text className="map-note" x={START - 10} y={TOP - 23}>
        asks
      </text>

      {attempts.map((attempt, index) => {
        const leg = legs[index]!;
        const last = index === attempts.length - 1;
        const label =
          attempt.status === "ok"
            ? "Answered"
            : attempt.status === "cancelled"
              ? "Hung up"
              : shortProblem(attempt.error_code);
        return (
          <g key={index}>
            <Stop status={attempt.status} x={leg.to} y={leg.y} size={last && attempt.status === "ok" ? 14 : 11} />
            <text className="map-label" x={leg.to} y={leg.y - 44} textAnchor={last ? "end" : "middle"} dx={last ? 14 : 0}>
              {label}
            </text>
            {attempt.status !== "skipped" && (
              <text className="map-note" x={leg.to} y={leg.y - 23} textAnchor={last ? "end" : "middle"} dx={last ? 14 : 0}>
                {attempt.status === "ok" ? "in" : "after"} {duration(attempt.latency_ms)}
              </text>
            )}
          </g>
        );
      })}

      <path className="map-measure" d={`M${START} ${height - 22}v10M${START} ${height - 17}H${middle - 80}M${middle + 80} ${height - 17}H${end}M${end} ${height - 22}v10`} />
      <text className="map-total" x={middle} y={height - 11} textAnchor="middle">
        {duration(request.latency_ms)} in total
      </text>
    </svg>
  );
}

function appName({ project }: RequestSummary): string {
  return project.length > 16 ? `${project.slice(0, 15)}…` : project;
}

function layOut(request: RequestSummary, models: string[]): Leg[] {
  const { attempts } = request;
  // Give every part its smallest width, then share what is left by how long each one took.
  const parts = attempts.map((attempt, index) => ({
    wait: attempt.waited_ms > 0 ? SHORTEST_WAIT : 0,
    took:
      index === 0
        ? appName(request).length * 10 + 70 // Its name stands above this line too.
        : attempts[index - 1]!.model !== attempt.model
          ? SHORTEST_CHANGE
          : SHORTEST_TRY,
  }));
  const least = parts.reduce((sum, part) => sum + part.wait + part.took, 0);
  const total = attempts.reduce((sum, attempt) => sum + attempt.waited_ms + attempt.latency_ms, 0) || 1;
  const width = ROOM - START - 24;
  const scale = Math.max(0, width - least) / total;

  let position = START;
  return attempts.map((attempt, index) => {
    const from = position;
    const asked = from + (attempt.waited_ms > 0 ? parts[index]!.wait + attempt.waited_ms * scale : 0);
    const to = asked + parts[index]!.took + attempt.latency_ms * scale;
    position = to;
    return { from, asked, to, y: TOP + models.indexOf(attempt.model) * LANE };
  });
}

/** No provider was called: the answer was in the cache, or the request never got that far. */
function ShortMap({ request }: { request: RequestSummary }) {
  const cached = request.status === "ok";
  const joined = request.cache_status === "joined";
  const model = request.model ?? request.requested_model;
  const stop = START + 170;
  return (
    <svg className="route-map" viewBox="0 0 580 150" role="img" aria-label="The route of this request, described in the list below">
      <path className={`line ${cached ? "line-cache" : "line-none"}`} d={`M${START} ${TOP}H${stop}`} />
      <circle className="stop-app" cx={START} cy={TOP} r={10} />
      <Stop status={cached ? "ok" : "error"} x={stop} y={TOP} size={cached ? 14 : 11} />
      <text className="map-label" x={START - 10} y={TOP - 44}>
        {appName(request)}
      </text>
      <text className="map-note" x={START - 10} y={TOP - 23}>
        asks
      </text>
      <text className="map-label" x={stop} y={TOP - 44} textAnchor="middle">
        {cached ? "Answered" : "Refused"}
      </text>
      <text className="map-note" x={stop} y={TOP - 23} textAnchor="middle">
        in {duration(request.latency_ms)}
      </text>
      {cached && (
        <>
          <path className="line line-ghost" d={`M${stop + 26} ${TOP}H296`} />
          <circle className="stop-ghost" cx={308} cy={TOP} r={11} />
          <text className="map-label map-quiet" x={330} y={TOP - 1}>
            {providerOf(model)} was not {joined ? "asked again" : "asked"}
          </text>
          <text className="map-note" x={330} y={TOP + 22}>
            {request.saved_usd === null ? "Cost saved: unknown" : `${money(request.saved_usd)} saved`}
          </text>
        </>
      )}
      <text className="map-note" x={START - 10} y={TOP + 50}>
        {cached ? "The request never left the gateway." : "No provider was called."}
      </text>
    </svg>
  );
}
