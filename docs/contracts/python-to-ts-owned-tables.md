# Contract: Python → TS-owned tables

The Budgets API reads tables it does not own, and its own tables have foreign
keys into them. This file is the exact list the contract test pins
(ADR 0002 §3 and "Contract test" under *Requirements recorded for later*).

It also covers the reverse direction, which exists in two places: Node code
that depends on Python-owned tables.

## Owner

| Tables | Owner | Changed only by |
|---|---|---|
| `users`, `categories`, `transactions`, `subscriptions`, and everything else in `src/db/schema.ts` | TypeScript | Drizzle migrations in `drizzle/` |
| `budgets`, `budget_alerts`, `python_migrations` | Python | SQL files in `backend/migrations/` |

Python never writes to a TS-owned table. Node never reads or writes a
Python-owned table (ADR 0002: the export goes through the API).

## Fields

### What Python relies on

Types are the Postgres types as created by the Drizzle migrations.

| Table | Column | Type | Nullable | Used for |
|---|---|---|---|---|
| `users` | `id` | `text`, primary key | no | Target of `budgets.user_id` FK. Existence check for the token's `sub`. |
| `users` | `email` | `text` | **yes** | Recipient of the over-budget email. Null for legacy accounts. |
| `users` | `email_verified_at` | `timestamptz` | yes | Only verified addresses are emailed. |
| `users` | `session_version` | `integer` | no | Only if revocation checking is adopted (spec Q23). |
| `users` | `deletion_requested_at` | `timestamptz` | yes | Alert worker skips users in the deletion grace period (spec Q11, proposed). |
| `categories` | `id` | `text`, primary key | no | Target of `budgets.category_id` FK. |
| `categories` | `user_id` | `text` | no | Ownership check on create/reassign; scoping the tree walk. |
| `categories` | `parent_id` | `text`, **no foreign key** | yes | Tree walk. May point at a missing row, another user's row, or form a cycle. |
| `categories` | `name` | `text` | no | Named in the over-budget email (spec Q14). |
| `transactions` | `user_id` | `text` | no | Scoping. |
| `transactions` | `category_id` | `text` | yes | Null means uncategorized: never counted. |
| `transactions` | `date` | `date` (no time, no zone) | no | Month window. |
| `transactions` | `amount_minor` | `integer` | no | Negative = spending. Summed as `bigint`. |
| `transactions` | `created_at` | `timestamptz`, default `now()` | **yes** (no `NOT NULL`) | Alert worker watermark: which users have new transactions since the last run (spec "Alert worker"). A NULL is invisible to the watermark (spec Q26). |

Not read, on purpose:

- `subscriptions` — the plan comes from the token (ADR 0002 §7). ADR 0002's
  context section lists it among tables the API reads; decision 7 overrides
  that. The contract test must **not** pin it, so billing changes cannot
  break the Budgets API.
- `accounts` — including `accounts.currency`. Amounts are summed across
  accounts regardless of currency (spec G5/Q8).

Behavior the API relies on that is not visible in the column list:

| Assumption | Where it comes from |
|---|---|
| Spending is a negative `amount_minor`; income and refunds are positive. | `src/server/analytics.server.ts` (`amount_minor < 0` for expenses). |
| Amounts are minor units of the account's currency. | `src/db/schema.ts` comment, `src/lib/money`. |
| Deleting a category first clears or reassigns `transactions.category_id`, then deletes descendants and the category. | `deleteCategory` in `src/server/categories.functions.ts`. |
| `hardDeleteUser` deletes the user's categories before the `users` row. | `src/server/compliance.server.ts`. |
| Ids are `text` (UUID strings generated in application code). | `crypto.randomUUID()` throughout `src/server`. |

Query rules for shared tables (ADR 0002 §3): select only the columns above,
never `SELECT *`; map rows to Pydantic models with `extra="ignore"`.

### What Node relies on from Python-owned tables

