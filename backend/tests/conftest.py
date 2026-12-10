"""Shared fixtures for the Budgets API tests.

Tokens are minted here with the standard library only (hmac + base64), not
with the JWT code under test, so the tests can build any malformed token and
do not trust the implementation to produce its own inputs.

Two kinds of app fixture:

- `client`: token tests. `users` is an in-memory fake (`FakeUserStore`) and
  nothing touches a database.
- `api`: budgets endpoint tests. A real Postgres database created for this
  pytest session (`testdb.py`, never the dev database, ADR 0001), with the
  Drizzle and then the Python migrations applied. Rows the API reads but does
  not own (`users`, `categories`, `accounts`, `transactions`) are inserted with
  `seed`, the way the Node app writes them. Every test creates its own users,
  so tests never see each other's rows.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

import testdb
from finance_backend.app import create_app
from finance_backend.auth import get_clock, get_token_secret, get_user_store
from finance_backend.settings import Settings

SECRET = "test-secret-that-is-at-least-32-characters-long"
NOW = 1_800_000_000  # fixed clock, seconds
ME = "/budgets-api/v1/budgets/me"
BUDGETS = "/budgets-api/v1/budgets"
EXPORT = "/budgets-api/v1/export"
APP_ORIGIN = "http://localhost:3000"

_DIGESTS = {"HS256": hashlib.sha256, "HS384": hashlib.sha384, "HS512": hashlib.sha512}


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def b64url_json(value: Any) -> str:
    return b64url(json.dumps(value, separators=(",", ":")).encode())


def sign(signing_input: str, *, secret: str = SECRET, alg: str = "HS256") -> str:
    digest = _DIGESTS[alg]
    return b64url(hmac.new(secret.encode(), signing_input.encode(), digest).digest())


def valid_claims(**overrides: Any) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "iss": "finance-tracker-web",
        "aud": "budgets-api",
        "sub": "user-a",
        "maxBudgets": 3,
        "sv": 0,
        "iat": NOW,
        "exp": NOW + 300,
    }
    claims.update(overrides)
    return claims


def make_token(
    claims: dict[str, Any] | None = None,
    *,
    header: dict[str, Any] | None = None,
    secret: str = SECRET,
    sign_alg: str = "HS256",
) -> str:
    """A compact JWS. `header` replaces the default header entirely;
    `sign_alg` is the HMAC actually used, independent of the header's `alg`."""
    head = b64url_json(header if header is not None else {"alg": "HS256", "typ": "JWT"})
    body = b64url_json(claims if claims is not None else valid_claims())
    signing_input = f"{head}.{body}"
    return f"{signing_input}.{sign(signing_input, secret=secret, alg=sign_alg)}"


def without(claim: str) -> dict[str, Any]:
    claims = valid_claims()
    del claims[claim]
    return claims


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class FakeUserStore:
    """Stands in for `users`: id -> session_version. Records every lookup."""

    def __init__(self) -> None:
        self.session_versions: dict[str, int] = {}
        self.lookups: list[str] = []

    async def get_session_version(self, user_id: str) -> int | None:
        self.lookups.append(user_id)
        return self.session_versions.get(user_id)


@pytest.fixture
def users() -> FakeUserStore:
    store = FakeUserStore()
    store.session_versions["user-a"] = 0
    return store


# Token tests never open a database: no lifespan runs and the user store is
# replaced, so this URL is never connected to.
UNUSED_DATABASE_URL = "postgres://unused@127.0.0.1:1/unused"


def token_test_app(users: FakeUserStore) -> Any:
    app = create_app(api_settings(UNUSED_DATABASE_URL))
    app.dependency_overrides[get_token_secret] = lambda: SECRET
    app.dependency_overrides[get_clock] = lambda: (lambda: NOW)
    app.dependency_overrides[get_user_store] = lambda: users
    return app


@pytest.fixture
def client(users: FakeUserStore) -> TestClient:
    return TestClient(token_test_app(users))


# ---------------------------------------------------------------------------
# Real database: the budgets endpoint tests
# ---------------------------------------------------------------------------


def new_id() -> str:
    # Ids are text UUIDs generated in application code, like crypto.randomUUID().
    return str(uuid.uuid4())


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    url = testdb.create_test_database()
    try:
        yield url
    finally:
        testdb.drop_test_database(url)


@pytest.fixture
def db(database_url: str) -> Iterator[psycopg.Connection]:
    """Autocommit connection for seeding and inspecting rows directly."""
    with psycopg.connect(database_url, autocommit=True, row_factory=dict_row) as conn:
        yield conn


