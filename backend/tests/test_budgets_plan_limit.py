"""Plan limit from the token's `maxBudgets`: spec C14-C16, R16-R18.

The API never knows plan names; it enforces the number in the token.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient

from conftest import BUDGETS, Seed, assert_problem, auth, create_budget


def test_free_plan_limit_counts_orphans(api: TestClient, seed: Seed) -> None:
    """R16: 3 budgets, one an orphan, maxBudgets 3 -> the 4th is refused."""
    user = seed.user()
    orphaned = seed.category(user)
    create_budget(api, user, orphaned)
    create_budget(api, user, seed.category(user))
    create_budget(api, user, seed.category(user))
    seed.delete_category(orphaned)
    before = seed.budget_ids(user)

    response = create_budget(api, user, seed.category(user), max_budgets=3)

    body = assert_problem(response, 403, "budget_limit_reached")
    assert body["limit"] == 3
    assert body["detail"] == "Budget limit of 3 reached."
    assert "free" not in body["detail"].lower() and "pro" not in body["detail"].lower()
    assert seed.budget_ids(user) == before


RACERS = 6


def test_free_plan_limit_holds_under_concurrency(api: TestClient, seed: Seed) -> None:
    """R16, concurrent part: several creates for different categories racing
    for the last slot. Exactly one wins. (Spec R16 uses two; more racers make
    a missing lock fail reliably instead of occasionally.)"""
    user = seed.user()
    create_budget(api, user, seed.category(user))
    create_budget(api, user, seed.category(user))
    categories = [seed.category(user) for _ in range(RACERS)]
    barrier = Barrier(RACERS)

    def create(category: str):
        barrier.wait()
        return create_budget(api, user, category, max_budgets=3)

    with ThreadPoolExecutor(RACERS) as pool:
        responses = list(pool.map(create, categories))

    assert sorted(r.status_code for r in responses) == [201] + [403] * (RACERS - 1)
    assert len(seed.budget_ids(user)) == 3


def test_zero_max_budgets_refuses_every_create(api: TestClient, seed: Seed) -> None:
    user = seed.user()

    response = create_budget(api, user, seed.category(user), max_budgets=0)

    assert assert_problem(response, 403, "budget_limit_reached")["limit"] == 0
    assert seed.budget_ids(user) == set()


def test_null_max_budgets_has_no_budget_limit(api: TestClient, seed: Seed) -> None:
    """R17: `maxBudgets: null` means unlimited."""
    user = seed.user()
    for _ in range(3):
        seed.budget_row(user, seed.category(user), 1_000)

    created = [create_budget(api, user, seed.category(user), max_budgets=None) for _ in range(3)]

    assert [r.status_code for r in created] == [201, 201, 201]
    listing = api.get(BUDGETS, headers=auth(user, max_budgets=None)).json()
    assert listing["max_budgets"] is None
    assert len(listing["budgets"]) == 6


def test_downgraded_user_keeps_existing_budgets(api: TestClient, seed: Seed) -> None:
    """R18: 5 budgets from a Pro period, now maxBudgets 3. Reading and removing
    still work; only creating is refused."""
    user = seed.user()
    ids = [seed.budget_row(user, seed.category(user), 1_000) for _ in range(5)]
    headers = auth(user, max_budgets=3)

    listing = api.get(BUDGETS, headers=headers)
    one = api.get(f"{BUDGETS}/{ids[0]}", headers=headers)
    removed = api.delete(f"{BUDGETS}/{ids[0]}", headers=headers)
    create = create_budget(api, user, seed.category(user), max_budgets=3)

    assert listing.status_code == 200
    assert {b["id"] for b in listing.json()["budgets"]} == set(ids)
    assert one.status_code == 200
    assert removed.status_code == 204
    assert assert_problem(create, 403, "budget_limit_reached")["limit"] == 3
    assert seed.budget_ids(user) == set(ids[1:])


def test_removing_a_budget_frees_a_slot(api: TestClient, seed: Seed) -> None:
    user = seed.user()
    first = create_budget(api, user, seed.category(user), max_budgets=1).json()
    assert create_budget(api, user, seed.category(user), max_budgets=1).status_code == 403

    api.delete(f"{BUDGETS}/{first['id']}", headers=auth(user, max_budgets=1))

    assert create_budget(api, user, seed.category(user), max_budgets=1).status_code == 201


def test_limit_counts_only_the_users_own_budgets(api: TestClient, seed: Seed) -> None:
    user_a, user_b = seed.user(), seed.user()
    for _ in range(3):
        seed.budget_row(user_b, seed.category(user_b), 1_000)

    assert create_budget(api, user_a, seed.category(user_a), max_budgets=1).status_code == 201
