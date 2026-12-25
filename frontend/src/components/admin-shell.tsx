"use client";

import { type FormEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { useReady } from "@/lib/browser";
import { ask, type Live, type Loaded, Problem, SessionContext, SLOW } from "@/lib/live";
import { BaseContext } from "@/lib/site";
import { Header, type PageName } from "./header";

/** Around every page with live data. Without a session it shows the login instead of the page. */
export function AdminShell({ current, children }: { current: PageName; children: ReactNode }) {
  const ready = useReady();
  const [loggedOut, setLoggedOut] = useState(false);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const session = useMemo(() => ({ onLoggedOut: () => setLoggedOut(true), setLoaded }), []);

  const logOut = async () => {
    // Also if this fails: then the session has ended already, or the page says what is wrong.
    await ask("POST", "/logout").catch((problem: Problem) => {
      if (problem.code !== "login_required") throw problem;
    });
    setLoggedOut(true);
  };

  return (
    <BaseContext value="/admin">
      <SessionContext value={session}>
        <Header current={current} live={{ loaded: loggedOut ? null : loaded, logOut: loggedOut ? null : logOut }} />
        <main id="content" tabIndex={-1} className="outline-none">
          {/* The saved page knows nothing yet, so it only says that it is loading. */}
          {!ready ? <Waiting /> : loggedOut ? <Login onDone={() => setLoggedOut(false)} /> : children}
        </main>
      </SessionContext>
    </BaseContext>
  );
}

function Login({ onDone }: { onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => field.current?.focus(), []);

  const send = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setProblem(null);
    try {
      await ask("POST", "/login", { password });
      onDone();
    } catch (error) {
      setProblem((error as Problem).message);
      setBusy(false);
      setPassword("");
      field.current?.focus();
    }
  };

  return (
    <div className="page login">
      <h1 className="title">Log in</h1>
      <p className="mt-3 text-muted">
        This is the live gateway, for its admin only. <a href="/">Back to the sample data</a>
      </p>
      <form onSubmit={send}>
        {/* For password managers, which want a name to save the password under. */}
        <input type="text" name="username" autoComplete="username" value="admin" readOnly hidden />
        <label htmlFor="password">Password</label>
        <input
          ref={field}
          id="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          aria-describedby={problem ? "login-problem" : undefined}
          onChange={(event) => setPassword(event.target.value)}
        />
        {problem && (
          <p id="login-problem" className="problem" role="alert">
            {problem}
          </p>
        )}
        <button type="submit" className="button" disabled={busy}>
          {busy ? "Logging in" : "Log in"}
        </button>
      </form>
    </div>
  );
}

/** Shows what was loaded, or why there is nothing to show yet. */
export function WhenLoaded<T>({ live, children }: { live: Live<T>; children: (data: T, at: number) => ReactNode }) {
  if (live.data === null) return live.problem ? <Unreachable live={live} /> : <Waiting />;
  return (
    <>
      {live.problem && (
        <p className="page problem mt-6" role="alert">
          {live.problem.message} This is what was loaded before.
        </p>
      )}
      <div className={live.busy ? "loading-again" : undefined} aria-busy={live.busy}>
        {children(live.data, live.at)}
      </div>
    </>
  );
}

function Waiting() {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), SLOW);
    return () => clearTimeout(timer);
  }, []);
  return (
    <div className="page py-16" role="status">
      <h1 className="title">{slow ? "The gateway is waking up" : "Loading"}</h1>
      {slow && (
        <p className="statement">
          It sleeps when nobody uses it, and needs about a minute to start. This page goes on by itself.
        </p>
      )}
    </div>
  );
}

function Unreachable({ live }: { live: Live<unknown> }) {
  return (
    <div className="page py-16" role="alert">
      <h1 className="title">{live.problem!.code === "unreachable" ? "The gateway does not answer" : "That did not work"}</h1>
      <p className="statement">
        {live.problem!.code === "unreachable"
          ? "It may still be starting, or it is switched off. The sample data does not need it."
          : live.problem!.message}
      </p>
      <p className="mt-6 flex flex-wrap items-center gap-6">
        <button type="button" className="button" onClick={live.refresh}>
          Try again
        </button>
        <a href="/">Go to the sample data</a>
      </p>
    </div>
  );
}