class Seed:
    """Inserts rows into the TS-owned tables the way the Node app does.

    Only the columns that are NOT NULL without a default are set, plus what
    the test is about, so the fixtures stay in step with `drizzle/`.
    """

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn
        self._accounts: dict[str, str] = {}

    def user(
        self, *, email: str | None = None, verified: bool = True, session_version: int = 0
    ) -> str:
        user_id = new_id()
        self.conn.execute(
            "INSERT INTO users (id, username, email, email_verified_at, password_hash,"
            " session_version) VALUES (%s, %s, %s, CASE WHEN %s THEN now() END, %s, %s)",
            (
                user_id,
                f"user-{user_id}",
                email or f"{user_id}@example.test",
                verified,
                "not-a-real-hash",
                session_version,
            ),
        )
        return user_id

    def category(self, user_id: str, *, parent_id: str | None = None, name: str = "Cat") -> str:
        category_id = new_id()
        self.conn.execute(
            "INSERT INTO categories (id, user_id, name, parent_id) VALUES (%s, %s, %s, %s)",
            (category_id, user_id, name, parent_id),
        )
        return category_id

    def account(self, user_id: str) -> str:
        if user_id not in self._accounts:
            account_id = new_id()
            self.conn.execute(
                "INSERT INTO accounts (id, user_id, name) VALUES (%s, %s, 'Main')",
                (account_id, user_id),
            )
            self._accounts[user_id] = account_id
        return self._accounts[user_id]

    def transaction(
        self, user_id: str, category_id: str | None, amount_minor: int, on: date
    ) -> str:
        """`amount_minor` as Node stores it: negative = spending."""
        transaction_id = new_id()
        self.conn.execute(
            "INSERT INTO transactions (id, user_id, account_id, date, amount_minor,"
            " category_id) VALUES (%s, %s, %s, %s, %s, %s)",
            (transaction_id, user_id, self.account(user_id), on, amount_minor, category_id),
        )
        return transaction_id

    def set_parent(self, category_id: str, parent_id: str | None) -> None:
        self.conn.execute(
            "UPDATE categories SET parent_id = %s WHERE id = %s", (parent_id, category_id)
        )

    def delete_category(self, category_id: str) -> None:
        """What `deleteCategory` does: clear transactions, then delete the row."""
        self.conn.execute(
            "UPDATE transactions SET category_id = NULL WHERE category_id = %s",
            (category_id,),
        )
        self.conn.execute("DELETE FROM categories WHERE id = %s", (category_id,))

    def delete_user(self, user_id: str) -> None:
        """What `hardDeleteUser` does, in its order: dependents, then the user."""
        for table in ("transactions", "accounts", "categories"):
            self.conn.execute(f"DELETE FROM {table} WHERE user_id = %s", (user_id,))
        self.conn.execute("DELETE FROM users WHERE id = %s", (user_id,))

    def budget_row(
        self,
        user_id: str,
        category_id: str | None,
        limit_minor: int,
        *,
        budget_id: str | None = None,
        created_at: datetime | None = None,
    ) -> str:
        """A budget inserted directly, bypassing the plan limit (e.g. a user who
        created them while on Pro, then downgraded). `created_at` defaults to
        the column default (now())."""
        budget_id = budget_id or new_id()
        self.conn.execute(
            "INSERT INTO budgets (id, user_id, category_id, limit_minor, created_at,"
            " updated_at) VALUES (%s, %s, %s, %s, COALESCE(%s, now()), COALESCE(%s, now()))",
            (budget_id, user_id, category_id, limit_minor, created_at, created_at),
        )
        return budget_id

    def alert(
        self,
        budget_id: str,
        period: date,
        *,
        spent_minor: int = 1,
        limit_minor: int = 1,
        sent_at: datetime | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO budget_alerts (budget_id, period, spent_minor, limit_minor, sent_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            (budget_id, period, spent_minor, limit_minor, sent_at),
        )

    def budget_ids(self, user_id: str) -> set[str]:
        rows = self.conn.execute(
            "SELECT id FROM budgets WHERE user_id = %s", (user_id,)
        ).fetchall()
        return {r["id"] for r in rows}


@pytest.fixture
def seed(db: psycopg.Connection) -> Seed:
    return Seed(db)


class Clock:
    """The one injectable clock (Unix seconds). Tests move it."""

    def __init__(self, now: int) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock(NOW)


def api_settings(database_url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": database_url,
        "budgets_token_secret": SECRET,
        "cors_origins": [APP_ORIGIN],
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def api(database_url: str, clock: Clock) -> Iterator[TestClient]:
    """The real app (lifespan, pool, real `users` lookup) on the test database.
    Only the clock is replaced."""
    app = create_app(api_settings(database_url))
    app.dependency_overrides[get_clock] = lambda: clock
    with TestClient(app) as test_client:
        yield test_client


def auth(
    user_id: str, *, max_budgets: int | None = 3, sv: int = 0, now: int = NOW
) -> dict[str, str]:
    """Authorization header with a valid token for a seeded user."""
    claims = valid_claims(sub=user_id, maxBudgets=max_budgets, sv=sv, iat=now, exp=now + 300)
    return bearer(make_token(claims))


def assert_problem(response: Any, status: int, code: str) -> dict[str, Any]:
    """An RFC 9457 problem document with the existing `error`/`code` members."""
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["type"] == f"urn:finance-tracker:problem:{code}"
    assert body["status"] == status
    assert body["code"] == code
    assert isinstance(body["title"], str) and body["title"]
    assert isinstance(body["detail"], str) and body["detail"]
    assert body["error"] == body["detail"]
    assert body["instance"] == response.request.url.path
    return body


def create_budget(
    api: TestClient,
    user_id: str,
    category_id: str,
    limit_minor: int = 10_000,
    *,
    max_budgets: int | None = 3,
) -> Any:
    return api.post(
        BUDGETS,
        json={"category_id": category_id, "limit_minor": limit_minor},
        headers=auth(user_id, max_budgets=max_budgets),
    )
