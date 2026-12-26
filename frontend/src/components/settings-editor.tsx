"use client";

import { type FormEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { modelName, providerOf } from "@/lib/requests";
import { type Problem, useAsk } from "@/lib/live";
import { Stop } from "./route";
import { type Editors, type Key, type Project, ProjectSection } from "./settings-page";
import { Track } from "./track";

const MOST_FALLBACKS = 3;
/** From here on, looking through all of them takes longer than typing a name. */
const MANY = 5;

interface Question {
  message: string;
  action: string;
  answer: (yes: boolean) => void;
}

/** Sends a change. If it can break something, the gateway says how, and it is sent again after a yes. */
type Change = (send: (confirmed: boolean) => Promise<unknown>, action: string, done: string) => Promise<boolean>;

export function SettingsEditor({
  projects,
  asOf,
  onChanged,
}: {
  projects: readonly Project[];
  asOf: number;
  onChanged: () => void;
}) {
  const ask = useAsk();
  const [question, setQuestion] = useState<Question | null>(null);
  const [newKey, setNewKey] = useState<string | null>(null);
  const [done, setDone] = useState("");
  const [search, setSearch] = useState("");
  const found = projects.filter(({ name }) => name.toLowerCase().includes(search.trim().toLowerCase()));

  const change: Change = async (send, action, message) => {
    setDone("");
    try {
      await send(false);
    } catch (problem) {
      const { code, message: why } = problem as Problem;
      if (code !== "needs_confirmation") throw problem;
      const yes = await new Promise<boolean>((answer) => setQuestion({ message: why, action, answer }));
      setQuestion(null);
      if (!yes) return false;
      await send(true);
    }
    setDone(message);
    onChanged();
    return true;
  };

  const create = async (project: string, perMinute: number, evals: boolean) => {
    setDone("");
    const { key } = await ask<{ key: string }>("POST", "/keys", {
      project,
      requests_per_minute: perMinute,
      evals,
    });
    setNewKey(key);
    onChanged();
    return true;
  };

  const editorsFor = (project: Project): Editors => {
    const path = `/projects/${encodeURIComponent(project.name)}`;
    const patch = (body: object) => (confirmed: boolean) => ask("PATCH", path, { ...body, confirmed });
    // The gateway refuses the rest for the playground, so it is not offered.
    const app = !project.playground;
    return {
      budget: <EditBudget project={project} change={change} patch={patch} />,
      fallbacks: app && <EditFallbacks project={project} change={change} patch={patch} />,
      cache: app && <EditCache project={project} change={change} patch={patch} />,
      text: (
        <Now
          label={project.saves_text ? "Stop saving" : "Start saving"}
          about={`questions and answers of ${project.name}`}
          act={() =>
            change(
              patch({ saves_text: !project.saves_text }),
              "Save questions and answers",
              project.saves_text
                ? `${project.name} no longer saves text. What is saved goes after 7 days.`
                : `${project.name} now saves questions and answers for 7 days.`,
            )
          }
        />
      ),
      key: (key) => <EditKey value={key} change={change} />,
      newKey: <NewKey project={project.name} create={create} />,
    };
  };

  return (
    <>
      <div className="page page-top settings-top">
        <div>
          <h1 className="title">Settings</h1>
          <p className="statement">
            Each app is a project with its own keys, budget and way around a failing model. Changes apply from the
            next request on.
          </p>
        </div>
        {/* The one main button of this page. A new project starts with one key. */}
        <section className="new-project" aria-labelledby="new-project">
          <h2 id="new-project" className="sr-only">
            New project
          </h2>
          <NewKey project={null} create={create} />
        </section>
      </div>
      <p className="page saved" role="status">
        {done}
      </p>
      <div className="page pb-16">
        {projects.length > MANY && (
          <p className="find">
            <label htmlFor="find">Find a project</label>
            <input id="find" type="search" autoComplete="off" value={search} onChange={(event) => setSearch(event.target.value)} />
            <span className="text-muted" role="status">
              {found.length === projects.length ? `${projects.length} projects` : `${found.length} of ${projects.length} projects`}
            </span>
          </p>
        )}
        {projects.length === 0 && (
          <div className="state">
            <Track end="waiting" />
            <p className="statement">There is no project yet. Create the first one, and give its key to an app.</p>
          </div>
        )}
        <div className="projects">
          {found.map((project) => (
            <ProjectSection key={project.name} project={project} asOf={asOf} edit={editorsFor(project)} />
          ))}
        </div>
      </div>
      {question && <Confirm question={question} />}
      {newKey && <ShowKey value={newKey} onClose={() => setNewKey(null)} />}
    </>
  );
}

// --- Dialogs -------------------------------------------------------------------------------------

function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    // Remember who opened it, and go back there afterwards.
    const before = document.activeElement as HTMLElement | null;
    dialog.current?.showModal();
    return () => before?.focus?.();
  }, []);
  return (
    <dialog
      ref={dialog}
      aria-labelledby={id}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      <h2 id={id} className="heading">
        {title}
      </h2>
      {children}
    </dialog>
  );
}

