"use client";

import { type FormEvent, type ReactNode, useState } from "react";
import type { components } from "@/lib/api-types";
import { count, duration, money } from "@/lib/format";
import { type Problem, useAsk, useLive } from "@/lib/live";
import { modelName, providerOf } from "@/lib/requests";
import { AdminShell, WhenLoaded } from "./admin-shell";
import { Steps } from "./request-detail";
import { SmallRoute } from "./route";
import { Track } from "./track";
import { PlaygroundWaiting } from "./waiting";

type State = components["schemas"]["PlaygroundState"];
type Model = components["schemas"]["PlaygroundModel"];
type Reply = components["schemas"]["PlaygroundReply"];

/** One side's question. Without a reply or a problem it is still on its way. */
interface Asked {
  model: string;
  reply?: Reply;
  problem?: Problem;
}

export function LivePlayground() {
  return (
    <AdminShell current="Playground" waiting={<PlaygroundWaiting />}>
      <PlaygroundNow />
    </AdminShell>
  );
}

function PlaygroundNow() {
  const live = useLive<State>("/playground");
  return <WhenLoaded live={live} waiting={<PlaygroundWaiting />}>{(state) => <Playground state={state} onSpent={live.refresh} />}</WhenLoaded>;
}

/** Two providers if there are two, because comparing them is what this page is for. */
function firstModels(models: Model[]): [string, string] {
  const first = models[0]!;
  const other = models.find(({ sent_to }) => sent_to !== null && sent_to !== first.sent_to);
  return [first.model, (other ?? models[1] ?? first).model];
}

function Playground({ state, onSpent }: { state: State; onSpent: () => void }) {
  const ask = useAsk();
  const [message, setMessage] = useState("");
  const [sides, setSides] = useState(() => firstModels(state.models));
  const [asked, setAsked] = useState<Asked[]>([]);
  const busy = asked.some(({ reply, problem }) => !reply && !problem);

  const receiverOf = (model: string) => state.models.find((one) => one.model === model)?.sent_to ?? null;
  const receivers = [...new Set(sides.map(receiverOf).filter((name) => name !== null))].sort();

  const send = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return; // Sending twice would cost twice.
    setAsked(sides.map((model) => ({ model })));
    await Promise.all(
      sides.map(async (model, index) => {
        const result: Asked = await ask<Reply>("POST", "/playground", { model, message }).then(
          (reply) => ({ model, reply }),
          (problem: Problem) => ({ model, problem }),
        );
        setAsked((before) => before.map((one, i) => (i === index ? result : one)));
      }),
    );
    onSpent();
  };

  return (
    <div className="page page-top pb-16">
      <h1 className="title">Playground</h1>
      <p className="statement">
        Send one message to two models and compare their answers.{" "}
        {state.models.every(({ sent_to }) => sent_to === null)
          ? "No provider has a key in this gateway, so there is only the mock."
          : "These are real calls, and they cost money on a paid plan."}
      </p>

      <div className="workbench">
      <form className="ask" onSubmit={send}>
        <label htmlFor="question">Your message</label>
        <textarea
          id="question"
          rows={4}
          required
          maxLength={state.longest_question}
          value={message}
          onChange={(event) => setMessage(event.target.value)}
        />
        <div className="pick">
          {sides.map((model, index) => (
            <Picker
              key={index}
              label={index === 0 ? "First model" : "Second model"}
              id={`model-${index}`}
              models={state.models}
              value={model}
              sentTo={receiverOf(model)}
              onChange={(name) => setSides(sides.map((side, i) => (i === index ? name : side)) as [string, string])}
            />
          ))}
        </div>
        <Receivers names={receivers} savesText={state.saves_text} />
        <div>
          {/* Not `disabled`: that would lose the focus. */}
          <button type="submit" className="button" aria-disabled={busy}>
            {busy ? "Waiting for the answers" : receivers.length > 0 ? `Send to ${receivers.join(" and ")}` : "Send to both"}
          </button>
          <p className="mt-2 text-sm text-muted">
            {money(state.spent_usd)} of {money(state.monthly_budget_usd)} spent this month. An answer stops after{" "}
            {count(state.longest_reply_tokens)} tokens, and a model&rsquo;s thinking counts as part of it. A model that
            fails is asked once more.
          </p>
        </div>
      </form>

      <div className="sides results">
        {asked.length > 0
          ? asked.map((one, index) => (
              <Result
                key={index}
                title={index === 0 ? "First answer" : "Second answer"}
                asked={one}
                longest={state.longest_reply_tokens}
              />
            ))
          : ["first", "second"].map((which) => (
              <div key={which} className="result">
                <Track end="waiting" />
                <p className="text-muted">The {which} answer appears here.</p>
              </div>
            ))}
      </div>
      </div>
    </div>
  );
}

