# Contract: shared config

Settings that both processes must agree on, plus constants that are duplicated
in both codebases. Two processes with separate config loaders means a value
can be right on one side and wrong on the other with no error.

- **Exists today:** `DATABASE_URL` (read by both).
- **Proposed:** every other variable name below. ADR 0002 says the free-limit
  variable name and the signing key distribution are "to be chosen".

## Owner

| Loader | Owner | How it reads |
|---|---|---|
| `src/server/env.ts` (`validateEnv`) | TypeScript | `process.env`, after `dotenv` loads `.env.local` then `.env`. Validated once at startup; production fails closed. |
| `drizzle.config.ts` | TypeScript | Same dotenv files; `DATABASE_URL` only. |
| `backend/finance_backend/migrate.py` (`load_database_url`) | Python | Environment, else a hand-written parser over repo-root `.env.local` then `.env`. `DATABASE_URL` only. |
| Python API settings | Python | Does not exist yet. Must follow the same precedence. |
| `.env.example` | Shared | The one place every variable is documented. |

## Fields

### Variables read by both sides

| Variable | Node use | Python use | Rule |
|---|---|---|---|
| `DATABASE_URL` | Pool in `src/db/index.ts`; drizzle-kit | Migration runner; API pool | Must be the same database. Must start with `postgres` (both sides check this). Ignored by Node when `TEST_MODE=1`. |
| `BUDGETS_TOKEN_SECRET` *(proposed)* | Signs the token | Verifies the token | Identical value on both sides. At least 32 characters. Must differ from `SESSION_SECRET`. Required in production on both sides. |
| `TEST_MODE` | Switches to PGlite, test email capture, test-only routes | *Undefined.* | Python must never run tests against the dev database (ADR 0001: separate test database, `TEST_DATABASE_URL` or similar, refuse to start if equal to `DATABASE_URL`). Not designed yet (spec Q24). |

### Variables read by one side that the other depends on

| Variable | Read by | The other side depends on it because |
|---|---|---|
| `BUDGETS_FREE_MAX_BUDGETS` *(proposed; default `3`, positive integer)* | Python | The UI shows the number in the upsell. It gets it from the API (`max_budgets`, and `limit` in the `budget_limit_reached` error), never from its own config. Named after `BILLING_FREE_MAX_ACCOUNTS`. |
| `BUDGETS_API_URL` *(proposed)* | Node | Server-to-server base URL for the GDPR export call. Not needed by the browser if the API is same-origin. |
| `APP_BASE_URL` | Node (email links, required in production) | Python needs the same value if it builds links in the over-budget email, or for CORS if the API is on a separate origin. |
| `EMAIL_PROVIDER`, `RESEND_API_KEY`, `EMAIL_FROM` | Node | Only if Python sends email itself ([email.md](email.md)). Then both must use the same sender identity. |
| `BILLING_FREE_MAX_ACCOUNTS`, Stripe variables | Node | Not shared. Listed to make clear that Python does not read them; the plan arrives in the token. |

### Constants duplicated in code

| Constant | TypeScript | Python | Rule |
|---|---|---|---|
| Plan values | `Plan = "free" \| "pro"` (`billing.server.ts`); Postgres enum `subscription_plan` | Accepted `plan` claim values | Same set. A new tier must be added on both sides; until then Python rejects its tokens ([ts-to-python-token.md](ts-to-python-token.md)). |
| Token `iss` / `aud` / lifetime | Issuer | Verifier | `finance-tracker-web` / `budgets-api` / 300 s. |
| API path prefix | Client base path | Router prefix | `/budgets-api/v1`. |
| Error codes | Paraglide message per code | Code emitted per error | Every code in the spec's error table has a message. |
| Money unit | Integer minor units (`src/lib/money`) | Integer minor units | No floats, no conversion. |
| Month timezone | Client shows "this month" | Server computes the window | UTC (spec Q1). The client must display the `period` the API returns rather than compute its own, or the two disagree near month boundaries. |

### Database session settings

| Setting | Finding | Rule |
|---|---|---|
| `TimeZone` | The local dev database session reports `America/Sao_Paulo`. It is a property of the server/role, not of either app. | Neither side may let the session timezone decide "this month". Python computes month boundaries from its clock and binds them as parameters. Optionally Python also sets `TimeZone=UTC` on its connections. |

## When it is violated

| Violation | Result |
|---|---|
| `BUDGETS_TOKEN_SECRET` differs between the processes | Every budgets request is `401`. The rest of the app works. No startup error on either side, because neither can see the other's value. |
| `BUDGETS_TOKEN_SECRET` unset or weak in production | Both sides refuse to boot (proposed, same policy as `SESSION_SECRET`). In development both fall back to one documented dev value so the feature works without setup. |
| `DATABASE_URL` differs between the processes | Budgets are written to a different database than the app reads. Foreign keys reject budgets for users that do not exist there, so it shows up as `401` for every user (the token's user is not found). |
| `DATABASE_URL` set in `.env.local` with quoting or `export` syntax that `dotenv` accepts but the Python parser does not | Python connects elsewhere or fails with "DATABASE_URL is not set". The Python parser handles `KEY=value` with optional quotes only. |
| `BUDGETS_FREE_MAX_BUDGETS` is not a positive integer | Python refuses to start (same policy as `BILLING_FREE_MAX_ACCOUNTS` in `env.ts`). |
| The UI hardcodes `3` | It shows the wrong number when the variable changes. The number must come from the API. |
| A plan tier is added on the TS side only | That tier's users get `401` from the Budgets API until Python is updated. |
| A variable is added to one loader and not to `.env.example` | Nothing fails; the next person cannot discover it. |
| The database session timezone is used for month boundaries | Around the 1st, budgets show the previous or next month's spending for several hours, and alerts are filed under the wrong `period`. Not an error anywhere. |

## Tests

| Test | Side | State |
|---|---|---|
| `tests/env.test.ts` — existing cases for `SESSION_SECRET`, email and billing config | TS (Vitest) | exists |
| `tests/env.test.ts` — new cases: `BUDGETS_TOKEN_SECRET` required and strong in production, differs from `SESSION_SECRET`; `BUDGETS_API_URL` parsed | TS (Vitest) | planned |
| `backend/tests/test_settings.py` — token secret required in production; `BUDGETS_FREE_MAX_BUDGETS` default 3, rejects `0`, `-1`, `abc`; `DATABASE_URL` precedence environment → `.env.local` → `.env` | Python | planned |
| Cross-language token fixture ([ts-to-python-token.md](ts-to-python-token.md)) — proves both sides derive the same signature from the same secret | Both | planned |
| `backend/tests/test_budgets_api.py::test_spent_covers_only_current_month` (spec R23), run with the database session `TimeZone` set to a non-UTC zone and the clock near a month boundary | Python | planned |
| `tests/env-example.test.ts` — every variable named in `src/server/env.ts` and in the Python settings module appears in `.env.example` | TS (Vitest) | planned |
| `tests/e2e/budgets.spec.ts` — the limit shown in the upsell equals the `limit` in the API's error | E2E | blocked (spec Q24) |
