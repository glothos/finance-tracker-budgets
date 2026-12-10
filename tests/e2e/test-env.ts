//
// Shared E2E environment: one Postgres test database used by both servers
// (the Node app and the Python Budgets API), as in production. Imported by
// playwright.config.ts, global-setup.ts and the specs.
//
// The database is dropped and recreated at the start of every run
// (global-setup.ts), so its name must end in "_test": the reset refuses any
// other database. Override the whole URL with E2E_DATABASE_URL.

export const E2E_DATABASE_URL =
  process.env.E2E_DATABASE_URL ??
  "postgres://postgres:postgres@127.0.0.1:5432/finance_test";

export const APP_ORIGIN = "http://127.0.0.1:3000";

/** The Python Budgets API under test (uvicorn), on its own test port. */
export const BUDGETS_API_PORT = 3999;
export const BUDGETS_API_ORIGIN = `http://127.0.0.1:${BUDGETS_API_PORT}`;

/** Shared by both servers: Node signs the budgets token, Python verifies it.
 * Test-only value, at least 32 characters and different from SESSION_SECRET. */
export const E2E_BUDGETS_TOKEN_SECRET =
  "e2e-budgets-token-secret-not-for-production-0123456789";
