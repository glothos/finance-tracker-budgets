# ADR 0002: Budgets API design (FastAPI, raw SQL, Pydantic)

- **Status:** Accepted (initial decision)
- **Builds on:** [ADR 0001](adr-0001-budgets-python-api-and-real-postgres.md)
- **Code location:** [`backend/`](../backend/)

## Context

ADR 0001 decided that Budgets is a separate Python API that talks to the
same Postgres database as the existing TanStack Start server functions. This
ADR fixes how that API is built.

Facts about the existing system that shape the design:

- Authentication is handled in-app with an encrypted, signed session cookie.
  `resolveSessionUser()` (`src/server/session.ts`) checks the cookie's
  `sessionVersion` against `users.session_version` in the database. There is
  no IdP and no JWT.
- Data scoping is manual. No middleware or row-level security binds queries
  to the user: every handler adds `user_id = <current user>` itself.
- The schema is owned by Drizzle (`src/db/schema.ts`, migrations in
  `drizzle/`). The Budgets API reads tables it does not own: `users`,
  `transactions`, `categories`, `subscriptions`.

## Decisions

### 1. HTTP layer: FastAPI

The API is a FastAPI application, served by uvicorn. Dependencies are managed
with uv (`backend/pyproject.toml`).

### 2. Data access: PostgreSQL with raw SQL, async psycopg

- Queries are hand-written SQL, with no ORM and no query builder. Values are
  always passed as bound parameters, never interpolated into the SQL string.
- The driver is psycopg 3 with an `AsyncConnectionPool`, and endpoints are
  `async def`.
- Every query that touches user data filters by the authenticated user's id
  explicitly. This matches how the Node side works, and nothing upstream
  scopes queries for us.

### 3. Schema mapping: Pydantic models

Rows are mapped to Pydantic models. There are two kinds:

- **Owned models (`budgets` and other tables the API owns):** strict. The
  model matches the table, and a mismatch is an error.
- **Shared models (`users`, `transactions`, `categories`, `subscriptions`, and
  anything else that is not the main feature of this API):** loosely mapped.
  - Queries select only the columns the API needs, never `SELECT *`.
  - The models ignore unknown fields (`extra="ignore"`), so columns added to
    shared tables by the Node side cannot break validation.
  - A **contract test** checks that the specific shared tables and columns the
    API relies on exist in the real schema (after the Drizzle migrations
    have run). If someone renames or drops one, the test fails and
    names it. Failing there is intended: it is a clear signal during
    development, whereas a runtime validation error in production is not.

**Why:** the Node app owns those tables and will keep changing them, and the
Budgets API should keep working through changes it doesn't care about.

### 4. Request and response schemas: Pydantic

Request bodies and responses are Pydantic models, and FastAPI generates the
OpenAPI schema from them. Those generated schemas are the API contract the
client consumes.

### 5. Migrations: Python owns its tables

The `budgets` table, and any later tables the API owns, are created by plain
SQL migration files under `backend/`, applied by a small runner in the
backend. They are not added to `src/db/schema.ts` or the Drizzle migrations,
so Drizzle never knows about them.

### 6. Authentication: short-lived signed token

The Python API does not read the session cookie. The Node app issues a
short-lived signed token for the current user, and the Python API verifies it
and takes the user id from it.

This keeps the sealed cookie format and the existing session code on the
Node side only.

Token details (full contract in
[ts-to-python-token.md](contracts/ts-to-python-token.md)):

- **Format:** JWT (JWS compact), `HS256` only; `none` and every other
  algorithm are rejected.
- **Claims:** exactly `iss` (`finance-tracker-web`), `aud` (`budgets-api`),
  `sub` (`users.id`), `maxBudgets` (decision 7), `sv`
  (`users.session_version` at issue time), `iat`, `exp`. Nothing else; the
  token is readable by the browser.
- **Lifetime:** 300 seconds, with 30 seconds of clock skew. Python rejects a
  token whose `exp - iat` exceeds 300.
- **Key:** a shared secret, `BUDGETS_TOKEN_SECRET`, at least 32 characters,
  distinct from `SESSION_SECRET`. Node refuses to boot in production
  without it; Python refuses to start without it in every environment.
- **Transport:** `Authorization: Bearer <token>`; never a cookie, never a URL.
  The browser gets it from a server function; Node mints one itself for the
  GDPR export call.
- **Session revocation is checked.** On every request Python compares `sv`
  with the current `users.session_version` of `sub` and returns `401` on a
  mismatch. It reads that row anyway to confirm the user exists, so the check
  costs no extra query.

### 7. Entitlements stay in TypeScript; Python enforces only a number

Deciding **who is on which plan, and what each plan allows,** stays in
`src/server/billing.server.ts` and is **never reimplemented in Python**. The
Budgets API does not know plan names or plan details.