| Dependency | Where | Fields |
|---|---|---|
| Account deletion | `hardDeleteUser` deletes `categories`, then `users`, and expects no foreign key to stop it. | `budgets.user_id … ON DELETE CASCADE`, `budgets.category_id … ON DELETE SET NULL`, `budget_alerts.budget_id … ON DELETE CASCADE`. |
| Category deletion | `deleteCategory` deletes from `categories` and expects no foreign key to stop it. | `budgets.category_id … ON DELETE SET NULL`. |
| Data export | `collectUserExport` must include budgets, through `GET /budgets-api/v1/export`, not by reading the tables. Not implemented yet. | `budgets[]`: `id`, `category_id`, `limit_minor`, `created_at`, `updated_at`. `budget_alerts[]`: `budget_id`, `period`, `spent_minor`, `limit_minor`, `created_at`, `sent_at`. |

## When it is violated

| Violation | Result |
|---|---|
| A Drizzle migration renames or drops a column in the table above | Python queries fail at runtime with `500`. The contract test fails first and names the column. |
| A Drizzle migration changes `users.id` or `categories.id` type, or drops/recreates either table | The migration itself fails: Postgres refuses because `budgets` has foreign keys on them. Drizzle cannot see why, since it does not know `budgets` exists. This is a cross-boundary dependency and needs the notify-and-confirm step in CLAUDE.md. |
| A Drizzle migration adds a column to a shared table | Nothing. Python selects named columns and ignores extras. |
| `pnpm run db:push` or `db:pull` is run against a database that has the Python tables | `drizzle.config.ts` has no table filter, so drizzle-kit sees `budgets`, `budget_alerts` and `python_migrations` as tables that are not in the schema. `push` will offer to **drop** them; `pull` will write them into the Drizzle schema. Either breaks ownership. Do not run them against a shared database until a `tablesFilter` excludes the Python tables. |
| A new Python-owned table holds user data without `ON DELETE CASCADE` to `users` | `hardDeleteUser` fails on the foreign key and the compliance sweep stalls for that user (see the comment on that function). |
| Someone removes an `ON DELETE` clause from `budgets` | Category deletion and account deletion in the Node app start failing with a foreign-key error. |
| A category row is deleted | By design: the budget becomes an orphan (`category_id` NULL), handled by the API. |
| The sign convention of `amount_minor` changes, or a new kind of row is negative without being spending | No error anywhere. Budgets silently show wrong totals. Only the spent-amount tests, which insert rows the way Node does, would catch it — and only if the fixtures are kept in step with Node. |
| Node reads `budgets` directly (e.g. for the export) | Works, but breaks ownership and would fail in `TEST_MODE`, where PGlite has no such table. Not allowed. |
| The Budgets API is down during a data export | The export must fail with an error, not return a zip without budgets (proposed). |

## Tests

| Test | Side | State |
|---|---|---|
| `backend/tests/test_contract_shared_schema.py::test_shared_tables_have_expected_columns_and_types` (spec R34). Runs on a database with **only** Drizzle migrations applied; asserts every row of the "What Python relies on" table through `information_schema`, including that `users.id` and `categories.id` are `text` primary keys. | Python | planned |
| `backend/tests/test_contract_shared_schema.py::test_subscriptions_is_not_queried` — no SQL in `finance_backend` mentions `subscriptions` or `accounts`. | Python | planned |
| `backend/tests/test_cascades.py::test_category_delete_orphans_budget` (spec R19) and `::test_user_delete_cascades_to_budgets_and_alerts` (spec R20) | Python | planned |
| `tests/compliance.test.ts` — "removes every row and the stored receipt images": extend to seed a budget and an alert and assert they are gone after `hardDeleteUser`. | TS (Vitest) | blocked (spec Q24): the test database is in-memory PGlite, which has no `budgets` table. Until then only the Python-side R20 covers the cascade, and it does not run the real `hardDeleteUser`. |
| `tests/compliance.test.ts` — "builds a zip with export.json, CSVs…": extend to assert budgets are in the export and that an unreachable Budgets API fails the export. | TS (Vitest) | planned (needs the export call and a stub for the API) |
| `tests/e2e/categories.spec.ts` — deleting a category that has a budget succeeds and the budget shows as "category deleted". | E2E | blocked (spec Q24) |
| A guard that `db:push` cannot drop Python tables (`tablesFilter` in `drizzle.config.ts`, plus a test that reads the config). | TS | planned; nothing guards this today |
