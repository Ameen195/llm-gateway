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
      <div className="page intro-columns">
        <p className="intro-sentence">
          This gateway sits between an app and its AI models: it retries, switches models when one fails, and
          reuses answers. It also tracks what every request costs, and tests prompts before they go live.
        </p>
        <ul className="intro-examples">
          {examples.map(({ request, title, text }, index) => (
            <li key={request.id}>
              <a className="example" href={`/requests?request=${request.id}`}>
                {/* The one moving thing on this page: a line fails, and the route goes on. */}
                <SmallRoute request={request} drawn={index === 0} />
                <span>
                  <strong>{title}</strong>
                  <span className="example-text">
                    {text} It took {duration(request.latency_ms).replace(" ", "\u00a0")}.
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
