/** The map with nothing on it yet: the app's stop, and a line that does not lead anywhere so far. */
export function Track({ end }: { end: "waiting" | "broken" }) {
  return (
    <svg className="track" viewBox="0 0 360 40" aria-hidden="true" focusable="false">
      <path className="line line-ink" d="M20 20H150" />
      <path className="line track-ahead" d="M150 20H330" />
      <circle className="stop-app" cx="20" cy="20" r="9" />
      {end === "broken" ? (
        <g className="stop-failed">
          <circle cx="160" cy="20" r="10" />
          <path d="M155.5 15.5l9 9m0 -9l-9 9" />
        </g>
      ) : null}
      <circle className="track-stop" cx="336" cy="20" r="9" />
    </svg>
  );
}