- `Entitlements` gains `maxBudgets: number | null` (`null` = unlimited), set
  per plan in `entitlementsForPlan()` like `maxAccounts`. The free-plan
  number (3) is configured on the **Node** side through an environment
  variable next to `BILLING_FREE_MAX_ACCOUNTS`.
- When Node issues the token (decision 6), it puts
  `getEntitlements().maxBudgets` in the `maxBudgets` claim. The Python API
  does not read `subscriptions`, interpret Stripe statuses or see a plan
  name.
- The Python API **enforces** the number: if `maxBudgets` is an integer, it
  counts the user's existing budgets and rejects creating one beyond it; if
  it is `null`, it applies no limit. A missing or malformed claim is a `401`,
  never "unlimited".

## Requirements recorded for later

- **Budgets data export endpoint (required).** The Python API must expose an
  endpoint that returns a user's budgets (and alert history) for the GDPR
  data export. Node's `collectUserExport` (`src/server/compliance.server.ts`)
  calls it and includes the result in the export zip. Node must not read the
  Python-owned tables directly. Node authenticates this call with a token it
  mints for the exporting user (decision 6).
- **Deletion needs no Python endpoint.** `budgets.user_id` and
  `budget_alerts.budget_id` are `ON DELETE CASCADE`, so `hardDeleteUser`
  removes them implicitly (see the comment on that function). A test must
  cover it.
- **Orphaned budgets.** `budgets.category_id` is `ON DELETE SET NULL`, so
  deleting a category leaves its budget with a NULL category. The required
  API behavior is specified in
  [budgets-api-spec.md](budgets-api-spec.md#orphaned-budgets).
- **Contract test.** Must pin `users.id` and `categories.id` as `text`
  primary keys, since `budgets` has foreign keys to them.

## Consequences

- **Revocation is immediate.** Because Python checks `sv` against
  `users.session_version` on every request (decision 6), revoking sessions on
  the Node side also stops budget requests at once. Python therefore depends
  on `users.session_version` as a shared column.
- **New secret to manage.** The token needs a signing key shared between the
  Node app and the Python API.
- **Two migration systems.** Drizzle migrations and the backend's own SQL
  migrations both run against one database and must be applied in a safe
  order. The budgets table can only reference `users` and `categories` after
  the Drizzle migrations have created them.
- **Compliance is split across both codebases.** Budgets are user data. The
  account export and deletion code lives in Node
  (`src/server/compliance.server.ts`) but must cover a table that only the
  Python side defines. The deletion code will need to know about the
  `budgets` table, which Drizzle does not define.
- **Entitlements live in one place (TypeScript), but changes are delayed.**
  Because the token carries the resolved limit (decision 7), an upgrade, or a
  downgrade after a cancelled subscription, reaches the Python API only when
  a new token is issued. The 5-minute token lifetime bounds how stale the
  limit can be.
- **No plan rule exists in Python.** The budget limit is part of
  `Entitlements` and is set in `entitlementsForPlan()`; Python only compares
  a count with the number it is given. Adding a plan tier, or changing a
  plan's limit, needs no Python change and cannot drift between the two
  sides.
- **Over-limit after a downgrade is unspecified.** The account limit keeps
  existing rows and only blocks creating new ones. Budgets are expected to
  behave the same way, but this is not decided yet.
- **Raw SQL means no compile-time check of queries.** The contract test and
  integration tests against a real Postgres carry that weight.

## As built

Where the code differs from, or has since settled, the text above:

- The API does not read `subscriptions`. The context section and decision 3
  list it among the shared tables; decision 7 overrides that.
- There are no Pydantic row models for shared tables. The SQL names each
  shared column it reads, which gives the same protection against added
  columns. The contract test of decision 3 is not written yet (spec R34).
- Over the limit after a downgrade: existing budgets stay usable and only
  creating is blocked (spec R18).
- Deletion needs no knowledge of `budgets` in Node: the foreign keys
  cascade.
- The free-plan variable is `BILLING_FREE_MAX_BUDGETS`.
- HS256 is hand-written on both sides, with no JWT library (`node:crypto`,
  Python standard library).
- The over-budget email is sent by a separate Python worker through Resend
  (spec, "Alert worker").
- The category tree is walked in SQL with a recursive CTE.
- Still open: how the E2E suite reaches the Python API (spec Q24).

## Open questions (as of the original decision)

- Name of the Node-side env variable for the free-plan budget limit.
- JWT implementation: a library (e.g. PyJWT and a Node equivalent) or
  hand-written HS256 verification with the standard library.
- How the budget-over-limit email is sent from Python: through the Node
  email provider, or a separate sender.
- How the existing E2E suite exercises the Python API, given that it runs
  against in-memory PGlite and `TEST_MODE`.
- Whether `categories.parent_id` handling (no foreign key in the schema, tree
  walked in code) should be reimplemented in SQL (recursive CTE) in the API.
