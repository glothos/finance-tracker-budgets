-- 0001: initial Budgets schema. Owned by the Python Budgets API (ADR 0002).
--
-- Runs AFTER the Drizzle migrations: it references users(id) and
-- categories(id), both text primary keys owned by Drizzle. Drizzle must never
-- reference anything created here.
--
-- Account deletion (hardDeleteUser in src/server/compliance.server.ts) relies
-- on the ON DELETE clauses below: deleting a user removes their budgets and
-- alerts. Do not remove them without changing that function.

CREATE TABLE budgets (
    id          text PRIMARY KEY,
    user_id     text NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    -- NULL means the category was deleted. The budget survives as an orphan
    -- (it still counts toward the free-plan limit) until the user reassigns
    -- or removes it.
    category_id text REFERENCES categories (id) ON DELETE SET NULL,
    -- Monthly limit in minor units (grosze/cents), like transactions.amount_minor.
    limit_minor integer NOT NULL CHECK (limit_minor > 0),
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    -- One budget per category per user. NULLs are distinct, so several
    -- orphaned budgets can coexist.
    CONSTRAINT budgets_user_category_key UNIQUE (user_id, category_id)
);

-- Lets the SET NULL on category deletion find its rows without a table scan.
CREATE INDEX budgets_category_idx ON budgets (category_id);

-- One row per (budget, month) once the over-budget email has been claimed.
-- The primary key is what enforces "max one email per budget per month".
CREATE TABLE budget_alerts (
    budget_id   text NOT NULL REFERENCES budgets (id) ON DELETE CASCADE,
    -- First day of the month the alert belongs to.
    period      date NOT NULL CHECK (date_trunc('month', period) = period),
    -- Snapshot of the amounts when the alert fired, in minor units.
    spent_minor integer NOT NULL,
    limit_minor integer NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    -- NULL until the email is actually sent, so a failed send can be retried.
    sent_at     timestamptz,
    PRIMARY KEY (budget_id, period)
);
