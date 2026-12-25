import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";
import type { ReactNode } from "react";
import "./globals.css";

// Our own copies, so that opening the page tells no other site about the visitor.
const overpass = localFont({
  src: "../fonts/overpass-latin.woff2",
  weight: "100 900",
  variable: "--font-overpass",
  display: "swap",
});

export const metadata: Metadata = {
  title: "LLM Gateway",
  description:
    "Sits between an app and its AI models: retries, switches models when one fails, and reuses answers.",
  icons: { icon: "/icon.svg" },
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#ffffff" },
    { media: "(prefers-color-scheme: dark)", color: "#0b1826" },
  ],
};

export default function Layout({ children }: { children: ReactNode }) {
  return (
    // theme.js may add an attribute before React starts, which is expected.
    <html lang="en" className={overpass.variable} suppressHydrationWarning>
      <head>
        <script src="/theme.js" />
      </head>
      <body>{children}</body>
    </html>
  );
}
