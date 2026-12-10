# Budgets — remaining work (personal tracking, delete when done)

## Alert worker (spec "Alert worker")
- [x] Create `0002_*.sql` (`spent_minor` → `bigint`, G1) and `0003_*.sql` (watermark table, G13) — confirmed
- [x] Procrastinate schema as a separate CLI step after the Python runner; add it to `migrate-all.sh` (G14)
- [x] Worker: periodic task every 60 s, run lock, check function, claim → send → `sent_at`, retries with `SKIP LOCKED`
- [x] Resend sender + console mode; env names (Q29) — `email_sender.py`, `EmailSettings`
- [x] Tests R27–R32, R35–R40 (`backend/tests/test_alerts.py`)
- [ ] Match the over-budget email body (`build_message` in `worker.py`) to the style of the existing UI

## API
- [x] E5 export + Node `collectUserExport` integration, fail loudly if API down (`503`, no zip) — spec R41–R43
- [x] Deletion: no budgets/alerts/Procrastinate rows or PII left; "what survives" table + Resend as processor in spec — R20, R44
- [x] Worker refuses to start without explicit `ALERT_EMAIL_PROVIDER` — R45
- [x] Spec: table location (`public` schema), C39–C42 / R41–R45; contracts test tables brought up to date
- [ ] Set `BUDGETS_API_URL` in the production deploy (Node now refuses to boot without it)
- [ ] Set `ALERT_EMAIL_PROVIDER=resend` (+ key, `ALERT_EMAIL_FROM`, `APP_BASE_URL`) for the production worker; `console` in local `backend/.env`
- [x] Privacy page (`privacy_sub_email`): list Resend for over-budget alert emails too
- [ ] Run E2E `tests/e2e/compliance.spec.ts` (export has empty budgets via TEST_MODE stub)
- [ ] Node-side deletion test with the real `hardDeleteUser` (blocked: Q24)
- [x] TS contract tests: `db:push` `tablesFilter` guard + Drizzle→Python static check (`tests/drizzle-boundary.test.ts`), `tests/env-example.test.ts`
- [ ] Missing Python contract tests: `test_subscriptions_is_not_queried`, migration order `test_refuses_to_run_before_drizzle` (+ the other `test_migrate.py` cases), OpenAPI fixture
- [ ] E6 `/health`, E7 `/health/ready`
- [ ] R34 contract test (`information_schema`)
- [x] Spec: document `/budgets/me`, `405 method_not_allowed`, `CORS_ORIGINS`, POST error precedence
- [x] Fix stale docstrings (`budgets.py:1`, `test_budgets_read_delete.py:123`)

## UI (TS)
- [x] `BUDGETS_API_PUBLIC_URL` (env, CSP `connect-src`, handed to the client via `getBudgetsToken`)
- [x] Budgets page + nav entry, Paraglide messages
- [x] Client fetch wrapper (problem+json → `{ error, code, limit? }`), token refresh on 401
- [x] Add / change limit / remove, spent/left/over display, orphan display, "limit reached" message (no upsell)
- [x] E2E `tests/e2e/budgets.spec.ts` against an in-browser fake API — not run yet (run on request)

## Infra / blockers
- [ ] Production: set `BUDGETS_API_PUBLIC_URL` (Node refuses to boot without it) and `CORS_ORIGINS` = app origin (Python); expose the API on that origin
- [ ] Test DB + E2E access to Python API (Q24), worker under Playwright (Q30)
- [ ] Dockerfile/CI: one Python image → migration job, API service, separate worker service (Q25)
- [ ] E2E `tests/e2e/budgets.spec.ts` against the real API instead of the fake (Q24)
