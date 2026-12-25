import { type Comparison, changeOf, type ComparedCase, diffOf, type RunSummary } from "@/lib/evals";
import { ago, duration, exactMoney } from "@/lib/format";
import { JUDGE } from "@/lib/judge";
import { CODE, JUDGE_RESULTS, REFUSED_CHANGE } from "@/lib/links";
import saved from "@/sample/evaluations.json";
import { Stop } from "./route";
import { Shell } from "./shell";

// A backend test checks this file against the API's own models.
const comparison = saved.comparison as unknown as Comparison;
const runs = saved.runs as unknown as RunSummary[];
const asOf = Date.parse(saved.captured_at);

/** What CI is told to accept, in .github/workflows/prompts.yml. */
const LOWEST_SCORE = 0.85;

export function EvaluationsPage() {
  const { old, new: now, cases, worse, better } = comparison;
  const broken = cases.filter((one) => changeOf(one) === "worse");
  const others = cases.filter((one) => changeOf(one) !== "worse");
  const score = now.score!;

  return (
    <Shell current="Evaluations">
      <div className="page page-top">
        <h1 className="title max-w-[22ch]">
          A changed prompt broke {worse} of {cases.length} cases, so it was blocked
        </h1>
        <p className="statement">
          It still passed <strong>{percent(score.passed / score.total)}</strong>, more than the {percent(LOWEST_SCORE)}{" "}
          that is needed. Only comparing every case with the old prompt shows what went wrong.
        </p>
        <p className="mt-5 flex flex-wrap items-center gap-x-6 gap-y-2">
          <a className="button" href={REFUSED_CHANGE}>
            See the real pull request
          </a>
          <span className="text-muted">
            {now.prompt}, version {now.prompt_version}, tested {ago(asOf - Date.parse(now.created_at))}
          </span>
        </p>
      </div>

      <section className="map-band map-band-always" aria-labelledby="cases-title">
        <div className="page">
          <h2 id="cases-title" className="heading">
            The same {cases.length} cases, with both prompts
          </h2>
          <TwoLines comparison={comparison} />
          <p className="map-scale">
            Every stop is a customer&rsquo;s message that has to be sorted. A cross is a wrong answer. Those that got
            worse come first.
          </p>
        </div>
      </section>

      <section className="page pt-12" aria-labelledby="broken-title">
        <h2 id="broken-title" className="heading">
          What broke
        </h2>
        <ol className="broken">
          {broken.map((one) => (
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

      <div className="page two-columns">
        <section aria-labelledby="change-title">
          <h2 id="change-title" className="heading">
            The change that did it
          </h2>
          <Diff comparison={comparison} />
        </section>
        <section aria-labelledby="numbers-title">
          <h2 id="numbers-title" className="heading">
            Side by side
          </h2>
          <SideBySide old={old} now={now} />
          <p className="mt-4 text-muted">
            {worse} got worse and {better} got better.{" "}
            {comparison.could_be_chance
              ? `So few could also be chance (p = ${comparison.chance.toFixed(2)}), but here not a single case may get worse.`
              : `That is unlikely to be chance (p = ${comparison.chance.toFixed(4)}).`}
          </p>
          <p className="mt-3 text-muted">
            The model is a stand-in that follows the rules in its prompt and knows nothing else. This shows that the
            test works, not how well a real model sorts messages.
          </p>
        </section>
      </div>

      <section className="page pt-14" aria-labelledby="others-title">
        <h2 id="others-title" className="heading">
          The other {others.length} cases
        </h2>
        <details className="as-table">
          <summary>Show them: nothing changed</summary>
          <Others cases={others} />
        </details>
      </section>

      <Judge />

      <section className="page pb-20 pt-14" aria-labelledby="runs-title">
        <h2 id="runs-title" className="heading">
          All runs
        </h2>
        <ul className="runs">
          {runs.map((run) => (
            <li key={run.id}>
              <strong>
                {run.prompt}, version {run.prompt_version}
              </strong>
              <span>
                {run.score ? `${run.score.passed} of ${run.score.total} passed` : `${run.errors} without a result`}
              </span>
              <span className="text-muted">{run.model}</span>
              <span className="text-muted">{ago(asOf - Date.parse(run.created_at))}</span>
            </li>
          ))}
        </ul>
        <p className="mt-5 max-w-[65ch] text-muted">
          Runs are started from the command line or by CI.{" "}
          <a href={`${CODE}#evaluations`}>How to run one</a>
        </p>
      </section>
    </Shell>
  );
}

function percent(share: number): string {
  return `${Math.round(share * 1000) / 10}%`;
}

/** Each prompt is a line and each case is a stop on it. Shares of the width, so it fits a phone. */
function TwoLines({ comparison: { old, new: now, cases } }: { comparison: Comparison }) {
  const x = (index: number) => ((index + 0.5) / cases.length) * 100;
  const worse = cases.filter((one) => changeOf(one) === "worse").length;
  const rows = [
    { run: old, y: 46, label: 22, side: "old" as const, name: "Old prompt" },
    // Its name stands below the line, away from what connects the two.
    { run: now, y: 108, label: 142, side: "new" as const, name: "New prompt" },
  ];
  return (
    <svg className="two-lines" role="img" aria-label={`Old prompt: ${total(old)}. New prompt: ${total(now)}.`}>
      {cases.slice(0, worse).map((one, index) => (
        <line key={one.name} className="two-lines-link" x1={`${x(index)}%`} x2={`${x(index)}%`} y1="54" y2="99" />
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
        {result.answer ?? "(deleted after 30 days)"}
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

/** The one part of this page that is not sample data. */
function Judge() {
  const { agreed, answers, needed, passedBad, passedBadAllowed } = JUDGE;
  const x = (index: number) => ((index + 0.5) / answers) * 100;
  return (
    <section className="judge" aria-labelledby="judge-title">
      <div className="page">
        <p className="judge-real">Real result, not sample data</p>
        <h2 id="judge-title" className="heading">
          Can a model judge answers? This one, not reliably enough
        </h2>
        <svg className="judge-line" role="img" aria-label={`The judge agreed with ${agreed} of ${answers} labels. ${needed} were needed.`}>
          <line className="line line-groq" x1={`${x(0)}%`} x2={`${x(answers - 1)}%`} y1="54" y2="54" />
          {Array.from({ length: answers }, (_, index) => (
            <svg key={index} x={`${x(index)}%`} y="54" overflow="visible">
              <Stop status={index < agreed ? "ok" : "error"} x={0} y={0} size={index < agreed ? 2.8 : 4} />
            </svg>
          ))}
          <line className="judge-needed" x1={`${(needed / answers) * 100}%`} x2={`${(needed / answers) * 100}%`} y1="26" y2="74" />
          <text className="map-note" x={`${(needed / answers) * 100}%`} y="18" textAnchor="end">
            needed: {needed}
          </text>
          <text className="map-label" x="0" y="18">
            {agreed} of {answers} agreed
          </text>
        </svg>
        <p className="mt-2 max-w-[68ch]">
          Before relying on a model as a judge, I labelled {answers} answers by hand and compared. gpt-oss-120b agreed
          on {agreed} and let {passedBad} bad answers pass, where I had allowed {passedBadAllowed}. Looking at the
          disagreements afterwards, all {answers - agreed} seemed to be my own labelling mistakes, but the result stays
          until I repeat it with new answers.
        </p>
        <p className="mt-3">
          <a href={JUDGE_RESULTS}>Read all {answers - agreed} disagreements</a>
        </p>
      </div>
    </section>
  );
}
