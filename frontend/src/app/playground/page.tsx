import type { Metadata } from "next";
import { PlaygroundPage } from "@/components/playground-page";

export const metadata: Metadata = { title: "Playground, LLM Gateway" };

export default function Page() {
  return <PlaygroundPage />;
}
