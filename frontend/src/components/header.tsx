"use client";

import { useReady } from "@/lib/browser";
import { CODE } from "@/lib/links";

export type PageName = "Overview" | "Requests" | "Evaluations" | "Settings" | "Playground";

const PAGES: { name: PageName; href: string }[] = [
  { name: "Overview", href: "/" },
  { name: "Requests", href: "/requests" },
  { name: "Evaluations", href: "/evaluations" },
  { name: "Settings", href: "/settings" },
  { name: "Playground", href: "/playground" },
];

export function Header({ current }: { current: PageName }) {
  return (
    <header>
      <a className="skip-link" href="#content">
        Skip to the content
      </a>
      <p className="notice">
        <strong>Sample data, not live.</strong> Speeds, costs and answers are simulated and say nothing about
        Gemini or Groq.
      </p>
      <div className="page top-bar">
        <a className="wordmark" href="/">
          <svg viewBox="0 0 34 20" aria-hidden="true" focusable="false">
            <path className="line line-gemini" d="M4 5H13" />
            <path className="line line-groq" d="M13 5L23 15H31" />
            <circle className="stop-app" cx="13" cy="5" r="3.6" />
          </svg>
          LLM Gateway
        </a>
        <nav aria-label="Pages">
          <ul>
            {PAGES.map(({ name, href }) => (
              <li key={name}>
                <a className="tab" href={href} aria-current={name === current ? "page" : undefined}>
                  {name}
                </a>
              </li>
            ))}
          </ul>
        </nav>
        <div className="top-tools">
          <ThemeSwitch />
          <a className="code-link" href={CODE}>
            View code
          </a>
        </div>
      </div>
    </header>
  );
}

function isDark(): boolean {
  const chosen = document.documentElement.dataset.theme;
  return chosen ? chosen === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
}

/** Names what it switches to. CSS shows the right name, because it knows the theme from the start. */
function ThemeSwitch() {
  const ready = useReady();
  return (
    <button
      type="button"
      className="theme-switch"
      disabled={!ready}
      onClick={() => {
        const theme = isDark() ? "light" : "dark";
        document.documentElement.dataset.theme = theme;
        try {
          localStorage.setItem("theme", theme);
        } catch {
          // Storage is switched off. The choice then lasts until the page is closed.
        }
      }}
    >
      <svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
        <circle cx="10" cy="10" r="7.5" />
        <path d="M10 2.5a7.5 7.5 0 0 1 0 15z" />
      </svg>
      <span className="to-dark">Dark mode</span>
      <span className="to-light">Light mode</span>
    </button>
  );
}