function Picker({
  label,
  id,
  models,
  value,
  sentTo,
  onChange,
}: {
  label: string;
  id: string;
  models: Model[];
  value: string;
  sentTo: string | null;
  onChange: (model: string) => void;
}) {
  const providers = [...new Set(models.map(({ model }) => providerOf(model)))];
  return (
    <div>
      <label htmlFor={id}>{label}</label>
      <span className="field field-wide">
        <select id={id} value={value} aria-describedby={`${id}-goes`} onChange={(event) => onChange(event.target.value)}>
          {providers.map((provider) => (
            <optgroup key={provider} label={provider}>
              {models
                .filter(({ model }) => providerOf(model) === provider)
                .map(({ model }) => (
                  <option key={model} value={model}>
                    {provider}: {modelName(model)}
                  </option>
                ))}
            </optgroup>
          ))}
        </select>
      </span>
      <p id={`${id}-goes`}>{sentTo === null ? "Stays in your gateway" : `Goes to ${sentTo}`}</p>
    </div>
  );
}

/** From their own terms, read on 2026-12-26. */
const TERMS: Record<string, ReactNode> = {
  Google: (
    <>
      With a free Gemini key, Google may use it to improve its products, and people may read it (
      <a href="https://ai.google.dev/gemini-api/terms">Google&rsquo;s terms</a>). Send nothing private.
    </>
  ),
  Groq: (
    <>
      Groq does not keep it by default, but may store it for up to 30 days to fix errors or look into abuse (
      <a href="https://console.groq.com/docs/your-data">Groq&rsquo;s data page</a>).
    </>
  ),
};

function Receivers({ names, savesText }: { names: string[]; savesText: boolean }) {
  return (
    <div className="receivers" role="group" aria-label="Who receives it">
      <p aria-live="polite">
        {names.length > 0 ? (
          <>
            Your message goes to <strong>{names.join(" and ")}</strong>, and to no other provider.
          </>
        ) : (
          <>
            Your message goes to <strong>no provider</strong>. Both models are the gateway&rsquo;s own mock.
          </>
        )}
      </p>
      <ul>
        {names.map((name) => (
          <li key={name}>{TERMS[name]}</li>
        ))}
        <li>
          {savesText
            ? "Your gateway saves the message and the answers for 7 days, because that is switched on in Settings."
            : "Your gateway logs the time and cost, but not the text."}
        </li>
      </ul>
    </div>
  );
}

function Result({ title, asked: { model, reply, problem }, longest }: { title: string; asked: Asked; longest: number }) {
  const name = modelName(model);
  const request = reply?.request;
  const answered = reply && reply.problem === null;
  return (
    <section aria-label={title} className="result">
      <h2 className="heading" aria-live="polite">
        {answered
          ? `${name} answered`
          : reply
            ? `${name} did not answer`
            : problem
              ? problem.code === "unreachable"
                ? `No answer from ${name} arrived`
                : `${name} was not asked`
              : `Asking ${name}`}
      </h2>
      {!reply && !problem && <p className="text-muted">Waiting for the whole answer</p>}
      {request && (
        <p className="text-muted">
          {duration(request.latency_ms)}, {money(request.cost_usd)}, {count(request.output_tokens)} tokens out
        </p>
      )}
      {(problem || reply?.problem) && (
        <p className="problem mt-3">
          {problem?.message ?? reply?.problem}
          {problem?.code === "unreachable" && " The model may have been asked all the same. If so, it is in Requests."}
        </p>
      )}
      {answered && (
        <>
          {reply.answer ? (
            // From a model, so it can contain anything. React adds it as text, never as HTML.
            <p className="text text-answer" data-testid="answer">
              {reply.answer}
            </p>
          ) : (
            <p className="mt-4">It sent no text.</p>
          )}
          {reply.cut_off && (
            <p className="mt-3 text-muted">
              It stopped at the limit of {count(longest)} tokens
              {reply.answer ? ", so the end is missing." : " before it had written anything."}
            </p>
          )}
        </>
      )}
      {request && (
        <>
          <SmallRoute request={request} />
          <Steps request={request} />
          <p className="mt-4">
            <a href={`/admin/requests?days=1&request=${request.id}`}>Open it in Requests</a>
          </p>
        </>
      )}
    </section>
  );
}
