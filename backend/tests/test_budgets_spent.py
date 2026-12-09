"""Spent amount and money format: spec "Spent amount", R22-R26 (C22-C26).

Money is integer minor units in every response, the same as
`transactions.amount_minor`: spending is stored negative and reported as a
positive `spent_minor`.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from fastapi.testclient import TestClient

from conftest import BUDGETS, Clock, Seed, auth, create_budget


def unix(day: date, hour: int = 0, minute: int = 0) -> int:
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC).timestamp())


def only_budget(api: TestClient, user: str, now: int | None = None) -> dict:
    headers = auth(user) if now is None else auth(user, now=now)
    budgets = api.get(BUDGETS, headers=headers).json()["budgets"]
    assert len(budgets) == 1
    return budgets[0]


def test_income_and_refunds_do_not_reduce_spent(api: TestClient, seed: Seed) -> None:
    """R22."""
    user = seed.user()
    category = seed.category(user)
    for amount in (-5_000, -2_500, 3_000, 100_000):
        seed.transaction(user, category, amount, date(2027, 1, 5))
    create_budget(api, user, category, 10_000)

    assert only_budget(api, user)["spent_minor"] == 7_500


def test_spent_covers_only_current_month(api: TestClient, seed: Seed, clock: Clock) -> None:
    """R23: the window is the calendar month; it resets with no write."""
    user = seed.user()
    category = seed.category(user)
    for day in (date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 31), date(2027, 1, 1)):
        seed.transaction(user, category, -1_000, day)
    clock.now = unix(date(2026, 12, 15))
    api.post(
        BUDGETS,
        json={"category_id": category, "limit_minor": 5_000},
        headers=auth(user, now=clock.now),
    )

    december = api.get(BUDGETS, headers=auth(user, now=clock.now)).json()
    assert december["period"] == "2026-12-01"
    assert december["budgets"][0]["spent_minor"] == 2_000

    clock.now = unix(date(2027, 1, 1))
    january = api.get(BUDGETS, headers=auth(user, now=clock.now)).json()
    assert january["period"] == "2027-01-01"
    assert january["budgets"][0]["spent_minor"] == 1_000


def test_month_is_decided_in_utc_not_the_database_timezone(
    api: TestClient, seed: Seed, clock: Clock
) -> None:
    """Spec Q1 / general rules: the dev database runs America/Sao_Paulo. At
    01:00 UTC on the 1st it is still the previous day there; the API must
    already be in the new month."""
    user = seed.user()
    category = seed.category(user)
    seed.transaction(user, category, -1_000, date(2027, 1, 31))
    seed.transaction(user, category, -7_000, date(2027, 2, 1))
    clock.now = unix(date(2027, 2, 1), hour=1)
    headers = auth(user, now=clock.now)
    api.post(BUDGETS, json={"category_id": category, "limit_minor": 5_000}, headers=headers)

    listing = api.get(BUDGETS, headers=headers).json()

    assert listing["period"] == "2027-02-01"
    assert listing["budgets"][0]["spent_minor"] == 7_000


def test_parent_budget_includes_descendants_only_own_and_survives_cycles(
    api: TestClient, seed: Seed
) -> None:
    """R24."""
    user_a, user_b = seed.user(), seed.user()
    parent = seed.category(user_a, name="Parent")
    child = seed.category(user_a, parent_id=parent, name="Child")
    grandchild = seed.category(user_a, parent_id=child, name="Grandchild")
    sibling = seed.category(user_a, name="Sibling")
    for category in (parent, child, grandchild, sibling):
        seed.transaction(user_a, category, -100, date(2027, 1, 2))
    create_budget(api, user_a, parent, 10_000)

    assert only_budget(api, user_a)["spent_minor"] == 300

    # Another user's category claiming A's Parent as its parent, and one of
    # A's categories hanging below that foreign category. The walk must stop
    # at the foreign row: A's "Hidden" is not in A's own Parent tree.
    intruder = seed.category(user_b, parent_id=parent)
    seed.transaction(user_b, intruder, -999, date(2027, 1, 2))
    hidden = seed.category(user_a, parent_id=intruder, name="Hidden")
    seed.transaction(user_a, hidden, -50, date(2027, 1, 2))
    assert only_budget(api, user_a)["spent_minor"] == 300

    # A cycle: Parent's parent is Grandchild.
    seed.set_parent(parent, grandchild)
    assert only_budget(api, user_a)["spent_minor"] == 300


def test_child_spending_counts_in_both_parent_and_child_budgets(
    api: TestClient, seed: Seed
) -> None:
    """Spec Q2 default: budgets are independent."""
    user = seed.user()
    parent = seed.category(user)
    child = seed.category(user, parent_id=parent)
    seed.transaction(user, child, -400, date(2027, 1, 9))
    create_budget(api, user, parent)
    create_budget(api, user, child)

    budgets = api.get(BUDGETS, headers=auth(user)).json()["budgets"]

    assert [b["spent_minor"] for b in budgets] == [400, 400]


def test_only_the_users_own_transactions_count(api: TestClient, seed: Seed) -> None:
    user_a, user_b = seed.user(), seed.user()
    category = seed.category(user_a)
    # A row that points at A's category but belongs to B (no FK prevents it).
    seed.transaction(user_b, category, -5_000, date(2027, 1, 9))
    create_budget(api, user_a, category)

    assert only_budget(api, user_a)["spent_minor"] == 0


def test_uncategorized_transactions_are_not_counted(api: TestClient, seed: Seed) -> None:
    """R25."""
    user = seed.user()
    category = seed.category(user)
    seed.transaction(user, None, -900, date(2027, 1, 9))
    seed.transaction(user, category, -100, date(2027, 1, 9))
    create_budget(api, user, category)

    assert only_budget(api, user)["spent_minor"] == 100


def test_over_budget_is_strictly_greater_than_limit(api: TestClient, seed: Seed) -> None:
    """R26."""
    user = seed.user()
    category = seed.category(user)
    seed.transaction(user, category, -10_000, date(2027, 1, 9))
    create_budget(api, user, category, 10_000)

    at_limit = only_budget(api, user)
    seed.transaction(user, category, -1, date(2027, 1, 9))
    over = only_budget(api, user)

    assert (at_limit["remaining_minor"], at_limit["over_budget"]) == (0, False)
    assert (over["remaining_minor"], over["over_budget"]) == (-1, True)


def test_money_is_integer_minor_units_like_transactions(api: TestClient, seed: Seed) -> None:
    """Amounts are JSON integers in minor units (grosze/cents), never floats
    or strings; spent is the sum of `-amount_minor` and may exceed the 32-bit
    range of a single transaction or limit (Postgres SUM -> bigint)."""
    user = seed.user()
    category = seed.category(user)
    for _ in range(3):
        seed.transaction(user, category, -2_000_000_000, date(2027, 1, 9))
    seed.transaction(user, category, -1, date(2027, 1, 9))

    created = create_budget(api, user, category, 1_999)
    raw = created.text

    body = created.json()
    assert body["limit_minor"] == 1_999
    assert body["spent_minor"] == 6_000_000_001
    assert body["remaining_minor"] == 1_999 - 6_000_000_001
    for key in ("limit_minor", "spent_minor", "remaining_minor"):
        assert type(body[key]) is int
    assert '"spent_minor":6000000001' in raw.replace(" ", "")
    assert "." not in raw.split('"spent_minor":')[1].split(",")[0]
