import { defineConfig, devices } from "@playwright/test";

const PORT = 8765;

export default defineConfig({
  testDir: "./tests",
  timeout: 30_000,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: "retain-on-failure",
  },
  projects: [
    { name: "e2e", testIgnore: /demo\.spec\.ts/, use: { ...devices["Desktop Chrome"] } },
    {
      name: "demo",
      testMatch: /demo\.spec\.ts/,
      retries: 0,
      timeout: 180_000,
      use: {
        ...devices["Desktop Chrome"],
        viewport: { width: 1280, height: 800 },
        video: { mode: "on", size: { width: 1280, height: 800 } },
      },
    },
  ],
  webServer: {
    command: `rm -rf ../.e2e-data && uv run --project .. agentops serve --port ${PORT}`,
    url: `http://127.0.0.1:${PORT}/health`,
    reuseExistingServer: false,
    timeout: 60_000,
    env: {
      AGENTOPS_DATABASE_URL: "sqlite:///../.e2e-data/ops.db",
      AGENTOPS_CHECKPOINT_PATH: "../.e2e-data/checkpoints.db",
      AGENTOPS_AUDIT_PATH: "../.e2e-data/audit.jsonl",
      AGENTOPS_TRACE_PATH: "../.e2e-data/traces.jsonl",
    },
  },
});
