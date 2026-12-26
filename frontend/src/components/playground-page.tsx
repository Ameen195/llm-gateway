"use client";

import { useEffect, useRef, useState } from "react";
import { useReady } from "@/lib/browser";
import { duration } from "@/lib/format";
import { type Model, MODELS, play, type Run } from "@/lib/mock";
import type { Line } from "@/lib/requests";
import saved from "@/sample/playground.json";
import { Mark, Try } from "./request-detail";
import { SmallRoute, Stop } from "./route";
import { Shell } from "./shell";
import { Track } from "./track";

interface Side {
  model: Model;
  backup: boolean;
}

const LONGEST = 500;
const FIRST_QUESTION = "My parcel has not arrived. Where is it?";
// Together these show what the gateway is for: one model fails and is replaced, the other is slow.
const FIRST_SIDES: [Side, Side] = [
  { model: "error", backup: true },
  { model: "slow", backup: false },
];

export function PlaygroundPage() {
  const ready = useReady();
  const [question, setQuestion] = useState(FIRST_QUESTION);
  const [rules, setRules] = useState(saved.rules);
  const [sides, setSides] = useState(FIRST_SIDES);
  const [runs, setRuns] = useState<[Run | null, Run | null]>([null, null]);
  const current = useRef<AbortController | null>(null);
  useEffect(() => () => current.current?.abort(), []);

  const busy = runs.some((run) => run !== null && run.result === null);
  const change = (index: number, changes: Partial<Side>) =>
    setSides(sides.map((side, i) => (i === index ? { ...side, ...changes } : side)) as [Side, Side]);

  const send = () => {
    current.current?.abort();
    const controller = new AbortController();
    current.current = controller;
    sides.forEach(({ model, backup }, index) => {
      void play(
        { model, fallback: backup ? "echo" : null, instructions: rules, question },
        controller.signal,
        (run) => {
          if (controller.signal.aborted) return;
          setRuns((before) => (index === 0 ? [run, before[1]] : [before[0], run]));
        },
      );
    });
  };

  return (
    <Shell current="Playground">
      <div className="page page-top pb-16">
        <h1 className="title">Playground</h1>
        <p className="statement">
          Send one message to two models and watch how the gateway deals with them.{" "}
          <strong>Simulated in your browser:</strong> nothing you write is sent anywhere.
        </p>

        <div className="workbench">
        <form
          className="ask"
          onSubmit={(event) => {
            event.preventDefault();
            send();
          }}
        >
          <label htmlFor="question">Your message</label>
          <textarea
            id="question"
            rows={2}
            maxLength={LONGEST}
            value={question}
            disabled={!ready}
            onChange={(event) => setQuestion(event.target.value)}
          />
          <div className="pick">
            {sides.map((side, index) => (
              <SidePicker key={index} index={index} side={side} ready={ready} change={(c) => change(index, c)} />
            ))}
          </div>
          {sides.some(({ model }) => model === "triage") && (
            <div className="rules">
              <label htmlFor="rules">Sorting rules</label>
              <textarea id="rules" rows={9} maxLength={2000} value={rules} onChange={(event) => setRules(event.target.value)} />
            </div>
          )}
          <button type="submit" className="button" disabled={!ready}>
            {busy ? "Start again" : "Send to both"}
          </button>
        </form>

        <div className="sides results">
          {runs.map((run, index) => (
            <Result key={index} index={index} run={run} />
          ))}
        </div>
        </div>
      </div>
    </Shell>
  );
}

function SidePicker({
  index,
  side,
  ready,
  change,
}: {
  index: number;
  side: Side;
  ready: boolean;
  change: (changes: Partial<Side>) => void;
}) {
  const chosen = MODELS.find(({ model }) => model === side.model)!;
  const id = `model-${index}`;
  return (
    <fieldset>
      <legend className="sr-only">Model {index + 1}</legend>
      <label htmlFor={id}>{index === 0 ? "First model" : "Second model"}</label>
      <span className="field field-wide">
        <select
          id={id}
          value={side.model}
          disabled={!ready}
          aria-describedby={`${id}-text`}
          onChange={(event) => change({ model: event.target.value as Model })}
        >
          {MODELS.map(({ model, name }) => (
            <option key={model} value={model}>
              {name}
            </option>
          ))}
        </select>
      </span>
      <p id={`${id}-text`} className="text-muted">
        {chosen.text}
      </p>
      <label className="tick">
        <input
          type="checkbox"
          checked={side.backup}
          disabled={!ready || side.model === "echo"}
          onChange={(event) => change({ backup: event.target.checked })}
        />
        If it fails, ask &ldquo;Repeats you&rdquo;
      </label>
    </fieldset>
  );
}

/** The backup has a colour of its own, so that a fallback is a change of line here as well. */
const lineFor = (model: string): Line => (model === "mock/echo" ? "backup" : "mock");

const nameOf = (model: string) => MODELS.find((one) => `mock/${one.model}` === model)!.name;

function Result({ index, run }: { index: number; run: Run | null }) {
  const title = index === 0 ? "First route" : "Second route";
  if (run === null) {
    return (
      <section aria-label={title} className="result result-empty">
        <Track end="waiting" />
        <p className="text-muted">The {title.toLowerCase()} appears here.</p>
      </section>
    );
  }
  const { result, attempts, asking, answer } = run;
  return (
    <section aria-label={title} className="result">
      <h2 className="heading" aria-live="polite">
        {result ? outcome(run) : `Asking \u201c${nameOf(asking ?? attempts.at(-1)!.model)}\u201d`}
      </h2>
      <p className="text-muted">
        {result ? `${duration(result.latency_ms)} in total` : asking ? "Waiting for the answer" : "Pausing before the next try"}
      </p>
      {result && <SmallRoute request={result} lineFor={lineFor} />}
      <ol className="steps">
        <li className={`step step-${lineFor(attempts[0]?.model ?? asking ?? "")}`}>
          <Mark>
            <circle className="stop-app" cx={12} cy={12} r={7} />
          </Mark>
          <p className="step-title">You ask</p>
        </li>
        {attempts.map((attempt, position) => (
          <Try
            key={position}
            attempt={attempt}
            nextModel={attempts[position + 1]?.model ?? (result ? undefined : (asking ?? attempt.model))}
            name={`\u201c${nameOf(attempt.model)}\u201d`}
            lineFor={lineFor}
          />
        ))}
        {!result && (
          <li className="step">
            <Mark>
              <Stop status="skipped" x={12} y={12} size={8} />
            </Mark>
            <p className="step-title text-muted">{asking ? "On the way" : "A short pause"}</p>
          </li>
        )}
      </ol>
      {answer && (
        <>
          <h3 className="mt-6 font-bold">Answer</h3>
          <p className="text text-answer" data-testid={`answer-${index}`}>
            {answer}
          </p>
        </>
      )}
    </section>
  );
}

function outcome({ attempts, answer, result }: Run): string {
  const first = attempts[0]!;
  const last = attempts.at(-1)!;
  if (result!.status === "error") {
    return answer ? "It broke off, and it was too late to switch" : "No answer: every try failed";
  }
  if (first.model !== last.model) return `\u201c${nameOf(first.model)}\u201d failed, so \u201c${nameOf(last.model)}\u201d answered`;
  return attempts.length > 1 ? "Answered on the second try" : "Answered on the first try";
}
