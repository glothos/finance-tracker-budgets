"""Budget endpoints (spec E1, E1b, E2, E3, E4) and the GDPR export (E5).

Every handler takes the user from the verified token (`get_principal`) and
passes it to every query. The month is the current UTC month from the
injected clock, except on the two reads, which accept `?month=YYYY-MM`
(spec Q1: the web client sends the browser's local month).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from psycopg import errors as pg_errors
from pydantic import AfterValidator

from finance_backend import budgets_repo as repo
from finance_backend.auth import Principal, Unauthorized, get_clock, get_principal
from finance_backend.db import Pool, get_pool
from finance_backend.errors import (
    budget_exists,
    budget_limit_reached,
    budget_not_found,
    category_not_found,
)
from finance_backend.models import Budget, BudgetCreate, BudgetList, BudgetUpdate, Export
from finance_backend.periods import Month

log = logging.getLogger(__name__)

API_PREFIX = "/budgets-api/v1"

CurrentPrincipal = Annotated[Principal, Depends(get_principal)]
DbPool = Annotated[Pool, Depends(get_pool)]
Clock = Annotated[Callable[[], int], Depends(get_clock)]


def _valid_month(value: str | None) -> str | None:
    if value is not None:
        Month.parse(value)  # ValueError -> 422 validation_error on `month`
    return value


# Query parameters are validated after the dependencies, so a bad token is
# always 401 whatever `month` holds.
MonthQuery = Annotated[
    str | None,
    Query(
        description="Month to compute spending for, YYYY-MM. Default: the current UTC month.",
        examples=["2027-01"],
    ),
    AfterValidator(_valid_month),
]


def _read_month(month: str | None, clock: Callable[[], int]) -> Month:
    return Month.parse(month) if month is not None else Month.containing(clock())


router = APIRouter(prefix=API_PREFIX)


@router.get("/budgets", response_model=BudgetList)
async def list_budgets(
    principal: CurrentPrincipal, pool: DbPool, clock: Clock, month: MonthQuery = None
) -> BudgetList:
    period = _read_month(month, clock)
    async with pool.connection() as conn:
        rows = await repo.list_budgets(conn, principal.user_id, period)
    return BudgetList(
        period=period.start,
        max_budgets=principal.max_budgets,
        budgets=[Budget.from_row(row) for row in rows],
    )


@router.post("/budgets", status_code=201, response_model=Budget)
async def create_budget(
    body: BudgetCreate,
    principal: CurrentPrincipal,
    pool: DbPool,
    clock: Clock,
    response: Response,
) -> Budget:
    user_id = principal.user_id
    month = Month.containing(clock())
    budget_id = str(uuid.uuid4())
    try:
        # One transaction: the lock, the count and the insert (spec C14).
        async with pool.connection() as conn:
            if not await repo.category_belongs_to(conn, user_id, body.category_id):
                raise category_not_found()
            if principal.max_budgets is not None:
                await repo.lock_budget_creation(conn, user_id)
                if await repo.count_budgets(conn, user_id) >= principal.max_budgets:
                    raise budget_limit_reached(principal.max_budgets)
            await repo.insert_budget(conn, budget_id, user_id, body.category_id, body.limit_minor)
            row = await repo.get_budget(conn, user_id, budget_id, month)
    except pg_errors.UniqueViolation:
        # budgets_user_category_key; decides under concurrency (C12).
        raise budget_exists() from None
    except pg_errors.ForeignKeyViolation as exc:
        # The user or the category was deleted after the checks above.
        if exc.diag.constraint_name == "budgets_user_id_fkey":
            raise Unauthorized("user deleted during the request") from None
        raise category_not_found() from None
    assert row is not None
    log.info("budget created id=%s user=%s", budget_id, user_id)
    response.headers["Location"] = f"{API_PREFIX}/budgets/{budget_id}"
    return Budget.from_row(row)


@router.get("/budgets/{budget_id}", response_model=Budget)
async def read_budget(
    budget_id: str,
    principal: CurrentPrincipal,
    pool: DbPool,
    clock: Clock,
    month: MonthQuery = None,
) -> Budget:
    period = _read_month(month, clock)
    async with pool.connection() as conn:
        row = await repo.get_budget(conn, principal.user_id, budget_id, period)
    if row is None:
        raise budget_not_found()
    return Budget.from_row(row)


@router.patch("/budgets/{budget_id}", response_model=Budget)
async def update_budget(
    budget_id: str,
    body: BudgetUpdate,
    principal: CurrentPrincipal,
    pool: DbPool,
    clock: Clock,
) -> Budget:
    """Change the limit and/or reassign the category. Never limited by the
    plan (spec C16) and never touches alerts (C35). Returns the same body as
    GET /budgets/{id}, recomputed."""
    user_id = principal.user_id
    month = Month.containing(clock())
    try:
        async with pool.connection() as conn:
            if not await repo.budget_exists(conn, user_id, budget_id):
                raise budget_not_found()
            if body.category_id is not None and not await repo.category_belongs_to(
                conn, user_id, body.category_id
            ):
                raise category_not_found()
            await repo.update_budget(
                conn,
                user_id,
                budget_id,
                category_id=body.category_id,
                limit_minor=body.limit_minor,
            )
            row = await repo.get_budget(conn, user_id, budget_id, month)
    except pg_errors.UniqueViolation:
        raise budget_exists() from None
    except pg_errors.ForeignKeyViolation:
        # The target category was deleted after the ownership check.
        raise category_not_found() from None
    assert row is not None
    log.info("budget updated id=%s user=%s", budget_id, user_id)
    return Budget.from_row(row)


@router.delete("/budgets/{budget_id}", status_code=204, response_class=Response)
async def delete_budget(budget_id: str, principal: CurrentPrincipal, pool: DbPool) -> Response:
    async with pool.connection() as conn:
        deleted = await repo.delete_budget(conn, principal.user_id, budget_id)
    if not deleted:
        raise budget_not_found()
    log.info("budget deleted id=%s user=%s", budget_id, principal.user_id)
    return Response(status_code=204)


@router.get("/export", response_model=Export)
async def export_data(principal: CurrentPrincipal, pool: DbPool) -> Export:
    """GDPR export (spec E5, *Compliance*): what is stored, nothing computed.
    Every budget, whatever `max_budgets` says. Called server-to-server by
    Node's `collectUserExport`."""
    async with pool.connection() as conn:
        budgets = await repo.export_budgets(conn, principal.user_id)
        alerts = await repo.export_alerts(conn, principal.user_id)
    return Export(budgets=budgets, budget_alerts=alerts)
