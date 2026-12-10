# Contract: TS → Python token

The Node app tells the Python API who the user is and how many budgets that
user may have.

- **Decided** (ADR 0002 §6, §7): a short-lived signed token, issued by Node,
  verified by Python; it carries the user id, the session version and the
  user's budget limit; Python never reads the session cookie or the
  `subscriptions` table, and never sees plan names.
- **Decided** (ADR 0002 §6): the format, claims, lifetime, key and transport
  below. Python checks `sv` against `users.session_version` on every request.

## Owner

| Part | Owner |
|---|---|
| Issuing (who the user is, their budget limit) | TypeScript: `resolveSessionUser()` in `src/server/session.ts` and `getEntitlements()` in `src/server/billing.server.ts` (`Entitlements` gains `maxBudgets: number \| null`). Issued in `src/server/budgets-token.server.ts` and exposed to the browser as the `getBudgetsToken` server function in `src/server/budgets.functions.ts`. |
| Verifying | Python: one FastAPI dependency used by every budgets endpoint (`get_principal` in `backend/finance_backend/auth.py`). |
| Claim set and signing key | Shared. A change needs both sides changed in the same release. |

## Fields

Format: JWT (JWS compact serialization), algorithm `HS256`, signed with
`BUDGETS_TOKEN_SECRET` ([shared-config.md](shared-config.md)).

Header:

| Field | Value | Rule |
|---|---|---|
| `alg` | `HS256` | Python accepts exactly this value. `none` and every other algorithm are rejected. |
| `typ` | `JWT` | |

Claims:

| Claim | Type | Set by Node to | Python requires |
|---|---|---|---|
| `iss` | string | `finance-tracker-web` | Exact match. |
| `aud` | string | `budgets-api` | Exact match. |
| `sub` | string | `users.id` of the session user | Non-empty; a row with this id exists in `users`. |
| `maxBudgets` | integer or `null` | `getEntitlements().maxBudgets`: the number of budgets the user may have, `null` for unlimited | Present. An integer `>= 0`, or `null`. Missing, negative, fractional, boolean or string values are rejected; a missing claim is never treated as unlimited. |
| `sv` | integer | `users.session_version` at issue time | Integer, equal to the current `users.session_version` of `sub`. Checked on every request. |
| `iat` | integer (seconds) | Now | Not in the future beyond 30 s of clock skew. |
| `exp` | integer (seconds) | `iat + 300` | Present and not passed (30 s skew allowed). `exp - iat` must not exceed 300; a longer-lived token is rejected. |

No other claims. No plan name, email, username or amounts in the token: it
is readable by the browser, and the Budgets API must not know which plans
exist or what they contain. Python only enforces the number it is given.

Naming: a claim carrying a value that TypeScript computes uses the TypeScript
name (`maxBudgets` is `Entitlements.maxBudgets`), because TypeScript owns the
computation. Python reads the claim under that exact name and may map it to a
snake_case attribute internally. `sv` is a copy of a database column, not a
computed value, and keeps its short name.

Transport: `Authorization: Bearer <token>`. Never in a cookie (that would make
the API a CSRF target) and never in a URL.

Lifetime: 5 minutes. This bounds how long an entitlement change (upgrade,
downgrade, cancellation) takes to reach the API. It no longer bounds
revocation: because `sv` is checked on every request, "log out everywhere"
and password changes stop budgets requests immediately. The client fetches a
new token when the current one is near expiry or after a `401`.

Issuing rules (Node):

- Only for a session that `resolveSessionUser()` accepts; otherwise `401`,
  the same as every other server function.
- `maxBudgets` is resolved through `getEntitlements()` at issue time, not
  cached from an earlier token. No plan-to-limit mapping exists anywhere
  except `entitlementsForPlan()`.
- `sv` is read from the `users` row at issue time (the value
  `resolveSessionUser()` just validated).
