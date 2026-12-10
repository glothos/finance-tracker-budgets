# Contract: Browser → Python API

The browser calls the Budgets API directly, next to the existing server
functions (ADR 0001, decision 1: no proxying through server functions).

- **Decided:** direct calls; request/response schemas are Pydantic models and
  the generated OpenAPI document is the contract (ADR 0002 §4).
- **Proposed:** paths, origin, headers and the error body. The endpoint and
  error definitions live in the [spec](../budgets-api-spec.md#endpoints) and
  are not repeated here.

## Owner

| Part | Owner |
|---|---|
| Endpoints, request/response/error schemas, OpenAPI document | Python (`backend/`). |
| The client: token fetch, HTTP calls, mapping errors to UI messages | TypeScript (`src/routes/_authed/budgets.tsx` and a small client module). |
| Response security headers and CSP of the page | TypeScript (`src/lib/http-security.ts`, `src/start.ts`). |
| Routing `/budgets-api/*` to the Python process | Deployment (reverse proxy); dev: Vite proxy. Not defined yet. |

## Fields

Origin and path (**proposed**): same origin as the app, prefix
`/budgets-api/v1`. The reason is in "When it is violated" below: the current
CSP blocks any other origin.

Request:

| Item | Value |
|---|---|
| `Authorization` | `Bearer <token>` from [ts-to-python-token.md](ts-to-python-token.md). Required on every endpoint except health. |
| `Content-Type` | `application/json` on `POST` and `PATCH`. |
| Cookies | Not used. The API ignores them. The session cookie is `httpOnly` and is never read by Python. |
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
| `Cache-Control` | `no-store` on every authenticated response (financial data). |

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
| API served from a different origin than the page | **Blocked today.** The CSP sent on every page is `connect-src 'self' ws: wss:` (`src/lib/http-security.ts`), so the browser refuses the request before it is sent. Fixing it that way needs three changes together: the API origin added to `connect-src`, the app origin in the Python API's `CORS_ORIGINS` (CORS itself is implemented, see the spec's Endpoints notes), and the API origin made known to the client at build or run time. Same-origin routing needs none of these. |
| Client sends a field the API does not know, or a float/string amount | `422 validation_error` with `errors[]`. |
| API adds a response field | Compatible. The client ignores unknown fields. |
| API removes or renames a response field, or changes a type | Breaking. The client renders `undefined`/`NaN`. Caught by the OpenAPI snapshot test below. |
| API returns an error without `error` / `code` (e.g. FastAPI's default `{"detail": ...}`) | The client's `"error" in result` check fails and the error is treated as a success payload. Caught by spec R33. |
| API returns a `code` the client has no message for | The client shows the English `error` text. Works, but untranslated. Caught by the code-list test below. |
| Token missing or expired | `401 unauthorized`; client refreshes once (above). |
| Python API down or not routed | Network error / `502` from the proxy. The Budgets page shows an error state; the rest of the app is unaffected because nothing else calls this API (except the data export, see [python-to-ts-owned-tables.md](python-to-ts-owned-tables.md)). |
| Request comes from another site | Nothing to exploit: no ambient credentials are used. Node's CSRF middleware (`src/start.ts`) does not cover this API and does not need to, as long as the token is never accepted from a cookie. |

## Tests

| Test | Side | State |
|---|---|---|
| `backend/tests/test_budgets_create.py`, `test_budgets_read_delete.py`, `test_budgets_update.py`, `test_budgets_spent.py`, `test_budgets_month.py`, `test_budgets_plan_limit.py` — spec R4–R26 (requests, responses, statuses) | Python | exists |
| `backend/tests/test_budgets_http.py::test_every_error_response_is_problem_json_with_error_and_code` (spec R33), E5 included | Python | exists |
| `backend/tests/test_openapi_contract.py` — the generated OpenAPI document equals the committed `docs/contracts/fixtures/budgets-openapi.json`. Any schema change shows up as a diff in review. | Python | planned |
| `tests/budgets-client.test.ts` — the fetch wrapper maps each problem `code` to `{ error, code, limit? }`, and every `code` in the committed OpenAPI document has a Paraglide message | TS (Vitest) | planned |
| `tests/http-security.test.ts` — "securityHeaders sets the standard set…" pins the current `connect-src`. It must be updated on purpose if a separate origin is chosen. | TS (Vitest) | exists |
| `tests/e2e/budgets.spec.ts` — create, change limit, remove, over-budget display, free-plan limit message (no upsell, spec Q28), orphan display, error and empty states | E2E | blocked (spec Q24) |

## Open

- Same origin vs separate origin (spec Q15). Everything above assumes same
  origin.
- Who runs the reverse proxy in dev and in production. The `Dockerfile`
  builds and runs only the Node app.
- ADR 0001 rejected proxying through *server functions*. A plain reverse
  proxy in front of both processes is a different thing, but it should be
  confirmed that it is acceptable.
