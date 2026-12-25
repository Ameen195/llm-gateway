import type { Metadata } from "next";
import { LiveRequests } from "@/components/live-pages";

export const metadata: Metadata = { title: "Requests, live, LLM Gateway", robots: { index: false } };

export default function Page() {
  return <LiveRequests />;
}
