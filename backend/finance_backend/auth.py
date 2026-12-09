"""Verifies the Node-issued budgets token (docs/contracts/ts-to-python-token.md).

`get_principal` is the one FastAPI dependency every budgets endpoint uses.
Every failure raises `Unauthorized`, which the app renders as one identical
`401 unauthorized` problem document; the reason is logged, the token never.

HS256 is verified with the standard library rather than a JWT library: the
contract is stricter than common libraries' defaults (exact string `aud`, no
booleans as integers, no extra claims, no duplicate JSON keys, `crit`
rejected), so the checks would be hand-written either way.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Protocol

from fastapi import Depends, Header, Request

from finance_backend.db import Pool, get_pool

log = logging.getLogger(__name__)

ISSUER = "finance-tracker-web"
AUDIENCE = "budgets-api"
MAX_LIFETIME_S = 300
CLOCK_SKEW_S = 30
CLAIMS = frozenset({"iss", "aud", "sub", "maxBudgets", "sv", "iat", "exp"})

_B64URL = re.compile(r"[A-Za-z0-9_-]*")


class Unauthorized(Exception):
    """Rendered as `401 unauthorized`. `reason` is for the log only."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Principal:
    user_id: str
    max_budgets: int | None  # None = unlimited


@dataclass(frozen=True)
class TokenClaims:
    sub: str
    max_budgets: int | None
    sv: int


class UserStore(Protocol):
    async def get_session_version(self, user_id: str) -> int | None:
        """`users.session_version` for the id, or None if there is no row."""


class PostgresUserStore:
    def __init__(self, pool: Pool) -> None:
        self._pool = pool

    async def get_session_version(self, user_id: str) -> int | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT session_version FROM users WHERE id = %s", (user_id,)
            )
            row = await cur.fetchone()
        return None if row is None else row["session_version"]


# ---------------------------------------------------------------------------
# Overridable dependencies (tests replace all three)
# ---------------------------------------------------------------------------


def get_token_secret(request: Request) -> str:
    # Validated at startup (settings.Settings), so never missing or short here.
    return request.app.state.settings.budgets_token_secret.get_secret_value()


def get_clock() -> Callable[[], int]:
    return lambda: int(time.time())


def get_user_store(pool: Annotated[Pool, Depends(get_pool)]) -> UserStore:
    return PostgresUserStore(pool)


# ---------------------------------------------------------------------------
# Token verification (pure, no I/O)
# ---------------------------------------------------------------------------


def _b64url_decode(segment: str, what: str) -> bytes:
    # Unpadded base64url only (RFC 7515 §2); a length of 1 mod 4 is never valid.
    if not segment or not _B64URL.fullmatch(segment) or len(segment) % 4 == 1:
        raise Unauthorized(f"{what} is not base64url")
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (binascii.Error, ValueError):
        raise Unauthorized(f"{what} is not base64url") from None


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _reject_constant(name: str) -> None:
    raise ValueError(f"non-standard JSON constant {name}")


def _json_object(raw: bytes, what: str) -> dict[str, Any]:
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicates,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, ValueError):
        raise Unauthorized(f"{what} is not valid JSON") from None
    if not isinstance(value, dict):
        raise Unauthorized(f"{what} is not a JSON object")
    return value


def _is_int(value: Any) -> bool:
    return type(value) is int  # bool is a subclass of int and is excluded


# TODO: These checks are too verbose for this function. Function is too long
def verify_token(token: str, secret: str, now: int) -> TokenClaims:
    """Checks everything that needs no database. Raises `Unauthorized`."""
    parts = token.split(".")
    if len(parts) != 3:
        raise Unauthorized("token does not have three segments")
    header_seg, payload_seg, signature_seg = parts

    header = _json_object(_b64url_decode(header_seg, "header"), "header")
    if header.get("alg") != "HS256":
        raise Unauthorized("alg is not HS256")
    if "crit" in header:
        raise Unauthorized("crit header is not supported")
    if "typ" in header and header["typ"] != "JWT":
        raise Unauthorized("typ is not JWT")

    signature = _b64url_decode(signature_seg, "signature")
    expected = hmac.new(
        secret.encode(), f"{header_seg}.{payload_seg}".encode(), hashlib.sha256
    ).digest()
    if not hmac.compare_digest(signature, expected):
        raise Unauthorized("bad signature")

    claims = _json_object(_b64url_decode(payload_seg, "payload"), "payload")

    if set(claims) != CLAIMS:
        missing = sorted(CLAIMS - set(claims))
        extra = sorted(set(claims) - CLAIMS)
        raise Unauthorized(f"claim set mismatch: missing={missing} extra={extra}")
    if claims["iss"] != ISSUER or type(claims["iss"]) is not str:
        raise Unauthorized("wrong iss")
    if claims["aud"] != AUDIENCE or type(claims["aud"]) is not str:
        raise Unauthorized("wrong aud")
    sub = claims["sub"]
    if type(sub) is not str or not sub:
        raise Unauthorized("invalid sub")
    max_budgets = claims["maxBudgets"]
    if max_budgets is not None and not (_is_int(max_budgets) and max_budgets >= 0):
        raise Unauthorized("invalid maxBudgets")
    if not _is_int(claims["sv"]):
        raise Unauthorized("invalid sv")

    iat, exp = claims["iat"], claims["exp"]
    if not (_is_int(iat) and _is_int(exp)):
        raise Unauthorized("iat/exp are not integers")
    # Clock checks first: "expired" is the most useful reason in the log.
    if exp < now - CLOCK_SKEW_S:
        raise Unauthorized("token expired")
    if iat > now + CLOCK_SKEW_S:
        raise Unauthorized("iat is in the future")
    if exp <= iat:
        raise Unauthorized("exp is not after iat")
    if exp - iat > MAX_LIFETIME_S:
        raise Unauthorized(f"lifetime {exp - iat}s exceeds {MAX_LIFETIME_S}s")

    return TokenClaims(sub=sub, max_budgets=max_budgets, sv=claims["sv"])


def _bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise Unauthorized("no Authorization header")
    scheme, _, credentials = authorization.partition(" ")
    if scheme.lower() != "bearer":
        raise Unauthorized("Authorization scheme is not Bearer")
    if not credentials or not re.fullmatch(r"[A-Za-z0-9_.-]+", credentials):
        raise Unauthorized("Bearer credentials are empty or malformed")
    return credentials


# ---------------------------------------------------------------------------
# The dependency
# ---------------------------------------------------------------------------


async def get_principal(
    secret: Annotated[str, Depends(get_token_secret)],
    clock: Annotated[Callable[[], int], Depends(get_clock)],
    users: Annotated[UserStore, Depends(get_user_store)],
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    try:
        claims = verify_token(_bearer_token(authorization), secret, clock())
        # Only now touch the database (spec C1).
        session_version = await users.get_session_version(claims.sub)
        if session_version is None:
            raise Unauthorized("user does not exist")
        if session_version != claims.sv:
            raise Unauthorized("session version is stale")
    except Unauthorized as exc:
        log.warning("budgets token rejected: %s", exc.reason)
        raise
    return Principal(user_id=claims.sub, max_budgets=claims.max_budgets)
