"""The alert worker (spec "Over-budget email", "Alert worker";
docs/contracts/email.md).

Run the worker with:
    uv run python -m procrastinate --app=finance_backend.worker.app worker

(`python -m`, not the `procrastinate` script: backend/ is not an installed
package, so only `-m` puts it on the import path.)

One periodic task, `check_over_budget`, every 60 s. Its lock keeps runs from
overlapping and its queueing lock keeps ticks from piling up behind a slow
run. It takes no arguments of its own (only Procrastinate's tick timestamp),
so the queue tables never hold user data. All the work is in
`run_over_budget_check`, which tests call directly with a fake sender.

A run:
1. reads the watermark (`budget_alert_runs.last_run_at`) and takes its own
   start time from the injected clock; the period is the current UTC month;
2. claims, in one statement, every over-budget candidate of that period
   (`INSERT ... ON CONFLICT DO NOTHING`). Candidates skip budgets already
   alerted for the period, orphans, users without a verified email and users
   in the deletion grace period. Without a watermark, or on the first run of
   a month, every candidate is evaluated; otherwise only budgets with a
   possible change since the watermark (Q26 lists what it cannot see);
3. sends every unsent alert of the period (the ones just claimed and earlier
   failures), each under `FOR UPDATE SKIP LOCKED` held across the send (G3
   option a), with the claim key as `Idempotency-Key` (Q27), then sets
   `sent_at`. A send failure is logged and leaves `sent_at` NULL;
4. on success sets `last_run_at` to the run's start time. A database error
   propagates (Procrastinate logs it) and leaves the watermark unchanged.

Importing this module needs no settings. Starting the worker validates the
email settings (`_pool`) and refuses to start without an explicit
`ALERT_EMAIL_PROVIDER`; the first run then builds the sender from them. Logs carry ids and
counts only: never addresses or amounts.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import procrastinate
from psycopg_pool import AsyncConnectionPool

from finance_backend.db import Pool, create_pool
from finance_backend.email_sender import (
    EmailMessage,
    EmailSender,
    alert_idempotency_key,
    make_sender,
)
from finance_backend.periods import Month
from finance_backend.settings import DatabaseSettings, EmailSettings

log = logging.getLogger(__name__)

BUDGETS_PATH = "/budgets"
TASK_LOCK = "check_over_budget"


def _pool(**kwargs: Any) -> AsyncConnectionPool:
    """Procrastinate's pool factory, called when the app opens, i.e. when the
    worker starts. The email settings are validated here first, so a worker
    without an explicit, valid `ALERT_EMAIL_PROVIDER` refuses to start
    instead of failing (or printing addresses) on its first run."""
    EmailSettings()
    return AsyncConnectionPool(DatabaseSettings().database_url, **kwargs)


app = procrastinate.App(connector=procrastinate.PsycopgConnector(pool_factory=_pool))


# Who may receive an alert (spec "Alert worker" 3). Used for new claims and
# for retries alike. `c` must be the budget's category, owned by the user.
_ELIGIBLE = """
    b.category_id IS NOT NULL
    AND u.email IS NOT NULL
    AND u.email_verified_at IS NOT NULL
    AND u.deletion_requested_at IS NULL
