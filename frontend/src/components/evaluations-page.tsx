import type { Comparison, RunSummary } from "@/lib/evals";
import { JUDGE } from "@/lib/judge";
import { CODE, JUDGE_RESULTS } from "@/lib/links";
import saved from "@/sample/evaluations.json";
import { ComparisonView, Runs } from "./comparison";
import { Stop } from "./route";
import { Shell } from "./shell";

// A backend test checks this file against the API's own models.
const comparison = saved.comparison as unknown as Comparison;
const runs = saved.runs as unknown as RunSummary[];
const asOf = Date.parse(saved.captured_at);

export function EvaluationsPage() {
  return (
    <Shell current="Evaluations">
      <ComparisonView comparison={comparison} asOf={asOf} refused />
      <Judge />
      <section className="page pb-20 pt-14" aria-labelledby="runs-title">
        <h2 id="runs-title" className="heading">
          All runs
        </h2>
        <Runs runs={runs} asOf={asOf} />
        <HowToRun />
      </section>
    </Shell>
  );
}

export function HowToRun() {
  return (
    <p className="mt-5 max-w-[65ch] text-muted">
      Runs are started from the command line or by CI. <a href={`${CODE}#evaluations`}>How to run one</a>
    </p>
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
