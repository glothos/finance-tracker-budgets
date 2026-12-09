-- 0002: budget_alerts.spent_minor integer -> bigint (spec G1).
--
-- The value written here is SUM(transactions.amount_minor) over a budgeted
-- category tree, which Postgres types as bigint. As integer, a user with more
-- than 21,474,836.47 of spending in one month made the alert insert fail
-- ("integer out of range"). Must be applied before the alert worker runs.
--
-- Python-owned column; no Drizzle-owned objects involved. Only depends on
-- 0001 (which created the table). limit_minor stays integer: it is copied
-- from budgets.limit_minor, which is integer.

ALTER TABLE budget_alerts ALTER COLUMN spent_minor TYPE bigint;
