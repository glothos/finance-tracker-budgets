import { defineConfig, devices } from "@playwright/test";
import {
  APP_ORIGIN,
  BUDGETS_API_ORIGIN,
  BUDGETS_API_PORT,
  E2E_BUDGETS_TOKEN_SECRET,
  E2E_DATABASE_URL,
} from "./tests/e2e/test-env";

export default defineConfig({
  testDir: "./tests/e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: 0,
  // Specs other than setup get a fresh, isolated user per test, so they run
  // in parallel. The setup project stays serial because it exercises the
  // global "no users yet" redirect.
  workers: process.env.CI ? 4 : undefined,
  reporter: "html",
  use: {
    baseURL: APP_ORIGIN,
    trace: "on-first-retry",
  },
  projects: [
    {
      // Setup specs exercise the global "are there any users yet?" redirect
      // logic, so they must run before any other spec creates a user. They
      // run serially (see test.describe.serial in setup.spec.ts) and the
      // chromium project depends on this finishing.
      name: "setup",
      testMatch: /setup\.spec\.ts/,
      workers: 1,
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "chromium",
      testIgnore: /setup\.spec\.ts/,
      dependencies: ["setup"],
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: [
    {
      // 1. Fresh test database (drop, create, ./migrate-all.sh), then the
      //    Python Budgets API on its test port. Playwright starts webServers
      //    in order and before `globalSetup`, so the reset lives here: the
      //    database is ready before either server connects
      //    (tests/e2e/global-setup.ts).
      command: `pnpm exec tsx tests/e2e/global-setup.ts && cd backend && uv run uvicorn finance_backend.app:app --host 127.0.0.1 --port ${BUDGETS_API_PORT}`,
      // No health endpoint yet (spec E6): an unauthenticated request answers
      // 401, which Playwright counts as "up".
      url: `${BUDGETS_API_ORIGIN}/budgets-api/v1/budgets/me`,
      env: {
        // The process environment wins over backend/.env.
        DATABASE_URL: E2E_DATABASE_URL,
        BUDGETS_TOKEN_SECRET: E2E_BUDGETS_TOKEN_SECRET,
        CORS_ORIGINS: APP_ORIGIN,
      },
      stdout: "pipe",
      stderr: "pipe",
      timeout: 120_000,
      reuseExistingServer: false,
    },
    {
      // 2. Production-built nitro server. `vite preview` doesn't run SSR for
      //    TanStack Start, so E2E builds the app and runs the real prod
      //    server — the same code path real users hit.
      command: "pnpm run preview",
      url: APP_ORIGIN,
      env: {
        // Build needs NODE_ENV=production so React Compiler emits prod JSX;
        // the runtime checks TEST_MODE=1 to enable the test-only endpoints
        // and in-memory email capture. Decoupled so the prod bundle is the
        // real one users hit.
        TEST_MODE: "1",
        // Same Postgres test database as the Budgets API. DATABASE_URL takes
        // precedence over TEST_MODE's in-memory PGlite (src/db/index.ts).
        DATABASE_URL: E2E_DATABASE_URL,
        HOST: "127.0.0.1",
        PORT: "3000",
        AI_FAKE: "1",
        // The free-plan budget limit the specs assert ("of 3 budgets used"),
        // whatever .env.local says.
        BILLING_FREE_MAX_BUDGETS: "3",
        AI_API_KEY: "test-key",
        // Email links inside captured test emails must point at the same
        // origin the browser drives.
        APP_BASE_URL: APP_ORIGIN,
        // Node signs the budgets token with the key the Python API verifies.
        BUDGETS_TOKEN_SECRET: E2E_BUDGETS_TOKEN_SECRET,
        // The real Budgets API: browser-facing origin (CSP connect-src) and
        // server-to-server URL (GDPR export).
        BUDGETS_API_PUBLIC_URL: BUDGETS_API_ORIGIN,
        BUDGETS_API_URL: BUDGETS_API_ORIGIN,
      },
      stdout: "pipe",
      stderr: "pipe",
      timeout: 180_000,
      reuseExistingServer: false, // We don't want to reuse existing server to avoid writing to the live database! Agents: ask the user to close the server if it's open.
    },
  ],
});
