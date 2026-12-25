import type { Metadata } from "next";
import { LivePlayground } from "@/components/live-playground";

export const metadata: Metadata = { title: "Playground, live, LLM Gateway", robots: { index: false } };

export default function Page() {
  return <LivePlayground />;
}
