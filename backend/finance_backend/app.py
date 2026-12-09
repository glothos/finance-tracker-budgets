"""Budgets API application (docs/budgets-api-spec.md).

Run (from backend/):  uv run uvicorn finance_backend.app:app
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from finance_backend.auth import Principal, Unauthorized, get_principal
from finance_backend.settings import get_settings

API_PREFIX = "/budgets-api/v1"

UNAUTHORIZED_DETAIL = "Missing or invalid credentials."


class Me(BaseModel):
    user_id: str
    max_budgets: int | None


router = APIRouter(prefix=API_PREFIX)


# Registered before any future `/budgets/{budget_id}` route so `me` is never
# captured as a budget id.
@router.get("/budgets/me", response_model=Me)
def read_me(principal: Annotated[Principal, Depends(get_principal)]) -> Me:
    return Me(user_id=principal.user_id, max_budgets=principal.max_budgets)


def _unauthorized(request: Request, _exc: Exception) -> JSONResponse:
    # Same body for every reason (contract: the reason is only logged).
    return JSONResponse(
        status_code=401,
        media_type="application/problem+json",
        headers={"WWW-Authenticate": "Bearer"},
        content={
            "type": "urn:finance-tracker:problem:unauthorized",
            "title": "Unauthorized",
            "status": 401,
            "detail": UNAUTHORIZED_DETAIL,
            "instance": request.url.path,
            "error": UNAUTHORIZED_DETAIL,
            "code": "unauthorized",
        },
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # Validate settings once at startup: a missing or invalid value stops the
    # server before it accepts requests, instead of failing on the first one.
    get_settings()
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Budgets API", lifespan=lifespan)
    app.include_router(router)
    app.add_exception_handler(Unauthorized, _unauthorized)
    return app


app = create_app()
