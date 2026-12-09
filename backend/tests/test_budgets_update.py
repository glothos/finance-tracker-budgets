"""PATCH /budgets/{id}: spec E3, R7/R12 (reassign parts), R14, R15, R18/R19
(change and reassign parts), C35 (alerts are never reset).

The response is the same `Budget` body as GET /budgets/{id}, with spent,
remaining and over_budget recomputed for the new limit or category.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import psycopg
import pytest
from fastapi.testclient import TestClient

from conftest import BUDGETS, Seed, assert_problem, auth, create_budget

THIS_MONTH = date(2027, 1, 1)  # NOW is 2027-01-15


def patch(api: TestClient, user: str, budget_id: str, body, *, max_budgets=3):
    return api.patch(
        f"{BUDGETS}/{budget_id}", json=body, headers=auth(user, max_budgets=max_budgets)
    )


def get(api: TestClient, user: str, budget_id: str) -> dict:
    response = api.get(f"{BUDGETS}/{budget_id}", headers=auth(user))
    assert response.status_code == 200, response.text
    return response.json()


def stored(db: psycopg.Connection, budget_id: str) -> dict:
    return db.execute(
        "SELECT category_id, limit_minor, created_at, updated_at FROM budgets WHERE id = %s",
        (budget_id,),
    ).fetchone()


def alerts(db: psycopg.Connection, budget_id: str) -> list[dict]:
    return db.execute(
        "SELECT period, spent_minor, limit_minor, created_at, sent_at FROM budget_alerts"
        " WHERE budget_id = %s ORDER BY period",
        (budget_id,),
    ).fetchall()


# --------------------------------------------------------------------------
# Changing the limit
# --------------------------------------------------------------------------


def test_patch_limit_returns_the_recomputed_budget_same_as_get(
    api: TestClient, seed: Seed
) -> None:
    user = seed.user()
    category = seed.category(user)
    seed.transaction(user, category, -7_000, date(2027, 1, 10))
    budget = create_budget(api, user, category, 10_000).json()
    assert budget["over_budget"] is False

    response = patch(api, user, budget["id"], {"limit_minor": 5_000})

    assert response.status_code == 200
    assert response.json() == {
        "id": budget["id"],
        "category_id": category,
        "limit_minor": 5_000,
        "spent_minor": 7_000,
        "remaining_minor": -2_000,
        "over_budget": True,
    }
    assert response.json() == get(api, user, budget["id"])


def test_raising_the_limit_clears_over_budget(api: TestClient, seed: Seed) -> None:
    user = seed.user()
    category = seed.category(user)
    seed.transaction(user, category, -12_000, date(2027, 1, 10))
    budget = create_budget(api, user, category, 10_000).json()

    body = patch(api, user, budget["id"], {"limit_minor": 20_000}).json()

    assert (body["remaining_minor"], body["over_budget"]) == (8_000, False)


def test_update_sets_updated_at(api: TestClient, seed: Seed, db) -> None:
    """R14: the table has no trigger, so the API sets updated_at."""
    user = seed.user()
    budget = create_budget(api, user, seed.category(user)).json()
    before = stored(db, budget["id"])

    patch(api, user, budget["id"], {"limit_minor": 12_345})

    after = stored(db, budget["id"])
    assert after["limit_minor"] == 12_345
    assert after["created_at"] == before["created_at"]
    assert after["updated_at"] > before["updated_at"]
    assert after["updated_at"] > after["created_at"]


# --------------------------------------------------------------------------
# Reassigning the category
# --------------------------------------------------------------------------


def test_patch_category_moves_the_budget_and_recomputes_spent(
    api: TestClient, seed: Seed
) -> None:
    user = seed.user()
    old, new = seed.category(user), seed.category(user)
    seed.transaction(user, old, -1_000, date(2027, 1, 10))
    seed.transaction(user, new, -9_000, date(2027, 1, 10))
    budget = create_budget(api, user, old, 5_000).json()

    response = patch(api, user, budget["id"], {"category_id": new})

    assert response.status_code == 200
    assert response.json() == {
        "id": budget["id"],
        "category_id": new,
        "limit_minor": 5_000,
        "spent_minor": 9_000,
        "remaining_minor": -4_000,
        "over_budget": True,
    }
    # The old category is free again.
    assert create_budget(api, user, old).status_code == 201


def test_patch_both_fields_at_once(api: TestClient, seed: Seed) -> None:
    user = seed.user()
    budget = create_budget(api, user, seed.category(user), 5_000).json()
    target = seed.category(user)

    body = patch(api, user, budget["id"], {"category_id": target, "limit_minor": 800}).json()

    assert (body["category_id"], body["limit_minor"]) == (target, 800)


def test_patch_to_its_own_category_is_200(api: TestClient, seed: Seed) -> None:
    user = seed.user()
    category = seed.category(user)
    budget = create_budget(api, user, category).json()

    response = patch(api, user, budget["id"], {"category_id": category})

    assert response.status_code == 200
    assert response.json()["category_id"] == category


def test_reassign_to_category_with_a_budget_is_409(api: TestClient, seed: Seed, db) -> None:
    """R12, reassign part: the budget keeps its category."""
    user = seed.user()
    x, y = seed.category(user), seed.category(user)
    create_budget(api, user, x)
    moving = create_budget(api, user, y).json()

    response = patch(api, user, moving["id"], {"category_id": x, "limit_minor": 1})

    assert_problem(response, 409, "budget_exists")
    row = stored(db, moving["id"])
    assert (row["category_id"], row["limit_minor"]) == (y, moving["limit_minor"])


def test_concurrent_reassigns_to_the_same_category_give_one_200_and_one_409(
    api: TestClient, seed: Seed
) -> None:
    user = seed.user()
    target = seed.category(user)
    ids = [create_budget(api, user, seed.category(user)).json()["id"] for _ in range(2)]
    barrier = Barrier(2)

    def move(budget_id: str):
        barrier.wait()
        return patch(api, user, budget_id, {"category_id": target})

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(move, ids))

    assert sorted(r.status_code for r in responses) == [200, 409]


def test_reassign_to_missing_or_foreign_category_is_404_and_indistinguishable(
    api: TestClient, seed: Seed, db
) -> None:
    """R7, reassign part."""
    user_a, user_b = seed.user(), seed.user()
    category = seed.category(user_a)
    budget = create_budget(api, user_a, category).json()

    foreign = patch(api, user_a, budget["id"], {"category_id": seed.category(user_b)})
    missing = patch(api, user_a, budget["id"], {"category_id": "no-such-category"})

    assert_problem(foreign, 404, "category_not_found")
    assert foreign.json() == missing.json()
    assert stored(db, budget["id"])["category_id"] == category


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({}, "body"),
        ({"category_id": None}, "category_id"),  # R15: a client cannot orphan a budget
        ({"limit_minor": None}, "limit_minor"),
        ({"limit_minor": 0}, "limit_minor"),
        ({"limit_minor": -1}, "limit_minor"),
        ({"limit_minor": 2_147_483_648}, "limit_minor"),
        ({"limit_minor": 10.0}, "limit_minor"),
        ({"limit_minor": "1000"}, "limit_minor"),
        ({"limit_minor": True}, "limit_minor"),
        ({"category_id": ""}, "category_id"),
        ({"limit_minor": 100, "id": "x"}, "id"),
        ({"limit_minor": 100, "user_id": "x"}, "user_id"),
        ([], "body"),
    ],
    ids=[
        "empty",
        "null-category",
        "null-limit",
        "zero",
        "negative",
        "above-int32",
        "float",
        "string",
        "bool",
        "empty-category",
        "unknown-id",
        "unknown-user-id",
        "array",
    ],
)
def test_patch_body_is_validated(api: TestClient, seed: Seed, db, body, field: str) -> None:
    user = seed.user()
    category = seed.category(user)
    budget = create_budget(api, user, category, 4_000).json()
    before = stored(db, budget["id"])

    response = patch(api, user, budget["id"], body)

    problem = assert_problem(response, 422, "validation_error")
    assert field in [e["field"] for e in problem["errors"]]
    assert stored(db, budget["id"]) == before


def test_patch_limit_at_the_int32_maximum_is_accepted(api: TestClient, seed: Seed) -> None:
    user = seed.user()
    budget = create_budget(api, user, seed.category(user)).json()

    response = patch(api, user, budget["id"], {"limit_minor": 2_147_483_647})

    assert response.status_code == 200
    assert response.json()["limit_minor"] == 2_147_483_647


# --------------------------------------------------------------------------
# Scoping, orphans, plan limit
# --------------------------------------------------------------------------


def test_patch_other_users_or_missing_budget_is_404(api: TestClient, seed: Seed, db) -> None:
    """R4: another user's budget is 404, identical to a missing one, and unchanged."""
    user_a, user_b = seed.user(), seed.user()
    b_budget = create_budget(api, user_b, seed.category(user_b), 7_000).json()
    before = stored(db, b_budget["id"])

    foreign = patch(api, user_a, b_budget["id"], {"limit_minor": 1})
    missing = patch(api, user_a, "no-such-budget", {"limit_minor": 1})

    assert_problem(foreign, 404, "budget_not_found")
    assert_problem(missing, 404, "budget_not_found")
    strip = lambda body: {k: v for k, v in body.items() if k != "instance"}  # noqa: E731
    assert strip(foreign.json()) == strip(missing.json())
    assert stored(db, b_budget["id"]) == before


