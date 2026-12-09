"""Budgets API application (docs/budgets-api-spec.md).

Run (from backend/):  uv run python -m finance_backend   (port from PORT, 3001)
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI
from pydantic import BaseModel
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp

from finance_backend import budgets
from finance_backend.auth import Principal, get_principal
from finance_backend.db import create_pool
from finance_backend.errors import UNAUTHORIZED_DETAIL, install_error_handlers
from finance_backend.settings import Settings, get_settings

API_PREFIX = budgets.API_PREFIX

__all__ = ["API_PREFIX", "UNAUTHORIZED_DETAIL", "app", "create_app"]


class Me(BaseModel):
    user_id: str
    max_budgets: int | None


me_router = APIRouter(prefix=API_PREFIX)


# Included before the budgets router so `me` is never captured as a budget id.
@me_router.get("/budgets/me", response_model=Me)
def read_me(principal: Annotated[Principal, Depends(get_principal)]) -> Me:
    return Me(user_id=principal.user_id, max_budgets=principal.max_budgets)


def _cors(app: ASGIApp, settings: Settings | None) -> ASGIApp:
    # Built when the middleware stack is (first ASGI event), so creating the
    # app object never reads settings; only starting it does.
    origins = (settings or get_settings()).cors_origins
    return CORSMiddleware(
        app,
        allow_origins=origins,
        allow_credentials=False,  # the token is a header, never a cookie
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["Location"],
        max_age=600,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    """`settings=None` reads them from the environment / backend/.env."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Validate settings once at startup: a missing or invalid value stops
        # the server before it accepts requests.
        resolved = settings or get_settings()
        app.state.settings = resolved
        pool = create_pool(resolved.database_url)
        await pool.open(wait=False)
        app.state.pool = pool
        try:
            yield
        finally:
            await pool.close()

    app = FastAPI(title="Budgets API", lifespan=lifespan)
    app.include_router(me_router)
    app.include_router(budgets.router)
    install_error_handlers(app)
    app.add_middleware(_cors, settings=settings)  # type: ignore[arg-type]
    return app


app = create_app()
