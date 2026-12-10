"""Cross-cutting HTTP behavior of the budgets endpoints: authentication on
every endpoint (R1, R3, R3b), problem documents (R33, C33) and CORS."""

from __future__ import annotations

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from conftest import (
    APP_ORIGIN,
    BUDGETS,
    EXPORT,
    Clock,
    Seed,
    api_settings,
    assert_problem,
    auth,
    create_budget,
)
from finance_backend.app import create_app
from finance_backend.auth import get_clock

ENDPOINTS = [
    ("GET", BUDGETS, None),
    ("POST", BUDGETS, {"category_id": "c", "limit_minor": 100}),
    ("GET", f"{BUDGETS}/some-id", None),
    ("PATCH", f"{BUDGETS}/some-id", {"limit_minor": 100}),
    ("DELETE", f"{BUDGETS}/some-id", None),
    ("GET", EXPORT, None),
]


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
def test_budget_endpoints_require_a_token(
    api: TestClient, seed: Seed, method: str, path: str, body
) -> None:
    """R1 on every budgets endpoint: no header, garbage, foreign token."""
    user = seed.user()
    for headers in ({}, {"Authorization": "Bearer garbage"}, auth(user, now=0)):
        response = api.request(method, path, json=body, headers=headers)
        assert_problem(response, 401, "unauthorized")
        assert response.headers["www-authenticate"] == "Bearer"
    assert seed.budget_ids(user) == set()


def test_create_with_token_for_deleted_user_is_401(api: TestClient, seed: Seed) -> None:
    """R3 against the real users table."""
    user = seed.user()
    category = seed.category(user)
    headers = auth(user)
    assert api.get(BUDGETS, headers=headers).status_code == 200

    seed.delete_user(user)

    response = api.post(
        BUDGETS, json={"category_id": category, "limit_minor": 100}, headers=headers
    )
    assert_problem(response, 401, "unauthorized")
    assert_problem(api.get(EXPORT, headers=headers), 401, "unauthorized")


def test_stale_session_version_is_401_on_budget_endpoints(
    api: TestClient, seed: Seed, db
) -> None:
    """R3b against the real users table."""
    user = seed.user()
    headers = auth(user)
    assert api.get(BUDGETS, headers=headers).status_code == 200

    db.execute("UPDATE users SET session_version = session_version + 1 WHERE id = %s", (user,))

    assert_problem(api.get(BUDGETS, headers=headers), 401, "unauthorized")
    assert_problem(api.get(EXPORT, headers=headers), 401, "unauthorized")
    assert api.get(BUDGETS, headers=auth(user, sv=1)).status_code == 200
    assert api.get(EXPORT, headers=auth(user, sv=1)).status_code == 200


def test_unknown_path_and_method_are_problem_documents(api: TestClient, seed: Seed) -> None:
    user = seed.user()

    assert_problem(api.get("/budgets-api/v1/nope", headers=auth(user)), 404, "not_found")
    assert_problem(api.put(BUDGETS, headers=auth(user)), 405, "method_not_allowed")
    assert_problem(api.patch(BUDGETS, headers=auth(user)), 405, "method_not_allowed")


def test_unhandled_exception_is_500_without_internals(
    database_url: str, clock: Clock, seed: Seed
) -> None:
    app = create_app(api_settings(database_url))
    app.dependency_overrides[get_clock] = lambda: clock
    boom = APIRouter()

    @boom.get("/budgets-api/v1/boom")
    async def _boom() -> None:
        raise RuntimeError("SELECT secret FROM internals")

    app.include_router(boom)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/budgets-api/v1/boom")

    body = assert_problem(response, 500, "internal_error")
    assert "SELECT" not in response.text
    assert "Traceback" not in response.text
    assert "RuntimeError" not in response.text
    assert body["detail"] == "Internal server error."


def test_every_error_response_is_problem_json_with_error_and_code(
    api: TestClient, seed: Seed
) -> None:
    """R33 for the errors these endpoints produce. None uses FastAPI's default
    `{"detail": ...}` shape."""
    user = seed.user()
    category = seed.category(user)
    create_budget(api, user, category)
    responses = {
        "unauthorized": api.get(BUDGETS),
        "validation_error": api.post(BUDGETS, json={}, headers=auth(user)),
        "category_not_found": create_budget(api, user, "missing"),
        "budget_exists": create_budget(api, user, category),
        "budget_limit_reached": create_budget(api, user, seed.category(user), max_budgets=1),
        "budget_not_found": api.delete(f"{BUDGETS}/missing", headers=auth(user)),
        "not_found": api.get("/nope"),
        "method_not_allowed": api.post(EXPORT, headers=auth(user)),
    }
    for code, response in {
        "unauthorized": api.get(EXPORT),
    }.items():
        body = assert_problem(response, response.status_code, code)
        assert not isinstance(body["detail"], list)
    for code, response in responses.items():
        body = assert_problem(response, response.status_code, code)
        assert not isinstance(body["detail"], list)


