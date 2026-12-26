import { Track } from "@/components/track";

export default function NotFound() {
  return (
    <main className="page state">
      <Track end="broken" />
      <h1 className="title">This page does not exist</h1>
      <p className="statement">The address may have a typing mistake in it.</p>
      <p className="state-actions">
        <a href="/">Go to the overview</a>
      </p>
    </main>
  );
}
