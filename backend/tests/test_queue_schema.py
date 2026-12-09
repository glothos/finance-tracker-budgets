"""Procrastinate schema step (spec G14). The session test database already
went through `queue_schema.run` once (testdb.create_test_database)."""

from __future__ import annotations

from finance_backend import queue_schema


def test_schema_was_applied_by_the_test_database_setup(db) -> None:
    for table in ("procrastinate_jobs", "procrastinate_periodic_defers"):
        row = db.execute("SELECT to_regclass(%s) AS t", (f"public.{table}",)).fetchone()
        assert row["t"] is not None, table


def test_second_run_is_a_no_op(database_url: str) -> None:
    """`procrastinate schema --apply` fails on an existing schema; the step
    must skip instead."""
    assert queue_schema.run(database_url) is False

