import type { Metadata } from "next";
import { LiveOverview } from "@/components/live-pages";

export const metadata: Metadata = { title: "Overview, live, LLM Gateway", robots: { index: false } };

export default function Page() {
  return <LiveOverview />;
}