def test_missing_budget_wins_over_missing_category(api: TestClient, seed: Seed) -> None:
    """The resource in the URL is checked first."""
    user = seed.user()

    response = patch(api, user, "no-such-budget", {"category_id": "no-such-category"})

    assert_problem(response, 404, "budget_not_found")


def test_orphan_can_be_reassigned_and_its_limit_changed(api: TestClient, seed: Seed) -> None:
    """R19, change and reassign parts."""
    user = seed.user()
    gone = seed.category(user)
    budget = create_budget(api, user, gone, 10_000).json()
    seed.delete_category(gone)

    changed = patch(api, user, budget["id"], {"limit_minor": 3_000})
    target = seed.category(user)
    seed.transaction(user, target, -500, date(2027, 1, 10))
    reassigned = patch(api, user, budget["id"], {"category_id": target})

    assert changed.status_code == 200
    assert changed.json()["category_id"] is None
    assert changed.json()["spent_minor"] == 0
    assert reassigned.status_code == 200
    assert reassigned.json()["category_id"] == target
    assert reassigned.json()["spent_minor"] == 500


def test_downgraded_user_can_change_and_reassign(api: TestClient, seed: Seed) -> None:
    """R18, change and reassign parts: the plan limit only blocks creating."""
    user = seed.user()
    ids = [seed.budget_row(user, seed.category(user), 1_000) for _ in range(5)]

    changed = patch(api, user, ids[0], {"limit_minor": 2_000}, max_budgets=3)
    reassigned = patch(api, user, ids[1], {"category_id": seed.category(user)}, max_budgets=3)
    unlimited = patch(api, user, ids[2], {"limit_minor": 3_000}, max_budgets=0)

    assert [r.status_code for r in (changed, reassigned, unlimited)] == [200, 200, 200]


