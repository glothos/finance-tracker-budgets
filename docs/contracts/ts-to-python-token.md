# Contract: TS → Python token

The Node app tells the Python API who the user is and which plan they are on.

- **Decided** (ADR 0002 §6, §7): a short-lived signed token, issued by Node,
  verified by Python; it carries the user id and the resolved plan; Python
  never reads the session cookie or the `subscriptions` table.
- **Proposed** (ADR 0002 lists these as open): everything below about format,
  claims, lifetime, key and transport.

## Owner

| Part | Owner |
|---|---|
| Issuing (who the user is, which plan) | TypeScript: `resolveSessionUser()` in `src/server/session.ts` and `getEffectivePlan()` in `src/server/billing.server.ts`. Exposed to the browser as a server function in a new `src/server/budgets.functions.ts`. |
| Verifying | Python: one FastAPI dependency used by every budgets endpoint. |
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
| `plan` | string | `free` or `pro`, from `getEffectivePlan()` | Exactly `free` or `pro`. Anything else is rejected, never treated as `pro`. |
| `sv` | integer | `users.session_version` at issue time | Integer. Compared with the current `users.session_version` if revocation checking is adopted (spec Q23). |
| `iat` | integer (seconds) | Now | Not in the future beyond 30 s of clock skew. |
| `exp` | integer (seconds) | `iat + 300` | Present and not passed (30 s skew allowed). `exp - iat` must not exceed 300; a longer-lived token is rejected. |

No other claims. No email, username or amounts in the token: it is readable
by the browser.

Transport: `Authorization: Bearer <token>`. Never in a cookie (that would make
the API a CSRF target) and never in a URL.

Lifetime: 5 minutes. This bounds two delays ADR 0002 accepts: how long a
revoked session keeps working for budgets (unless `sv` is checked), and how
long a plan change takes to reach the API. The client fetches a new token
when the current one is near expiry or after a `401`.

Issuing rules (Node):

- Only for a session that `resolveSessionUser()` accepts; otherwise `401`,
  the same as every other server function.
- The plan is resolved at issue time, not cached from an earlier token.
- For the GDPR export call (Node → `GET /export`), Node mints a token for the
  exporting user the same way and sends it server to server.

## When it is violated

| Violation | Result |
|---|---|
| Missing, malformed, wrong signature, wrong `alg`, expired, wrong `iss`/`aud`, missing claim | Python: `401`, `code: "unauthorized"`. Same body for every reason; the reason goes to the log with the request id, never the token itself. |
| Unknown `plan` (e.g. a tier added on the TS side only) | Python: `401`. Fails closed. Budgets stop working for that tier until Python knows it, which is loud and safe; the alternative (treating it as `pro`) silently removes the limit. |
| `sub` has no `users` row (account hard-deleted) | Python: `401`. |
| Node signs with a different secret than Python verifies with | Every budgets request is `401`. The Budgets page must show an error state, not a login redirect loop: the session itself is still valid. |
| `BUDGETS_TOKEN_SECRET` unset or shorter than 32 characters | Both processes refuse to start in production (same policy as `SESSION_SECRET` in `src/server/env.ts`). |
| Node puts a stale plan in the token | Not detectable by Python. The user keeps the old plan's limit for at most the token lifetime. Accepted (ADR 0002). |
| Token leaked | Usable for at most 5 minutes, only against the Budgets API, only for that user. |

## Tests

| Test | Side | State |
|---|---|---|
| `backend/tests/test_auth_token.py::test_request_without_valid_token_is_401` (spec R1) | Python | planned |
| `backend/tests/test_auth_token.py::test_unknown_plan_claim_is_401` (spec R2) | Python | planned |
| `backend/tests/test_auth_token.py::test_token_for_deleted_user_is_401` (spec R3) | Python | planned |
| `backend/tests/test_auth_token.py::test_alg_none_and_overlong_lifetime_are_rejected` | Python | planned |
| `tests/budgets-token.test.ts` — issued token has exactly the claims above, `exp - iat == 300`, plan follows `getEffectivePlan` for free / pro / `past_due` / canceled, no token without a valid session | TS (Vitest) | planned |
| **Cross-language fixture:** `docs/contracts/fixtures/budgets-token.json` holding a secret, a fixed clock, a claim set and the expected compact token. The TS test asserts Node produces it; the Python test asserts Python accepts it. This is the only test that fails when one side changes the format alone. | Both | planned |
| `tests/env.test.ts` — production refuses to boot without a strong `BUDGETS_TOKEN_SECRET` | TS (Vitest) | planned (file exists, case does not) |
| `tests/e2e/budgets.spec.ts` — signed-in user sees budgets; after "log out everywhere" the Budgets page stops working within the token lifetime | E2E | blocked (spec Q24: E2E cannot reach the Python API yet) |

## Open

- JWT/HS256 itself, the claim names and the 300 s lifetime are proposals.
- `backend/pyproject.toml` has no JWT library. Either add one (e.g. PyJWT) or
  verify HS256 by hand with the standard library; the Node side needs the
  same choice (`package.json` has none either).
- Whether Python checks `sv` on every request (spec Q23).
