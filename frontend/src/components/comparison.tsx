import { type Comparison, changeOf, type ComparedCase, diffOf, type RunSummary } from "@/lib/evals";
import { ago, count, duration, exactMoney } from "@/lib/format";
import { REFUSED_CHANGE } from "@/lib/links";
import { Stop } from "./route";

/** What CI is told to accept, in .github/workflows/prompts.yml. */
const LOWEST_SCORE = 0.85;

/** Two runs next to each other, with what got worse first. `refused` is for the change that CI blocked. */
export function ComparisonView({
  comparison,
  asOf,
  refused = false,
}: {
  comparison: Comparison;
  asOf: number;
  refused?: boolean;
}) {
  const { old, new: now, cases, worse, better } = comparison;
  const broken = cases.filter((one) => changeOf(one) === "worse");
  const fixed = cases.filter((one) => changeOf(one) === "better");
  const others = cases.filter((one) => !["worse", "better"].includes(changeOf(one)));
  const messages = `${count(cases.length)} test ${cases.length === 1 ? "message" : "messages"}`;
  const samePrompt = old.prompt === now.prompt && old.prompt_version === now.prompt_version;

  return (
    <>
      <div className="page page-top verdict">
        <div>
          <h1 className="title">
            {refused
              ? `A changed prompt broke ${worse} of ${messages}, so it was blocked`
              : worse > 0
                ? `The new run broke ${count(worse)} of ${messages}`
                : better > 0
                  ? `The new run fixed ${count(better)} of ${messages}, and broke none`
                  : "Both runs did equally well"}
          </h1>
          <p className="statement">
            {refused ? (
              <>
                It still passed <strong>{percent(now.score!.passed / now.score!.total)}</strong>, more than the{" "}
                {percent(LOWEST_SCORE)} that is needed. Only comparing every message shows what went wrong.
              </>
            ) : (
              <>
                {nameOf(now)}, from {ago(asOf - Date.parse(now.created_at))}, compared with {nameOf(old)}, from{" "}
                {ago(asOf - Date.parse(old.created_at))}.
              </>
            )}
          </p>
        </div>
        {refused && (
          <p className="verdict-link">
            <a className="button" href={REFUSED_CHANGE}>
              See the real pull request
            </a>
            <span className="text-muted">
              {nameOf(now)}, tested {ago(asOf - Date.parse(now.created_at))}
            </span>
          </p>
        )}
      </div>

      <section className="map-band map-band-always cases-band" aria-labelledby="cases-title">
        <div className="page">
          <h2 id="cases-title" className="heading">
            The same {messages}, with both {samePrompt ? "runs" : "prompts"}
          </h2>
          <TwoLines comparison={comparison} />
          <p className="map-scale">
            Every stop is one test message. A cross is a wrong answer. Those that got worse come first.
            {cases.length > SHOWN && ` Only the first ${SHOWN} are drawn.`}
          </p>
        </div>
      </section>

      <div className="page what-and-why">
        <div>
          <Changed title="What broke" cases={broken} />
          <Changed title="What was fixed" cases={fixed} />
          {worse + better === 0 && <p className="text-muted">No message got a better or a worse result.</p>}
        </div>
        <section aria-labelledby="change-title">
          <h2 id="change-title" className="heading">
            {refused ? "The change that did it" : "What changed in the prompt"}
          </h2>
          {samePrompt ? (
            <p className="mt-3 text-muted">Nothing. Both runs used the same version, so the model answered differently.</p>
          ) : (
            <Diff comparison={comparison} />
          )}
        </section>
      </div>

      <div className="page two-columns">
        <section aria-labelledby="numbers-title">
          <h2 id="numbers-title" className="heading">
            Side by side
          </h2>
          <SideBySide old={old} now={now} />
        </section>
        <section aria-labelledby="chance-title">
          <h2 id="chance-title" className="heading">
            Could it be chance?
          </h2>
          <p className="mt-2 max-w-[68ch]">
            {count(worse)} got worse and {count(better)} got better.{" "}
            {worse + better === 0
              ? ""
              : comparison.could_be_chance
                ? `So few could also be chance (p = ${comparison.chance.toFixed(2)})${refused ? ", but here not a single one may get worse" : ""}.`
                : `That is unlikely to be chance (p = ${comparison.chance.toFixed(4)}).`}
          </p>
          {refused && (
            <p className="mt-2 max-w-[68ch] text-muted">
              The model is a stand-in that follows the rules in its prompt and knows nothing else. This shows that
              the test works, not how well a real model sorts messages.
            </p>
          )}
          {others.length > 0 && (
            <details className="as-table">
              <summary>
                Show the other {count(others.length)} {others.length === 1 ? "message" : "messages"}: nothing changed
              </summary>
              <Others cases={others} />
            </details>
          )}
        </section>
      </div>
    </>
  );
}

export function nameOf(run: RunSummary): string {
  return run.prompt === null ? `Check of ${run.judge_model}` : `${run.prompt}, version ${run.prompt_version}`;
}

/** How a run ended, or how far it is. */
export function resultOf(run: RunSummary): string {
  if (run.status !== "finished") {
    const names = { running: "Running", waiting: "Waiting for a limit", stopped: "Stopped" };
    return `${names[run.status]}: ${count(run.finished_cases)} of ${count(run.cases)}`;
  }
  if (run.score) return `${count(run.score.passed)} of ${count(run.score.total)} passed`;
  if (run.agreed !== null) return `${count(run.agreed)} of ${count(run.cases)} agreed`;
  return `${count(run.errors)} without a result`;
}

