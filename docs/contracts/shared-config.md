# Contract: shared config

Settings that both processes must agree on, plus constants that are duplicated
in both codebases. Two processes with separate config loaders means a value
can be right on one side and wrong on the other with no error.

- **Exists today:** `DATABASE_URL` and `BUDGETS_TOKEN_SECRET` (read by
  both), `BILLING_FREE_MAX_BUDGETS`, `BUDGETS_API_URL` and
  `BUDGETS_API_PUBLIC_URL` (Node only), `CORS_ORIGINS` (Python only).
- Every other variable below also exists in the loader named for it.

## Owner

| Loader | Owner | How it reads |
|---|---|---|
| `src/server/env.ts` (`validateEnv`) | TypeScript | `process.env`, after `dotenv` loads `.env.local` then `.env`. Validated once at startup; production fails closed. |
| `drizzle.config.ts` | TypeScript | Same dotenv files; `DATABASE_URL` only. |
| `backend/finance_backend/settings.py` (`Settings`, `DatabaseSettings`) | Python | pydantic-settings: the process environment, then `backend/.env` by absolute path. Environment variables override the file. Never reads the repo-root `.env.local` or `.env`. The API validates `Settings` once at startup and refuses to start on a missing or invalid value; `migrate.py` validates only `DatabaseSettings` (`DATABASE_URL`). |
| `.env.example` | TypeScript | Every variable the Node app reads. |
| `backend/.env.example` | Python | Every variable the Budgets API reads, with example values. |

## Fields

### Variables read by both sides

