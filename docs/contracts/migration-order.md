# Contract: migration order

Two migration systems write to one database. The order is fixed.

- **Decided:** CLAUDE.md "Migrations and schema changes", ADR 0002 §5,
  `migrate-all.sh`, `backend/finance_backend/migrate.py`.

## Owner

| System | Owner | Files | Bookkeeping |
|---|---|---|---|
| Procrastinate (queue) | Python (alert worker) | Shipped with the pinned `procrastinate` package | Procrastinate's own; **not** in `python_migrations`, no checksum |
| Drizzle | TypeScript | `drizzle/*.sql`, `drizzle/meta/_journal.json`, generated from `src/db/schema.ts` | `drizzle.__drizzle_migrations` |
| Budgets API SQL | Python | `backend/migrations/NNNN_*.sql`, applied by `backend/finance_backend/migrate.py` | `public.python_migrations` |
| The order itself | Repository rule (CLAUDE.md). Whoever adds a migration on either side must check it against this file. | `migrate-all.sh` | — |

## Fields

The order:

1. Drizzle migrations (`pnpm run db:migrate`, or the Node app at startup via
   `runMigrations` in `src/db/migrate.ts`).
2. Python migrations (`uv run python -m finance_backend.migrate` from
   `backend/`).
3. Procrastinate schema, as its own step
   (`uv run python -m finance_backend.queue_schema` from `backend/`). It
   applies the schema of the pinned package only when `procrastinate_jobs`
   does not exist yet and is otherwise a no-op; an upgrade uses
   Procrastinate's own migration files. Decided (spec G14).
   It references no app table; nothing on either side may reference its
   objects; drizzle-kit `push`/`pull` must not be pointed at them.
4. Only then may the Python API and the alert worker start. In production
   these run as one-off migration job → API service + separate worker
   service, from the same Python image (spec Q25).

Rules:

| Rule | Detail |
|---|---|
| Python may depend on Drizzle-owned objects. | Today: `budgets.user_id → users(id)`, `budgets.category_id → categories(id)`. |
| Drizzle must never depend on anything Python creates. | No Drizzle migration and nothing in `src/db/schema.ts` may mention `budgets`, `budget_alerts`, `budget_alert_runs`, `python_migrations` or a `procrastinate_*` table. |
| Each side changes only its own tables. | A constraint Python wants on `categories` (e.g. spec G2, option b) is a Drizzle migration and a cross-boundary dependency. |
| Any cross-boundary dependency needs notify-and-confirm before the migration is created. | CLAUDE.md. |
| Python migration files are immutable once applied. | Fix forward with a new file. `0001_create_budgets.sql` is already applied to the local database. |

`python_migrations` (created by the runner, not by a migration file):

| Column | Type | Meaning |
|---|---|---|
| `name` | `text`, primary key | File name, e.g. `0001_create_budgets.sql`. Files apply in sorted name order. |
| `checksum` | `text`, not null | SHA-256 of the file bytes at apply time. |
| `applied_at` | `timestamptz`, not null, default `now()` | |

Runner constants that are part of the contract:

| Constant | Value | Meaning |
|---|---|---|
| `REQUIRED_DRIZZLE_TABLES` | `("users", "categories")` | Tables that must exist before any Python migration runs. Must be extended when a Python migration references another Drizzle table. |
| `ADVISORY_LOCK_KEY` | `7204001` | Session advisory lock so two runners cannot apply at once. Nothing else may use this key. |
| Database | `DATABASE_URL` | Same variable as Node, but read from the process environment, then `backend/.env`; never from the repo-root `.env.local` ([shared-config.md](shared-config.md)). |

Each pending file runs in one transaction together with its bookkeeping row.

## When it is violated

