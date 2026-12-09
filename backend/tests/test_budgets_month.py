"""The `month` query parameter on E1 (`GET /budgets`) and E1b
(`GET /budgets/{id}`): spec Q1 (decided), R23b-R23d.

`month=YYYY-MM` picks the calendar month that `spent_minor`,
`remaining_minor` and `over_budget` are computed for. Without it, the month
is the current UTC month from the injected clock. The web client sends the
browser's local month (`currentLocalMonth()` in `src/lib/budget-month.ts`),
the same month the dashboard shows.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from conftest import BUDGETS, Clock, Seed, assert_problem, auth, create_budget, make_token


def unix(day: date, hour: int = 0, minute: int = 0) -> int:
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC).timestamp())


def seed_three_months(seed: Seed, user: str, category: str) -> None:
    """December -1000, January -3000 (twice -1500), February -7000."""
    seed.transaction(user, category, -1_000, date(2026, 12, 31))
    seed.transaction(user, category, -1_500, date(2027, 1, 1))
    seed.transaction(user, category, -1_500, date(2027, 1, 31))
    seed.transaction(user, category, -7_000, date(2027, 2, 1))


def test_list_computes_spent_for_the_requested_month(api: TestClient, seed: Seed) -> None:
    """R23b: the clock is 2027-01-15 (conftest NOW); any month can be asked for."""
    user = seed.user()
    category = seed.category(user)
    seed_three_months(seed, user, category)
    create_budget(api, user, category, 5_000)

    for month, period, spent in (
        ("2026-12", "2026-12-01", 1_000),
        ("2027-01", "2027-01-01", 3_000),
        ("2027-02", "2027-02-01", 7_000),
        ("2027-03", "2027-03-01", 0),
    ):
        response = api.get(BUDGETS, params={"month": month}, headers=auth(user))

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["period"] == period
        [budget] = body["budgets"]
        assert budget["spent_minor"] == spent
        assert budget["remaining_minor"] == 5_000 - spent
        assert budget["over_budget"] is (spent > 5_000)


def test_read_computes_spent_for_the_requested_month(api: TestClient, seed: Seed) -> None:
    """R23b for E1b."""
    user = seed.user()
    category = seed.category(user)
    seed_three_months(seed, user, category)
    budget_id = create_budget(api, user, category, 5_000).json()["id"]

    december = api.get(f"{BUDGETS}/{budget_id}", params={"month": "2026-12"}, headers=auth(user))
    february = api.get(f"{BUDGETS}/{budget_id}", params={"month": "2027-02"}, headers=auth(user))

    assert december.status_code == 200, december.text
    assert december.json()["spent_minor"] == 1_000
    assert december.json()["over_budget"] is False
    assert february.status_code == 200, february.text
    assert february.json()["spent_minor"] == 7_000
    assert february.json()["remaining_minor"] == -2_000
    assert february.json()["over_budget"] is True


def test_without_month_the_current_utc_month_is_used(
    api: TestClient, seed: Seed, clock: Clock
) -> None:
    """R23c / Q1: at 2027-01-31 23:30 UTC a browser in UTC+1 is already in
    February; without `month` the API still answers for January (UTC), and
    with `month=2027-02` it answers for the browser's month."""
    user = seed.user()
    category = seed.category(user)
    seed_three_months(seed, user, category)
    budget_id = create_budget(api, user, category, 5_000).json()["id"]
    clock.now = unix(date(2027, 1, 31), hour=23, minute=30)
    headers = auth(user, now=clock.now)

    default_list = api.get(BUDGETS, headers=headers).json()
    default_read = api.get(f"{BUDGETS}/{budget_id}", headers=headers).json()
    local_list = api.get(BUDGETS, params={"month": "2027-02"}, headers=headers).json()
    local_read = api.get(
        f"{BUDGETS}/{budget_id}", params={"month": "2027-02"}, headers=headers
    ).json()

    assert default_list["period"] == "2027-01-01"
    assert default_list["budgets"][0]["spent_minor"] == 3_000
    assert default_read["spent_minor"] == 3_000
    assert local_list["period"] == "2027-02-01"
    assert local_list["budgets"][0]["spent_minor"] == 7_000
    assert local_read["spent_minor"] == 7_000


