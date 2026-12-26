import type { ReactNode } from "react";
import type { components } from "@/lib/api-types";
import { ago, count, exactMoney } from "@/lib/format";
import { lineOf, modelName, providerOf } from "@/lib/requests";
import saved from "@/sample/projects.json";
import { Shell } from "./shell";

export type Project = components["schemas"]["ProjectSettings"];
export type Key = components["schemas"]["KeySettings"];

// A backend test checks this file against the API's own models.
const projects = saved.projects as unknown as Project[];
const asOf = Date.parse(saved.captured_at);

export function SettingsPage() {
  return (
    <Shell current="Settings">
      <div className="page page-top">
        <h1 className="title">Settings</h1>
        <p className="statement">
          Each app is a project with its own keys, budget and way around a failing model. <strong>View only:</strong>{" "}
          changing anything needs the <a href="/admin/settings">admin login</a>.
        </p>
      </div>
      <div className="page pb-16">
        <div className="projects">
          {projects.map((project) => (
            <ProjectSection key={project.name} project={project} asOf={asOf} />
          ))}
        </div>
      </div>
    </Shell>
  );
}

/** What changes each setting. The sample has none of these. */
export interface Editors {
  budget: ReactNode;
  fallbacks: ReactNode;
  cache: ReactNode;
  text: ReactNode;
  key: (key: Key) => ReactNode;
  newKey: ReactNode;
}

export function ProjectSection({ project, asOf, edit }: { project: Project; asOf: number; edit?: Editors }) {
  const id = `project-${project.name}`;
  const hours = project.cache_ttl_seconds === null ? null : project.cache_ttl_seconds / 3600;
  return (
    <section className="project" aria-labelledby={id}>
      <div className="project-name">
        <h2 id={id}>{project.name}</h2>
        <p className="text-muted">Created {ago(asOf - Date.parse(project.created_at))}</p>
        {project.playground && (
          <p className="mt-1">
            For your own questions in the <a href="/admin/playground">Playground</a>. No app can use it.
          </p>
        )}
      </div>

      <div>
        <h3>Budget</h3>
        <Budget project={project} />
        {edit?.budget}
      </div>

      <div>
        <h3>If a model fails</h3>
        {project.playground ? (
          <p className="text-muted">No other one is asked, so your text goes only to the provider that you pick.</p>
        ) : project.fallbacks.length === 0 ? (
          <p className="text-muted">Nothing else is tried after a second attempt. The app gets an error.</p>
        ) : (
          <ul className="chains">
            {project.fallbacks.map(({ model, then }) => (
              <li key={model}>
                <Station model={model} />
                {then.map((next) => (
                  <span key={next} className="chain-next">
                    <svg viewBox="0 0 44 34" aria-hidden="true" focusable="false">
                      <path className={`line line-${lineOf(next)}`} d="M2 6H10L32 28H42" />
                      <path className={`line line-${lineOf(model)}`} d="M0 6H10" />
                    </svg>
                    <span className="sr-only">, then </span>
                    <Station model={next} />
                  </span>
                ))}
              </li>
            ))}
          </ul>
        )}
        {edit?.fallbacks}
      </div>

      <div>
        <h3>What it keeps</h3>
        <ul className="keeps">
          <li>
            {hours === null
              ? "Does not reuse answers"
              : `Reuses answers for ${hours} ${hours === 1 ? "hour" : "hours"}`}
            {edit?.cache}
          </li>
          <li>
            {project.saves_text ? "Saves questions and answers for 7 days" : "Does not save questions or answers"}
            {edit?.text}
          </li>
        </ul>
      </div>

      <div className="project-keys">
        <h3>Keys</h3>
        {project.playground ? (
          <p className="text-muted">None. Only the admin login opens it.</p>
        ) : (
          <>
            <ul className="keys">
              {project.keys.map((key) => (
                <KeyRow key={key.prefix} value={key} asOf={asOf} edit={edit?.key(key)} />
              ))}
            </ul>
            {edit?.newKey}
          </>
        )}
      </div>
    </section>
  );
}

function Station({ model }: { model: string }) {
  return (
    <span className="station">
      <span className={`station-sign station-${lineOf(model)}`}>{providerOf(model)}</span> {modelName(model)}
    </span>
  );
}

/** The month's budget as a line: how far it has come, and where it ends. */
function Budget({ project }: { project: Project }) {
  const { monthly_budget_usd: limit, spent_usd: spent } = project;
  if (limit === null) {
    return (
      <>
        <svg className="budget" aria-hidden="true" focusable="false">
          <line className="line line-ghost" x1="8" x2="100%" y1="12" y2="12" />
          <circle className="stop-app" cx="9" cy="12" r="6.5" />
        </svg>
        <p>
          <strong>{exactMoney(spent)}</strong> spent this month. <span className="text-muted">There is no limit.</span>
        </p>
      </>
    );
  }
  const share = Math.min(Number(spent) / Number(limit), 1);
  const at = `${Math.max(share * 97, 3)}%`;
  return (
    <>
      <svg className="budget" aria-hidden="true" focusable="false">
        <line className="budget-rest" x1="8" x2="98.5%" y1="12" y2="12" />
        <line className="line line-ink" x1="8" x2={at} y1="12" y2="12" />
        <circle className="stop-answer" cx={at} cy="12" r="7" />
        <line className="budget-end" x1="99%" x2="99%" y1="3" y2="21" />
      </svg>
      <p>
        <strong>{exactMoney(spent)}</strong> of ${Number(limit).toFixed(2)} spent this month{" "}
        <span className="text-muted">({Math.round(share * 100)}%). After that, requests are refused.</span>
      </p>
    </>
  );
}

function KeyRow({ value, asOf, edit }: { value: Key; asOf: number; edit?: ReactNode }) {
  const revoked = value.revoked_at !== null;
  return (
    <li className={revoked ? "key key-revoked" : "key"}>
      <span className="key-prefix">{value.prefix}…</span>
      <span>
        {revoked
          ? `Revoked ${ago(asOf - Date.parse(value.revoked_at!))}`
          : `${count(value.requests_per_minute)} requests a minute`}
        {!revoked && value.evals && ", may run evaluations"}
      </span>
      <span className="text-muted">Created {ago(asOf - Date.parse(value.created_at))}</span>
      {!revoked && edit}
    </li>
  );
}
