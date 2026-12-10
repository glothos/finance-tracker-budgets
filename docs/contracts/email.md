# Contract: email

"User gets an email when they go over a budget. Max one email per budget per
month." (TASK.md)

- **Decided:** the once-per-month guarantee is the `budget_alerts` primary
  key; `sent_at` records an actual send (migration, spec).
- **Decided:** the Python alert worker (Procrastinate, every 60 s) runs the
  check and sends the email itself through **Resend**, the provider Node
  already uses — option A below (spec Q5, Q21; spec "Alert worker").

## Owner

| Part | Owner |
|---|---|
| Deciding that an alert is due; claiming it; recording `sent_at` | Python (`budget_alerts` is Python-owned). |
| The existing email provider: `sendEmail`, provider selection, Resend credentials, the `TEST_MODE` capture buffer and `/test-emails` | TypeScript (`src/server/email.ts`, `src/server/env.ts`, `src/routes/test-emails.ts`). |
| Recipient address and its verification state | TypeScript (`users.email`, `users.email_verified_at`). Python reads them ([python-to-ts-owned-tables.md](python-to-ts-owned-tables.md)). |
| Actually sending the over-budget email | Python alert worker, via Resend (`backend/finance_backend/email_sender.py`). From address from `ALERT_EMAIL_FROM` (spec Q29, decided). |

## Fields

### The existing provider (what any sender must match)

`EmailMessage` in `src/server/email.ts`:

| Field | Type | Rule |
|---|---|---|
| `to` | string | One address. |
| `subject` | string | Plain text. |
| `text` | string | Plain text body. There is no HTML variant. |

Provider modes, chosen at startup by `EMAIL_PROVIDER` / `TEST_MODE`:

| Mode | When | Behavior |
|---|---|---|
| `test` | `TEST_MODE=1` | Appended to an in-memory array **inside the Node process**; read back by `GET /test-emails?to=`. |
| `console` | development default | Printed to the Node process's stdout. |
| `resend` | `EMAIL_PROVIDER=resend` | `POST https://api.resend.com/emails` with `from` (`EMAIL_FROM`), `to`, `subject`, `text`; throws on a non-2xx response. |

### The alert

Claim record, `budget_alerts`:

| Column | Type | Rule |
|---|---|---|
| `budget_id` | `text`, FK → `budgets(id)` `ON DELETE CASCADE` | With `period`, the primary key: this is the idempotency key of the email. |
| `period` | `date` | First day of the month the alert belongs to (database check). |
| `spent_minor` | `bigint` (since `0002`, spec G1) | Spent at the moment the alert was claimed. |
| `limit_minor` | `integer` | Limit at that moment. |
| `created_at` | `timestamptz` | When the alert was claimed. |
| `sent_at` | `timestamptz`, nullable | Null until the provider accepted the message. |

Inputs needed to build the message:

| Input | Source | Rule |
|---|---|---|
| Recipient | `users.email` | Must be non-null and `users.email_verified_at` non-null; otherwise no alert is claimed (spec R32). Stored lowercased. |
| Category name | `categories.name` | Read at send time. Never null here: orphans do not alert. |
| Spent, limit | The claim row's snapshot | So a retry sends the same numbers that triggered the alert. |
| Month | `period` | |
| Link | `APP_BASE_URL` + the Budgets page path | Same base URL Node uses for its email links. |
| Language | — | No stored locale exists (spec G6). English. |

Message (implemented in `build_message`, `backend/finance_backend/worker.py`):

| Field | Content |
|---|---|
| `to` | The user's verified email. |
| `subject` | Names the category and says the monthly budget was exceeded. No amounts in the subject. |
| `text` | Category name, month, limit and spent formatted like the app does (`formatMinor`), and the link to the Budgets page. No transaction descriptions. |

Sequence (the same for either sender):

1. Compute `spent_minor` for the budget for the current period.
2. If `spent_minor > limit_minor`, the budget is not an orphan, and the user
   has a verified email: `INSERT INTO budget_alerts … ON CONFLICT DO NOTHING`.
3. Only if that insert created the row: send.
4. On provider success: set `sent_at`.
5. On failure: leave `sent_at` NULL, log the budget id and period (no
   amounts, no address), and do not fail the worker run.
6. A retry picks rows with `sent_at IS NULL` for the **current** period and
   repeats 3–5 under a lock on the row (spec G3).

### The sender choice

**Decided: A, with Resend** (the table is kept for the reasoning).

