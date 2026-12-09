"""Token verification: docs/contracts/ts-to-python-token.md.

Every rejection must be the same `401 unauthorized` problem document, so most
tests here only assert `assert_unauthorized`. The reason is logged, never
returned, and the token itself is never logged.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from finance_backend.app import create_app
from finance_backend.auth import get_clock, get_token_secret, get_user_store

from conftest import (
    ME,
    NOW,
    SECRET,
    FakeUserStore,
    b64url,
    b64url_json,
    bearer,
    make_token,
    sign,
    valid_claims,
    without,
)

FIXTURE = (
    Path(__file__).resolve().parents[2] / "docs/contracts/fixtures/budgets-token.json"
)

UNAUTHORIZED_BODY = {
    "type": "urn:finance-tracker:problem:unauthorized",
    "title": "Unauthorized",
    "status": 401,
    "detail": "Missing or invalid credentials.",
    "instance": ME,
    "error": "Missing or invalid credentials.",
    "code": "unauthorized",
}


def assert_unauthorized(response) -> None:
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == UNAUTHORIZED_BODY


def get_me(client: TestClient, token: str) -> Any:
    return client.get(ME, headers=bearer(token))


# --------------------------------------------------------------------------
# Happy paths
# --------------------------------------------------------------------------


def test_valid_token_returns_principal(client: TestClient) -> None:
    response = get_me(client, make_token())
    assert response.status_code == 200
    assert response.json() == {"user_id": "user-a", "max_budgets": 3}


@pytest.mark.parametrize("max_budgets", [0, 3, 1000, None])
def test_valid_max_budgets_values_are_accepted(client: TestClient, max_budgets) -> None:
    response = get_me(client, make_token(valid_claims(maxBudgets=max_budgets)))
    assert response.status_code == 200
    assert response.json()["max_budgets"] == max_budgets


def test_bearer_scheme_is_case_insensitive(client: TestClient) -> None:
    # RFC 9110 §11.1: auth schemes are case-insensitive.
    response = client.get(ME, headers={"Authorization": f"bearer {make_token()}"})
    assert response.status_code == 200


def test_non_zero_session_version_matching_the_row_is_accepted(
    client: TestClient, users: FakeUserStore
) -> None:
    users.session_versions["user-a"] = 7
    assert get_me(client, make_token(valid_claims(sv=7))).status_code == 200


def test_typ_header_is_optional(client: TestClient) -> None:
    token = make_token(header={"alg": "HS256"})
    assert get_me(client, token).status_code == 200


@pytest.mark.parametrize(
    "iat, exp",
    [
        (NOW + 30, NOW + 330),  # iat in the future, exactly at the skew limit
        (NOW - 320, NOW - 20),  # expired 20 s ago, inside the skew
        (NOW - 330, NOW - 30),  # expired exactly at the skew limit
        (NOW, NOW + 1),  # very short lifetime
        (NOW, NOW + 300),  # exactly the maximum lifetime
    ],
)
def test_clock_skew_and_lifetime_boundaries_are_accepted(
    client: TestClient, iat: int, exp: int
) -> None:
    response = get_me(client, make_token(valid_claims(iat=iat, exp=exp)))
    assert response.status_code == 200


def test_cross_language_fixture_is_accepted(users: FakeUserStore) -> None:
    """The fixture the TS issuer must reproduce byte for byte."""
    fixture = json.loads(FIXTURE.read_text())
    claims = fixture["claims"]
    users.session_versions[claims["sub"]] = claims["sv"]

    app = create_app()
    app.dependency_overrides[get_token_secret] = lambda: fixture["secret"]
    app.dependency_overrides[get_clock] = lambda: (lambda: fixture["now"])
    app.dependency_overrides[get_user_store] = lambda: users

    response = TestClient(app).get(ME, headers=bearer(fixture["token"]))
    assert response.status_code == 200
    assert response.json() == {
        "user_id": claims["sub"],
        "max_budgets": claims["maxBudgets"],
    }


# --------------------------------------------------------------------------
# R1: requests without a valid token (transport and structure)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer    "},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"Authorization": "Token " + "x.y.z"},
        {"Authorization": "Bearer a.b.c extra"},
        {"Authorization": "Bearer\t"},
    ],
    ids=[
        "no-header",
        "empty-header",
        "scheme-only",
        "scheme-and-space",
        "scheme-and-spaces",
        "basic-scheme",
        "token-scheme",
        "two-credentials",
        "scheme-and-tab",
    ],
)
def test_request_without_valid_token_is_401(client: TestClient, headers) -> None:
    assert_unauthorized(client.get(ME, headers=headers))


def test_valid_token_without_scheme_is_401(client: TestClient) -> None:
    assert_unauthorized(client.get(ME, headers={"Authorization": make_token()}))


def test_token_in_cookie_or_query_is_ignored(client: TestClient) -> None:
    token = make_token()
    assert_unauthorized(client.get(ME, params={"token": token}))
    assert_unauthorized(client.get(ME, params={"access_token": token}))
    client.cookies.set("token", token)
    assert_unauthorized(client.get(ME))


def _valid_parts() -> list[str]:
    return make_token().split(".")


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        "a.b",
        "a.b.c.d",
        "..",
        ".".join(_valid_parts()[:2]),  # header.payload, no signature segment
        ".".join(_valid_parts()) + ".",  # trailing extra segment
        ".".join(_valid_parts()[:2]) + ".",  # empty signature
        "." + ".".join(_valid_parts()[1:]),  # empty header
        _valid_parts()[0] + ".." + _valid_parts()[2],  # empty payload
        "!!!." + ".".join(_valid_parts()[1:]),  # header not base64url
        _valid_parts()[0] + ".***." + _valid_parts()[2],  # payload not base64url
        ".".join(_valid_parts()[:2]) + ".%%%",  # signature not base64url
        "a" + ".".join(_valid_parts()),  # header base64 has a bad length
    ],
    ids=[
        "one-segment",
        "two-segments",
        "four-segments",
        "all-empty",
        "missing-signature",
        "extra-segment",
        "empty-signature",
        "empty-header",
        "empty-payload",
        "header-not-base64",
        "payload-not-base64",
        "signature-not-base64",
        "header-bad-length",
    ],
)
def test_structurally_malformed_token_is_401(client: TestClient, token: str) -> None:
    assert_unauthorized(get_me(client, token))


def _signed(header_segment: str, payload_segment: str) -> str:
    signing_input = f"{header_segment}.{payload_segment}"
    return f"{signing_input}.{sign(signing_input)}"


@pytest.mark.parametrize(
    "header_segment, payload_segment",
    [
        (b64url(b"not json"), b64url_json(valid_claims())),
        (b64url_json({"alg": "HS256"}), b64url(b"not json")),
        (b64url_json(["HS256"]), b64url_json(valid_claims())),
        (b64url_json({"alg": "HS256"}), b64url_json([valid_claims()])),
        (b64url_json({"alg": "HS256"}), b64url_json("a string")),
        (b64url_json({"alg": "HS256"}), b64url_json(None)),
        (b64url_json({"alg": "HS256"}), b64url(b"\xff\xfe invalid utf-8")),
    ],
    ids=[
        "header-not-json",
        "payload-not-json",
        "header-is-array",
        "payload-is-array",
        "payload-is-string",
        "payload-is-null",
        "payload-not-utf8",
    ],
)
def test_correctly_signed_but_undecodable_token_is_401(
    client: TestClient, header_segment: str, payload_segment: str
) -> None:
    assert_unauthorized(get_me(client, _signed(header_segment, payload_segment)))


# --------------------------------------------------------------------------
# Header / algorithm
# --------------------------------------------------------------------------


def test_alg_none_and_overlong_lifetime_are_rejected(client: TestClient) -> None:
    unsigned = (
        b64url_json({"alg": "none", "typ": "JWT"}) + "." + b64url_json(valid_claims())
    )
    assert_unauthorized(get_me(client, unsigned + "."))
    assert_unauthorized(get_me(client, make_token(header={"alg": "none"})))
    assert_unauthorized(get_me(client, make_token(valid_claims(exp=NOW + 301))))


@pytest.mark.parametrize(
    "header, sign_alg",
    [
        ({"alg": "none"}, "HS256"),
        ({"alg": "None"}, "HS256"),
        ({"alg": "NONE"}, "HS256"),
        ({"alg": "hs256"}, "HS256"),
        ({"alg": "HS384"}, "HS384"),
        ({"alg": "HS512"}, "HS512"),
        ({"alg": "RS256"}, "HS256"),  # key-confusion attempt
        ({"alg": "ES256"}, "HS256"),
        ({"alg": "HS384"}, "HS256"),  # header lies about the HMAC used
        ({"alg": "HS256"}, "HS512"),
        ({"typ": "JWT"}, "HS256"),  # alg missing
        ({"alg": None}, "HS256"),
        ({"alg": ["HS256"]}, "HS256"),
        ({"alg": "HS256", "crit": ["exp"]}, "HS256"),  # unsupported critical ext
        ({"alg": "HS256", "typ": "at+jwt"}, "HS256"),  # different token type
    ],
    ids=[
        "none",
        "None",
        "NONE",
        "lowercase-hs256",
        "hs384",
        "hs512",
        "rs256",
        "es256",
        "header-hs384-signed-hs256",
        "header-hs256-signed-hs512",
        "alg-missing",
        "alg-null",
        "alg-array",
        "crit",
        "typ-not-jwt",
    ],
)
def test_wrong_algorithm_or_header_is_401(
    client: TestClient, header: dict, sign_alg: str
) -> None:
    assert_unauthorized(get_me(client, make_token(header=header, sign_alg=sign_alg)))


# --------------------------------------------------------------------------
# Signature
# --------------------------------------------------------------------------


def test_wrong_secret_is_401(client: TestClient) -> None:
    other = "another-secret-that-is-at-least-32-characters"
    assert_unauthorized(get_me(client, make_token(secret=other)))


def test_tampered_payload_is_401(client: TestClient) -> None:
    head, _, sig = make_token().split(".")
    tampered = b64url_json(valid_claims(maxBudgets=None))
    assert_unauthorized(get_me(client, f"{head}.{tampered}.{sig}"))


def test_truncated_or_padded_signature_is_401(client: TestClient) -> None:
    token = make_token()
    assert_unauthorized(get_me(client, token[:-1]))
    assert_unauthorized(get_me(client, token[:-4]))
    assert_unauthorized(get_me(client, token + "A"))
    assert_unauthorized(get_me(client, token + "="))


def test_signature_from_another_token_is_401(client: TestClient) -> None:
    head, body, _ = make_token().split(".")
    _, _, other_sig = make_token(valid_claims(sub="user-b")).split(".")
    assert_unauthorized(get_me(client, f"{head}.{body}.{other_sig}"))


# --------------------------------------------------------------------------
# Claims
# --------------------------------------------------------------------------


@pytest.mark.parametrize("claim", ["iss", "aud", "sub", "maxBudgets", "sv", "iat", "exp"])
def test_missing_claim_is_401(client: TestClient, claim: str) -> None:
    assert_unauthorized(get_me(client, make_token(without(claim))))


@pytest.mark.parametrize(
    "overrides",
    [
        {"iss": "someone-else"},
        {"iss": "Finance-Tracker-Web"},
        {"iss": ""},
        {"iss": None},
        {"iss": ["finance-tracker-web"]},
        {"aud": "another-api"},
        {"aud": ""},
        {"aud": None},
        {"aud": ["budgets-api"]},  # contract: a string, exact match
        {"aud": ["budgets-api", "another-api"]},
    ],
    ids=lambda o: f"{next(iter(o))}={next(iter(o.values()))!r}",
)
def test_wrong_issuer_or_audience_is_401(client: TestClient, overrides) -> None:
    assert_unauthorized(get_me(client, make_token(valid_claims(**overrides))))


@pytest.mark.parametrize("sub", ["", None, 123, True, ["user-a"], {"id": "user-a"}])
def test_invalid_sub_is_401(client: TestClient, sub) -> None:
    assert_unauthorized(get_me(client, make_token(valid_claims(sub=sub))))


@pytest.mark.parametrize(
    "max_budgets",
    [-1, 1.5, 3.0, True, False, "3", "null", "", [], [3], {}],
    ids=repr,
)
def test_invalid_max_budgets_claim_is_401(client: TestClient, max_budgets) -> None:
    """Missing is covered by test_missing_claim_is_401; accepted values by
    test_valid_max_budgets_values_are_accepted."""
    assert_unauthorized(get_me(client, make_token(valid_claims(maxBudgets=max_budgets))))


@pytest.mark.parametrize("sv", [None, "0", 0.0, 0.5, False, True, [0]], ids=repr)
def test_invalid_session_version_type_is_401(client: TestClient, sv) -> None:
    assert_unauthorized(get_me(client, make_token(valid_claims(sv=sv))))


@pytest.mark.parametrize("claim", ["iat", "exp"])
@pytest.mark.parametrize(
    "bad", [None, "1800000000", 1_800_000_000.5, True, [NOW]], ids=repr
)
def test_non_integer_timestamps_are_401(client: TestClient, claim: str, bad) -> None:
    assert_unauthorized(get_me(client, make_token(valid_claims(**{claim: bad}))))


@pytest.mark.parametrize(
    "iat, exp",
    [
        (NOW - 400, NOW - 31),  # expired beyond the skew
        (NOW - 300, NOW - 60),
        (NOW + 31, NOW + 331),  # issued in the future beyond the skew
        (NOW, NOW + 301),  # lifetime over 300 s
        (NOW - 3600, NOW + 3600),  # long-lived token, currently "valid"
        (NOW, NOW),  # zero lifetime
        (NOW + 20, NOW + 10),  # exp before iat
    ],
    ids=[
        "expired-beyond-skew",
        "expired-long-ago",
        "iat-in-future",
        "lifetime-301",
        "lifetime-2h",
        "lifetime-zero",
        "exp-before-iat",
    ],
)
def test_expired_future_or_overlong_token_is_401(
    client: TestClient, iat: int, exp: int
) -> None:
    assert_unauthorized(get_me(client, make_token(valid_claims(iat=iat, exp=exp))))


@pytest.mark.parametrize(
    "extra",
    [{"plan": "pro"}, {"email": "a@example.com"}, {"nbf": NOW}, {"jti": "x"}],
    ids=lambda e: next(iter(e)),
)
def test_unknown_claim_is_401(client: TestClient, extra) -> None:
    """Contract: "No other claims". Fails closed so a Node side that still
    sends `plan` (pre-ADR-revision) is caught instead of silently accepted."""
    assert_unauthorized(get_me(client, make_token(valid_claims(**extra))))


def test_duplicate_claim_keys_are_401(client: TestClient) -> None:
    # JSON with two "maxBudgets" keys: parsers disagree on which wins, so the
    # verifier must not pick one (RFC 7515 §5.2 allows rejecting).
    head = b64url_json({"alg": "HS256", "typ": "JWT"})
    raw = json.dumps(valid_claims(maxBudgets=0), separators=(",", ":"))
    raw = raw[:-1] + ',"maxBudgets":null}'
    body = b64url(raw.encode())
    assert_unauthorized(get_me(client, _signed(head, body)))


# --------------------------------------------------------------------------
# Database checks: R3 and session revocation
# --------------------------------------------------------------------------


def test_token_for_deleted_user_is_401(client: TestClient, users: FakeUserStore) -> None:
    token = make_token()
    assert get_me(client, token).status_code == 200
    del users.session_versions["user-a"]
    assert_unauthorized(get_me(client, token))


def test_token_for_unknown_user_is_401(client: TestClient) -> None:
    assert_unauthorized(get_me(client, make_token(valid_claims(sub="nobody"))))


def test_stale_session_version_is_401(client: TestClient, users: FakeUserStore) -> None:
    token = make_token()
    assert get_me(client, token).status_code == 200
    users.session_versions["user-a"] = 1  # "log out everywhere"
    assert_unauthorized(get_me(client, token))


def test_session_version_ahead_of_row_is_401(
    client: TestClient, users: FakeUserStore
) -> None:
    assert_unauthorized(get_me(client, make_token(valid_claims(sv=1))))


def test_invalid_token_never_reaches_the_database(
    client: TestClient, users: FakeUserStore
) -> None:
    """Spec C1: no database access before the token passes."""
    get_me(client, make_token(secret="another-secret-that-is-at-least-32-chars"))
    get_me(client, make_token(valid_claims(exp=NOW - 100)))
    get_me(client, make_token(valid_claims(maxBudgets=-1)))
    client.get(ME)
    assert users.lookups == []


# --------------------------------------------------------------------------
# Response and logging
# --------------------------------------------------------------------------


def test_all_rejections_have_identical_body(client: TestClient, users) -> None:
    users.session_versions["user-b"] = 5
    responses = [
        client.get(ME),
        get_me(client, "garbage"),
        get_me(client, make_token(secret="another-secret-that-is-at-least-32-chars")),
        get_me(client, make_token(valid_claims(exp=NOW - 100))),
        get_me(client, make_token(valid_claims(aud="other"))),
        get_me(client, make_token(valid_claims(sub="nobody"))),
        get_me(client, make_token(valid_claims(sub="user-b", sv=4))),
    ]
    bodies = {r.content for r in responses}
    assert len(bodies) == 1
    for r in responses:
        assert_unauthorized(r)


def test_rejection_reason_is_logged_without_the_token(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    token = make_token(valid_claims(exp=NOW - 100))
    signature = token.rsplit(".", 1)[1]
    with caplog.at_level(logging.INFO, logger="finance_backend.auth"):
        get_me(client, token)
    records = [r for r in caplog.records if r.name == "finance_backend.auth"]
    assert records, "a rejection must be logged"
    text = " ".join(r.getMessage() for r in records)
    assert "expired" in text
    assert token not in text
    assert signature not in text
    assert SECRET not in text
