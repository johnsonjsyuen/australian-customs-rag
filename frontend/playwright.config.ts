import { defineConfig } from "@playwright/test";

const liveUrl = process.env.CUSTOMS_RAG_LIVE_URL;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 2 : 0,
  reporter: "line",
  use: {
    baseURL: liveUrl ?? "http://127.0.0.1:4173",
    channel: "chrome",
    headless: true,
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
  webServer: liveUrl ? undefined : {
    command: "npm run dev -- --host 127.0.0.1 --port 4173",
    url: "http://127.0.0.1:4173/research/conversation-1",
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
});
