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
Node side only. Token details are not fixed here and need their own
decision (see open questions).

### 7. Plan resolution stays in TypeScript; Python enforces the budget limit

Deciding **who is on which plan** stays in `src/server/billing.server.ts` and
is **never reimplemented in Python**.

- When the Node side issues the token (decision 6), it includes the user's
  resolved plan (`free` or `pro`). The Python API does not read
  `subscriptions` or interpret Stripe statuses.
- The Python API **enforces** the limit: for a `free` user it counts the
  user's existing budgets and rejects creating one beyond the limit; for a
  `pro` user it applies no limit.
- **Initial source of the number:** the free-plan budget limit (3) is
  configured through an environment variable of the **Python API**, the same
  way `freeMaxAccounts` is set through `BILLING_FREE_MAX_ACCOUNTS` on the
  TypeScript side. The variable name is to be chosen.
- **Later:** the limit may move into a database table that both sides read, so
  there is one source of truth for the number. That is a future change and is
  not part of the initial implementation.

## Requirements recorded for later

- **Budgets data export endpoint (required).** The Python API must expose an
  endpoint that returns a user's budgets (and alert history) for the GDPR
  data export. Node's `collectUserExport` (`src/server/compliance.server.ts`)
  calls it and includes the result in the export zip. Node must not read the
  Python-owned tables directly. Auth for this call is covered by the token
  open question.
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

- **Revocation is delayed.** The Node side revokes sessions immediately via
  `users.session_version`. With a signed token the Python API will honor a
  revoked session until its token expires, unless it also checks the user
  row. The token lifetime therefore bounds how long a revoked session stays
  valid for budget requests.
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
- **Plan resolution stays in one place (TypeScript), but plan changes are
  delayed.** Because the token carries the plan (decision 7), an upgrade, or a
  downgrade after a cancelled subscription, reaches the Python API only when
  a new token is issued. The token lifetime therefore also bounds how stale
  the plan can be.
- **The budget limit number lives only in the Python API.** The token says
  which plan the user is on, and Python maps `free` to its env-configured
  limit and `pro` to unlimited. That mapping is a small plan rule that exists
  in Python, while the TypeScript `Entitlements` type has no budget field.
  The two can drift if a plan tier is added, so a new tier must be handled
  on both sides. Moving the number into a shared table (decision 7, "Later")
  would reduce, but not remove, this.
- **Over-limit after a downgrade is unspecified.** The account limit keeps
  existing rows and only blocks creating new ones. Budgets are expected to
  behave the same way, but this is not decided yet.
- **Raw SQL means no compile-time check of queries.** The contract test and
  integration tests against a real Postgres carry that weight.

## Open questions (not decided here)

- Token format and lifecycle: who issues it, which endpoint, signing
  algorithm and key distribution, lifetime, and how the browser sends it.
- Name of the Python-side env variable for the free-plan budget limit.
- How the budget-over-limit email is sent from Python: through the Node
  email provider, or a separate sender.
- How the existing E2E suite exercises the Python API, given that it runs
  against in-memory PGlite and `TEST_MODE`.
- Whether `categories.parent_id` handling (no foreign key in the schema, tree
  walked in code) should be reimplemented in SQL (recursive CTE) in the API.
