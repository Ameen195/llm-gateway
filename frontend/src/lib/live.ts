"use client";

import { createContext, useCallback, useContext, useEffect, useState, useSyncExternalStore } from "react";

/** The gateway's own words about what went wrong, or ours if it could not be reached. */
export class Problem extends Error {
  constructor(
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

// Render's free plan stops an idle service, and starting it again takes about a minute.
const LONGEST_WAIT = 100_000;
/** After this long it is probably asleep, and worth explaining. */
export const SLOW = 2_500;
const PAUSE = 3_000;
// Render stops it after 15 minutes without a request. This is well before that.
const MAY_SLEEP_AFTER = 10 * 60_000;

let answeredAt = 0;
let waking = false;
const watchers = new Set<() => void>();

function setWaking(now: boolean): void {
  if (now === waking) return;
  waking = now;
  for (const changed of watchers) changed();
}

/** Whether something is waiting for a gateway that is asleep. */
export function useWaking(): boolean {
  return useSyncExternalStore(
    (changed) => {
      watchers.add(changed);
      return () => watchers.delete(changed);
    },
    () => waking,
    () => false,
  );
}

type Reply = { ok: true; body: unknown } | { ok: false; code: string; message: string };

/**
 * Sends it once. Null means that the gateway itself did not answer: nothing came, or something came
 * from Render or Vercel, such as a 502 or Render's own page about a service that is starting. That
 * page can have any status, so only the gateway's own JSON counts as an answer.
 */
async function send(method: string, path: string, body: unknown, wait: number): Promise<Reply | null> {
  const slow = Date.now() - answeredAt > MAY_SLEEP_AFTER ? setTimeout(() => setWaking(true), SLOW) : undefined;
  let reply: Reply | null = null;
  try {
    const response = await fetch(`/api/admin${path}`, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? null : JSON.stringify(body),
      signal: AbortSignal.timeout(wait),
      cache: "no-store",
    });
    if (response.status === 204) reply = { ok: true, body: undefined };
    else if (!response.headers.has("x-vercel-error")) {
      const found = (await response.json()) as { error?: { code?: string; message?: string } } | null;
      if (response.ok && found !== null) reply = { ok: true, body: found };
      else if (found?.error?.message) {
        reply = { ok: false, code: found.error.code ?? "other", message: found.error.message };
      }
    }
  } catch {
    // No connection, no answer in time, or no JSON.
  }
  clearTimeout(slow);
  if (reply) answeredAt = Date.now();
  setWaking(reply === null);
  return reply;
}

/** Reads something, again and again until the gateway is awake. Reading twice changes nothing. */
async function read(path: string, stillWanted: () => boolean): Promise<Reply | null> {
  const until = Date.now() + LONGEST_WAIT;
  for (;;) {
    const reply = await send("GET", path, undefined, until - Date.now());
    if (reply || !stillWanted() || !navigator.onLine || Date.now() + PAUSE >= until) return reply;
    await new Promise((resolve) => setTimeout(resolve, PAUSE));
  }
}

/**
 * Ask the gateway something. The session is in a cookie that this code cannot read. The browser adds
 * it by itself, and only for our own address.
 *
 * A change is never sent twice, because the first one may have arrived: a question to a model would
 * then cost twice. So if the gateway may be asleep, something harmless wakes it first.
 */
export async function ask<T>(method: string, path: string, body?: unknown, stillWanted = () => true): Promise<T> {
  let reply: Reply | null;
  if (method === "GET") reply = await read(path, stillWanted);
  else {
    const awake = Date.now() - answeredAt <= MAY_SLEEP_AFTER || (await read("/session", stillWanted)) !== null;
    reply = awake ? await send(method, path, body, LONGEST_WAIT) : null;
  }
  if (reply === null) {
    setWaking(false);
    throw new Problem("unreachable", "The gateway does not answer.");
  }
  if (!reply.ok) throw new Problem(reply.code, reply.message);
  return reply.body as T;
}

/** Like `ask`, for everything that is not loaded by `useLive`. Shows the login if the session has ended. */
export function useAsk(): typeof ask {
  const { onLoggedOut } = useContext(SessionContext);
  return useCallback(
    async <T,>(method: string, path: string, body?: unknown) => {
      try {
        return await ask<T>(method, path, body);
      } catch (problem) {
        if ((problem as Problem).code === "login_required") onLoggedOut();
        throw problem;
      }
    },
    [onLoggedOut],
  );
}

interface Session {
  /** Call this when the gateway says that nobody is logged in. */
  onLoggedOut: () => void;
  /** Shown in the bar at the top. */
  setLoaded: (loaded: Loaded | null) => void;
}

export interface Loaded {
  at: number;
  busy: boolean;
  refresh: () => void;
}

export const SessionContext = createContext<Session>({ onLoggedOut: () => {}, setLoaded: () => {} });

export interface Live<T> {
  data: T | null;
  /** When `data` arrived. Ages count from there. */
  at: number;
  busy: boolean;
  problem: Problem | null;
  refresh: () => void;
}

/**
 * Loads something once, and again only when `path` changes or someone asks for it. There is no timer
 * and nothing happens when the tab is opened again, because every question wakes the database.
 *
 * While something new is loading, the old data stays. `shown` is false for a part of the page that
 * is hidden, so that the bar at the top is about what can be seen.
 */
export function useLive<T>(path: string | null, shown = true): Live<T> {
  const { onLoggedOut, setLoaded } = useContext(SessionContext);
  const [round, setRound] = useState(0);
  const [found, setFound] = useState<{ data: T | null; at: number; problem: Problem | null; for: string | null }>({
    data: null,
    at: 0,
    problem: null,
    for: null,
  });
  const wanted = path === null ? null : `${round} ${path}`;
  const busy = wanted !== null && found.for !== wanted;

  useEffect(() => {
    if (path === null || wanted === null) return;
    let current = true;
    ask<T>("GET", path, undefined, () => current).then(
      (data) => current && setFound({ data, at: Date.now(), problem: null, for: wanted }),
      (problem: Problem) => {
        if (!current) return;
        if (problem.code === "login_required") onLoggedOut();
        else setFound((before) => ({ ...before, problem, for: wanted }));
      },
    );
    return () => {
      current = false;
    };
  }, [path, wanted, onLoggedOut]);

  const refresh = useCallback(() => setRound((before) => before + 1), []);
  useEffect(() => {
    if (shown) setLoaded(found.data === null ? null : { at: found.at, busy, refresh });
  }, [found.data, found.at, busy, refresh, setLoaded, shown]);
  return { data: found.data, at: found.at, busy, problem: busy ? null : found.problem, refresh };
}
