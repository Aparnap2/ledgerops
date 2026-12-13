import { defineConfig, devices } from "@playwright/test";

const webBaseURL = process.env.E2E_WEB_BASE_URL ?? "http://localhost:3000";
const apiBaseURL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";

export default defineConfig({
  testDir: "./e2e",
  globalSetup: "./e2e/global-setup.mts",
  globalTeardown: "./e2e/global-teardown.mts",
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? "github" : "list",
  use: {
    baseURL: webBaseURL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      name: "api",
      command: "uv run uvicorn apps.api.main:app --host localhost --port 8000",
      cwd: "../..",
      env: { EXTRACTION_FIXTURE_PATH: "apps/web/e2e/fixtures/extraction.json" },
      url: `${apiBaseURL}/health`,
      reuseExistingServer: true,
      timeout: 180_000,
      stdout: "pipe",
      stderr: "pipe",
    },
    {
      name: "beat",
      command: "uv run celery -A apps.worker.celery_app beat --loglevel=info",
      cwd: "../..",
      reuseExistingServer: true,
      timeout: 180_000,
      stdout: "pipe",
      stderr: "pipe",
    },
    {
      name: "worker",
      command: "uv run celery -A apps.worker.celery_app worker --loglevel=info --concurrency=2",
      cwd: "../..",
      reuseExistingServer: true,
      timeout: 180_000,
      env: { EXTRACTION_FIXTURE_PATH: "apps/web/e2e/fixtures/extraction.json" },
      stdout: "pipe",
      stderr: "pipe",
    },
    {
      name: "web",
      // Production build+start: dev-mode Fast Refresh can drop the first
      // client-side navigation to a cold-compiled route, which flakes E2E.
      command: "pnpm build && pnpm start --port 3000",
      url: webBaseURL,
      reuseExistingServer: true,
      timeout: 600_000,
      env: {
        NEXT_PUBLIC_API_BASE_URL: apiBaseURL,
        EXTRACTION_FIXTURE_PATH: "apps/web/e2e/fixtures/extraction.json",
      },
      stdout: "pipe",
      stderr: "pipe",
    },
  ],
});
