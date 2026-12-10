# Finance Tracker — take-home task: monthly category budgets

A personal finance tracker built with TanStack Start, Drizzle (Postgres),
TanStack Query, Tailwind/shadcn UI and Paraglide i18n. This branch adds the
feature described in [TASK.md](TASK.md): monthly budgets per category, built
as a separate Python API and worker next to the existing Node app.

## What the feature does

- A **Budgets** page in the main navigation lists the user's budgets for the
  current month: limit, spent, left, and an "Over budget" badge with the
  amount over.
- The user can add a budget for a category, change its limit, move it to
  another category, and remove it. One budget per category.
- A budget on a parent category includes spending in all its subcategories.
- Only spending counts (negative amounts). Income and refunds never reduce
  the spent amount. Uncategorized transactions are not counted.
- Budgets reset every month. Nothing is stored for the reset: spent is
  computed on every read over the month's transactions.
- When a budget goes over, the user gets one email, at most once per budget
  per month. It goes only to a verified address and never during the
  account-deletion grace period.
- Free plan: up to 3 budgets (`BILLING_FREE_MAX_BUDGETS`). Pro: unlimited. A
  user at the limit sees a plain "limit reached" message; there is no upsell
  UI.
- Deleting a category keeps its budget as "Category deleted", so the user
  can reassign or remove it.
- Compliance: budgets and alert history are part of the data export, and
  they are removed with the account.

## Architecture

1. **Node app** (TanStack Start, port 3000): everything that existed before,
   plus the Budgets page and a server function that issues a 5-minute signed
   token.
2. **Python Budgets API** (FastAPI, `backend/`, port 3001): the browser calls
   it directly, cross-origin, with that token. It owns the `budgets` and
   `budget_alerts` tables and computes spent amounts in SQL.
3. **Alert worker** (Procrastinate, same `backend/` package): every 60
   seconds it finds budgets that went over, records the alert and sends the
   email through Resend (or prints it in console mode).
4. **One Postgres** holds everything in the `public` schema: Drizzle owns the
   app tables, Python owns its own, and the worker's queue lives there too.
   Migrations run in a fixed order: Drizzle, then Python, then the queue.
5. **Why:** budgets had to be written in Python. Sharing the database avoids
   a Node-to-Python hop on every request and a message broker, and plan
   rules stay in TypeScript because the token carries only the user's limit.

Details: [ADR 0001](docs/adr-0001-budgets-python-api-and-real-postgres.md),
[ADR 0002](docs/adr-0002-budgets-api-design.md), the
[API spec](docs/budgets-api-spec.md) and the
[contracts](docs/contracts/README.md) between the two sides.

## Running everything locally