# --------------------------------------------------------------------------
# Alerts: one email per budget per month still holds (C35)
# --------------------------------------------------------------------------


def test_changing_the_limit_never_resets_this_months_alert(
    api: TestClient, seed: Seed, db
) -> None:
    """An alert already claimed (and sent) this month stays exactly as it
    was: lowering or raising the limit, or going over again, does not delete,
    rewrite or re-arm it, so no second email can follow."""
    user = seed.user()
    category = seed.category(user)
    seed.transaction(user, category, -12_000, date(2027, 1, 10))
    budget = create_budget(api, user, category, 10_000).json()
    db.execute(
        "INSERT INTO budget_alerts (budget_id, period, spent_minor, limit_minor, sent_at)"
        " VALUES (%s, %s, 12000, 10000, now())",
        (budget["id"], THIS_MONTH),
    )
    before = alerts(db, budget["id"])

    raised = patch(api, user, budget["id"], {"limit_minor": 20_000})
    lowered = patch(api, user, budget["id"], {"limit_minor": 5_000})

    assert raised.json()["over_budget"] is False
    assert lowered.json()["over_budget"] is True
    assert alerts(db, budget["id"]) == before


def test_reassigning_never_resets_this_months_alert(api: TestClient, seed: Seed, db) -> None:
    """Same budget, same month: moving it to another category does not make
    it a new budget for alerting."""
    user = seed.user()
    budget = create_budget(api, user, seed.category(user)).json()
    seed.alert(budget["id"], THIS_MONTH)
    before = alerts(db, budget["id"])

    response = patch(api, user, budget["id"], {"category_id": seed.category(user)})

    assert response.status_code == 200
    assert alerts(db, budget["id"]) == before


def test_unsent_alert_is_left_for_the_retry(api: TestClient, seed: Seed, db) -> None:
    """A claimed alert whose send failed (sent_at NULL) is not touched either:
    the retry still sends it once (spec C30)."""
    user = seed.user()
    budget = create_budget(api, user, seed.category(user)).json()
    seed.alert(budget["id"], THIS_MONTH)
    before = alerts(db, budget["id"])
    assert before[0]["sent_at"] is None

    response = patch(api, user, budget["id"], {"limit_minor": 1})

    assert response.status_code == 200
    assert alerts(db, budget["id"]) == before


def test_patch_creates_no_alert_when_none_was_triggered(
    api: TestClient, seed: Seed, db
) -> None:
    """Going over through PATCH claims nothing by itself: no alert existed
    this month, so the over-budget check can still claim the single one."""
    user = seed.user()
    category = seed.category(user)
    seed.transaction(user, category, -7_000, date(2027, 1, 10))
    budget = create_budget(api, user, category, 10_000).json()

    over = patch(api, user, budget["id"], {"limit_minor": 5_000}).json()

    assert over["over_budget"] is True
    assert alerts(db, budget["id"]) == []
