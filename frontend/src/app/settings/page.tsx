import type { Metadata } from "next";
import { SettingsPage } from "@/components/settings-page";

export const metadata: Metadata = { title: "Settings, LLM Gateway" };

export default function Page() {
  return <SettingsPage />;
}