"""

# Evaluate the candidates and claim the over-budget ones, in one statement.
#
# `tree` walks each candidate's category and its descendants, restricted to
# the budget owner's categories at every level, UNION ending the recursion on
# cyclic data (G11), as in budgets_repo. Spending is summed over the period
# only, so transactions_user_date_idx (user_id, date) serves the scan.
_CLAIM = f"""
WITH RECURSIVE candidates AS (
    SELECT b.id, b.user_id, b.category_id, b.limit_minor
    FROM budgets b
    JOIN users u ON u.id = b.user_id
    WHERE {_ELIGIBLE}
      AND NOT EXISTS (
          SELECT 1 FROM budget_alerts a
          WHERE a.budget_id = b.id AND a.period = %(period)s
      )
      AND (
          %(full)s
          OR b.created_at > %(since)s
          OR b.updated_at > %(since)s
          OR EXISTS (
              SELECT 1 FROM transactions t
              WHERE t.user_id = b.user_id
                AND t.date >= %(period)s AND t.date < %(period_end)s
                AND t.created_at > %(since)s
          )
      )
),
tree (budget_id, user_id, category_id) AS (
        SELECT cb.id, cb.user_id, c.id
        FROM candidates cb
        JOIN categories c ON c.id = cb.category_id AND c.user_id = cb.user_id
    UNION
        SELECT t.budget_id, t.user_id, c.id
        FROM tree t
        JOIN categories c ON c.parent_id = t.category_id AND c.user_id = t.user_id
),
spent AS (
    SELECT t.budget_id, SUM(-tx.amount_minor)::bigint AS spent_minor
    FROM tree t
    JOIN transactions tx ON tx.category_id = t.category_id AND tx.user_id = t.user_id
    WHERE tx.amount_minor < 0
      AND tx.date >= %(period)s AND tx.date < %(period_end)s
    GROUP BY t.budget_id
),
claimed AS (
    INSERT INTO budget_alerts (budget_id, period, spent_minor, limit_minor)
    SELECT cb.id, %(period)s, s.spent_minor, cb.limit_minor
    FROM candidates cb
    JOIN spent s ON s.budget_id = cb.id
    WHERE s.spent_minor > cb.limit_minor
    ON CONFLICT (budget_id, period) DO NOTHING
    RETURNING budget_id
)
SELECT (SELECT count(*) FROM candidates) AS evaluated,
       ARRAY(SELECT budget_id FROM claimed ORDER BY budget_id) AS claimed
"""

_ELIGIBLE_ALERT_FROM = """
    FROM budget_alerts a
    JOIN budgets b ON b.id = a.budget_id
    JOIN users u ON u.id = b.user_id
    JOIN categories c ON c.id = b.category_id AND c.user_id = b.user_id
"""

# Unsent alerts of the current period only; past periods are never retried.
_UNSENT = f"""
SELECT a.budget_id
{_ELIGIBLE_ALERT_FROM}
WHERE a.period = %(period)s AND a.sent_at IS NULL AND {_ELIGIBLE}
ORDER BY a.created_at, a.budget_id
"""

# Re-read under the row lock: the row may have been sent by another run, its
# budget removed (cascade) or its user filtered out since `_UNSENT`.
_LOCK_UNSENT = f"""
SELECT a.spent_minor, a.limit_minor, u.email, c.name AS category_name
{_ELIGIBLE_ALERT_FROM}
WHERE a.budget_id = %(budget_id)s AND a.period = %(period)s
  AND a.sent_at IS NULL AND {_ELIGIBLE}
