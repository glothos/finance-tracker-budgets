"""GET /export: spec E5 and *Compliance* (GDPR data export).

The export is what is stored: the user's budgets and their alert history,
stored columns only, no computed fields. Node's `collectUserExport` calls it
and adds the result to the export zip (ADR 0002). Alerts are joined through
`budgets` because `budget_alerts` has no `user_id` (G12).
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from conftest import BUDGETS, EXPORT, Seed, assert_problem, auth, create_budget

BUDGET_KEYS = {"id", "category_id", "limit_minor", "created_at", "updated_at"}
ALERT_KEYS = {"budget_id", "period", "spent_minor", "limit_minor", "created_at", "sent_at"}


def export(api: TestClient, user: str, **auth_kwargs: Any) -> dict[str, Any]:
    response = api.get(EXPORT, headers=auth(user, **auth_kwargs))
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json"
    return response.json()


def ts(value: str) -> datetime:
    """A timestamp from the export: ISO 8601 with an explicit offset."""
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None, value
    return parsed


def test_export_without_budgets_is_200_and_empty(api: TestClient, seed: Seed) -> None:
    assert export(api, seed.user()) == {"budgets": [], "budget_alerts": []}


def test_export_budget_has_stored_columns_only(
    api: TestClient, seed: Seed, db: psycopg.Connection
) -> None:
    """No computed fields (spent/remaining/over_budget/period) even when the
    category has spending this month, and no `user_id`."""
    user = seed.user()
    category = seed.category(user)
    seed.transaction(user, category, -15_000, date(2027, 1, 5))
    created = create_budget(api, user, category, 10_000).json()

    body = export(api, user)

    assert body["budget_alerts"] == []
    [budget] = body["budgets"]
    assert set(budget) == BUDGET_KEYS
    row = db.execute(
        "SELECT id, category_id, limit_minor, created_at, updated_at FROM budgets WHERE id = %s",
        (created["id"],),
    ).fetchone()
    assert budget["id"] == row["id"]
    assert budget["category_id"] == row["category_id"] == category
    assert budget["limit_minor"] == row["limit_minor"] == 10_000
    assert ts(budget["created_at"]) == row["created_at"]
    assert ts(budget["updated_at"]) == row["updated_at"]


def test_export_reflects_updates(api: TestClient, seed: Seed) -> None:
    user = seed.user()
    created = create_budget(api, user, seed.category(user), 10_000).json()
    response = api.patch(
        f"{BUDGETS}/{created['id']}", json={"limit_minor": 25_000}, headers=auth(user)
    )
    assert response.status_code == 200, response.text

    [budget] = export(api, user)["budgets"]

    assert budget["limit_minor"] == 25_000
    assert ts(budget["updated_at"]) > ts(budget["created_at"])


def test_export_includes_orphaned_budget(api: TestClient, seed: Seed) -> None:
    user = seed.user()
    category = seed.category(user)
    created = create_budget(api, user, category).json()
    seed.delete_category(category)

    [budget] = export(api, user)["budgets"]

    assert budget["id"] == created["id"]
    assert budget["category_id"] is None


def test_export_alert_has_stored_columns_only(
    api: TestClient, seed: Seed, db: psycopg.Connection
) -> None:
    user = seed.user()
    budget_id = seed.budget_row(user, seed.category(user), 5_000)
    sent_at = datetime(2026, 12, 3, 8, 30, tzinfo=UTC)
    seed.alert(budget_id, date(2026, 12, 1), spent_minor=7_500, limit_minor=5_000, sent_at=sent_at)
    seed.alert(budget_id, date(2027, 1, 1), spent_minor=6_000, limit_minor=5_000)

    alerts = export(api, user)["budget_alerts"]

    assert [set(a) for a in alerts] == [ALERT_KEYS, ALERT_KEYS]
    december, january = alerts
    assert december["budget_id"] == january["budget_id"] == budget_id
    assert december["period"] == "2026-12-01"
    assert december["spent_minor"] == 7_500
    assert december["limit_minor"] == 5_000
    assert ts(december["sent_at"]) == sent_at
    assert january["period"] == "2027-01-01"
    assert january["spent_minor"] == 6_000
    assert january["sent_at"] is None
    rows = db.execute(
        "SELECT created_at FROM budget_alerts WHERE budget_id = %s ORDER BY period",
        (budget_id,),
    ).fetchall()
    assert [ts(a["created_at"]) for a in alerts] == [r["created_at"] for r in rows]


def test_export_alert_spent_beyond_int32(api: TestClient, seed: Seed) -> None:
    """`spent_minor` is bigint (G1); it must come out as an exact integer."""
    user = seed.user()
    budget_id = seed.budget_row(user, seed.category(user), 5_000)
    seed.alert(budget_id, date(2027, 1, 1), spent_minor=3_000_000_000, limit_minor=5_000)

    [alert] = export(api, user)["budget_alerts"]

    assert alert["spent_minor"] == 3_000_000_000
    assert isinstance(alert["spent_minor"], int)


def test_export_orders_budgets_and_alerts(api: TestClient, seed: Seed) -> None:
    """Budgets by `created_at, id`; alerts by `period, budget_id`. Both orders
    are deterministic so two exports of the same data are identical."""
    user = seed.user()
    t0 = datetime(2026, 11, 1, tzinfo=UTC)
    def budget(budget_id: str, created_at: datetime) -> str:
        return seed.budget_row(
            user, seed.category(user), 100, budget_id=budget_id, created_at=created_at
        )

    late = budget("c-late", t0 + timedelta(days=1))
    tie_b = budget("b-tie", t0)
    tie_a = budget("a-tie", t0)
    for budget_id in (late, tie_b):
        for period in (date(2027, 1, 1), date(2026, 12, 1)):
            seed.alert(budget_id, period)

    body = export(api, user)

    assert [b["id"] for b in body["budgets"]] == [tie_a, tie_b, late]
    assert [(a["period"], a["budget_id"]) for a in body["budget_alerts"]] == [
        ("2026-12-01", tie_b),
        ("2026-12-01", late),
        ("2027-01-01", tie_b),
        ("2027-01-01", late),
    ]


def test_export_is_scoped_to_token_user(api: TestClient, seed: Seed) -> None:
    user_a, user_b = seed.user(), seed.user()
    a_budget = seed.budget_row(user_a, seed.category(user_a), 100)
    b_budget = seed.budget_row(user_b, seed.category(user_b), 200)
    seed.alert(a_budget, date(2027, 1, 1))
    seed.alert(b_budget, date(2027, 1, 1))

    a_export = export(api, user_a)
    b_export = export(api, user_b)

    assert [b["id"] for b in a_export["budgets"]] == [a_budget]
    assert [a["budget_id"] for a in a_export["budget_alerts"]] == [a_budget]
    assert [b["id"] for b in b_export["budgets"]] == [b_budget]
    assert [a["budget_id"] for a in b_export["budget_alerts"]] == [b_budget]


def test_export_omits_alerts_of_removed_budget(api: TestClient, seed: Seed) -> None:
    """G12: alert history goes with the budget (FK cascade)."""
    user = seed.user()
    keep = create_budget(api, user, seed.category(user)).json()["id"]
    gone = create_budget(api, user, seed.category(user)).json()["id"]
    seed.alert(keep, date(2027, 1, 1))
    seed.alert(gone, date(2027, 1, 1))

    assert api.delete(f"{BUDGETS}/{gone}", headers=auth(user)).status_code == 204
    body = export(api, user)

    assert [b["id"] for b in body["budgets"]] == [keep]
    assert [a["budget_id"] for a in body["budget_alerts"]] == [keep]


def test_export_ignores_max_budgets(api: TestClient, seed: Seed) -> None:
    """The plan limit only blocks creating. A downgraded user over the limit
    still gets every budget in the export."""
    user = seed.user()
    ids = {seed.budget_row(user, seed.category(user), 100) for _ in range(4)}

    body = export(api, user, max_budgets=0)

    assert {b["id"] for b in body["budgets"]} == ids


def test_export_works_during_deletion_grace_period(
    api: TestClient, seed: Seed, db: psycopg.Connection
) -> None:
    """Users in the grace period can still sign in and export (Q11 only
    suppresses emails)."""
    user = seed.user()
    budget_id = seed.budget_row(user, seed.category(user), 100)
    db.execute(
        "UPDATE users SET deletion_requested_at = now() WHERE id = %s", (user,)
    )

    assert [b["id"] for b in export(api, user)["budgets"]] == [budget_id]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_export_rejects_other_methods(api: TestClient, seed: Seed, method: str) -> None:
    user = seed.user()
    budget_id = seed.budget_row(user, seed.category(user), 100)

    response = api.request(method, EXPORT, headers=auth(user))

    assert_problem(response, 405, "method_not_allowed")
    assert seed.budget_ids(user) == {budget_id}


def test_export_section_for_two_users_is_complete_and_isolated(api: TestClient, seed: Seed) -> None:
    """User A: two budgets (different limits) and one sent alert. User B has
    budgets and alerts too, including on the same period. A's export is
    exactly A's rows, every stored value, and nothing of B's."""
    user_a, user_b = seed.user(), seed.user()
    t0 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    groceries = seed.category(user_a, name="Groceries")
    transport = seed.category(user_a, name="Transport")
    a_groceries = seed.budget_row(user_a, groceries, 50_000, budget_id="a-1", created_at=t0)
    a_transport = seed.budget_row(
        user_a, transport, 12_000, budget_id="a-2", created_at=t0 + timedelta(hours=1)
    )
    sent_at = datetime(2026, 12, 20, 8, 1, tzinfo=UTC)
    seed.alert(
        a_groceries, date(2026, 12, 1), spent_minor=60_000, limit_minor=50_000, sent_at=sent_at
    )

    b_budget = seed.budget_row(
        user_b, seed.category(user_b), 99_000, budget_id="b-1", created_at=t0
    )
    seed.alert(
        b_budget, date(2026, 12, 1), spent_minor=123_456, limit_minor=99_000, sent_at=sent_at
    )
    seed.alert(b_budget, date(2027, 1, 1), spent_minor=100_000, limit_minor=99_000)

    body = export(api, user_a)

    assert set(body) == {"budgets", "budget_alerts"}
    budgets = [
        {**b, "created_at": ts(b["created_at"]), "updated_at": ts(b["updated_at"])}
        for b in body["budgets"]
    ]
    assert budgets == [
        {
            "id": a_groceries,
            "category_id": groceries,
            "limit_minor": 50_000,
            "created_at": t0,
            "updated_at": t0,
        },
        {
            "id": a_transport,
            "category_id": transport,
            "limit_minor": 12_000,
            "created_at": t0 + timedelta(hours=1),
            "updated_at": t0 + timedelta(hours=1),
        },
    ]
    [alert] = body["budget_alerts"]
    assert set(alert) == ALERT_KEYS
    assert {k: alert[k] for k in ("budget_id", "period", "spent_minor", "limit_minor")} == {
        "budget_id": a_groceries,
        "period": "2026-12-01",
        "spent_minor": 60_000,
        "limit_minor": 50_000,
    }
    assert ts(alert["sent_at"]) == sent_at
    ts(alert["created_at"])

    # Nothing of B's anywhere in A's response.
    raw = json.dumps(body)
    for leaked in (user_b, b_budget, "99000", "123456"):
        assert leaked not in raw
    assert [b["id"] for b in export(api, user_b)["budgets"]] == [b_budget]