| | A. Python sends directly | B. Python asks Node to send |
|---|---|---|
| How | Python calls Resend itself, with its own copy of `EMAIL_PROVIDER`, `RESEND_API_KEY`, `EMAIL_FROM`. | Python calls an internal Node endpoint with a message; Node calls `sendEmail`. |
| Extra contract | The three email variables become shared config; the provider modes are reimplemented in Python. | A new internal endpoint with its own authentication (a Python → Node credential; the user token goes the other way and cannot be reused as is). |
| E2E | **`/test-emails` cannot see the email**: the capture buffer is in the Node process. A second capture mechanism in Python and a second test endpoint are needed. | Works with the existing `/test-emails`. |
| Failure coupling | Independent of Node. | Node down means no alert email until a retry. |
| Fits the ADRs | Yes. | ADR 0001 avoids Node ↔ Python calls on the request path; this is one, but off the user's request path. |

Fields of the internal request if B is chosen (**proposed**): `to`, `subject`,
`text` — exactly `EmailMessage`, so Node adds no budget logic and Python keeps
ownership of the content. Authentication: a separate shared secret, sent as a
bearer token; the endpoint is not reachable from the browser.

## When it is violated

| Violation | Result |
|---|---|
| The check runs twice for the same budget and month | The second insert conflicts and sends nothing. One email. |
| Two checks run concurrently | One insert wins; the other sees no inserted row and sends nothing. One email. |
| The provider fails | Row exists with `sent_at` NULL. The worker run still completes. The next run retries it. |
| Python crashes after the provider accepted the message but before `sent_at` is written | The worker sends the claim key (`budget-alert/<budget_id>/<period>`) as Resend's `Idempotency-Key`, so a retry within Resend's key window is dropped by Resend: one email. A retry after the window sends a second email (spec Q27, decided, accepted for v1). |
| Two retries run at once | The retry holds `FOR UPDATE SKIP LOCKED` on the row across the send (spec G3, option a), so the second one skips it. One email. |
| The email is sent before the claim row is inserted | Duplicates on every check. The order in the sequence is the contract. |
| A retry sends an alert for a past month | The user gets a stale "over budget" email weeks later. Retries are limited to the current period. |
| The budget is removed between claim and send | The claim row is gone (cascade). The sender must re-read the row and skip if it is missing. |
| The user has no verified email | No row, no email. If they verify later in the same month, the alert is sent then. |
| The user is hard-deleted | Rows cascade away. Nothing to send. |
| The email is sent in the wrong provider mode (e.g. Python uses Resend while Node is in `TEST_MODE`) | Real emails from a test run. Python's mode (`ALERT_EMAIL_PROVIDER`, required, no default) must never be `resend` in development or tests; this is the main risk of A. |
| Amounts or the address are written to logs | Violates the logging rule shared with `compliance.server.ts`: ids and counts only. |
| The sender uses a different `EMAIL_FROM` than Node | Deliverability and trust problems; mail from two identities for one product. |

## Tests

| Test | Side | State |
|---|---|---|
| `backend/tests/test_alerts.py::test_alert_is_claimed_once_per_budget_per_month` (spec R27) | Python | done |
| `backend/tests/test_alerts.py::test_alert_period_is_first_of_month` (spec R28) | Python | done |
| `backend/tests/test_alerts.py::test_alert_snapshots_spent_and_limit` (spec R29) | Python | done |
| `backend/tests/test_alerts.py::test_failed_send_leaves_sent_at_null_and_retry_sends_once` (spec R30) | Python | done |
| `backend/tests/test_alerts.py::test_orphan_budget_never_alerts` (spec R31) | Python | done |
| `backend/tests/test_alerts.py::test_no_alert_without_verified_email` (spec R32) | Python | done |
| `backend/tests/test_alerts.py::test_message_goes_to_the_verified_address_without_amounts_in_the_subject` and `backend/tests/test_email_sender.py::test_message_is_exactly_to_subject_text` — the message handed to the sender is exactly `{to, subject, text}` | Python | done |
| `backend/tests/test_alerts.py::test_logs_carry_no_amounts_or_addresses` | Python | done |
| These Python tests use a fake sender injected into the check. They prove the claim logic, not delivery. | | |
| `tests/e2e/budgets.spec.ts` — spending over a budget produces exactly one email, and a second transaction in the same month produces no second one | E2E | blocked: `/test-emails` cannot see Python-sent mail; needs a Python capture mode, the worker running under Playwright (spec Q30) (E2E already reaches the Python API, spec Q24) |
| `backend/tests/test_email_sender.py` (spec R39) — Resend request uses `ALERT_EMAIL_FROM` and the claim key as `Idempotency-Key`; console/test mode makes no HTTP call; `ALERT_EMAIL_PROVIDER` has no default | Python | done |
| `backend/tests/test_worker_startup.py` (spec R45) — the worker refuses to start without an explicit mode | Python | done |
| `backend/tests/test_user_deletion.py::test_after_worker_run_and_delete_no_user_id_or_email_survives` (spec R44) — a real worker run (Procrastinate job) logs no user id or address, and the job holds only the timestamp | Python | done |

## Open

- Watermark blind spots (spec Q26).
- Whether the email may contain amounts (spec Q14).
