"use client";

import { useSyncExternalStore } from "react";
import { useReady } from "@/lib/browser";

// The other pages come next. They are named here so that the finished width can be judged.
const PAGES = ["Overview", "Requests", "Evaluations", "Settings", "Playground"];

export function Header({ current }: { current: string }) {
  return (
    <header>
      <a className="skip-link" href="#content">
        Skip to the content
      </a>
      <p className="notice">
        <strong>Sample data, not live.</strong> The real gateway handled these requests, but with stand-ins
        for the providers. Speeds, costs and answers are simulated and say nothing about Gemini or Groq.
      </p>
      <div className="page flex flex-wrap items-center gap-x-8 gap-y-1 py-3">
        <a className="wordmark" href="/">
          <svg viewBox="0 0 34 20" aria-hidden="true" focusable="false">
            <path className="line line-gemini" d="M4 5H13" />
            <path className="line line-groq" d="M13 5L23 15H31" />
            <circle className="stop-app" cx="13" cy="5" r="3.6" />
          </svg>
          LLM Gateway
        </a>
        <nav aria-label="Pages" className="order-last -mx-1 w-full overflow-x-auto sm:order-none sm:w-auto">
          <ul className="flex gap-x-1">
            {PAGES.map((page) => (
              <li key={page}>
                {page === current ? (
                  <a className="tab tab-current" href="/" aria-current="page">
                    {page}
                  </a>
                ) : (
                  <span className="tab tab-later" title="Not built yet">
                    {page}
                    <span className="sr-only"> (not built yet)</span>
                  </span>
                )}
              </li>
            ))}
          </ul>
        </nav>
        <ThemeSwitch />
      </div>
    </header>
  );
}

const THEME_CHANGED = "themechange";

function watchTheme(changed: () => void): () => void {
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  system.addEventListener("change", changed);
  window.addEventListener(THEME_CHANGED, changed);
  return () => {
    system.removeEventListener("change", changed);
    window.removeEventListener(THEME_CHANGED, changed);
  };
}

function isDark(): boolean {
  const chosen = document.documentElement.dataset.theme;
  return chosen ? chosen === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function ThemeSwitch() {
  const ready = useReady();
  const dark = useSyncExternalStore(watchTheme, isDark, () => false);
  return (
    <button
      type="button"
      className="theme-switch"
      aria-pressed={dark}
      disabled={!ready}
      onClick={() => {
        const theme = dark ? "light" : "dark";
        document.documentElement.dataset.theme = theme;
        try {
          localStorage.setItem("theme", theme);
        } catch {
          // Storage is switched off. The choice then lasts until the page is closed.
        }
        window.dispatchEvent(new Event(THEME_CHANGED));
      }}
    >
      <svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
        <circle cx="10" cy="10" r="7.5" />
        <path d="M10 2.5a7.5 7.5 0 0 1 0 15z" />
      </svg>
      Dark mode
    </button>
  );
}
