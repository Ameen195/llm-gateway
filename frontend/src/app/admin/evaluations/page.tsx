import type { Metadata } from "next";
import { LiveEvaluations } from "@/components/live-pages";

export const metadata: Metadata = { title: "Evaluations, live, LLM Gateway", robots: { index: false } };

export default function Page() {
  return <LiveEvaluations />;
}
