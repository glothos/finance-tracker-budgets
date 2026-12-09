"""The over-budget check and the alert worker (spec "Over-budget email",
"Alert worker"; R27–R32, R35–R38, R40; docs/contracts/email.md).

The check is one function, `run_over_budget_check(pool, sender, *, clock,
app_base_url)`, in `finance_backend.worker`. The Procrastinate periodic task
`check_over_budget` only calls it. These tests call the function directly
with a fake sender and an injected clock (Unix seconds), on the real test
database.

What a run does, per spec:
- only the current UTC month (`period` = first day, from the clock);
- skips budgets already alerted for that period (anti-join on
  `budget_alerts`), orphans, users without a verified email and users in the
  deletion grace period;
- sums spending over `date >= period AND date < next period` only;
- evaluates only budgets with a possible change since the watermark
  (`budget_alert_runs.last_run_at`), except the first run of a month and the
  run with no watermark row, which evaluate every candidate;
- claims (`INSERT ... ON CONFLICT DO NOTHING`), then sends, then sets
  `sent_at`; retries current-period rows with `sent_at IS NULL` under
  `FOR UPDATE SKIP LOCKED`; the claim key is the `Idempotency-Key`;
- on success sets `last_run_at` to the run's start time. A send failure does
  not fail the run; a database error does, and leaves the watermark alone.

The test database is shared by the whole session, so a run also sees other
tests' budgets. Every assertion is therefore about this test's own budgets
(by id or by recipient), and the single watermark row is cleared before and
after each test. Rows whose timing matters get explicit `created_at` /
`updated_at` values relative to the injected clock.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest

from conftest import Seed
from finance_backend.db import create_pool
from finance_backend.email_sender import EmailMessage, EmailSendError, alert_idempotency_key
from finance_backend.worker import app, check_over_budget, run_over_budget_check

APP_BASE_URL = "http://localhost:3000"
RUN_TIMEOUT = 15  # seconds; a run that blocks on a locked row fails the test


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def at(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


@dataclass
class Sent:
    message: EmailMessage
    idempotency_key: str


class FakeSender:
    """Records every message handed to it. `fail=True` raises like a
    rejected Resend call. `delay` widens race windows in concurrency tests."""

    def __init__(self, *, fail: bool = False, delay: float = 0.0) -> None:
        self.fail = fail
        self.delay = delay
        self.sent: list[Sent] = []
        self.attempts: list[str] = []

    async def send(self, message: EmailMessage, *, idempotency_key: str) -> str | None:
        self.attempts.append(idempotency_key)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise EmailSendError("Resend returned 500", status=500)
        self.sent.append(Sent(message, idempotency_key))
        return f"fake-{uuid.uuid4()}"

    async def aclose(self) -> None:
        return None

    def keys_for(self, *budget_ids: str) -> list[str]:
        prefixes = tuple(f"budget-alert/{b}/" for b in budget_ids)
        return [s.idempotency_key for s in self.sent if s.idempotency_key.startswith(prefixes)]

    def to(self, address: str) -> list[Sent]:
        return [s for s in self.sent if s.message.to == address]


async def _run(database_url: str, sender: FakeSender, now: datetime) -> None:
    async with create_pool(database_url) as pool:
        await asyncio.wait_for(
            run_over_budget_check(
                pool,
                sender,
                clock=lambda: int(now.timestamp()),
                app_base_url=APP_BASE_URL,
            ),
            RUN_TIMEOUT,
        )


def run_check(database_url: str, sender: FakeSender, now: datetime) -> None:
    asyncio.run(_run(database_url, sender, now))


def run_concurrently(
    database_url: str, senders: list[FakeSender], now: datetime
) -> None:
    """One pool per run, like separate worker processes."""

    async def go() -> None:
        await asyncio.gather(*(_run(database_url, s, now) for s in senders))

    asyncio.run(go())


def watermark(db: psycopg.Connection) -> datetime | None:
    row = db.execute("SELECT last_run_at FROM budget_alert_runs").fetchone()
    return None if row is None else row["last_run_at"]


def clear_watermark(db: psycopg.Connection) -> None:
    db.execute("DELETE FROM budget_alert_runs")


def set_watermark(db: psycopg.Connection, value: datetime) -> None:
    clear_watermark(db)
    db.execute("INSERT INTO budget_alert_runs (last_run_at) VALUES (%s)", (value,))


def alerts(db: psycopg.Connection, budget_id: str) -> list[dict]:
    return db.execute(
        "SELECT period, spent_minor, limit_minor, sent_at FROM budget_alerts"
        " WHERE budget_id = %s ORDER BY period",
        (budget_id,),
    ).fetchall()


def created(db: psycopg.Connection, table: str, row_id: str, when: datetime) -> None:
    """Backdates (or forward-dates) a row's `created_at`, and for budgets also
    `updated_at`, so the watermark sees it at `when`."""
    assert table in ("budgets", "transactions")
    columns = "created_at = %s, updated_at = %s" if table == "budgets" else "created_at = %s"
    params = (when, when, row_id) if table == "budgets" else (when, row_id)
    db.execute(f"UPDATE {table} SET {columns} WHERE id = %s", params)


@dataclass
class Over:
    user: str
    category: str
    budget: str
    email: str


def over_budget(
    seed: Seed,
    db: psycopg.Connection,
    *,
    on: date,
    limit_minor: int = 10_000,
    spent_minor: int = 12_000,
    created_at: datetime | None = None,
    name: str = "Groceries",
) -> Over:
    """A verified user with one budget and one spending transaction on `on`.
    Both rows get `created_at` (default: one hour before `on` at noon)."""
    email = f"{uuid.uuid4()}@example.test"
    user = seed.user(email=email)
    category = seed.category(user, name=name)
    budget = seed.budget_row(user, category, limit_minor)
    tx = seed.transaction(user, category, -spent_minor, on)
    when = created_at or (datetime(on.year, on.month, on.day, 11, tzinfo=UTC))
    created(db, "budgets", budget, when)
    created(db, "transactions", tx, when)
    return Over(user=user, category=category, budget=budget, email=email)


@pytest.fixture(autouse=True)
def no_watermark(db: psycopg.Connection) -> Iterator[None]:
    """The watermark is one global row; every test starts and ends without it
    (test_migrations_alerts.py also relies on the table being empty)."""
    clear_watermark(db)
    yield
    clear_watermark(db)


# ---------------------------------------------------------------------------
# The periodic task
# ---------------------------------------------------------------------------


def test_check_over_budget_is_a_locked_periodic_task_every_minute() -> None:
    """Spec "Alert worker": one periodic task, every 60 s, with a lock and a
    queueing lock so a slow run is never overlapped by the next tick."""
    periodic = [
        p for p in app.periodic_registry.periodic_tasks.values() if p.task is check_over_budget
    ]
    assert len(periodic) == 1
    task = periodic[0]
    assert task.cron.split() == ["*"] * 5
    assert task.tzinfo in (None, UTC) or str(task.tzinfo) == "UTC"
    lock = task.configure_kwargs.get("lock") or check_over_budget.lock
    queueing_lock = task.configure_kwargs.get("queueing_lock") or check_over_budget.queueing_lock
    assert lock, "check_over_budget needs a lock so runs never overlap"
    assert queueing_lock, "check_over_budget needs a queueing lock so ticks do not pile up"


# ---------------------------------------------------------------------------
# Over-budget email (R27–R32)
# ---------------------------------------------------------------------------


def test_alert_is_claimed_once_per_budget_per_month(database_url, seed, db) -> None:
    """R27 (C27)."""
    jan = at(2027, 1, 15)
    b = over_budget(seed, db, on=date(2027, 1, 10))
    senders = [FakeSender(delay=0.05), FakeSender(delay=0.05)]

    run_concurrently(database_url, senders, jan)
    run_check(database_url, senders[0], jan + timedelta(minutes=1))
    run_check(database_url, senders[1], jan + timedelta(minutes=2))

    rows = alerts(db, b.budget)
    assert [r["period"] for r in rows] == [date(2027, 1, 1)]
    assert rows[0]["sent_at"] is not None
    keys = senders[0].keys_for(b.budget) + senders[1].keys_for(b.budget)
    assert keys == [alert_idempotency_key(b.budget, date(2027, 1, 1))]

    # Next month, over again: a second row and a second email.
    tx = seed.transaction(b.user, b.category, -15_000, date(2027, 2, 3))
    created(db, "transactions", tx, at(2027, 2, 3, 9))
    feb_sender = FakeSender()
    run_check(database_url, feb_sender, at(2027, 2, 3, 10))

    assert [r["period"] for r in alerts(db, b.budget)] == [date(2027, 1, 1), date(2027, 2, 1)]
    assert feb_sender.keys_for(b.budget) == [alert_idempotency_key(b.budget, date(2027, 2, 1))]


def test_alert_period_is_first_of_month(database_url, seed, db) -> None:
    """R28 (C28)."""
    b = over_budget(seed, db, on=date(2026, 12, 15))

    run_check(database_url, FakeSender(), at(2026, 12, 15))

    assert [r["period"] for r in alerts(db, b.budget)] == [date(2026, 12, 1)]
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(
            "INSERT INTO budget_alerts (budget_id, period, spent_minor, limit_minor)"
            " VALUES (%s, %s, 1, 1)",
            (b.budget, date(2026, 12, 15)),
        )


def test_alert_snapshots_spent_and_limit(database_url, seed, db) -> None:
    """R29 (C29)."""
    b = over_budget(seed, db, on=date(2027, 1, 10), limit_minor=10_000, spent_minor=12_000)

    run_check(database_url, FakeSender(), at(2027, 1, 15))
    db.execute(
        "UPDATE budgets SET limit_minor = 20000, updated_at = %s WHERE id = %s",
        (at(2027, 1, 15, 13), b.budget),
    )
    run_check(database_url, FakeSender(), at(2027, 1, 15, 14))

    [row] = alerts(db, b.budget)
    assert (row["spent_minor"], row["limit_minor"]) == (12_000, 10_000)


def test_alert_spent_is_summed_over_the_category_tree_in_the_month_only(
    database_url, seed, db
) -> None:
    """Month range on transactions: only `period <= date < next period`
    counts; descendants count; income never reduces spending."""
    jan = at(2027, 1, 15)
    user = seed.user()
    parent = seed.category(user, name="Food")
    child = seed.category(user, parent_id=parent, name="Restaurants")
    budget = seed.budget_row(user, parent, 10_000)
    created(db, "budgets", budget, at(2027, 1, 1, 1))
    for amount, on in [
        (-6_000, date(2027, 1, 1)),  # first day: counts
        (-4_500, date(2027, 1, 31)),  # last day, child: counts
        (3_000, date(2027, 1, 20)),  # income: ignored
        (-50_000, date(2026, 12, 31)),  # previous month: ignored
        (-50_000, date(2027, 2, 1)),  # next month: ignored
    ]:
        category = child if on.day == 31 and on.month == 1 else parent
        tx = seed.transaction(user, category, amount, on)
        created(db, "transactions", tx, at(2027, 1, 1, 2))

    run_check(database_url, FakeSender(), jan)

    [row] = alerts(db, budget)
    assert row["spent_minor"] == 10_500


def test_budget_exactly_at_the_limit_does_not_alert(database_url, seed, db) -> None:
    """Over means `spent_minor > limit_minor`."""
    b = over_budget(seed, db, on=date(2027, 1, 10), limit_minor=10_000, spent_minor=10_000)
    sender = FakeSender()

    run_check(database_url, sender, at(2027, 1, 15))

    assert alerts(db, b.budget) == []
    assert sender.keys_for(b.budget) == []


def test_failed_send_leaves_sent_at_null_and_retry_sends_once(database_url, seed, db) -> None:
    """R30 (C30): a send failure does not fail the run; the retry sends with
    the same claim key, once."""
    b = over_budget(seed, db, on=date(2027, 1, 10))
    key = alert_idempotency_key(b.budget, date(2027, 1, 1))
    failing = FakeSender(fail=True)

    run_check(database_url, failing, at(2027, 1, 15, 12, 0))  # does not raise

    [row] = alerts(db, b.budget)
    assert row["sent_at"] is None
    assert key in failing.attempts
    # The run still succeeded: the watermark moved to its start time.
    assert watermark(db) == at(2027, 1, 15, 12, 0)

    working = FakeSender()
    run_check(database_url, working, at(2027, 1, 15, 12, 1))
    assert working.keys_for(b.budget) == [key]
    [row] = alerts(db, b.budget)
    assert row["sent_at"] is not None

    again = FakeSender()
    run_check(database_url, again, at(2027, 1, 15, 12, 2))
    assert again.keys_for(b.budget) == []


def test_orphan_budget_never_alerts(database_url, seed, db) -> None:
    """R31 (C31): an orphan is never claimed, and an unsent alert of a budget
    that became an orphan is not retried."""
    user = seed.user()
    orphan = seed.budget_row(user, None, 1)
    created(db, "budgets", orphan, at(2027, 1, 10))
    b = over_budget(seed, db, on=date(2027, 1, 10))
    seed.alert(b.budget, date(2027, 1, 1))  # claimed, never sent
    seed.delete_category(b.category)  # now an orphan
    sender = FakeSender()

    run_check(database_url, sender, at(2027, 1, 15))

    assert alerts(db, orphan) == []
    assert sender.keys_for(orphan, b.budget) == []
    [row] = alerts(db, b.budget)
    assert row["sent_at"] is None


@pytest.mark.parametrize("missing", ["email", "verification"])
def test_no_alert_without_verified_email(database_url, seed, db, missing: str) -> None:
    """R32 (C32). The check function sends once the address is verified; the
    worker's watermark does not see a verification (Q26), so the test clears
    it to make the next run evaluate the budget."""
    b = over_budget(seed, db, on=date(2027, 1, 10))
    if missing == "email":
        db.execute("UPDATE users SET email = NULL WHERE id = %s", (b.user,))
    else:
        db.execute("UPDATE users SET email_verified_at = NULL WHERE id = %s", (b.user,))
    sender = FakeSender()

    run_check(database_url, sender, at(2027, 1, 15))

    assert alerts(db, b.budget) == []
    assert sender.keys_for(b.budget) == []

    db.execute(
        "UPDATE users SET email = %s, email_verified_at = %s WHERE id = %s",
        (b.email, at(2027, 1, 16), b.user),
    )
    clear_watermark(db)
    run_check(database_url, sender, at(2027, 1, 16, 13))

    assert sender.keys_for(b.budget) == [alert_idempotency_key(b.budget, date(2027, 1, 1))]
    assert [s.message.to for s in sender.to(b.email)] == [b.email]


def test_unsent_alert_of_unverified_user_is_not_retried(database_url, seed, db) -> None:
    """Spec "Alert worker" 3: the skip filters apply to retries too."""
    b = over_budget(seed, db, on=date(2027, 1, 10))
    seed.alert(b.budget, date(2027, 1, 1))
    db.execute("UPDATE users SET email_verified_at = NULL WHERE id = %s", (b.user,))
    sender = FakeSender()

    run_check(database_url, sender, at(2027, 1, 15))

    assert sender.keys_for(b.budget) == []
    assert alerts(db, b.budget)[0]["sent_at"] is None


def test_message_goes_to_the_verified_address_without_amounts_in_the_subject(
    database_url, seed, db
) -> None:
    """docs/contracts/email.md "Message": `to` is the user's address; the
    subject names the category and carries no amount; the body names the
    category and links to the app."""
    b = over_budget(
        seed, db, on=date(2027, 1, 10), limit_minor=43_21, spent_minor=98_76, name="Rent"
    )
    sender = FakeSender()

    run_check(database_url, sender, at(2027, 1, 15))

    [sent] = sender.to(b.email)
    assert sent.idempotency_key == alert_idempotency_key(b.budget, date(2027, 1, 1))
    assert "Rent" in sent.message.subject
    for amount in ("98.76", "9876", "43.21", "4321"):
        assert amount not in sent.message.subject
    assert "Rent" in sent.message.text
    assert APP_BASE_URL in sent.message.text


def test_logs_carry_no_amounts_or_addresses(
    database_url, seed, db, caplog: pytest.LogCaptureFixture
) -> None:
    """Logs carry ids and counts only, on success and on a failed send."""
    b = over_budget(seed, db, on=date(2027, 1, 10), limit_minor=43_21, spent_minor=98_76)
    caplog.set_level(logging.DEBUG)

    run_check(database_url, FakeSender(fail=True), at(2027, 1, 15, 12, 0))
    run_check(database_url, FakeSender(), at(2027, 1, 15, 12, 1))

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert b.budget in text  # ids are logged
    for secret in (b.email, "98.76", "9876", "43.21", "4321"):
        assert secret not in text


# ---------------------------------------------------------------------------
# Alert worker (R35–R38, R40)
# ---------------------------------------------------------------------------


def test_worker_checks_only_current_month_and_skips_alerted_budgets(
    database_url, seed, db
) -> None:
    """R35 (C36)."""
    jan = at(2027, 1, 15)
    x = over_budget(seed, db, on=date(2027, 1, 5))
    db.execute(
        "INSERT INTO budget_alerts (budget_id, period, spent_minor, limit_minor, sent_at)"
        " VALUES (%s, '2027-01-01', 1, 1, %s)",
        (x.budget, at(2027, 1, 5)),
    )
    y = over_budget(seed, db, on=date(2026, 12, 20), created_at=at(2027, 1, 2))
    future = over_budget(seed, db, on=date(2027, 2, 2), created_at=at(2027, 1, 2))
    z = over_budget(seed, db, on=date(2027, 1, 6))
    sender = FakeSender()

    run_check(database_url, sender, jan)

    assert sender.keys_for(x.budget, y.budget, future.budget) == []
    [x_row] = alerts(db, x.budget)
    assert (x_row["spent_minor"], x_row["limit_minor"]) == (1, 1)
    assert alerts(db, y.budget) == []
    assert alerts(db, future.budget) == []
    assert [r["period"] for r in alerts(db, z.budget)] == [date(2027, 1, 1)]
    assert sender.keys_for(z.budget) == [alert_idempotency_key(z.budget, date(2027, 1, 1))]


def test_unsent_alerts_of_past_months_are_never_retried(database_url, seed, db) -> None:
    """Spec "Retries": only current-period rows with `sent_at IS NULL`."""
    b = over_budget(seed, db, on=date(2026, 12, 10))
    seed.alert(b.budget, date(2026, 12, 1))
    sender = FakeSender()

    run_check(database_url, sender, at(2027, 1, 15))

    assert sender.keys_for(b.budget) == []
    [row] = alerts(db, b.budget)
    assert row["period"] == date(2026, 12, 1)
    assert row["sent_at"] is None


def test_retry_skips_a_row_locked_by_another_retry(database_url, seed, db) -> None:
    """G3 option a: `FOR UPDATE SKIP LOCKED`. A row held by another
    transaction is skipped, not waited for, and sent by a later run."""
    b = over_budget(seed, db, on=date(2027, 1, 10))
    seed.alert(b.budget, date(2027, 1, 1))
    key = alert_idempotency_key(b.budget, date(2027, 1, 1))

    with psycopg.connect(database_url) as holder:
        with holder.transaction():
            holder.execute(
                "SELECT 1 FROM budget_alerts WHERE budget_id = %s FOR UPDATE", (b.budget,)
            )
            blocked = FakeSender()
            run_check(database_url, blocked, at(2027, 1, 15, 12, 0))  # must not block
            assert blocked.keys_for(b.budget) == []

    sender = FakeSender()
    run_check(database_url, sender, at(2027, 1, 15, 12, 1))
    assert sender.keys_for(b.budget) == [key]
    assert alerts(db, b.budget)[0]["sent_at"] is not None


def test_worker_watermark_advances_only_after_success(database_url, seed, db) -> None:
    """R36 (C37). "No budget is evaluated" is shown with a change the
    watermark cannot see (an edited amount, Q26): if the run at T2 evaluated
    the budget, it would alert."""
    t1, t2, t3, t4 = (at(2027, 1, 15, 12, m) for m in (0, 1, 2, 3))
    b = over_budget(
        seed, db, on=date(2027, 1, 10), limit_minor=10_000, spent_minor=5_000,
        created_at=at(2027, 1, 10),
    )
    run_check(database_url, FakeSender(), t1)
    assert watermark(db) == t1

    db.execute(
        "UPDATE transactions SET amount_minor = -20000 WHERE user_id = %s", (b.user,)
    )
    quiet = FakeSender()
    run_check(database_url, quiet, t2)
    assert alerts(db, b.budget) == []
    assert quiet.keys_for(b.budget) == []
    assert watermark(db) == t2

    # A new transaction after T2 makes the budget visible again; the run at T3
    # fails on a database error before finishing.
    tx = seed.transaction(b.user, b.category, -100, date(2027, 1, 15))
    created(db, "transactions", tx, t2 + timedelta(seconds=30))
    trigger = f"fail_claim_{uuid.uuid4().hex}"
    db.execute(
        f"CREATE FUNCTION {trigger}() RETURNS trigger LANGUAGE plpgsql AS"
        " $$ BEGIN RAISE EXCEPTION 'injected failure'; END $$"
    )
    try:
        db.execute(
            f"CREATE TRIGGER {trigger} BEFORE INSERT ON budget_alerts FOR EACH ROW"
            f" WHEN (NEW.budget_id = '{b.budget}') EXECUTE FUNCTION {trigger}()"
        )
        failing_run = FakeSender()
        with pytest.raises(psycopg.Error):
            run_check(database_url, failing_run, t3)
        assert failing_run.keys_for(b.budget) == []
    finally:
        db.execute(f"DROP TRIGGER IF EXISTS {trigger} ON budget_alerts")
        db.execute(f"DROP FUNCTION IF EXISTS {trigger}()")

    assert watermark(db) == t2
    assert alerts(db, b.budget) == []

    sender = FakeSender()
    run_check(database_url, sender, t4)
    assert sender.keys_for(b.budget) == [alert_idempotency_key(b.budget, date(2027, 1, 1))]
    assert alerts(db, b.budget)[0]["sent_at"] is not None
    assert watermark(db) == t4


def test_worker_watermark_sees_new_budgets_and_lowered_limits(database_url, seed, db) -> None:
    """Spec "Watermark" 2: `budgets.created_at` / `updated_at` after the
    watermark make a budget a candidate, with no new transaction."""
    t1, t2 = at(2027, 1, 15, 12, 0), at(2027, 1, 15, 12, 1)
    lowered = over_budget(
        seed, db, on=date(2027, 1, 10), limit_minor=50_000, spent_minor=12_000,
        created_at=at(2027, 1, 10),
    )
    run_check(database_url, FakeSender(), t1)
    assert alerts(db, lowered.budget) == []

    db.execute(
        "UPDATE budgets SET limit_minor = 10000, updated_at = %s WHERE id = %s",
        (t1 + timedelta(seconds=20), lowered.budget),
    )
    # A new budget on a category whose spending (created long ago) is over.
    user = seed.user()
    category = seed.category(user)
    tx = seed.transaction(user, category, -9_000, date(2027, 1, 3))
    created(db, "transactions", tx, at(2027, 1, 3))
    new = seed.budget_row(user, category, 1_000)
    created(db, "budgets", new, t1 + timedelta(seconds=40))
    sender = FakeSender()

    run_check(database_url, sender, t2)

    assert sender.keys_for(lowered.budget) == [
        alert_idempotency_key(lowered.budget, date(2027, 1, 1))
    ]
    assert sender.keys_for(new) == [alert_idempotency_key(new, date(2027, 1, 1))]


def test_first_run_of_a_month_evaluates_every_budget(database_url, seed, db) -> None:
    """R37 (C37): spending dated February, created in January, before the
    January watermark; the first February run still finds it."""
    b = over_budget(seed, db, on=date(2027, 2, 10), created_at=at(2027, 1, 20))
    set_watermark(db, at(2027, 1, 31, 23, 59))
    sender = FakeSender()

    run_check(database_url, sender, at(2027, 2, 1, 0, 0))
    run_check(database_url, sender, at(2027, 2, 1, 0, 1))

    assert sender.keys_for(b.budget) == [alert_idempotency_key(b.budget, date(2027, 2, 1))]
    assert [r["period"] for r in alerts(db, b.budget)] == [date(2027, 2, 1)]


def test_concurrent_worker_runs_send_one_email(database_url, seed, db) -> None:
    """R38 (C38). The Procrastinate lock keeps runs apart in production; the
    check must still hold if two start at once."""
    budgets = [over_budget(seed, db, on=date(2027, 1, 10)).budget for _ in range(3)]
    senders = [FakeSender(delay=0.05) for _ in range(2)]

    run_concurrently(database_url, senders, at(2027, 1, 15))

    keys = senders[0].keys_for(*budgets) + senders[1].keys_for(*budgets)
    assert sorted(keys) == sorted(
        alert_idempotency_key(b, date(2027, 1, 1)) for b in budgets
    )
    for budget in budgets:
        [row] = alerts(db, budget)
        assert row["sent_at"] is not None


def test_no_alert_for_user_pending_deletion(database_url, seed, db) -> None:
    """R40 (Q11): no new claim and no retry while `deletion_requested_at` is
    set; after cancelling, the next run that sees a change alerts as usual."""
    t1, t2 = at(2027, 1, 15, 12, 0), at(2027, 1, 15, 12, 1)
    b = over_budget(seed, db, on=date(2027, 1, 10))  # over, never claimed
    unsent = seed.budget_row(b.user, seed.category(b.user, name="Travel"), 1)
    created(db, "budgets", unsent, at(2027, 1, 10))
    seed.alert(unsent, date(2027, 1, 1))  # claimed before the request, not sent
    db.execute(
        "UPDATE users SET deletion_requested_at = %s WHERE id = %s", (at(2027, 1, 14), b.user)
    )
    sender = FakeSender()

    run_check(database_url, sender, t1)

    assert alerts(db, b.budget) == []
    assert sender.keys_for(b.budget, unsent) == []
    assert alerts(db, unsent)[0]["sent_at"] is None

    db.execute("UPDATE users SET deletion_requested_at = NULL WHERE id = %s", (b.user,))
    tx = seed.transaction(b.user, b.category, -100, date(2027, 1, 15))
    created(db, "transactions", tx, t1 + timedelta(seconds=30))

    run_check(database_url, sender, t2)

    assert sorted(sender.keys_for(b.budget, unsent)) == sorted(
        [
            alert_idempotency_key(b.budget, date(2027, 1, 1)),
            alert_idempotency_key(unsent, date(2027, 1, 1)),
        ]
    )
