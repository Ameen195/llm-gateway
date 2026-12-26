"use client";

import { Track } from "@/components/track";

/** If a page itself breaks. The gateway goes on for its apps, whatever happens here. */
export default function Broken() {
  return (
    <main className="page state">
      <Track end="broken" />
      <h1 className="title">This page broke</h1>
      <p className="statement">That is a mistake in the dashboard. The gateway itself is not affected.</p>
      <p className="state-actions">
        <button type="button" className="button" onClick={() => window.location.reload()}>
          Load it again
        </button>
        <a href="/">Go to the sample data</a>
      </p>
    </main>
  );
}
