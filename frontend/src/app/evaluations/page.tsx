import type { Metadata } from "next";
import { EvaluationsPage } from "@/components/evaluations-page";

export const metadata: Metadata = { title: "Evaluations, LLM Gateway" };

export default function Page() {
  return <EvaluationsPage />;
}
