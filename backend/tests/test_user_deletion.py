"""Account deletion vs the Budgets API's data (spec *Compliance*, R20, G12).

Node's `hardDeleteUser` deletes the user's rows and then `users`; the Python
tables follow by foreign key: `budgets.user_id ... ON DELETE CASCADE`, then
`budget_alerts.budget_id ... ON DELETE CASCADE`. There is no delete endpoint.
`seed.delete_user` deletes in `hardDeleteUser`'s order.

The second test also runs the real alert worker through Procrastinate
(defer, then one worker pass) before the deletion, and then checks that no
table in the database, Procrastinate's included, and no log record still
holds the user's id or email address.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime

import procrastinate
import psycopg
import pytest
from fastapi.testclient import TestClient

from conftest import EXPORT, Seed, assert_problem, auth
from finance_backend import worker


def count(db: psycopg.Connection, sql: str, *params: object) -> int:
    row = db.execute(sql, params).fetchone()
    assert row is not None
    return row["n"]


def user_budget_rows(db: psycopg.Connection, user_id: str) -> int:
    return count(db, "SELECT count(*) AS n FROM budgets WHERE user_id = %s", user_id)


def alert_rows(db: psycopg.Connection, budget_ids: list[str]) -> int:
    return count(
        db, "SELECT count(*) AS n FROM budget_alerts WHERE budget_id = ANY(%s)", budget_ids
    )


def test_user_delete_leaves_no_budgets_or_alerts(
    api: TestClient, seed: Seed, db: psycopg.Connection
) -> None:
    """Every budget (orphan included) and every alert (sent, unsent, past
    months) of the deleted user is gone; another user's rows stay."""
    user, other = seed.user(), seed.user()
    groceries = seed.category(user)
    transport = seed.category(user)
    orphaned = seed.category(user)
    budgets = [
        seed.budget_row(user, groceries, 50_000),
        seed.budget_row(user, transport, 12_000),
        seed.budget_row(user, orphaned, 7_000),
    ]
    seed.delete_category(orphaned)  # budgets[2] becomes an orphan
    seed.alert(budgets[0], date(2026, 11, 1), sent_at=datetime(2026, 11, 20, tzinfo=UTC))
    seed.alert(budgets[0], date(2026, 12, 1))  # claimed, never sent
    seed.alert(budgets[1], date(2026, 12, 1), sent_at=datetime(2026, 12, 3, tzinfo=UTC))
    other_budget = seed.budget_row(other, seed.category(other), 99_000)
    seed.alert(other_budget, date(2026, 12, 1))
    assert user_budget_rows(db, user) == 3
    assert alert_rows(db, budgets) == 3
    headers = auth(user)

    seed.delete_user(user)

    assert user_budget_rows(db, user) == 0
    assert count(db, "SELECT count(*) AS n FROM budgets WHERE id = ANY(%s)", budgets) == 0
    assert alert_rows(db, budgets) == 0
    # No alert anywhere points to a budget that no longer exists.
    assert (
        count(
            db,
            "SELECT count(*) AS n FROM budget_alerts a"
            " LEFT JOIN budgets b ON b.id = a.budget_id WHERE b.id IS NULL",
        )
        == 0
    )
    assert seed.budget_ids(other) == {other_budget}
    assert alert_rows(db, [other_budget]) == 1
    # A token issued before the deletion can no longer read anything.
    assert_problem(api.get(EXPORT, headers=headers), 401, "unauthorized")


def tables_containing(db: psycopg.Connection, needles: list[str]) -> dict[str, list[str]]:
    """Every table in `public` whose row text contains one of `needles`."""
    tables = [
        r["table_name"]
        for r in db.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
            " ORDER BY table_name"
        ).fetchall()
    ]
    found: dict[str, list[str]] = {}
    for table in tables:
        rows = db.execute(f'SELECT t::text AS row FROM "{table}" t').fetchall()
        hits = [n for n in needles if any(n in r["row"] for r in rows)]
        if hits:
            found[table] = hits
    return found


async def _defer_and_work_once(database_url: str, timestamp: int) -> None:
    """What production does: the job is deferred, then a worker runs it.
    Same task, same arguments as the periodic deferrer."""
    connector = procrastinate.PsycopgConnector(conninfo=database_url)
    with worker.app.replace_connector(connector) as app:
        async with app.open_async():
            await worker.check_over_budget.defer_async(timestamp=timestamp)
            await asyncio.wait_for(
                app.run_worker_async(
                    wait=False, listen_notify=False, install_signal_handlers=False
                ),
                30,
            )
    if worker._resources is not None:
        await worker._resources[0].close()


@pytest.fixture
def worker_env(
    database_url: str, db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """The worker reads its settings from the environment on its first run:
    point it at the test database, never send real email."""
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("ALERT_EMAIL_PROVIDER", "console")
    monkeypatch.setattr(worker, "_resources", None)
    db.execute("DELETE FROM budget_alert_runs")  # full run; test_alerts.py expects it empty
    yield
    db.execute("DELETE FROM budget_alert_runs")


def test_after_worker_run_and_delete_no_user_id_or_email_survives(
    database_url: str,
    seed: Seed,
    db: psycopg.Connection,
    worker_env: None,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    email = f"{uuid.uuid4()}@example.test"
    user = seed.user(email=email)
    category = seed.category(user, name="Groceries")
    budget = seed.budget_row(user, category, 10_000)
    # The real worker uses the real clock: spend in the current UTC month.
    seed.transaction(user, category, -12_000, datetime.now(UTC).date())
    timestamp = int(datetime.now(UTC).timestamp())
    caplog.set_level(logging.DEBUG)

    asyncio.run(_defer_and_work_once(database_url, timestamp))

    # The worker really ran for this user: alert claimed and sent (console).
    [alert] = db.execute(
        "SELECT sent_at FROM budget_alerts WHERE budget_id = %s", (budget,)
    ).fetchall()
    assert alert["sent_at"] is not None
    assert f"To: {email}" in capsys.readouterr().out
    # Procrastinate holds only the tick timestamp, never user data.
    jobs = db.execute(
        "SELECT args, lock, queueing_lock FROM procrastinate_jobs"
        " WHERE task_name = 'check_over_budget' AND (args->>'timestamp')::bigint = %s",
        (timestamp,),
    ).fetchall()
    assert jobs == [
        {
            "args": {"timestamp": timestamp},
            "lock": "check_over_budget",
            "queueing_lock": "check_over_budget",
        }
    ]

    seed.delete_user(user)

    assert user_budget_rows(db, user) == 0
    assert alert_rows(db, [budget]) == 0
    # No table, Procrastinate's included, still holds anything of the user.
    assert tables_containing(db, [user, email, budget, category]) == {}
    # Worker and Procrastinate logs (message and structured `extra`) carry
    # no user id and no address. The budget id is logged by design, inside
    # the alert key `budget-alert/<budget_id>/<period>`.
    logged = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    assert f"budget-alert/{budget}/" in logged
    assert user not in logged
    assert email not in logged
