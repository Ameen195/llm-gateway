import { type ReactNode, useEffect, useRef } from "react";
import { addressWith, go } from "@/lib/browser";
import { ago, clock, count, duration, money } from "@/lib/format";
import {
  type Attempt,
  type Line,
  lineOf,
  modelName,
  problem,
  providerOf,
  type RequestDetail as Detail,
  storyOf,
} from "@/lib/requests";
import { visitorsTime } from "@/lib/sample";
import { Stop } from "./route";
import { RouteMap } from "./route-map";

export function RequestDetail({
  request,
  asOf,
  opened,
  query,
}: {
  request: Detail;
  asOf: number;
  opened: number | null;
  query: URLSearchParams;
}) {
  const article = useRef<HTMLElement>(null);
  // The page has changed without loading, so say so to anyone who cannot see it.
  useEffect(() => {
    window.scrollTo(0, 0);
    article.current?.focus({ preventScroll: true });
  }, [request.id]);

  const back = addressWith(query, { request: null });
  return (
    <article ref={article} tabIndex={-1} aria-labelledby="story" className="pb-20 outline-none">
      <div className="page pt-8">
        <a
          className="back"
          href={back}
          onClick={(event) => {
            event.preventDefault();
            go(back);
          }}
        >
          All requests
        </a>
        <h1 id="story" className="title mt-4 max-w-[24ch]">
          {storyOf(request)}
        </h1>
        <p className="mt-3 text-muted">
          {ago(asOf - Date.parse(request.started_at))}
          {opened !== null && `, on ${clock(visitorsTime(request.started_at, asOf, opened))}`}
        </p>
      </div>

      <div className="map-band">
        <div className="page">
          <RouteMap request={request} />
          {request.attempts.length > 0 && (
            <p className="map-scale">
              A longer line took longer. It is not exactly to scale: short ones are stretched to fit their labels.
            </p>
          )}
        </div>
      </div>

      <div className="page grid gap-x-16 gap-y-12 pt-10 lg:grid-cols-[minmax(0,7fr)_minmax(0,4fr)]">
        <div>
          <h2 className="heading">Step by step</h2>
          <Steps request={request} />
          <Texts request={request} />
        </div>
        <Facts request={request} />
      </div>
    </article>
  );
}

export function Steps({ request }: { request: Pick<Detail, "attempts" | "cache_status" | "error_code" | "latency_ms" | "model" | "project" | "requested_model" | "status"> }) {
  const { attempts } = request;
  const first = attempts[0];
  return (
    <ol className="steps">
      <li className={`step step-${first ? lineOf(first.model) : request.status === "ok" ? "cache" : "none"}`}>
        <Mark>
          <circle className="stop-app" cx={12} cy={12} r={7} />
        </Mark>
        <p className="step-title">
          {request.project} asks for{" "}
          {request.model === null ? request.requested_model : modelName(request.requested_model)}
        </p>
      </li>
      {attempts.map((attempt, index) => (
        <Try key={index} attempt={attempt} nextModel={attempts[index + 1]?.model} />
      ))}
      {attempts.length === 0 && (
        <li className="step">
          <Mark>
            <Stop status={request.status === "ok" ? "ok" : "error"} x={12} y={12} size={9} />
          </Mark>
          <p className="step-title">
            {request.cache_status === "hit" && "The gateway already had this answer"}
            {request.cache_status === "joined" && "The same question was already on its way"}
            {request.status === "error" && problem(request.error_code, "The gateway")}
          </p>
          <p className="step-note">
            {request.cache_status === "hit" &&
              `${providerOf(request.model!)} gave it earlier to the same question. It came back in ${duration(request.latency_ms)}, and nobody was paid.`}
            {request.cache_status === "joined" &&
              `One call to ${providerOf(request.model!)} answered both, so only one was paid for.`}
            {request.status === "error" && "No provider was called, so it cost nothing."}
          </p>
        </li>
      )}
    </ol>
  );
}