function Confirm({ question: { message, action, answer } }: { question: Question }) {
  return (
    <Dialog title={`${action}?`} onClose={() => answer(false)}>
      <p className="mt-3">{message}</p>
      <p className="dialog-buttons">
        {/* First, so that it has the focus and Enter breaks nothing. */}
        <button type="button" className="button button-quiet" autoFocus onClick={() => answer(false)}>
          Cancel
        </button>
        <button type="button" className="button button-danger" onClick={() => answer(true)}>
          {action}
        </button>
      </p>
    </Dialog>
  );
}

/** The key is only in this component's memory. When it closes, it is gone. */
function ShowKey({ value, onClose }: { value: string; onClose: () => void }) {
  const [copied, setCopied] = useState<"no" | "yes" | "failed">("no");
  const copy = () => {
    // Not every browser allows this, for example without HTTPS.
    navigator.clipboard?.writeText(value).then(
      () => setCopied("yes"),
      () => setCopied("failed"),
    ) ?? setCopied("failed");
  };
  return (
    <Dialog title="Copy the new key now" onClose={() => {}}>
      <p className="mt-3">It is shown only this once. Only its hash is stored, so nobody can look it up later.</p>
      <output className="new-key">{value}</output>
      <p className="dialog-buttons">
        <button type="button" className="button" autoFocus onClick={copy}>
          {copied === "yes" ? "Copied" : "Copy"}
        </button>
        <button type="button" className="button button-quiet" onClick={onClose}>
          I have saved it
        </button>
      </p>
      <p role="status">{copied === "failed" && "Copying did not work. Select the key and copy it yourself."}</p>
    </Dialog>
  );
}

// --- Forms ---------------------------------------------------------------------------------------

/** A button that opens a small form in its place. */
function Edit({
  label,
  about,
  save = "Save",
  main = false,
  onSave,
  onOpen,
  children,
}: {
  label: string;
  /** Whether this is the main button of the page. */
  main?: boolean;
  /** What this is about, for people who hear the button without seeing where it stands. */
  about: string;
  save?: string;
  onSave: (values: FormData) => Promise<boolean>;
  onOpen?: () => void;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const form = useRef<HTMLFormElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const opened = useRef(false);
  useEffect(() => {
    if (open) form.current?.querySelector<HTMLElement>("input, select")?.focus();
    else if (opened.current) button.current?.focus();
    opened.current = open;
  }, [open]);

  if (!open) {
    return (
      <button
        ref={button}
        type="button"
        className={main ? "button" : "edit"}
        onClick={() => {
          onOpen?.();
          setOpen(true);
        }}
      >
        {label}
        <span className="sr-only"> {about}</span>
      </button>
    );
  }
  const close = () => {
    setProblem(null);
    setOpen(false);
  };
  return (
    <form
      ref={form}
      className="edit-form"
      aria-label={`${label} ${about}`}
      onKeyDown={(event) => event.key === "Escape" && close()}
      onSubmit={async (event: FormEvent<HTMLFormElement>) => {
        event.preventDefault();
        if (busy) return;
        const values = new FormData(event.currentTarget);
        setBusy(true);
        setProblem(null);
        try {
          if (await onSave(values)) close();
        } catch (error) {
          setProblem((error as Problem).message);
        }
        setBusy(false);
      }}
    >
      {children}
      {problem && (
        <p className="problem" role="alert">
          {problem}
        </p>
      )}
      <p className="edit-buttons">
        <button type="submit" className="button" aria-disabled={busy}>
          {busy ? "Saving" : save}
        </button>
        <button type="button" className="button button-quiet" disabled={busy} onClick={close}>
          Cancel
        </button>
      </p>
    </form>
  );
}

/** A button that changes something at once. */
function Now({
  label,
  about,
  dangerous = false,
  act,
}: {
  label: string;
  about: string;
  /** It cannot be undone, so it must not look like the changes around it. */
  dangerous?: boolean;
  act: () => Promise<boolean>;
}) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  return (
    <>
      <button
        type="button"
        className={dangerous ? "revoke" : "edit"}
        // Not `disabled`: that would lose the focus, which has to come back here after a question.
        aria-disabled={busy}
        onClick={async () => {
          if (busy) return;
          setBusy(true);
          setProblem(null);
          await act().catch((error: Problem) => setProblem(error.message));
          setBusy(false);
        }}
      >
        {dangerous && (
          <svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
            <Stop status="error" x={10} y={10} size={7.5} />
          </svg>
        )}
        {label}
        <span className="sr-only"> {about}</span>
      </button>
      {problem && (
        <span className="problem" role="alert">
          {problem}
        </span>
      )}
    </>
  );
}

