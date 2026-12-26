"use client";

import { type MouseEvent, useSyncExternalStore } from "react";

// The saved page has no address or clock yet, so the first drawing uses fixed values. After that
// the browser's own take over. Doing this any other way would make the two versions disagree.

const CHANGED = "querychange";

function watchAddress(changed: () => void): () => void {
  window.addEventListener("popstate", changed);
  window.addEventListener(CHANGED, changed);
  return () => {
    window.removeEventListener("popstate", changed);
    window.removeEventListener(CHANGED, changed);
  };
}

/** The part of the address after "?". Filters and open requests are kept there, to share. */
export function useQuery(): URLSearchParams {
  const search = useSyncExternalStore(
    watchAddress,
    () => window.location.search,
    () => "",
  );
  return new URLSearchParams(search);
}

/** The same page with some of the query changed. Null removes a value. */
export function addressWith(query: URLSearchParams, changes: Record<string, string | null>): string {
  const next = new URLSearchParams(query);
  for (const [name, value] of Object.entries(changes)) {
    if (value === null) next.delete(name);
    else next.set(name, value);
  }
  return `?${next}`;
}

export function go(address: string, { replace = false } = {}): void {
  window.history[replace ? "replaceState" : "pushState"](null, "", address);
  window.dispatchEvent(new Event(CHANGED));
}

/** For links that stay on this page. Opening one in a new tab still works as usual. */
export function follow(event: MouseEvent<HTMLAnchorElement>, options?: { replace: boolean }): void {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
  event.preventDefault();
  go(event.currentTarget.search || window.location.pathname, options);
}

// The same width as in pages.css, where the panel moves next to the list.
const WIDE = "(min-width: 80rem)";

/** Whether there is room for two things next to each other. The saved page does not know. */
export function useWide(): boolean {
  return useSyncExternalStore(
    (changed) => {
      const media = window.matchMedia(WIDE);
      media.addEventListener("change", changed);
      return () => media.removeEventListener("change", changed);
    },
    () => window.matchMedia(WIDE).matches,
    () => false,
  );
}

const opened = typeof window === "undefined" ? 0 : Date.now();

/**
 * Whether the page's code has loaded. Until then a choice in a menu would be lost without a word,
 * so menus and buttons stay disabled. Links work without any code.
 */
export function useReady(): boolean {
  return useOpened() !== null;
}

/** When the page was opened, or null in the saved page. */
export function useOpened(): number | null {
  return useSyncExternalStore(
    () => () => {},
    () => opened,
    () => null,
  );
}
