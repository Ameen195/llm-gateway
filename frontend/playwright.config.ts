import { defineConfig, devices } from "@playwright/test";

const PORT = 3200;

// The finished files, served with the headers from vercel.json. There is no backend at all.
export default defineConfig({
  testDir: "tests",
  testIgnore: "live/**",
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
    // Nobody listens there, so every page here has to work without the gateway.
    env: { PORT: String(PORT), API_URL: "http://127.0.0.1:1" },
    url: `http://127.0.0.1:${PORT}`,
    reuseExistingServer: false,
  },
});
