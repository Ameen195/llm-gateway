import { defineConfig, devices } from "@playwright/test";

const PORT = 3201;

// The pages with live data, against a real gateway with a real database and only the mock:
//   ../.github/scripts/test-gateway.sh up
export default defineConfig({
  testDir: "tests/live",
  globalSetup: "./tests/live/setup.ts",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: 0,
  workers: 4,
  reporter: process.env.CI ? [["list"], ["github"]] : "list",
  use: { baseURL: `http://127.0.0.1:${PORT}` },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "phone", use: { ...devices["Pixel 7"] } },
  ],
  webServer: {
    command: "node scripts/serve.mjs",
    env: { PORT: String(PORT), API_URL: "http://127.0.0.1:8100" },
    url: `http://127.0.0.1:${PORT}`,
    reuseExistingServer: false,
  },
});