Requirements: Node.js 22+, pnpm 10 (`corepack enable` picks up the pinned
version; use `pnpm`, not `npm`), [uv](https://docs.astral.sh/uv/) with
Python 3.12+, and Postgres 16 on `127.0.0.1:5432`.

Without any `.env` file the Node app still starts on an embedded PGlite
database (`./data/pg`), but the Budgets page then shows "not configured": the
Python side cannot reach PGlite. The steps below run the full feature.

### 1. Postgres

Create one database for both sides. The role needs `CREATEDB` if you also
want to run the Python tests.

```bash
createdb finance
```

### 2. Environment

The two sides read different files. Neither reads the other's.

Repo root, `.env.local` (Node app and drizzle-kit; see `.env.example` for
every variable):

```bash
DATABASE_URL=postgres://USER:PASSWORD@127.0.0.1:5432/finance
BUDGETS_TOKEN_SECRET=<at least 32 characters>
BUDGETS_API_URL=http://127.0.0.1:3001         # server to server: data export
BUDGETS_API_PUBLIC_URL=http://127.0.0.1:3001  # browser: added to the CSP
AI_FAKE=1                                     # no AI provider needed
```

`backend/.env` (API, migration runner and worker; see
`backend/.env.example`):

```bash
DATABASE_URL=postgres://USER:PASSWORD@127.0.0.1:5432/finance
BUDGETS_TOKEN_SECRET=<the same value as in .env.local>
CORS_ORIGINS=http://localhost:3000,http://127.0.0.1:3000
ALERT_EMAIL_PROVIDER=console
```

What has to match:

- **`BUDGETS_TOKEN_SECRET` must be the same on both sides.** Node signs the
  token with it and Python verifies it. Neither side can see the other's
  value, so a mismatch gives no startup error: every budgets request is
  `401` and the page shows an error. Generate one with `openssl rand -hex 32`
  and paste it into both files. Node has a built-in development fallback when
  the variable is unset; Python has none and refuses to start, so set it
  explicitly in both.
- `DATABASE_URL` must point at the same database in both files.
- `CORS_ORIGINS` must contain the exact origin in the browser's address bar.
  Its default is `http://localhost:3000` only; the line above also allows
  `http://127.0.0.1:3000`.
- `ALERT_EMAIL_PROVIDER` has no default. The worker refuses to start without
  it. `console` prints emails to the worker's terminal and sends nothing;
  `resend` also needs `RESEND_API_KEY`, `ALERT_EMAIL_FROM` and
  `APP_BASE_URL`.

### 3. Install and migrate

```bash
pnpm install
(cd backend && uv sync)
./migrate-all.sh
```

`migrate-all.sh` runs the three steps in their fixed order: Drizzle
(`pnpm run db:migrate`), the Python SQL migrations
(`uv run python -m finance_backend.migrate`), then the Procrastinate queue
schema (`uv run python -m finance_backend.queue_schema`). The Python runner
refuses to run before Drizzle has created `users` and `categories`.

### 4. Start the three processes

Each in its own terminal:

```bash
# Node app, http://localhost:3000
pnpm run dev

# Budgets API, http://127.0.0.1:3001
cd backend && uv run python -m finance_backend

# Alert worker
cd backend && uv run python -m procrastinate --app=finance_backend.worker.app worker
```

The app works without the API or the worker: only the Budgets page and the
data export need the API, and only the emails need the worker.

## Tests

| Suite | Command | Needs |
|---|---|---|
| TypeScript typecheck | `pnpm run typecheck` | Nothing running. |
| TypeScript lint | `pnpm run lint` | Nothing running. |
| TypeScript unit tests (Vitest) | `pnpm run test` | Nothing running. In-memory PGlite; the Budgets API is a mock HTTP server (`tests/helpers/mock-budgets-api.ts`). |
| Python tests (pytest) | `cd backend && uv run pytest` | Postgres running and a role with `CREATEDB`. Each run creates a throwaway database `budgets_test_<random>` on the server of `TEST_DATABASE_URL` (or `DATABASE_URL`), applies all three migration steps to it and drops it. The dev database is never queried. |
| Python lint | `cd backend && uv run ruff check .` | Nothing running. |
| E2E (Playwright) | `pnpm exec playwright install chromium` once, then `pnpm run test:e2e` | Ports 3000 and 3999 free: stop `pnpm run dev` first. Postgres running on `127.0.0.1:5432` (role `postgres`, or set `E2E_DATABASE_URL`; the database name must end in `_test`) and `uv` installed. Playwright drops and recreates a Postgres test database `finance_test` (`E2E_DATABASE_URL`), runs `./migrate-all.sh` against it (`tests/e2e/global-setup.ts`), then starts the real Python API (uvicorn, port 3999) and the Node app in `TEST_MODE` on that same database. The alert worker does not run. |
| Everything on the TypeScript side | `pnpm run check` | Typecheck, lint, unit and E2E. It does not run the Python tests. |

The cross-language token fixture
(`docs/contracts/fixtures/budgets-token.json`) is tested from both sides, so
run both `pnpm run test` and `uv run pytest` after changing the token.

## Demo path (about 3 minutes)

Before starting: all three processes running, the worker in `console` mode,
its terminal visible.

1. Open <http://localhost:3000> and create the first user with an email
   address. The verification link is printed in the Node terminal; open it.
   Alert emails only go to a verified address.
2. **Accounts:** add one account. **Categories:** add "Food", then
   "Groceries" under it.
3. **Transactions:** add an expense of 120 in "Groceries", dated today.
4. **Budgets → Add budget:** category "Food", limit 100. The row shows spent
   120.00, "Over by 20.00" and the "Over budget" badge. The budget is on the
   parent and the spending is in the subcategory.
5. Within about a minute the worker terminal prints the email:
   "Food: monthly budget exceeded".
6. Add an income of 50 in "Groceries" (the Income toggle), then another
   expense. Spent ignores the income, and no second email arrives this month.
7. Edit the budget and raise the limit to 200: the badge clears and "Left"
   shows what remains.
8. Add budgets on two more categories, then try a fourth: "You can have at
   most 3 budgets."

If there is time:

- Delete a category that has a budget: the budget stays, shown as "Category
  deleted", and can be reassigned or removed.
- **Settings → export:** the zip contains `budgets.csv` and
  `budget_alerts.csv`. Stop the Budgets API and export again: the export
  fails with a message instead of producing a zip without budgets.
- Pro has no limit. Without Stripe configured there is no button for it, so
  set the plan in the database and reload the Budgets page:

  ```sql
  INSERT INTO subscriptions (user_id, plan, status)
  SELECT id, 'pro', 'active' FROM users WHERE username = '<your username>'
  ON CONFLICT (user_id) DO UPDATE SET plan = 'pro', status = 'active';
  ```

## Known limitations and next steps

Not built yet:

- **The alert worker under E2E (spec Q30).** Playwright runs the real
  Budgets API and the Node app on one Postgres test database (spec Q24), but
  not the worker, and `/test-emails` cannot see Python-sent mail, so the
  over-budget email has no E2E test. Node's unit tests still run on
  in-memory PGlite, so a Node unit test of `hardDeleteUser` with budget rows
  is still missing; the Python tests cover that cascade.
- **Dockerfile and CI (spec Q25).** The `Dockerfile` and
  `.github/workflows/ci.yml` build and test only the Node app. Decided but
  not built: one Python image with three roles (a one-off migration job, the
  API service, a separate worker service). CI has no Postgres and no uv, so
  the Python tests do not run there.
- **Health endpoints.** The API has no `/health` or `/health/ready` (spec E6,
  E7). It also starts when Python migrations are pending and fails on the
  first query instead; the readiness check is meant to catch that.
- **Old-job cleanup.** The worker's periodic task leaves one finished job row
  per minute in `procrastinate_jobs`, plus its events, and nothing purges
  them. The rows hold no user data (only a timestamp), so this is table
  growth, not a privacy issue. Next step: schedule Procrastinate's built-in
  cleanup of old jobs.
- **No `Cache-Control` on API responses.** The client requests with
  `cache: "no-store"`, but the API does not send a `no-store` header for
  its financial data yet.
- **Missing contract tests on the Python side:** the shared-schema test
  through `information_schema` (spec R34), a check that no SQL mentions
  `subscriptions`, tests for the migration runner's guards
  (`test_migrate.py`), and a committed OpenAPI fixture.
- **Email body.** The over-budget email is plain text written for this
  feature (`build_message` in `backend/finance_backend/worker.py`); its
  wording has not been matched to the app's other emails.

Needed for a production deploy:

- Node refuses to boot without `BUDGETS_API_URL` and
  `BUDGETS_API_PUBLIC_URL`.
- The API must be exposed on that public origin, with `CORS_ORIGINS` set to
  the app's origin.
- The worker needs `ALERT_EMAIL_PROVIDER=resend`, `RESEND_API_KEY`,
  `ALERT_EMAIL_FROM` and `APP_BASE_URL`.
- The same `BUDGETS_TOKEN_SECRET` on both services.

Accepted for this version (reasons in the [spec](docs/budgets-api-spec.md)):

- The alert check only looks at budgets whose user has a new transaction or
  a changed budget since the last run. An edited transaction, a category
  moved under a budgeted parent, or an email verified mid-month can put a
  budget over with no email that month (Q26).
- Amounts are summed across accounts whatever their currency, as the
  dashboard does (Q8).
- The page shows the browser's local month; alerts use the UTC month (Q1).
- A plan change reaches the API when the next token is issued, at most 5
  minutes later.
- The email is English only (Q14).

## Project conventions

Conventions for this codebase, including which checks to run after a change,
are in [CLAUDE.md](CLAUDE.md) (identical to [AGENTS.md](AGENTS.md)).
`backend/README.md` covers the Python package layout.

## How we'd like you to work

You're welcome — encouraged — to use AI coding agents. Treat the task as
you would a real feature in an unfamiliar codebase.

In the interview we'll ask you to:

- walk us through your workflow and your conversations with the agent(s);
- explain the design of your solution and how it fits the existing code;
- demo the feature running locally.

Please keep your agent session history and any agent configuration you
used so you can show them. Note that `.gitignore` excludes `.claude/`,
`.agents/`, `.mcp.json` etc. — remove those entries if you'd like to commit
your setup.
