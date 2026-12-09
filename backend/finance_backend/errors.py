"""RFC 9457 problem documents with the app's existing `error`/`code` members
(spec "Errors", C33).

Every non-2xx response goes through here, including FastAPI's validation
errors, Starlette's 404/405 and unhandled exceptions, so the client never sees
FastAPI's default `{"detail": ...}` shape.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from finance_backend.auth import Unauthorized

log = logging.getLogger(__name__)

PROBLEM_JSON = "application/problem+json"

TITLES = {
    "unauthorized": "Unauthorized",
    "budget_limit_reached": "Budget limit reached",
    "budget_not_found": "Budget not found",
    "category_not_found": "Category not found",
    "budget_exists": "Budget already exists",
    "validation_error": "Invalid request",
    "not_found": "Not found",
    "method_not_allowed": "Method not allowed",
    "internal_error": "Internal server error",
    "service_unavailable": "Service unavailable",
}

UNAUTHORIZED_DETAIL = "Missing or invalid credentials."


class Problem(Exception):
    """A domain error rendered as a problem document. `extra` becomes
    top-level extension members (e.g. `limit`)."""

    def __init__(self, status: int, code: str, detail: str, **extra: Any) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.extra = extra


def budget_not_found() -> Problem:
    return Problem(404, "budget_not_found", "Budget not found.")


def category_not_found() -> Problem:
    # Identical for a missing category and another user's category (C6, C7).
    return Problem(404, "category_not_found", "Category not found.")


def budget_exists() -> Problem:
    return Problem(409, "budget_exists", "This category already has a budget.")


def budget_limit_reached(limit: int) -> Problem:
    # Names no plan: the UI builds the upsell text from `code` and `limit`.
    return Problem(403, "budget_limit_reached", f"Budget limit of {limit} reached.", limit=limit)


def problem_response(
    request: Request,
    status: int,
    code: str,
    detail: str,
    *,
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        media_type=PROBLEM_JSON,
        headers=headers,
        content={
            "type": f"urn:finance-tracker:problem:{code}",
            "title": TITLES[code],
            "status": status,
            "detail": detail,
            "instance": request.url.path,
            "error": detail,
            "code": code,
            **extra,
        },
    )


def _field(loc: tuple[Any, ...]) -> str:
    """("body", "limit_minor") -> "limit_minor"; ("body",) or a JSON decode
    position ("body", 12) -> "body"."""
    rest = loc[1:] if loc and loc[0] in ("body", "query", "path", "header") else loc
    return rest[0] if rest and isinstance(rest[0], str) else "body"


async def _problem(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, Problem)
    return problem_response(request, exc.status, exc.code, exc.detail, **exc.extra)


async def _unauthorized(request: Request, _exc: Exception) -> JSONResponse:
    # Same body for every reason (contract: the reason is only logged).
    return problem_response(
        request,
        401,
        "unauthorized",
        UNAUTHORIZED_DETAIL,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def _validation(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # `msg` only: `input` would echo request data back.
    errors = [{"field": _field(tuple(e["loc"])), "message": e["msg"]} for e in exc.errors()]
    detail = "; ".join(f"{e['field']}: {e['message']}" for e in errors) or "Invalid request."
    return problem_response(request, 422, "validation_error", detail, errors=errors)


async def _http(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    if exc.status_code == 404:
        code, detail = "not_found", "Not found."
    elif exc.status_code == 405:
        code, detail = "method_not_allowed", "Method not allowed."
    else:
        log.error("unexpected HTTPException %s", exc.status_code)
        code, detail = "internal_error", "Internal server error."
        return problem_response(request, 500, code, detail)
    return problem_response(request, exc.status_code, code, detail, headers=exc.headers)


async def _internal(request: Request, exc: Exception) -> JSONResponse:
    log.error("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    return problem_response(request, 500, "internal_error", "Internal server error.")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(Problem, _problem)
    app.add_exception_handler(Unauthorized, _unauthorized)
    app.add_exception_handler(RequestValidationError, _validation)
    app.add_exception_handler(StarletteHTTPException, _http)
    app.add_exception_handler(Exception, _internal)
