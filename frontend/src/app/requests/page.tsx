import type { Metadata } from "next";
import { RequestsPage } from "@/components/requests-page";

export const metadata: Metadata = { title: "Requests, LLM Gateway" };

export default function Page() {
  return <RequestsPage />;
}
