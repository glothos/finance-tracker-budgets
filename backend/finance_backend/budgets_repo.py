"""Raw SQL for budgets. Every statement filters by the caller's user id
(spec C4); values are always bound parameters.

Functions take an open connection, so the caller decides the transaction.
Shared (Drizzle-owned) tables are read by named columns only.
"""

from __future__ import annotations

from psycopg import AsyncConnection
from psycopg.rows import DictRow

from finance_backend.models import BudgetRow, ExportAlert, ExportBudget
from finance_backend.periods import Month

Conn = AsyncConnection[DictRow]

# First key of the two-key advisory lock that serializes budget creation per
# user (spec C14). Distinct from the migration runner's single-key lock.
CREATE_LOCK_NAMESPACE = 7_204_002

# Budgets of one user with this month's spending.
#
# `tree` maps each budget to its category and all descendants. `parent_id`
# has no foreign key (G11), so every level is restricted to the user's own
# categories, and UNION (not UNION ALL) drops repeated (budget, category)
# pairs, which ends the recursion on cyclic data and counts each category
# once. Orphans (category_id NULL) have no tree and spend 0.
_SELECT_WITH_SPENT = """
WITH RECURSIVE tree (budget_id, category_id) AS (
        SELECT b.id, c.id
        FROM budgets b
        JOIN categories c ON c.id = b.category_id AND c.user_id = b.user_id
        WHERE b.user_id = %(user_id)s {budget_filter}
    UNION
        SELECT t.budget_id, c.id
        FROM tree t
        JOIN categories c ON c.parent_id = t.category_id AND c.user_id = %(user_id)s
),
spent AS (
    SELECT t.budget_id, SUM(-tx.amount_minor) AS spent_minor
    FROM tree t
    JOIN transactions tx ON tx.category_id = t.category_id
    WHERE tx.user_id = %(user_id)s
      AND tx.amount_minor < 0
      AND tx.date >= %(month_start)s
      AND tx.date < %(month_end)s
    GROUP BY t.budget_id
)
SELECT b.id, b.category_id, b.limit_minor, b.created_at, b.updated_at,
       COALESCE(s.spent_minor, 0)::bigint AS spent_minor
FROM budgets b
LEFT JOIN spent s ON s.budget_id = b.id
WHERE b.user_id = %(user_id)s {budget_filter}
ORDER BY b.created_at, b.id
"""

_LIST = _SELECT_WITH_SPENT.format(budget_filter="")
_ONE = _SELECT_WITH_SPENT.format(budget_filter="AND b.id = %(budget_id)s")


async def list_budgets(conn: Conn, user_id: str, month: Month) -> list[BudgetRow]:
    cur = await conn.execute(
        _LIST, {"user_id": user_id, "month_start": month.start, "month_end": month.end}
    )
    return [BudgetRow.model_validate(row) for row in await cur.fetchall()]


async def get_budget(
    conn: Conn, user_id: str, budget_id: str, month: Month
) -> BudgetRow | None:
    cur = await conn.execute(
        _ONE,
        {
            "user_id": user_id,
            "budget_id": budget_id,
            "month_start": month.start,
            "month_end": month.end,
        },
    )
    row = await cur.fetchone()
    return None if row is None else BudgetRow.model_validate(row)


async def category_belongs_to(conn: Conn, user_id: str, category_id: str) -> bool:
    cur = await conn.execute(
        "SELECT 1 FROM categories WHERE id = %s AND user_id = %s", (category_id, user_id)
    )
    return await cur.fetchone() is not None


async def lock_budget_creation(conn: Conn, user_id: str) -> None:
    """Held until the transaction ends: one create at a time per user."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (CREATE_LOCK_NAMESPACE, user_id)
    )


async def count_budgets(conn: Conn, user_id: str) -> int:
    """All of the user's budgets, orphans included (spec C14)."""
    cur = await conn.execute("SELECT count(*) AS n FROM budgets WHERE user_id = %s", (user_id,))
    row = await cur.fetchone()
    assert row is not None
    return row["n"]


async def insert_budget(
    conn: Conn, budget_id: str, user_id: str, category_id: str, limit_minor: int
) -> None:
    await conn.execute(
        "INSERT INTO budgets (id, user_id, category_id, limit_minor) VALUES (%s, %s, %s, %s)",
        (budget_id, user_id, category_id, limit_minor),
    )


async def budget_exists(conn: Conn, user_id: str, budget_id: str) -> bool:
    """Locks the row until the transaction ends, so a concurrent delete
    cannot slip between this check and the update."""
    cur = await conn.execute(
        "SELECT 1 FROM budgets WHERE id = %s AND user_id = %s FOR UPDATE", (budget_id, user_id)
    )
    return await cur.fetchone() is not None


async def update_budget(
    conn: Conn,
    user_id: str,
    budget_id: str,
    *,
    category_id: str | None,
    limit_minor: int | None,
) -> None:
    """None leaves a column as it is. Always sets updated_at (no trigger, G7).

    Never touches budget_alerts: an alert already claimed this month stays,
    so a new limit or category cannot cause a second email (spec C35)."""
    await conn.execute(
        """
        UPDATE budgets
        SET category_id = COALESCE(%(category_id)s, category_id),
            limit_minor = COALESCE(%(limit_minor)s, limit_minor),
            updated_at = now()
        WHERE id = %(budget_id)s AND user_id = %(user_id)s
        """,
        {
            "category_id": category_id,
            "limit_minor": limit_minor,
            "budget_id": budget_id,
            "user_id": user_id,
        },
    )


async def delete_budget(conn: Conn, user_id: str, budget_id: str) -> bool:
    """Alert rows go with it (ON DELETE CASCADE). False if no such budget."""
    cur = await conn.execute(
        "DELETE FROM budgets WHERE id = %s AND user_id = %s RETURNING id", (budget_id, user_id)
    )
    return await cur.fetchone() is not None


async def export_budgets(conn: Conn, user_id: str) -> list[ExportBudget]:
    """Every budget of the user, orphans included, stored columns only."""
    cur = await conn.execute(
        "SELECT id, category_id, limit_minor, created_at, updated_at"
        " FROM budgets WHERE user_id = %s ORDER BY created_at, id",
        (user_id,),
    )
    return [ExportBudget.model_validate(row) for row in await cur.fetchall()]


async def export_alerts(conn: Conn, user_id: str) -> list[ExportAlert]:
    """Alert history of the user's budgets. `budget_alerts` has no user_id
    (G12), so it is scoped through `budgets`."""
    cur = await conn.execute(
        "SELECT a.budget_id, a.period, a.spent_minor, a.limit_minor, a.created_at, a.sent_at"
        " FROM budget_alerts a JOIN budgets b ON b.id = a.budget_id"
        " WHERE b.user_id = %s ORDER BY a.period, a.budget_id",
        (user_id,),
    )
    return [ExportAlert.model_validate(row) for row in await cur.fetchall()]
