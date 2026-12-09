"""Shared fixtures for the Budgets API tests.

Tokens are minted here with the standard library only (hmac + base64), not
with the JWT code under test, so the tests can build any malformed token and
do not trust the implementation to produce its own inputs.

The users table is replaced by an in-memory fake (`FakeUserStore`): the test
database is not designed yet (spec Q24) and tests must never touch the dev
database (ADR 0001).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from finance_backend.app import create_app
from finance_backend.auth import get_clock, get_token_secret, get_user_store

SECRET = "test-secret-that-is-at-least-32-characters-long"
NOW = 1_800_000_000  # fixed clock, seconds
ME = "/budgets-api/v1/budgets/me"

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

    def get_session_version(self, user_id: str) -> int | None:
        self.lookups.append(user_id)
        return self.session_versions.get(user_id)


@pytest.fixture
def users() -> FakeUserStore:
    store = FakeUserStore()
    store.session_versions["user-a"] = 0
    return store


@pytest.fixture
def client(users: FakeUserStore) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_token_secret] = lambda: SECRET
    app.dependency_overrides[get_clock] = lambda: (lambda: NOW)
    app.dependency_overrides[get_user_store] = lambda: users
    return TestClient(app)