type Patch = (body: object) => (confirmed: boolean) => Promise<unknown>;
interface Editor {
  project: Project;
  change: Change;
  patch: Patch;
}

function EditBudget({ project, change, patch }: Editor) {
  const [none, setNone] = useState(project.monthly_budget_usd === null);
  return (
    <Edit
      label="Change"
      about={`the budget of ${project.name}`}
      onOpen={() => setNone(project.monthly_budget_usd === null)}
      onSave={(values) => {
        const amount = none ? null : String(values.get("amount")).replace(/[$\s]/g, "");
        return change(
          patch({ monthly_budget_usd: amount }),
          amount === null ? "Remove the budget" : "Lower the budget",
          amount === null ? `${project.name} has no limit now.` : `${project.name} may now spend $${amount} a month.`,
        );
      }}
    >
      <label>
        Dollars a month
        <input
          name="amount"
          inputMode="decimal"
          autoComplete="off"
          required={!none}
          disabled={none}
          pattern="\s*\$?\s*\d{1,9}(\.\d{1,12})?\s*"
          title="An amount such as 5 or 0.25"
          defaultValue={project.monthly_budget_usd === null ? "" : String(Number(project.monthly_budget_usd))}
        />
      </label>
      {!project.playground && (
        <label className="tick">
          <input type="checkbox" checked={none} onChange={(event) => setNone(event.target.checked)} />
          No limit
        </label>
      )}
    </Edit>
  );
}

function EditCache({ project, change, patch }: Editor) {
  const seconds = project.cache_ttl_seconds;
  const [off, setOff] = useState(seconds === null);
  return (
    <Edit
      label="Change"
      about={`how long ${project.name} reuses answers`}
      onOpen={() => setOff(seconds === null)}
      onSave={(values) => {
        const hours = off ? null : Number(values.get("hours"));
        return change(
          patch({ cache_hours: hours }),
          "Save",
          hours === null
            ? `${project.name} no longer reuses answers, and has forgotten those it had.`
            : `${project.name} now reuses answers for ${hours} ${hours === 1 ? "hour" : "hours"}.`,
        );
      }}
    >
      <label>
        Hours, from 1 to 168
        <input
          name="hours"
          type="number"
          min={1}
          max={168}
          required={!off}
          disabled={off}
          defaultValue={seconds === null ? 24 : Math.max(1, Math.round(seconds / 3600))}
        />
      </label>
      <label className="tick">
        <input type="checkbox" checked={off} onChange={(event) => setOff(event.target.checked)} />
        Do not reuse answers
      </label>
    </Edit>
  );
}

