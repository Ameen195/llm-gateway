import type { ReactNode } from "react";
import { useSlow } from "./admin-shell";
import { Track } from "./track";

// What the live pages look like before their data is there. Everything has about the size that it
// will have, so that the page does not jump. The Overview has its own.

const AWAKE = "It sleeps when nobody uses it, and needs about a minute to start. This page goes on by itself.";

/** One line that says what is happening, where the page's own first line will be. */
function Status({ className = "statement" }: { className?: string }) {
  const slow = useSlow();
  return (
    <p className={className} role="status">
      {slow ? (
        <>
          <strong>The gateway is waking up.</strong> {AWAKE}
        </>
      ) : (
        "Loading"
      )}
    </p>
  );
}

const times = (count: number, draw: (index: number) => ReactNode) => Array.from({ length: count }, (_, index) => draw(index));

export function Alone({ children }: { children: ReactNode }) {
  return <div className="page page-top">{children}</div>;
}

export function RequestsWaiting() {
  return (
    <div className="request-list" aria-busy="true">
      <div className="title-row">
        <h1 className="title">Requests</h1>
      </div>
      <Status className="kinds kinds-waiting" />
      <div className="ghost-rows" aria-hidden="true">
        {times(12, (index) => (
          <div key={index}>
            <svg viewBox="0 0 140 30" focusable="false">
              <path className="ghost" strokeWidth="5" d={index % 4 === 1 ? "M8 8H92L106 22H132" : index % 3 === 2 ? "M8 15H34" : "M8 15H132"} />
            </svg>
            <span />
            <span />
          </div>
        ))}
      </div>
    </div>
  );
}

export function PanelWaiting() {
  const slow = useSlow();
  return (
    <div className="detail" role="status">
      <h1 className="title">{slow ? "The gateway is waking up" : "Loading"}</h1>
      {slow && <p className="statement">{AWAKE}</p>}
      <div className="detail-map">
        <Track end="waiting" />
      </div>
      <Blocks rows={4} />
    </div>
  );
}

export function EvaluationsWaiting() {
  return (
    <div aria-busy="true">
      <div className="page pickers" aria-hidden="true">
        <div className="ghost-block ghost-field" />
        <div className="ghost-block ghost-field" />
      </div>
      <ComparisonWaiting />
    </div>
  );
}

export function ComparisonWaiting() {
  return (
    <div aria-busy="true">
      <div className="page page-top">
        <h1 className="title">Evaluations</h1>
        <Status />
      </div>
      <div className="map-band map-band-always cases-band" aria-hidden="true">
        <div className="page">
          <p className="heading">The same messages, with both prompts</p>
          <svg className="two-lines" focusable="false">
            <line className="ghost" strokeWidth="5" x1="1%" x2="99%" y1="40" y2="40" />
            <line className="ghost" strokeWidth="5" x1="1%" x2="99%" y1="88" y2="88" />
          </svg>
        </div>
      </div>
      <div className="page what-and-why" aria-hidden="true">
        <Blocks rows={4} />
        <Blocks rows={6} />
      </div>
    </div>
  );
}

export function SettingsWaiting() {
  const slow = useSlow();
  return (
    <div className="page page-top" aria-busy="true">
      <h1 className="title">{slow ? "The gateway is waking up" : "Loading"}</h1>
      <p className="statement" role="status">
        {slow ? AWAKE : "Your projects, with their budgets, fallbacks and keys."}
      </p>
      <div className="projects" aria-hidden="true">
        {times(3, (index) => (
          <div key={index} className="project">
            <Blocks rows={2} />
            <Blocks rows={3} />
            <Blocks rows={3} />
            <Blocks rows={3} />
          </div>
        ))}
      </div>
    </div>
  );
}

export function PlaygroundWaiting() {
  return (
    <div className="page page-top" aria-busy="true">
      <h1 className="title">Playground</h1>
      <Status />
      <div className="workbench" aria-hidden="true">
        <Blocks rows={7} />
        <div className="sides results">
          {times(2, (index) => (
            <div key={index} className="result">
              <Track end="waiting" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

function Blocks({ rows }: { rows: number }) {
  return (
    <div className="ghost-blocks" aria-hidden="true">
      {times(rows, (index) => (
        <div key={index} className="ghost-block" />
      ))}
    </div>
  );
}