- For the GDPR export call (Node → `GET /export`), Node mints a token for the
  exporting user the same way and sends it server to server.

## When it is violated

| Violation | Result |
|---|---|
| Missing, malformed, wrong signature, wrong `alg`, expired, wrong `iss`/`aud`, missing claim | Python: `401`, `code: "unauthorized"`. Same body for every reason; the reason goes to the log, never the token itself. |
| `maxBudgets` missing or not an integer `>= 0` or `null` | Python: `401`. Fails closed; never treated as unlimited. |
| `sv` differs from `users.session_version` (session revoked by "log out everywhere", password change, etc.) | Python: `401`. The browser's next token request also fails at `resolveSessionUser()`, so the user is sent to log in. |
| `sub` has no `users` row (account hard-deleted) | Python: `401`. |
| Node signs with a different secret than Python verifies with | Every budgets request is `401`. The Budgets page must show an error state, not a login redirect loop: the session itself is still valid. |
| `BUDGETS_TOKEN_SECRET` unset or shorter than 32 characters | Node refuses to boot in production and uses a development fallback elsewhere (same policy as `SESSION_SECRET` in `src/server/env.ts`). Python has no fallback and refuses to start in every environment. |
| Node puts a stale `maxBudgets` in the token | Not detectable by Python. The user keeps the old limit for at most the token lifetime. Accepted (ADR 0002). |
| A plan tier is added on the TS side | No Python change. The tier's `maxBudgets` in `entitlementsForPlan()` reaches Python as a number. |
| Token leaked | Usable for at most 5 minutes, only against the Budgets API, only for that user, and only until the user's session is revoked. |

## Tests

| Test | Side | State |
|---|---|---|
| `backend/tests/test_auth_token.py::test_request_without_valid_token_is_401` (spec R1) | Python | exists |
| `backend/tests/test_auth_token.py::test_invalid_max_budgets_claim_is_401` — missing, `-1`, `1.5`, `true`, `"3"` are rejected; `0`, `3` and `null` are accepted | Python | exists |
| `backend/tests/test_auth_token.py::test_token_for_deleted_user_is_401` (spec R3) | Python | exists |
| `backend/tests/test_auth_token.py::test_stale_session_version_is_401` — a valid token is rejected once `users.session_version` is incremented | Python | exists |
| `backend/tests/test_auth_token.py::test_alg_none_and_overlong_lifetime_are_rejected` | Python | exists |
| `tests/budgets-token.test.ts` — issued token has exactly the claims above, `exp - iat == 300`, `sv` equals `users.session_version`, `maxBudgets` equals `getEntitlements().maxBudgets` for free / pro / `past_due` / canceled, no token without a valid session | TS (Vitest) | exists |
| **Cross-language fixture:** `docs/contracts/fixtures/budgets-token.json` holding a secret, a fixed clock, a claim set and the expected compact token. The TS test asserts Node produces it; the Python test asserts Python accepts it. This is the only test that fails when one side changes the format alone. | Both | exists (`tests/budgets-token.test.ts`, `backend/tests/test_auth_token.py`) |
| `tests/env.test.ts` — production refuses to boot without a strong `BUDGETS_TOKEN_SECRET` | TS (Vitest) | exists |
| `tests/budgets-export.test.ts` — the E5 call carries a token for the exporting user (`sub`, `sv`, `iss`, `aud`), verified independently by the mock API; a token signed with another key is rejected (`401`) and fails the export; the token never appears in the error | TS (Vitest) | done |
| `tests/e2e/budgets.spec.ts` — signed-in user sees budgets; after "log out everywhere" the Budgets page stops working immediately | E2E | blocked (spec Q24: E2E cannot reach the Python API yet) |

## Open

- ~~JWT library or hand-written HS256.~~ **Decided:** no JWT library on
  either side. Node signs with `node:crypto`; Python verifies with the
  standard library (`hmac`, `hashlib`), because the contract is stricter
  than common libraries' defaults.