# --------------------------------------------------------------------------
# CORS: CORS_ORIGINS, no credentials
# --------------------------------------------------------------------------


def test_cors_preflight_allows_the_configured_origin(api: TestClient) -> None:
    response = api.options(
        BUDGETS,
        headers={
            "Origin": APP_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization, content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == APP_ORIGIN
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "PATCH" in response.headers["access-control-allow-methods"]
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed_headers and "content-type" in allowed_headers
    assert "access-control-allow-credentials" not in response.headers


def test_cors_simple_response_carries_origin_without_credentials(
    api: TestClient, seed: Seed
) -> None:
    user = seed.user()

    response = api.get(BUDGETS, headers={**auth(user), "Origin": APP_ORIGIN})

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == APP_ORIGIN
    assert "access-control-allow-credentials" not in response.headers


def test_cors_error_responses_also_carry_the_origin(api: TestClient) -> None:
    """Otherwise the browser hides the 401 body from the client code."""
    response = api.get(BUDGETS, headers={"Origin": APP_ORIGIN})

    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == APP_ORIGIN


def test_cors_rejects_other_origins(api: TestClient) -> None:
    preflight = api.options(
        BUDGETS,
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    simple = api.get(BUDGETS, headers={"Origin": "https://evil.example"})

    assert preflight.status_code == 400
    assert "access-control-allow-origin" not in preflight.headers
    assert "access-control-allow-origin" not in simple.headers


def test_routing_errors_come_before_the_token(api: TestClient, seed: Seed) -> None:
    """Spec "Order of checks", step 1: no token needed for 404/405."""
    assert_problem(api.get("/budgets-api/v1/nope"), 404, "not_found")
    assert_problem(api.put(BUDGETS), 405, "method_not_allowed")
    assert_problem(api.post(f"{BUDGETS}/me", headers=auth(seed.user())), 405, "method_not_allowed")


@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_malformed_json_is_422_even_without_a_valid_token(
    api: TestClient, seed: Seed, method: str
) -> None:
    """Spec "Order of checks", step 2 (known exception to "401 first"):
    FastAPI parses the JSON body before it runs the token dependency."""
    path = BUDGETS if method == "POST" else f"{BUDGETS}/some-id"
    headers = {"Authorization": "Bearer garbage", "Content-Type": "application/json"}
    response = api.request(method, path, content=b"{", headers=headers)
    assert_problem(response, 422, "validation_error")


def test_post_error_precedence(api: TestClient, seed: Seed) -> None:
    """Spec "Order of checks", steps 3-5 on POST /budgets."""
    user = seed.user()
    category = seed.category(user)
    create_budget(api, user, category, 100)
    at_limit = auth(user, max_budgets=1)

    # Token before fields.
    response = api.post(BUDGETS, json={"limit_minor": -1}, headers={"Authorization": "Bearer x"})
    assert_problem(response, 401, "unauthorized")
    # Fields before the category.
    response = api.post(BUDGETS, json={"category_id": "nope", "limit_minor": 0}, headers=at_limit)
    assert_problem(response, 422, "validation_error")
    # Category before the plan limit.
    response = api.post(BUDGETS, json={"category_id": "nope", "limit_minor": 5}, headers=at_limit)
    assert_problem(response, 404, "category_not_found")
    # Plan limit before the duplicate.
    response = api.post(BUDGETS, json={"category_id": category, "limit_minor": 5}, headers=at_limit)
    assert_problem(response, 403, "budget_limit_reached")
    # Under the limit, the duplicate.
    response = api.post(BUDGETS, json={"category_id": category, "limit_minor": 5}, headers=auth(user))
    assert_problem(response, 409, "budget_exists")


def test_budgets_me_is_reserved(api: TestClient, seed: Seed) -> None:
    """GET /budgets/me is the token echo; PATCH and DELETE on it address a
    budget with id "me", which never exists (ids are UUIDs)."""
    user = seed.user()
    assert api.get(f"{BUDGETS}/me", headers=auth(user)).json() == {
        "user_id": user,
        "max_budgets": 3,
    }
    assert_problem(api.delete(f"{BUDGETS}/me", headers=auth(user)), 404, "budget_not_found")
    response = api.patch(f"{BUDGETS}/me", json={"limit_minor": 5}, headers=auth(user))
    assert_problem(response, 404, "budget_not_found")
