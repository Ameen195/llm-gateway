import type { NextConfig } from "next";

const config: NextConfig = {
  // Plain files: no server of ours has to be awake for a visitor to see the page.
  output: "export",
  poweredByHeader: false,
  devIndicators: false,
};

export default config;
