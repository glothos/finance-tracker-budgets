-- 0003: watermark for the over-budget alert worker (spec G13).
--
-- Exactly one row (the CHECK on the boolean primary key allows only `true`).
-- `last_run_at` is the start of the last successful run; the next run only
-- looks at budgets and transactions changed since then, except the first run
-- of a month, which checks every budget (R36, R37). No row means the worker
-- has never run, which is treated like the first run of the month.
--
-- Python-owned, no foreign keys, no Drizzle-owned objects. Only ordering
-- requirement: after 0001.

CREATE TABLE budget_alert_runs (
    id          boolean PRIMARY KEY DEFAULT true CHECK (id),
    last_run_at timestamptz NOT NULL
);
