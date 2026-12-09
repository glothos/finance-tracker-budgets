"""GET /budgets, GET /budgets/{id}, DELETE /budgets/{id}: spec E1, E4,
R4 (C4), R13 (C13), R19 (C18), R20 (C19), R21 (C20)."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from conftest import BUDGETS, Seed, assert_problem, auth, create_budget


def test_list_without_budgets_is_200_and_empty(api: TestClient, seed: Seed) -> None:
    user = seed.user()

    response = api.get(BUDGETS, headers=auth(user))

    assert response.status_code == 200
    assert response.json() == {"period": "2027-01-01", "max_budgets": 3, "budgets": []}


def test_list_returns_budgets_in_creation_order_with_period_and_limit(
    api: TestClient, seed: Seed
) -> None:
    user = seed.user()
    created = [
        create_budget(api, user, seed.category(user), limit).json()
        for limit in (300, 100, 200)
    ]

    response = api.get(BUDGETS, headers=auth(user, max_budgets=5))

    assert response.status_code == 200
    assert response.json() == {"period": "2027-01-01", "max_budgets": 5, "budgets": created}


def test_get_budget_by_id(api: TestClient, seed: Seed) -> None:
    user = seed.user()
    created = create_budget(api, user, seed.category(user), 4_200).json()

    response = api.get(f"{BUDGETS}/{created['id']}", headers=auth(user))

    assert response.status_code == 200
    assert response.json() == created


@pytest.mark.parametrize("budget_id", ["no-such-budget", "00000000-0000-0000-0000-000000000000"])
def test_get_unknown_budget_is_404(api: TestClient, seed: Seed, budget_id: str) -> None:
    response = api.get(f"{BUDGETS}/{budget_id}", headers=auth(seed.user()))

    assert_problem(response, 404, "budget_not_found")


def test_other_users_budget_is_invisible_and_untouchable(api: TestClient, seed: Seed) -> None:
    """R4: another user's budget is never listed, and reads/deletes of its id
    are 404 (not 403), identical to an id that does not exist."""
    user_a, user_b = seed.user(), seed.user()
    b_budget = create_budget(api, user_b, seed.category(user_b), 7_000).json()
    a_budget = create_budget(api, user_a, seed.category(user_a)).json()

    listed = api.get(BUDGETS, headers=auth(user_a)).json()["budgets"]
    get_foreign = api.get(f"{BUDGETS}/{b_budget['id']}", headers=auth(user_a))
    delete_foreign = api.delete(f"{BUDGETS}/{b_budget['id']}", headers=auth(user_a))
    get_missing = api.get(f"{BUDGETS}/missing", headers=auth(user_a))

    assert [b["id"] for b in listed] == [a_budget["id"]]
    for response in (get_foreign, delete_foreign):
        body = assert_problem(response, 404, "budget_not_found")
        assert {k: v for k, v in body.items() if k != "instance"} == {
            k: v for k, v in get_missing.json().items() if k != "instance"
        }
    assert api.get(f"{BUDGETS}/{b_budget['id']}", headers=auth(user_b)).json() == b_budget


def test_delete_budget_returns_204_and_second_delete_is_404(
    api: TestClient, seed: Seed
) -> None:
    user = seed.user()
    keep = create_budget(api, user, seed.category(user)).json()
    remove = create_budget(api, user, seed.category(user)).json()

    response = api.delete(f"{BUDGETS}/{remove['id']}", headers=auth(user))

    assert response.status_code == 204
    assert response.content == b""
    assert seed.budget_ids(user) == {keep["id"]}
    assert_problem(api.get(f"{BUDGETS}/{remove['id']}", headers=auth(user)), 404, "budget_not_found")
    assert_problem(
        api.delete(f"{BUDGETS}/{remove['id']}", headers=auth(user)), 404, "budget_not_found"
    )


def test_delete_budget_removes_alerts(api: TestClient, seed: Seed, db) -> None:
    """R21: alert history goes with the budget (FK cascade)."""
    user = seed.user()
    budget = create_budget(api, user, seed.category(user)).json()
    seed.alert(budget["id"], date(2027, 1, 1))

    assert api.delete(f"{BUDGETS}/{budget['id']}", headers=auth(user)).status_code == 204

    remaining = db.execute(
        "SELECT count(*) AS n FROM budget_alerts WHERE budget_id = %s", (budget["id"],)
    ).fetchone()
    assert remaining["n"] == 0


def test_multiple_orphans_coexist(api: TestClient, seed: Seed) -> None:
    """R13: NULL categories are distinct in the unique constraint."""
    user = seed.user()
    x, y = seed.category(user), seed.category(user)
    create_budget(api, user, x, max_budgets=None)
    create_budget(api, user, y, max_budgets=None)

    seed.delete_category(x)
    seed.delete_category(y)

    budgets = api.get(BUDGETS, headers=auth(user)).json()["budgets"]
    assert [b["category_id"] for b in budgets] == [None, None]


def test_category_delete_orphans_budget(api: TestClient, seed: Seed) -> None:
    """R19: the budget survives as an orphan with zeroed spending, and can
    still be read and removed (changing and reassigning an orphan:
    test_budgets_update.py)."""
    user = seed.user()
    category = seed.category(user)
    seed.transaction(user, category, -50_000, date(2027, 1, 10))
    budget = create_budget(api, user, category, 10_000).json()
    assert budget["over_budget"] is True

    seed.delete_category(category)

    orphan = {
        "id": budget["id"],
        "category_id": None,
        "limit_minor": 10_000,
        "spent_minor": 0,
        "remaining_minor": 10_000,
        "over_budget": False,
    }
    assert api.get(BUDGETS, headers=auth(user)).json()["budgets"] == [orphan]
    assert api.get(f"{BUDGETS}/{budget['id']}", headers=auth(user)).json() == orphan
    assert api.delete(f"{BUDGETS}/{budget['id']}", headers=auth(user)).status_code == 204


def test_user_delete_cascades_to_budgets_and_alerts(api: TestClient, seed: Seed, db) -> None:
    """R20: in the order hardDeleteUser uses; other users are untouched."""
    user_a, user_b = seed.user(), seed.user()
    a_budget = create_budget(api, user_a, seed.category(user_a)).json()
    seed.alert(a_budget["id"], date(2027, 1, 1))
    b_budget = create_budget(api, user_b, seed.category(user_b)).json()

    seed.delete_user(user_a)

    assert seed.budget_ids(user_a) == set()
    alerts = db.execute(
        "SELECT count(*) AS n FROM budget_alerts WHERE budget_id = %s", (a_budget["id"],)
    ).fetchone()
    assert alerts["n"] == 0
    assert seed.budget_ids(user_b) == {b_budget["id"]}
