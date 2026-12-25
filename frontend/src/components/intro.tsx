import { follow } from "@/lib/browser";
import { duration } from "@/lib/format";
import type { RequestSummary } from "@/lib/requests";
import { SmallRoute } from "./route";

export interface Example {
  request: RequestSummary;
  title: string;
  text: string;
}

/** For someone who has never heard of a gateway: what it does, and three requests that show it. */
export function Intro({ examples }: { examples: Example[] }) {
  return (
    <section className="intro" aria-label="What this is">
      <div className="page grid gap-x-14 gap-y-8 py-10 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)] lg:items-center lg:py-14">
        <p className="intro-sentence">
          This gateway sits between an app and its AI models: if a model fails it tries again or switches to
          another, and it reuses answers it already has.
        </p>
        <ul className="intro-examples">
          {examples.map(({ request, title, text }) => (
            <li key={request.id}>
              <a className="example" href={`?request=${request.id}`} onClick={follow}>
                <SmallRoute request={request} drawn />
                <span>
                  <strong>{title}</strong>
                  <span className="example-text">
                    {text} It took {duration(request.latency_ms)}.
                  </span>
                </span>
              </a>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