/** Runs as a list, newest first. */
export function Runs({ runs, asOf }: { runs: readonly RunSummary[]; asOf: number }) {
  return (
    <ul className="runs">
      {runs.map((run) => (
        <li key={run.id}>
          <strong>{nameOf(run)}</strong>
          <span>{resultOf(run)}</span>
          <span className="text-muted">{run.model ?? run.project}</span>
          <span className="text-muted">{ago(asOf - Date.parse(run.created_at))}</span>
        </li>
      ))}
    </ul>
  );
}

function Changed({ title, cases }: { title: string; cases: readonly ComparedCase[] }) {
  if (cases.length === 0) return null;
  const id = title.toLowerCase().replaceAll(" ", "-");
  return (
    <section aria-labelledby={id}>
      <h2 id={id} className="heading">
        {title}
      </h2>
      <ol className="broken">
        {cases.map((one) => (
          <li key={one.name}>
            <blockquote>{one.input}</blockquote>
            <dl>
              <Answer who="Old prompt" result={one.old} />
              <Answer who="New prompt" result={one.new} />
            </dl>
          </li>
        ))}
      </ol>
    </section>
  );
}

// More stops than this would run into each other, even on a wide screen.
const SHOWN = 60;

function percent(share: number): string {
  return `${Math.round(share * 1000) / 10}%`;
}

/** Each prompt is a line and each case is a stop on it. Shares of the width, so it fits a phone. */
function TwoLines({ comparison: { old, new: now, cases: all } }: { comparison: Comparison }) {
  const cases = all.slice(0, SHOWN);
  const x = (index: number) => ((index + 0.5) / cases.length) * 100;
  const worse = cases.filter((one) => changeOf(one) === "worse").length;
  const rows = [
    { run: old, y: 40, label: 17, side: "old" as const, name: "Old prompt" },
    // Its name stands below the line, away from what connects the two.
    { run: now, y: 88, label: 120, side: "new" as const, name: "New prompt" },
  ];
  return (
    <svg className="two-lines" role="img" aria-label={`Old prompt: ${total(old)}. New prompt: ${total(now)}.`}>
      {cases.slice(0, worse).map((one, index) => (
        <line key={one.name} className="two-lines-link" x1={`${x(index)}%`} x2={`${x(index)}%`} y1="48" y2="79" />
      ))}
      {rows.map(({ run, y, label, side, name }) => (
        <g key={side}>
          <text className="map-label" x="0" y={label}>
            {name}
          </text>
          <text className="map-note" x="100%" y={label} textAnchor="end">
            {total(run)}
          </text>
          <line className="line line-mock" x1={`${x(0)}%`} x2={`${x(cases.length - 1)}%`} y1={y} y2={y} />
          {cases.map((one, index) => (
            <svg key={one.name} x={`${x(index)}%`} y={y} overflow="visible">
              <Stop status={one[side].passed ? "ok" : "error"} x={0} y={0} size={one[side].passed ? 3.6 : 5} />
            </svg>
          ))}
        </g>
      ))}
    </svg>
  );
}

function total({ score, errors }: RunSummary): string {
  return score ? `${score.passed} of ${score.total} right` : `${errors} without a result`;
}

function Answer({ who, result }: { who: string; result: ComparedCase["old"] }) {
  return (
    <div>
      <dt>{who}</dt>
      <dd>
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <Stop status={result.passed ? "ok" : "error"} x={12} y={12} size={9} />
        </svg>
        <span className={(result.answer?.length ?? 0) > 40 ? "long-answer" : undefined}>
          {result.answer ?? "(deleted after 30 days)"}
        </span>
        <span className="sr-only">{result.passed ? ", which is right" : ", which is wrong"}</span>
      </dd>
    </div>
  );
}

function Diff({ comparison: { old_messages: before, new_messages: after } }: { comparison: Comparison }) {
  const text = (messages: Comparison["old_messages"]) =>
    messages.map(({ role, content }) => `${role}:\n${content}`).join("\n\n");
  return (
    <div className="diff">
      {diffOf(text(before), text(after)).map(({ text: line, kind }, index) => (
        <p key={index} className={`diff-${kind}`}>
          <span>{line || "\u00a0"}</span>
          {kind !== "same" && <span className="diff-kind">{kind}</span>}
        </p>
      ))}
    </div>
  );
}

function SideBySide({ old, now }: { old: RunSummary; now: RunSummary }) {
  const rows: [string, (run: RunSummary) => string][] = [
    ["Passed", (run) => (run.score ? `${run.score.passed} of ${run.score.total}` : "no score")],
    ["Score", (run) => (run.score ? percent(run.score.passed / run.score.total) : "no score")],
    [
      "95% interval",
      (run) => (run.score ? `${percent(run.score.low)} to ${percent(run.score.high)}` : "none"),
    ],
    ["Typical time", (run) => (run.median_latency_ms === null ? "unknown" : duration(run.median_latency_ms))],
    ["Cost", (run) => exactMoney(run.cost_usd)],
  ];
  return (
    <table className="side-by-side">
      <thead>
        <tr>
          <td />
          <th scope="col">Old prompt</th>
          <th scope="col">New prompt</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(([name, value]) => (
          <tr key={name}>
            <th scope="row">{name}</th>
            <td>{value(old)}</td>
            <td>{value(now)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Others({ cases }: { cases: ComparedCase[] }) {
  return (
    <table>
      <thead>
        <tr>
          <th scope="col">Message</th>
          <th scope="col">Old prompt</th>
          <th scope="col">New prompt</th>
        </tr>
      </thead>
      <tbody>
        {cases.map((one) => (
          <tr key={one.name}>
            <th scope="row">{one.input}</th>
            <td>{one.old.answer}</td>
            <td>{one.new.answer}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

