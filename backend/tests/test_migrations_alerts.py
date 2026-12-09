"""Schema from 0002 (G1) and 0003 (G13), on the migrated test database."""

from __future__ import annotations

from datetime import date

import psycopg
import pytest

from conftest import Seed

BIG = 6_000_000_001  # above integer range (2147483647)


def test_alert_snapshot_accepts_spending_above_integer_range(seed: Seed, db) -> None:
    """G1 / C29: an alert for a very large month can be stored."""
    user = seed.user()
    budget = seed.budget_row(user, seed.category(user), 10_000)

    db.execute(
        "INSERT INTO budget_alerts (budget_id, period, spent_minor, limit_minor)"
        " VALUES (%s, %s, %s, 10000)",
        (budget, date(2027, 1, 1), BIG),
    )

    row = db.execute(
        "SELECT spent_minor FROM budget_alerts WHERE budget_id = %s", (budget,)
    ).fetchone()
    assert row["spent_minor"] == BIG


def test_watermark_table_holds_exactly_one_row(db) -> None:
    """G13: one row, keyed by `true`; a second row is impossible. Rolled back
    so the shared test database has no watermark afterwards."""
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO budget_alert_runs (last_run_at) VALUES (now())")

        with pytest.raises(psycopg.errors.UniqueViolation), db.transaction():
            db.execute("INSERT INTO budget_alert_runs (last_run_at) VALUES (now())")
        with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
            db.execute(
                "INSERT INTO budget_alert_runs (id, last_run_at) VALUES (false, now())"
            )

        count = db.execute("SELECT count(*) AS n FROM budget_alert_runs").fetchone()
        assert count["n"] == 1
