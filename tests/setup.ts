import "@testing-library/jest-dom/vitest";

// Vitest runs under NODE_ENV=test by default, but our DB / test-only routes
// gate on TEST_MODE=1 instead so the production build (which has NODE_ENV
// replaced at compile time) can still flip into test mode at runtime.
process.env.TEST_MODE = "1";

// Unit tests always run against the in-memory PGlite instance — never a real
// Postgres picked up from .env files. DATABASE_URL takes precedence over
// TEST_MODE (src/db/index.ts), so it is set to "" rather than deleted:
// dotenv (src/server/env.ts) never overwrites a variable that is already
// set, even to "", but would fill a deleted one from .env.local.
process.env.DATABASE_URL = "";
