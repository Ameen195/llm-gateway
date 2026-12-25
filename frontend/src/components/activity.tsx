import { useState } from "react";
import { useReady } from "@/lib/browser";
import { count, exactMoney } from "@/lib/format";
import type { Bar, Overview } from "@/lib/overview";

const TOP = 8;
const HEIGHT = 132;

/**
 * Requests for each hour or day. The numbers of the chosen bar stand below the chart. An invisible
 * slider lies on top of it, so choosing one works the same with a mouse, a finger and the arrow keys.
 */
export function Activity({ overview }: { overview: Overview }) {
  const { bars, days } = overview;
  const ready = useReady();
  const [chosen, setChosen] = useState<number | null>(null);
  const picked = Math.min(chosen ?? bars.length - 1, bars.length - 1);
  const most = Math.max(...bars.map((bar) => bar.requests), 1);
  const step = 100 / bars.length;
  const tall = (requests: number) => (requests / most) * HEIGHT;

  return (
    <div className="activity">
      <div className="activity-chart">
        <svg aria-hidden="true" focusable="false">
          <line className="chart-rule" x1="0" x2="100%" y1={TOP} y2={TOP} />
          {bars.map((bar, index) => {
            const x = `${index * step + step * 0.14}%`;
            const width = `${step * 0.72}%`;
            const parts = [
              { name: "called", requests: bar.requests - bar.cached - bar.failed },
              { name: "cached", requests: bar.cached },
              { name: "failed", requests: bar.failed },
            ].filter(({ requests }) => requests > 0);
            let bottom = TOP + HEIGHT;
            return (
              <g key={index} className={index === picked ? "bar bar-chosen" : "bar"}>
                {parts.map(({ name, requests }) => {
                  const height = tall(requests);
                  bottom -= height;
                  return (
                    <rect key={name} className={`bar-${name}`} x={x} width={width} y={bottom + 1} height={Math.max(height - 2, 1.5)} rx={1.5} />
                  );
                })}
              </g>
            );
          })}
          <line className="chart-base" x1="0" x2="100%" y1={TOP + HEIGHT + 1} y2={TOP + HEIGHT + 1} />
          <rect className="bar-mark" x={`${picked * step + step * 0.14}%`} width={`${step * 0.72}%`} y={TOP + HEIGHT + 5} height="4" rx="2" />
        </svg>
        <input
          type="range"
          min={0}
          max={bars.length - 1}
          value={picked}
          disabled={!ready}
          aria-label={days === 1 ? "Hour" : "Day"}
          aria-valuetext={`${when(picked, overview)}: ${inWords(bars[picked]!)}`}
          onChange={(event) => setChosen(Number(event.target.value))}
          onPointerMove={(event) => {
            const box = event.currentTarget.getBoundingClientRect();
            const share = (event.clientX - box.left) / box.width;
            setChosen(Math.max(0, Math.min(bars.length - 1, Math.floor(share * bars.length))));
          }}
        />
      </div>
      <p className="chart-ends">
        <span>{days === 1 ? "24 hours ago" : `${days} days ago`}</span>
        <span>now</span>
      </p>
      <p className="activity-readout">
        <strong>{when(picked, overview)}:</strong> {inWords(bars[picked]!)}
      </p>
      <ul className="chart-key">
        <li>
          <svg viewBox="0 0 12 12" aria-hidden="true">
            <rect className="bar-called" width="12" height="12" rx="2" />
          </svg>
          a model was called
        </li>
        <li>
          <svg viewBox="0 0 12 12" aria-hidden="true">
            <rect className="bar-cached" width="12" height="12" rx="2" />
          </svg>
          cached
        </li>
        <li>
          <svg viewBox="0 0 12 12" aria-hidden="true">
            <rect className="bar-failed" width="12" height="12" rx="2" />
          </svg>
          failed
        </li>
        <li className="ml-auto">at most {count(most)}</li>
      </ul>
      <details className="as-table">
        <summary>Show as a table</summary>
        <table>
          <thead>
            <tr>
              <th scope="col">When</th>
              <th scope="col">Requests</th>
              <th scope="col">Cached</th>
              <th scope="col">Failed</th>
              <th scope="col">Cost</th>
            </tr>
          </thead>
          <tbody>
            {bars.map((bar, index) => (
              <tr key={index}>
                <th scope="row">{when(index, overview)}</th>
                <td>{count(bar.requests)}</td>
                <td>{count(bar.cached)}</td>
                <td>{count(bar.failed)}</td>
                <td>{exactMoney(bar.cost_usd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}

function when(index: number, { bars, days }: Overview): string {
  const back = bars.length - 1 - index;
  if (days === 1) return back === 0 ? "In the last hour" : `${back} to ${back + 1} hours ago`;
  return back === 0 ? "In the last 24 hours" : `${back} to ${back + 1} days ago`;
}

function inWords(bar: Bar): string {
  if (bar.requests === 0) return "no requests";
  const parts = [`${count(bar.requests)} ${bar.requests === 1 ? "request" : "requests"} for ${exactMoney(bar.cost_usd)}`];
  if (bar.cached > 0) parts.push(`${count(bar.cached)} from the cache`);
  if (bar.failed > 0) parts.push(`${count(bar.failed)} failed`);
  return parts.join(", ");
}
