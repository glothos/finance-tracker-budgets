# ADR 0001: Budgets as a separate Python API, and real Postgres for local development

- **Status:** Accepted (initial decision)
- **Context feature:** Monthly category budgets ([TASK.md](../TASK.md))

## Context

The app is a TanStack Start application. Its server logic lives in TanStack
server functions (`src/server/*.functions.ts`) that talk to Postgres through
Drizzle. Locally the database is an embedded PGlite instance (`./data/pg`),
and in tests it is in-memory PGlite. `src/db/index.ts` already switches to a
`node-postgres` pool when `DATABASE_URL` is set.

The Budgets feature has a constraint: **it must be implemented in Python.**

## Decision 1: Budgets live in a new Python API; existing features stay as they are

All Budgets work lives in [`backend/`](../backend/) (FastAPI, uv-managed). The
existing server functions are **not** migrated.

```
app ------> current server functions --> DB
    \                                    /
     -----> new budgets API (Python) ----
```

- The client calls two sources: the existing server functions for everything
  that exists today, and the new Budgets API for budget data.
- Both talk to the same database.
- Nothing in the current Node/TypeScript server is rewritten as part of this
  feature.

**Why:** The client can consume two different routes of data without trouble,
and migrating all existing features to Python is not worth the effort.

**Alternatives considered:**

- *Migrate everything to Python:* large cost, high regression risk, and no
  user-facing benefit.
- *Have server functions proxy to the Python API:* adds a second layer of
  communication (client → server function → Python API) for no gain. Calling
  the Python API directly avoids it.

## Decision 2: Use a real local Postgres instead of PGlite for development

Local development moves to a real Postgres 16 instance, configured through
the `DATABASE_URL` environment variable (Postgres is installed under `~/pg`
and listens on `127.0.0.1:5432` only).

**Why:**

- The existing `DATABASE_URL` support already implies PGlite is not what runs
  in production. Developing against real Postgres removes that mismatch.
- The feature needs a second-language service. Both runtimes should talk to
  one Postgres directly. This avoids multi-layer communication between server
  functions and a secondary Python API, which migrating to raw Postgres
  makes unnecessary.
- PGlite is an embedded database that runs inside the Node process, so a
  separate Python process cannot connect to it.

**Scope:** Real Postgres is used for development **and for `TEST_MODE=1`**
(unit tests and the E2E dev server). Tests run against a **separate database
from the dev server**, never the dev data. PGlite is removed from the
runtime paths once the test migration is done.

*Amended:* the initial version of this ADR kept in-memory PGlite for
`TEST_MODE`. That was reversed because a Python process cannot reach
in-memory PGlite, so the Budgets API could not be covered by E2E tests, and
Node code (e.g. compliance export/delete) could not touch the Python-owned
`budgets` and `budget_alerts` tables in tests.

*Clarified (as built):* both sides share one database **and one schema,
`public`**. The Python-owned tables (`budgets`, `budget_alerts`,
`budget_alert_runs`, `python_migrations`) and Procrastinate's tables sit next
to the Drizzle-owned ones; there is no separate `budgets` schema. Ownership
is per table (see [contracts/python-to-ts-owned-tables.md](contracts/python-to-ts-owned-tables.md)).

*As built:* `DATABASE_URL` wins over `TEST_MODE` in `src/db/index.ts`.
The E2E suite runs on real Postgres: Playwright drops and recreates the test
database `finance_test`, runs `migrate-all.sh` against it
(`tests/e2e/global-setup.ts`), and starts the Python Budgets API and the
Node app (in `TEST_MODE`, for the test-only routes and email capture) on
that one database (spec Q24). Node's unit tests still run on in-memory
PGlite (`tests/setup.ts` sets `DATABASE_URL` to `""`) and reach budget data
through a mock of the API; PGlite is still the fallback when `DATABASE_URL`
is unset. The Python tests use a throwaway database per pytest session
(`backend/tests/testdb.py`). CI has no Postgres yet (spec Q25).

**Alternatives considered for the test database:**

- *Keep PGlite for `TEST_MODE`:* rejected, per the amendment above.
- *SQLite for `TEST_MODE`:* rejected. The schema and migrations are
  Postgres-dialect (`pgTable`/`pgEnum`, `CREATE TYPE`, `timestamptz`,
  `ILIKE`, `to_char`), so SQLite would need a second Drizzle schema, a second
  migration set, and every Python query and migration written in two
  dialects. Tests would also run on a dialect production does not use. Rough
  estimate: 8-12 days against 2-3 days for real Postgres, plus a permanent
  dual-dialect maintenance cost. The project already moved from SQLite to
  Postgres on purpose.

**Test database requirements:**

- Separate database from dev. `TEST_MODE` must not fall back to
  `DATABASE_URL`; it uses its own connection setting (name to be chosen,
  e.g. `TEST_DATABASE_URL`) and startup must refuse to run if it equals
  `DATABASE_URL`.
- Each parallel worker (Vitest and Playwright) needs isolated state, e.g. a
  database cloned per worker from a template that already has all migrations
  applied.
- Setup applies migrations in the fixed order: Drizzle first, then the Python
  SQL migrations, before the Python API starts.
- `pnpm run check` and CI now require a running Postgres.

## Consequences

- Two runtimes and two toolchains (pnpm and uv) to build, run and test.
- Tests need a running Postgres; the existing unit and E2E suites must be
  moved off PGlite (`tests/setup.ts`, `tests/db-migrate.test.ts`,
  `tests/health.test.ts`, `playwright.config.ts`, `src/db/index.ts`).
- The database schema is shared between a TypeScript app and a Python
  service, so changes to tables the Budgets API reads (`transactions`,
  `categories`, `users`, `subscriptions`) can break it.
- The Budgets API must reproduce what the Node side already enforces:
  per-user data scoping and plan entitlements (the free-plan limit).
- Budgets are user data, so the compliance export and account-deletion code
  (`src/server/compliance.server.ts`) must cover the new tables.

## Open questions (not decided here)

- Which side owns the `budgets` table migration, Drizzle or Python?
  **Decided:** Python (ADR 0002 §5).
- How the Python API authenticates the user. The session cookie is sealed by
  the TanStack Start session code. **Decided:** a short-lived token issued
  by Node (ADR 0002 §6).
- How the test database is provisioned and isolated per worker (created by
  test tooling vs. a fixed `finance_test` database; template cloning), and how
  CI provides Postgres. The *direction* (real Postgres, separate database) is
  decided above; the mechanism is not.
- Whether the `TEST_MODE` migration is delivered as a separate task from the
  Budgets work. It touches every existing test, so it is its own regression
  risk.