| Violation | Result | Enforced by |
|---|---|---|
| Python migrations run before Drizzle on an empty database | Runner exits: "Missing Drizzle-owned table(s): users, categories. Drizzle migrations must run first…". Nothing is applied. | `assert_drizzle_tables` in `migrate.py` (exists) |
| An applied Python migration file is edited | Runner exits: "… was modified after being applied. Add a new migration instead of editing it." | Checksum comparison in `migrate.py` (exists) |
| A Python migration fails halfway | Its transaction rolls back, including the bookkeeping row. Earlier files stay applied. | `conn.transaction()` in `migrate.py` (exists) |
| Two runners start at once | The second waits on the advisory lock, then finds nothing pending. | `pg_advisory_lock` in `migrate.py` (exists) |
| A Python migration references a Drizzle table that is not in `REQUIRED_DRIZZLE_TABLES` | On a correctly ordered database: works. On a wrongly ordered one: a raw Postgres error instead of the clear message. | Nothing. Review only. |
| A Drizzle migration references a Python-owned table | Fails on any fresh database (the table does not exist yet), but **passes on a developer database where Python migrations already ran**. So it can be merged without anyone noticing. | `tests/drizzle-boundary.test.ts` (exists, static). |
| A Drizzle migration drops or retypes `users.id` / `categories.id` | Postgres refuses because of the foreign keys from `budgets`. The Node app fails to start (it migrates at startup). | Postgres; contract test in [python-to-ts-owned-tables.md](python-to-ts-owned-tables.md) |
| The Python API starts against a database whose Python migrations are not applied | Nothing stops it today; the first query fails with "relation budgets does not exist" → `500`. The Node side has `assertSchemaUpToDate` for this; Python has no equivalent yet. | Nothing today. Proposed: API startup and `GET /health/ready` fail unless every file in `backend/migrations/` is in `python_migrations` with a matching checksum. |
| The Node app is deployed and migrates at startup, but nobody runs step 2 | Budgets API is broken or stale while the rest of the app works. | Nothing. The `Dockerfile` copies only `drizzle/`, and CI (`.github/workflows/ci.yml`) has no Postgres, no uv and no Python step. |
| `migrate-all.sh` is run with a different `DATABASE_URL` than the app uses | Each half uses whatever it resolves: Drizzle reads the repo-root `.env.local` / `.env`, the Python steps read `backend/.env`, and the process environment overrides both. They agree only if both files name the same database, or the variable is exported for the whole script. | Convention |
| Migrations are run in `TEST_MODE` | Both sides migrate whatever `DATABASE_URL` they resolve; Node uses in-memory PGlite only when `DATABASE_URL` is unset or empty (unit tests). | E2E passes its test database explicitly to `migrate-all.sh` and both servers (`tests/e2e/global-setup.ts`, `playwright.config.ts`). The Python tests migrate their own throwaway database (`backend/tests/testdb.py`). |

## Tests

| Test | Side | State |
|---|---|---|
| `tests/db-migrate.test.ts` — "applies all migrations to an empty database and is idempotent", "assertSchemaUpToDate throws when migrations are missing" | TS (Vitest) | exists (Drizzle half only, on PGlite) |
| Runtime guards in `backend/finance_backend/migrate.py` (table check, checksum, lock) | Python | exist as code, **no tests** |
| `backend/tests/test_migrations_alerts.py` — `0002` (`spent_minor` accepts values above the `integer` range) and `0003` (the watermark table holds exactly one row) | Python | exists |
| `backend/tests/test_queue_schema.py` — the Procrastinate schema is applied by the test database setup, and a second run of the step is a no-op | Python | exists |
| `backend/tests/test_migrate.py::test_refuses_to_run_before_drizzle` — empty database → exits naming `users`, `categories`; nothing created | Python | planned |
| `backend/tests/test_migrate.py::test_applies_in_order_and_is_idempotent` — after Drizzle: applies `0001`, second run reports nothing to apply | Python | planned |
| `backend/tests/test_migrate.py::test_modified_applied_file_is_an_error` | Python | planned |
| `backend/tests/test_migrate.py::test_failed_migration_leaves_no_partial_state` | Python | planned |
| `tests/drizzle-boundary.test.ts` — "Drizzle never depends on Python-owned tables": no line in `drizzle/*.sql` or `src/db/schema.ts` names `budgets`, `budget_alerts`, `budget_alert_runs`, `python_migrations` or a Procrastinate table (whole, case-sensitive identifiers). Static, runs without a database, and is the only thing that catches a Drizzle → Python dependency before it reaches a fresh environment. | TS (Vitest) | exists |
| Fresh-database run of `migrate-all.sh`, then the E2E suite on that database (`tests/e2e/global-setup.ts`) | E2E | exists locally; in CI blocked (spec Q25): CI has no Postgres yet |
| `backend/tests/test_health.py::test_ready_is_503_when_python_migrations_are_pending` | Python | planned |

## Open

- Who runs step 2 in production and in CI (spec Q25).
- Whether the Python API refuses to start on pending migrations (proposed
  above).
- How Node's unit tests get a database that has the Python tables. E2E
  already uses a fresh Postgres test database with every migration applied
  (spec Q24); the Python tests use their own throwaway database.
