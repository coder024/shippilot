import { defineConfig, devices } from "@playwright/test";

// E2E runs against the real stack: FastAPI (fresh SQLite DB, rule-based LLM) + Vite preview build.
export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: { baseURL: "http://localhost:4173", trace: "retain-on-failure", screenshot: "only-on-failure" },
  // PW_CHANNEL=chrome uses an installed Google Chrome instead of the downloaded Chromium.
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], channel: process.env.PW_CHANNEL } }],
  webServer: [
    {
      command: "cd ../backend && rm -f e2e.db && SHIPPILOT_DATABASE_URL=sqlite:///e2e.db python -m uvicorn app.main:app --port 8000",
      url: "http://localhost:8000/readyz",
      reuseExistingServer: !process.env.CI,
      timeout: 60_000,
    },
    {
      command: "npm run build && npm run preview",
      url: "http://localhost:4173",
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
  ],
});
