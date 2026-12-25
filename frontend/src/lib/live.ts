"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";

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

/**
 * Ask the gateway something. The session is in a cookie that this code cannot read. The browser adds
 * it by itself, and only for our own address.
 */
export async function ask<T>(method: string, path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/admin${path}`, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? null : JSON.stringify(body),
      signal: AbortSignal.timeout(LONGEST_WAIT),
      cache: "no-store",
    });
  } catch {
    throw new Problem("unreachable", "The gateway does not answer.");
  }
  if (response.status === 204) return undefined as T;
  const reply = (await response.json().catch(() => null)) as { error?: { code?: string; message?: string } } | null;
  if (response.ok && reply !== null) return reply as T;
  if (reply?.error?.message) throw new Problem(reply.error.code ?? "other", reply.error.message);
  throw new Problem("unreachable", `The gateway does not answer properly (${response.status}).`);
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
    ask<T>("GET", path).then(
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