export function Try({
  attempt,
  nextModel,
  name,
  lineFor = lineOf,
}: {
  attempt: Attempt;
  nextModel: string | undefined;
  /** What to call the model, if not by its provider. */
  name?: string;
  lineFor?: (model: string) => Line;
}) {
  const provider = name ?? providerOf(attempt.model);
  const title =
    attempt.status === "ok"
      ? `${provider} answered`
      : attempt.status === "cancelled"
        ? `The app hung up while ${provider} was answering`
        : problem(attempt.error_code, provider);
  return (
    <li className={nextModel ? `step step-${lineFor(nextModel)}` : "step"}>
      <Mark>
        <Stop status={attempt.status} x={12} y={12} size={9} />
      </Mark>
      <p className="step-title">{title}</p>
      <p className="step-note">
        {name === undefined && modelName(attempt.model)}
        {attempt.status !== "skipped" && (
          <>
            {attempt.waited_ms > 0 && `${name === undefined ? ", a" : "A"}sked after a pause of ${duration(attempt.waited_ms)}`}
            {`${name === undefined || attempt.waited_ms > 0 ? ". " : ""}Took ${duration(attempt.latency_ms)}`}
            {attempt.output_tokens > 0 && name === undefined && ` and cost ${money(attempt.cost_usd)}`}
            {attempt.status === "error" &&
              attempt.output_tokens === 0 &&
              attempt.prompt_tokens === 0 &&
              name === undefined &&
              ", at no cost"}
          </>
        )}
        .
      </p>
    </li>
  );
}

export function Mark({ children }: { children: ReactNode }) {
  return (
    <svg className="step-mark" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      {children}
    </svg>
  );
}

/** Written by people and models, so it can contain anything. React adds it as text, never as HTML. */
function Texts({ request }: { request: Detail }) {
  if (request.text === null) {
    return (
      <p className="mt-12 max-w-[60ch] text-muted">
        {request.saves_text
          ? "The question and answer are gone: saved text is deleted after 7 days."
          : `The question and answer were not saved. That is the default, and ${request.project} has not changed it.`}
      </p>
    );
  }
  return (
    <>
      <h2 className="heading mt-12">Question</h2>
      <pre className="text" data-testid="prompt" tabIndex={0} aria-label="Question">
        {request.text.prompt}
      </pre>
      <h2 className="heading mt-10">Answer</h2>
      {request.text.reply ? (
        <pre className="text text-answer" data-testid="reply" tabIndex={0} aria-label="Answer">
          {request.text.reply}
        </pre>
      ) : (
        <p className="mt-3 text-muted">There was none.</p>
      )}
    </>
  );
}

function Facts({ request }: { request: Detail }) {
  const facts: [string, ReactNode][] = [
    ["Total time", duration(request.latency_ms)],
    ...(request.first_token_ms === null
      ? []
      : [["First words after", duration(request.first_token_ms)] as [string, ReactNode]]),
    ["Cost", money(request.cost_usd)],
    ...(request.saved_usd === null ? [] : [["Saved by the cache", money(request.saved_usd)] as [string, ReactNode]]),
    ["Tokens in", count(request.prompt_tokens)],
    ["Tokens out", count(request.output_tokens)],
    ["Asked for", request.requested_model],
    ["Answered by", request.status === "ok" ? request.model : "nobody"],
    ["Status", request.http_status],
    // The playground has none. Its row among the keys is only a name.
    ["Key", request.key_prefix.startsWith("gw_") ? `${request.key_prefix}…` : "none, sent by the admin"],
    ["Request ID", request.request_id],
  ];
  return (
    <aside aria-labelledby="facts-title">
      <h2 id="facts-title" className="heading">
        Details
      </h2>
      <dl className="facts">
        {facts.map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {request.tokens_estimated && (
        <p className="mt-3 text-sm text-muted">
          The provider did not report every token, so these are estimates.
        </p>
      )}
    </aside>
  );
}