FOR UPDATE OF a SKIP LOCKED
"""


@dataclass(frozen=True)
class RunSummary:
    """Counts of one run, for logs."""

    evaluated: int
    claimed: int
    sent: int
    failed: int


async def run_over_budget_check(
    pool: Pool,
    sender: EmailSender,
    *,
    clock: Callable[[], int],
    app_base_url: str,
) -> RunSummary:
    """One run of the over-budget check. Raises on a database error, in which
    case the watermark is not advanced."""
    run_started = clock()
    run_at = datetime.fromtimestamp(run_started, UTC)
    month = Month.containing(run_started)
    month_start = datetime(month.start.year, month.start.month, 1, tzinfo=UTC)

    async with pool.connection() as conn:
        cur = await conn.execute("SELECT last_run_at FROM budget_alert_runs")
        row = await cur.fetchone()
        since: datetime | None = None if row is None else row["last_run_at"]
        full = since is None or since < month_start

        cur = await conn.execute(
            _CLAIM,
            {
                "period": month.start,
                "period_end": month.end,
                "full": full,
                "since": since,
            },
        )
        claim = await cur.fetchone()
        assert claim is not None
    for budget_id in claim["claimed"]:
        log.info(
            "alert claimed: key=%s", alert_idempotency_key(budget_id, month.start)
        )

    async with pool.connection() as conn:
        cur = await conn.execute(_UNSENT, {"period": month.start})
        unsent = [r["budget_id"] for r in await cur.fetchall()]

    sent = failed = 0
    for budget_id in unsent:
        outcome = await _send_one(pool, sender, budget_id, month.start, app_base_url)
        if outcome is True:
            sent += 1
        elif outcome is False:
            failed += 1

    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO budget_alert_runs (id, last_run_at) VALUES (true, %s)"
            " ON CONFLICT (id) DO UPDATE SET last_run_at = EXCLUDED.last_run_at",
            (run_at,),
        )

    summary = RunSummary(
        evaluated=claim["evaluated"], claimed=len(claim["claimed"]), sent=sent, failed=failed
    )
    log.info(
        "over-budget check done: full=%s evaluated=%d claimed=%d sent=%d failed=%d",
        full,
        summary.evaluated,
        summary.claimed,
        summary.sent,
        summary.failed,
    )
    return summary


async def _send_one(
    pool: Pool, sender: EmailSender, budget_id: str, period: date, app_base_url: str
) -> bool | None:
    """True if sent, False if the send failed, None if the row was skipped
    (locked by another run, already sent, or no longer eligible). The row
    lock is held across the send."""
    key = alert_idempotency_key(budget_id, period)
    async with pool.connection() as conn:
        cur = await conn.execute(_LOCK_UNSENT, {"budget_id": budget_id, "period": period})
        row = await cur.fetchone()
        if row is None:
            return None
        message = build_message(
            to=row["email"],
            category_name=row["category_name"],
            period=period,
            spent_minor=row["spent_minor"],
            limit_minor=row["limit_minor"],
            app_base_url=app_base_url,
        )
        try:
            await sender.send(message, idempotency_key=key)
        except Exception as exc:  # any send failure must not fail the run
            log.warning("alert email not sent: key=%s error=%s", key, type(exc).__name__)
            return False
        await conn.execute(
            "UPDATE budget_alerts SET sent_at = now() WHERE budget_id = %s AND period = %s",
            (budget_id, period),
        )
    log.info("alert email sent: key=%s", key)
    return True


def format_minor(minor: int) -> str:
    """Like the app's `formatMinor` (src/lib/money.ts): "12.34", "-0.05"."""
    sign = "-" if minor < 0 else ""
    whole, cents = divmod(abs(minor), 100)
    return f"{sign}{whole}.{cents:02d}"


def build_message(
    *,
    to: str,
    category_name: str,
    period: date,
    spent_minor: int,
    limit_minor: int,
    app_base_url: str,
) -> EmailMessage:
    """English only (Q14). Amounts in the body, never in the subject."""
    month = period.strftime("%B %Y")
    return EmailMessage(
        to=to,
        subject=f"{category_name}: monthly budget exceeded",
        text=(
            f"You went over your {category_name} budget for {month}.\n"
            f"\n"
            f"Spent: {format_minor(spent_minor)}\n"
            f"Limit: {format_minor(limit_minor)}\n"
            f"\n"
            f"See your budgets: {app_base_url.rstrip('/')}{BUDGETS_PATH}\n"
        ),
    )


# Created on the first run, inside the worker's event loop, and kept for the
# life of the process.
_resources: tuple[Pool, EmailSender, str] | None = None


async def _worker_resources() -> tuple[Pool, EmailSender, str]:
    global _resources
    if _resources is None:
        email = EmailSettings()
        pool = create_pool(DatabaseSettings().database_url)
        await pool.open()
        _resources = (pool, make_sender(email), email.base_url)
    return _resources


@app.periodic(cron="* * * * *")
@app.task(name="check_over_budget", lock=TASK_LOCK, queueing_lock=TASK_LOCK)
async def check_over_budget(timestamp: int) -> None:
    """`timestamp` is Procrastinate's tick; the run uses its own start time."""
    pool, sender, base_url = await _worker_resources()
    await run_over_budget_check(
        pool, sender, clock=lambda: int(time.time()), app_base_url=base_url
    )