def test_month_does_not_change_which_budgets_are_listed(api: TestClient, seed: Seed) -> None:
    """A budget is not tied to a month: one created "now" is listed for any
    month, with the limit it has now."""
    user = seed.user()
    created = create_budget(api, user, seed.category(user), 4_200).json()

    body = api.get(BUDGETS, params={"month": "2020-06"}, headers=auth(user)).json()

    assert body["period"] == "2020-06-01"
    assert body["max_budgets"] == 3
    assert body["budgets"] == [created]  # no spending: identical to the create response


def test_post_and_patch_ignore_month_and_use_the_current_utc_month(
    api: TestClient, seed: Seed
) -> None:
    """`month` is only for reads. Writes answer for the current UTC month,
    and an unknown query parameter on them is ignored, not an error."""
    user = seed.user()
    category = seed.category(user)
    seed_three_months(seed, user, category)

    created = api.post(
        BUDGETS,
        params={"month": "2027-02"},
        json={"category_id": category, "limit_minor": 5_000},
        headers=auth(user),
    )
    updated = api.patch(
        f"{BUDGETS}/{created.json()['id']}",
        params={"month": "2027-02"},
        json={"limit_minor": 6_000},
        headers=auth(user),
    )

    assert created.status_code == 201, created.text
    assert created.json()["spent_minor"] == 3_000
    assert updated.status_code == 200, updated.text
    assert updated.json()["spent_minor"] == 3_000


@pytest.mark.parametrize(
    "month",
    [
        "",
        "2027",
        "2027-1",
        "2027-001",
        "27-01",
        "2027-00",
        "2027-13",
        "2027/01",
        "2027-01-01",
        " 2027-01",
        "2027-01 ",
        "0000-01",  # no year 0
        "9999-12",  # its end (first day of the next month) is not a date
        "+027-01",
        "２０２７-01",  # non-ASCII digits
        "abcd-ef",
    ],
)
def test_invalid_month_is_422(api: TestClient, seed: Seed, month: str) -> None:
    """R23d: same `validation_error` problem as a bad body, on field `month`."""
    user = seed.user()
    budget_id = create_budget(api, user, seed.category(user)).json()["id"]

    for path in (BUDGETS, f"{BUDGETS}/{budget_id}"):
        response = api.get(path, params={"month": month}, headers=auth(user))

        body = assert_problem(response, 422, "validation_error")
        assert [e["field"] for e in body["errors"]] == ["month"]


def test_boundary_years_are_accepted(api: TestClient, seed: Seed) -> None:
    user = seed.user()

    first = api.get(BUDGETS, params={"month": "0001-01"}, headers=auth(user))
    last = api.get(BUDGETS, params={"month": "9999-11"}, headers=auth(user))

    assert first.status_code == 200, first.text
    assert first.json()["period"] == "0001-01-01"
    assert last.status_code == 200, last.text
    assert last.json()["period"] == "9999-11-01"


def test_invalid_token_is_401_before_month_is_validated(api: TestClient, seed: Seed) -> None:
    """Authentication comes first: an unauthenticated caller learns nothing
    about the parameters."""
    response = api.get(
        BUDGETS,
        params={"month": "nope"},
        headers={"Authorization": f"Bearer {make_token()}x"},
    )

    assert_problem(response, 401, "unauthorized")


def test_unknown_budget_with_valid_month_is_404(api: TestClient, seed: Seed) -> None:
    user_a, user_b = seed.user(), seed.user()
    b_budget = create_budget(api, user_b, seed.category(user_b)).json()["id"]

    response = api.get(f"{BUDGETS}/{b_budget}", params={"month": "2027-01"}, headers=auth(user_a))

    assert_problem(response, 404, "budget_not_found")
