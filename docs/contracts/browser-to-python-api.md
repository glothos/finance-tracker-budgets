# Contract: Browser → Python API

The browser calls the Budgets API directly, next to the existing server
functions (ADR 0001, decision 1: no proxying through server functions).

- **Decided:** direct calls; request/response schemas are Pydantic models and
  the generated OpenAPI document is the contract (ADR 0002 §4).
- **Decided:** the API has its own origin, separate from the app's (spec
  Q15). The browser reaches it cross-origin, with CORS; there is no reverse
  proxy in front of both processes.
- **Implemented:** paths, headers and the error body. The endpoint and
  error definitions live in the [spec](../budgets-api-spec.md#endpoints) and
  are not repeated here.

## Owner

| Part | Owner |
|---|---|
| Endpoints, request/response/error schemas, OpenAPI document | Python (`backend/`). |
| The client: token fetch, HTTP calls, mapping errors to UI messages | TypeScript (`src/routes/_authed/budgets.tsx`, `src/lib/budgets-client.ts`, `src/lib/budgets-errors.ts`). |
| Response security headers and CSP of the page, including the API origin in `connect-src` | TypeScript (`src/lib/http-security.ts`, `src/start.ts`), from `BUDGETS_API_PUBLIC_URL`. |
| The API's public origin and telling the client about it | Configuration: `BUDGETS_API_PUBLIC_URL`, read by Node ([shared-config.md](shared-config.md)). |
| CORS: which page origins may call the API | Python (`CORS_ORIGINS`, `backend/finance_backend/settings.py`). Must list the app's origin ([shared-config.md](shared-config.md)). |
| Exposing the Python process on its public origin | Deployment. Not defined yet (spec Q25). |

## Fields

Origin (**decided**, spec Q15): the API's own origin, `BUDGETS_API_PUBLIC_URL`
(`scheme://host[:port]`, no path), separate from the app's origin. Path
(**implemented**): prefix `/budgets-api/v1`, so a URL is
`BUDGETS_API_PUBLIC_URL + "/budgets-api/v1/budgets"`. Because the call is
cross-origin, three things must agree (see "When it is violated" below):

| Item | Value |
|---|---|
| Page CSP | `connect-src` includes the `BUDGETS_API_PUBLIC_URL` origin, next to `'self' ws: wss:`. |
| API CORS | `CORS_ORIGINS` includes the app's origin (`APP_BASE_URL`). Credentials are never allowed (spec, Endpoints notes). |
| Client base URL | The client gets `BUDGETS_API_PUBLIC_URL` from Node at run time, as `apiUrl` in the `getBudgetsToken` server function's result (`src/server/budgets.functions.ts`), next to the token. Not hardcoded, not a build-time constant. |

Request:

| Item | Value |
|---|---|
| `Authorization` | `Bearer <token>` from [ts-to-python-token.md](ts-to-python-token.md). Required on every endpoint except health. |
| `Content-Type` | `application/json` on `POST` and `PATCH`. |
| Cookies | Not used. The client sends no credentials (`credentials: "omit"`) and the API ignores cookies. The session cookie is `httpOnly`, scoped to the app's origin, and is never read by Python. |
| `Origin` | Set by the browser (cross-origin request). Must be in `CORS_ORIGINS`, or the browser does not let the client read the response. Every authenticated request is preceded by an `OPTIONS` preflight, because `Authorization` (and `Content-Type: application/json`) are not CORS-safelisted; the preflight is cached 600 s. |
| Body fields | `category_id` (string), `limit_minor` (JSON integer, `1..=2147483647`). Unknown fields are rejected. |
| Query | `month=YYYY-MM` on `GET /budgets` and `GET /budgets/{id}`, optional. The client always sends `currentLocalMonth()` from `src/lib/budget-month.ts` (spec Q1). |

Response:

| Item | Value |
|---|---|
| Success `Content-Type` | `application/json` |
| Error `Content-Type` | `application/problem+json` |
| Budget | `id`, `category_id` (string or null), `limit_minor`, `spent_minor`, `remaining_minor`, `over_budget` |
| List wrapper | `period` (`YYYY-MM-01`), `max_budgets` (integer or null), `budgets` |
| Error | `type`, `title`, `status`, `detail`, `instance`, `error`, `code`, and `limit` / `errors` where applicable |
| `Cache-Control` | Not set by the API today. The client asks for `cache: "no-store"` on every request (`src/lib/budgets-client.ts`). A `no-store` response header for financial data is still to be added. |

Client rules (TypeScript side of the contract):

- Calls go through TanStack Query, like every other data source in route
  components (CLAUDE.md). The token comes from a server function in
  `src/server/budgets.functions.ts`; the route imports nothing server-only.
- The fetch wrapper turns a non-2xx problem document into
  `{ error, code, limit? }` and returns it, so route code branches the same
  way it does for `createAccount`. It throws only on network failure or a
  body that is not a problem document.
- User-facing text is chosen by `code` through Paraglide messages. `error` /
  `detail` are English and are a fallback only.
- On `401`: fetch a new token once and retry once. If it is still `401`,
  show an error state. Do not redirect to login unless the server function
  that issues the token itself returned `401`.
- Amounts are sent and received as integers in minor units; formatting and
  parsing use the existing helpers in `src/lib/money`.
- A `null` `category_id` is a normal value ("category deleted"), not an
  error.
- Category names and colors are not in the response. The client joins on
  `category_id` with the categories it already loads from `getCategories`.

## When it is violated

| Violation | Result |
|---|---|
| API origin missing from the page's `connect-src` | The browser refuses the request before it is sent (CSP violation in the console); the client sees a network error. Without `BUDGETS_API_PUBLIC_URL` the CSP stays `connect-src 'self' ws: wss:` (`src/lib/http-security.ts`). |
| App origin missing from `CORS_ORIGINS` (or wrong scheme/port) | The preflight gets no CORS headers, so the browser never sends the actual request; the client sees a network error and nothing is written. The default `http://localhost:3000` only fits development. |
| `BUDGETS_API_PUBLIC_URL` unset, or different from where the API is exposed | The client calls the wrong host: network errors, or CSP and actual host disagree. |
| `BUDGETS_API_PUBLIC_URL` set to the server-to-server `BUDGETS_API_URL` value (e.g. an internal `http://budgets:8000`) | The browser cannot resolve or reach the host. The two variables are separate on purpose ([shared-config.md](shared-config.md)). |
| Client sends a field the API does not know, or a float/string amount | `422 validation_error` with `errors[]`. |
| API adds a response field | Compatible. The client ignores unknown fields. |
| API removes or renames a response field, or changes a type | Breaking. The client renders `undefined`/`NaN`. Caught by the OpenAPI snapshot test below. |
| API returns an error without `error` / `code` (e.g. FastAPI's default `{"detail": ...}`) | The client's `"error" in result` check fails and the error is treated as a success payload. Caught by spec R33. |
| API returns a `code` the client has no message for | The client shows the English `error` text. Works, but untranslated. Caught by the code-list test below. |
| Token missing or expired | `401 unauthorized`; client refreshes once (above). |
| Python API down or not reachable | Network error. The Budgets page shows an error state; the rest of the app is unaffected because nothing else calls this API (except the data export, see [python-to-ts-owned-tables.md](python-to-ts-owned-tables.md)). |
| Request comes from another site | Nothing to exploit: no ambient credentials are used. Node's CSRF middleware (`src/start.ts`) does not cover this API and does not need to, as long as the token is never accepted from a cookie. |

## Tests

| Test | Side | State |
|---|---|---|
| `backend/tests/test_budgets_create.py`, `test_budgets_read_delete.py`, `test_budgets_update.py`, `test_budgets_spent.py`, `test_budgets_month.py`, `test_budgets_plan_limit.py` — spec R4–R26 (requests, responses, statuses) | Python | exists |
| `backend/tests/test_budgets_http.py::test_every_error_response_is_problem_json_with_error_and_code` (spec R33), E5 included | Python | exists |
| `backend/tests/test_openapi_contract.py` — the generated OpenAPI document equals the committed `docs/contracts/fixtures/budgets-openapi.json`. Any schema change shows up as a diff in review. | Python | planned |
| `tests/budgets-client.test.ts` — URL, bearer header, `credentials: "omit"`, JSON bodies, problem document → `{ error, code, status, limit?, errors? }`, token reuse and refresh, one 401 retry, throws on network failure / non-problem body / unset origin; every code in `BUDGETS_ERROR_CODES` (`src/lib/budgets-errors.ts`, copied from the spec's error table) has its own Paraglide message | TS (Vitest) | exists. Checking the codes against the committed OpenAPI document instead of the spec waits for that fixture. |
| `tests/http-security.test.ts` — "connect-src is self + HMR sockets, plus the Budgets API origin when set": `'self' ws: wss:` without it, the origin appended when set, no other directive widened | TS (Vitest) | exists |
| `backend/tests/test_budgets_http.py::test_cors_*` — preflight allows the configured origin, responses carry it without credentials, error responses carry it too, other origins get no CORS headers; `backend/tests/test_settings.py::test_cors_origins_*` / `test_invalid_cors_origin_is_rejected` — parsing and startup validation of `CORS_ORIGINS` | Python | exists |
| `tests/e2e/budgets.spec.ts` — nav, month and bearer token on the wire, CSP `connect-src` on the page, create (minor units on the wire), cancel, change limit (only the changed field sent), unchanged save, reassign, remove, spending from transactions (subcategories counted; other categories, last month and income not), over-budget and exactly-at-limit display, orphan after deleting its category (display, reassign, remove), free-plan limit message (no upsell, spec Q28), Pro without limit, form validation, `budget_exists` / `category_not_found` / `budget_not_found` from a second tab, isolation between users, API unreachable + retry, 401 retry, generic 500 | E2E | exists, against the real API and Postgres test database. Network failures, 401 and 500 are injected with `page.route()`; every other request reaches the API. |

## Open

- ~~Same origin vs separate origin (spec Q15).~~ **Decided:** separate
  origin, CORS, no reverse proxy. The proxy questions that came with
  same-origin routing no longer apply.
- ~~How Node hands `BUDGETS_API_PUBLIC_URL` to the client.~~ **Done:** at run
  time, in the `getBudgetsToken` result (`apiUrl`).
- How the API is exposed on its public origin in production (spec Q25).