function EditFallbacks({ project, change, patch }: Editor) {
  const ask = useAsk();
  const [models, setModels] = useState<string[]>([]);
  const [model, setModel] = useState("");
  const [then, setThen] = useState<string[]>([]);
  const chainOf = (name: string) => project.fallbacks.find((chain) => chain.model === name)?.then ?? [];

  const choose = (name: string) => {
    setModel(name);
    setThen(chainOf(name));
  };
  const open = () => {
    choose(project.fallbacks[0]?.model ?? "");
    // Only now, because most visits to this page change nothing.
    void ask<string[]>("GET", "/models").then(setModels, () => {});
  };
  const options = [...new Set([...models, ...project.fallbacks.flatMap((chain) => [chain.model, ...chain.then])])].sort();

  return (
    <Edit
      label="Change"
      about={`what ${project.name} does if a model fails`}
      onOpen={open}
      onSave={() => {
        const others = project.fallbacks.filter((chain) => chain.model !== model);
        const wanted = then.filter(Boolean);
        return change(
          patch({ fallbacks: wanted.length > 0 ? [...others, { model, then: wanted }] : others }),
          "Save",
          wanted.length > 0
            ? `If ${modelName(model)} fails, ${project.name} now asks ${wanted.map(modelName).join(", then ")}.`
            : `${project.name} has no fallback for ${modelName(model)} now.`,
        );
      }}
    >
      <label>
        If this model fails
        <ModelSelect value={model} options={options} onChange={choose} empty="Choose a model" required />
      </label>
      {Array.from({ length: Math.min(then.length + 1, MOST_FALLBACKS) }, (_, index) => (
        <label key={index}>
          {index === 0 ? "ask this one" : "and if that fails"}
          <ModelSelect
            value={then[index] ?? ""}
            options={options.filter((name) => name !== model && (name === then[index] || !then.includes(name)))}
            onChange={(name) =>
              setThen(name ? [...then.slice(0, index), name, ...then.slice(index + 1)] : then.slice(0, index))
            }
            empty="nothing else"
          />
        </label>
      ))}
      <p className="text-muted">Questions are then also sent to those providers.</p>
    </Edit>
  );
}

function ModelSelect({
  value,
  options,
  onChange,
  empty,
  required = false,
}: {
  value: string;
  options: string[];
  onChange: (value: string) => void;
  empty: string;
  required?: boolean;
}) {
  return (
    <span className="field field-wide">
      <select value={value} required={required} onChange={(event) => onChange(event.target.value)}>
        <option value="">{empty}</option>
        {options.map((name) => (
          <option key={name} value={name}>
            {providerOf(name)}: {modelName(name)}
          </option>
        ))}
      </select>
    </span>
  );
}

function EditKey({ value, change }: { value: Key; change: Change }) {
  const ask = useAsk();
  const path = `/keys/${encodeURIComponent(value.prefix)}`;
  return (
    <span className="key-edit">
      <Edit
        label="Change limit"
        about={`of ${value.prefix}`}
        onSave={(values) => {
          const limit = Number(values.get("limit"));
          return change(
            () => ask("PATCH", path, { requests_per_minute: limit }),
            "Save",
            `${value.prefix} may now make ${limit} requests a minute.`,
          );
        }}
      >
        <PerMinute value={value.requests_per_minute} />
      </Edit>
      <Now
        label={value.evals ? "Forbid evaluations" : "Allow evaluations"}
        about={`with ${value.prefix}`}
        act={() =>
          change(
            () => ask("PATCH", path, { evals: !value.evals }),
            "Save",
            `${value.prefix} ${value.evals ? "can no longer" : "can now"} run evaluations.`,
          )
        }
      />
      <Now
        label="Revoke"
        about={value.prefix}
        dangerous
        act={() =>
          change(
            (confirmed) => ask("POST", `${path}/revoke`, { confirmed }),
            `Revoke ${value.prefix}`,
            `${value.prefix} is revoked.`,
          )
        }
      />
    </span>
  );
}

function PerMinute({ value }: { value: number }) {
  return (
    <label>
      Requests a minute
      <input name="limit" type="number" min={1} max={1_000_000} required defaultValue={value} />
    </label>
  );
}

function NewKey({
  project,
  create,
}: {
  project: string | null;
  create: (project: string, perMinute: number, evals: boolean) => Promise<boolean>;
}) {
  return (
    <div>
      <Edit
        label={project === null ? "Create a project" : "Create a key"}
        main={project === null}
        about={project === null ? "" : `for ${project}`}
        save="Create"
        onSave={(values) =>
          create(project ?? String(values.get("name")), Number(values.get("limit")), values.get("evals") === "on")
        }
      >
        {project === null && (
          <label>
            Name
            <input name="name" required maxLength={100} autoComplete="off" pattern=".*\S.*" title="At least one letter" />
          </label>
        )}
        <PerMinute value={60} />
        <label className="tick">
          <input name="evals" type="checkbox" />
          May run evaluations. Not for a key in an app, because it can read test data.
        </label>
      </Edit>
    </div>
  );
}
