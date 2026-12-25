import type { Metadata } from "next";
import { LiveSettings } from "@/components/live-pages";

export const metadata: Metadata = { title: "Settings, live, LLM Gateway", robots: { index: false } };

export default function Page() {
  return <LiveSettings />;
}