| Variable | Node use | Python use | Rule |
|---|---|---|---|
| `DATABASE_URL` | Pool in `src/db/index.ts`; drizzle-kit. Set in the repo-root `.env.local`. | Migration runner; API. Set in `backend/.env` (or the environment). | Must be the same database in both files. Must start with `postgres` (Python accepts `postgres://` and `postgresql://`). Takes precedence over `TEST_MODE` on the Node side (E2E points both sides at one test database); Node uses in-memory PGlite only when it is unset or empty (unit tests). |
| `BUDGETS_TOKEN_SECRET` | Signs the token. Set in the repo-root `.env.local`; when unset outside production, Node uses `DEV_BUDGETS_TOKEN_SECRET` (`src/server/env.ts`). | Verifies the token. Set in `backend/.env` (or the environment). | **The value in `backend/.env` must equal the value in the repo-root `.env.local`** (or Node's dev fallback when `.env.local` does not set it; `backend/.env.example` ships that value). At least 32 characters on both sides. Node also requires it to differ from `SESSION_SECRET` and refuses to boot in production without it; Python always requires it. Neither side can check the other's value. |
| `TEST_MODE` | Test email capture, test-only routes; in-memory PGlite when `DATABASE_URL` is unset or empty | Not read. | The Python tests never query the dev database: `backend/tests/testdb.py` creates a throwaway database `budgets_test_<random>` on the server of `TEST_DATABASE_URL` (or `DATABASE_URL`) and drops it afterwards. E2E shares one test database between both sides: Playwright recreates `finance_test` and runs `migrate-all.sh` on it (`tests/e2e/global-setup.ts`, spec Q24). |

### Variables read by one side that the other depends on

| Variable | Read by | The other side depends on it because |
|---|---|---|
| `BILLING_FREE_MAX_BUDGETS` (default `3`, positive integer) | Node (`env.billing.freeMaxBudgets` → `Entitlements.maxBudgets`) | Python enforces the number, received as the token's `maxBudgets` claim. Python has no limit setting of its own. |
| `BUDGETS_API_URL` | Node | **Server-to-server only.** Base URL (`http(s)://host[:port]`, no path) for the GDPR export call (spec E5). Required in production. Unset in `TEST_MODE`: Node answers the export call with an in-process empty stub (no Python API under E2E, spec Q24). Unset anywhere else: every data export fails. Never sent to the browser and never put in the CSP: it may be an internal address (e.g. `http://budgets:8000`). The browser uses `BUDGETS_API_PUBLIC_URL`. |
| `BUDGETS_API_PUBLIC_URL` | Node (`env.budgetsApiPublicUrl`) | **Browser-facing.** The API's public origin (`http(s)://host[:port]`, no path, trailing slashes dropped), separate from the app's origin (spec Q15). Node adds it to the page's `connect-src` (`src/start.ts`) and hands it to the client as `apiUrl` in the `getBudgetsToken` result; the client appends `/budgets-api/v1`. Anything with a path, query, fragment or credentials stops Node at boot. May equal `BUDGETS_API_URL` when the API has one public address, but is set separately. Python must list the app's origin in `CORS_ORIGINS` for it to work. Required in production; unset outside production, the Budgets page cannot reach the API. |
| `CORS_ORIGINS` | Python (`Settings.cors_origins`) | **Browser-facing.** Page origins allowed to call the API: exact `scheme://host[:port]`, comma-separated or a JSON list, no wildcard, no path; invalid value stops the API at startup. Default `http://localhost:3000` (development only). Must contain the app's origin, i.e. the origin of Node's `APP_BASE_URL`. Not read by Node. |
| `APP_BASE_URL` | Node (email links, required in production); Python alert worker (`EmailSettings`, link in the over-budget email) | Same value on both sides, set separately (repo-root `.env.local` / `backend/.env`). Text only: the worker never requests it. Python requires it when `ALERT_EMAIL_PROVIDER=resend`; in console mode it falls back to Node's development default `http://localhost:3000`. |
| `EMAIL_FROM` | Node | Python sends the over-budget email itself through Resend ([email.md](email.md)). Python reads `ALERT_EMAIL_FROM` instead and never falls back to this; set both to the same address (spec Q29, decided). |
| `RESEND_API_KEY` | Node (`EMAIL_PROVIDER=resend`); Python alert worker (`ALERT_EMAIL_PROVIDER=resend`, spec Q29) | Same variable name on both sides, set separately (repo-root `.env.local` / `backend/.env`). May be the same key or a separate Resend key. |
| `ALERT_EMAIL_FROM`, `ALERT_EMAIL_PROVIDER` | Python (alert worker, `EmailSettings`) | Not read by Node. `ALERT_EMAIL_PROVIDER` is required, no default: the worker refuses to start without it. `console` never sends (prints to stdout, development only); `resend` requires `RESEND_API_KEY`, `ALERT_EMAIL_FROM` and `APP_BASE_URL`. |
| `BILLING_FREE_MAX_ACCOUNTS`, Stripe variables | Node | Not shared. Listed to make clear that Python does not read them; only the resolved budget limit arrives in the token. |

### Constants duplicated in code

| Constant | TypeScript | Python | Rule |
|---|---|---|---|
| Token `iss` / `aud` / lifetime / claim set | `src/server/budgets-token.server.ts` | `finance_backend/auth.py` | `finance-tracker-web` / `budgets-api` / 300 s / exactly `iss aud sub maxBudgets sv iat exp`. Pinned by `docs/contracts/fixtures/budgets-token.json` ([ts-to-python-token.md](ts-to-python-token.md)). |
| API path prefix | Client base path | Router prefix | `/budgets-api/v1`. |
| Error codes | Paraglide message per code | Code emitted per error | Every code in the spec's error table has a message. |
| Money unit | Integer minor units (`src/lib/money`) | Integer minor units | No floats, no conversion. |
| Month timezone | Client sends `month=currentLocalMonth()` (`src/lib/budget-month.ts`, same logic as the dashboard's current month) | Server computes the window for that month; without `month`, the current UTC month | Browser local month on reads, UTC otherwise (spec Q1). The client displays the `period` the API returns. |

### Database session settings

| Setting | Finding | Rule |
|---|---|---|
| `TimeZone` | The local dev database session reports `America/Sao_Paulo`. It is a property of the server/role, not of either app. | Neither side may let the session timezone decide "this month". Python computes month boundaries from its clock and binds them as parameters. Python also sets `TimeZone=UTC` on its connections (`backend/finance_backend/db.py`). |

## When it is violated

| Violation | Result |
|---|---|
| `BUDGETS_TOKEN_SECRET` in `backend/.env` differs from the repo-root `.env.local` (or from Node's dev fallback) | Every budgets request is `401`. The rest of the app works. No startup error on either side, because neither can see the other's value. |
| `BUDGETS_TOKEN_SECRET` unset or shorter than 32 characters | Node: refuses to boot in production; in development falls back to `DEV_BUDGETS_TOKEN_SECRET`. Python: refuses to start in every environment (no fallback); copying `backend/.env.example` gives the dev value. |
| `DATABASE_URL` differs between the processes | Budgets are written to a different database than the app reads. Foreign keys reject budgets for users that do not exist there, so it shows up as `401` for every user (the token's user is not found). |
| `DATABASE_URL` set only in the repo-root `.env.local` | Python refuses to start: it does not read that file. Set it in `backend/.env` too. |
| `CORS_ORIGINS` does not contain the app's origin (e.g. production left on the default) | Every browser call to the API fails its preflight; the client sees a network error. Server-to-server calls (`BUDGETS_API_URL`) are unaffected, so the data export still works. |
| `BUDGETS_API_PUBLIC_URL` unset, wrong, or set to an internal `BUDGETS_API_URL` value | The browser calls an unreachable or CSP-blocked host; the Budgets page shows an error state. |
| `BILLING_FREE_MAX_BUDGETS` is not a positive integer | Node refuses to start (same policy as `BILLING_FREE_MAX_ACCOUNTS`). |
| The UI hardcodes `3` | It shows the wrong number when the variable changes. The number must come from `Entitlements` or the API (`max_budgets`, `limit`). |
| A variable is added to a loader and not to its `.env.example` (`.env.example` for Node, `backend/.env.example` for Python) | Nothing fails; the next person cannot discover it. |
| The database session timezone is used for month boundaries | Around the 1st, budgets show the previous or next month's spending for several hours, and alerts are filed under the wrong `period`. Not an error anywhere. |

## Tests

| Test | Side | State |
|---|---|---|
| `tests/env.test.ts` — existing cases for `SESSION_SECRET`, email and billing config | TS (Vitest) | exists |
| `tests/env.test.ts` — `BUDGETS_TOKEN_SECRET` required and strong in production, differs from `SESSION_SECRET`, dev fallback; `BILLING_FREE_MAX_BUDGETS` default 3, rejects `0`, `-1`, `1.5`, `abc` | TS (Vitest) | exists |
| `tests/env.test.ts` — `BUDGETS_API_URL` parsed (http(s) only, trailing slashes dropped), required in production unless `TEST_MODE` | TS (Vitest) | exists |
| `tests/env.test.ts` — `BUDGETS_API_PUBLIC_URL` parsed to an origin (http(s) only; path, query, fragment, credentials rejected; trailing slashes dropped), independent of `BUDGETS_API_URL`, required in production unless `TEST_MODE` | TS (Vitest) | exists |
| `backend/tests/test_settings.py::test_cors_origins_*`, `::test_invalid_cors_origin_is_rejected` — default, list parsing, rejects wildcard/path | Python | exists |
| `backend/tests/test_worker_startup.py` (spec R45) and `test_email_sender.py::test_provider_has_no_default` — the worker refuses to start without an explicit `ALERT_EMAIL_PROVIDER`, or with `resend` but no key; starts with explicit `console` or complete `resend` | Python | done |
| `backend/tests/test_settings.py` — `backend/.env` by absolute path; environment overrides the file; secret required and `>= 32` characters; `DATABASE_URL` must be postgres; values never echoed in errors; app refuses to start on invalid settings | Python | exists |
| Cross-language token fixture ([ts-to-python-token.md](ts-to-python-token.md)) — proves both sides derive the same signature from the same secret | Both | exists (`tests/budgets-token.test.ts`, `backend/tests/test_auth_token.py`) |
| `backend/tests/test_budgets_spent.py::test_spent_covers_only_current_month` (spec R23) and `::test_month_is_decided_in_utc_not_the_database_timezone` (non-UTC session `TimeZone`, clock near a month boundary) | Python | exists |
| `tests/env-example.test.ts` — every key of `envSchema` in `src/server/env.ts` appears in `.env.example` (except the run modes `NODE_ENV`, `TEST_MODE`), and every field of the Python settings classes appears in `backend/.env.example` | TS (Vitest) | exists |
| `tests/e2e/budgets.spec.ts` — the limit shown in the "limit reached" message equals the `limit` in the API's error (no upsell UI, spec Q28) | E2E | exists, against the real API. |
