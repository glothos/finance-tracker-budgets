"""Pydantic models (ADR 0002 §3, §4).

- Request models are strict: unknown fields are rejected and `limit_minor`
  must be a JSON integer (`10.0`, `"10"`, `true` are refused).
- `BudgetRow` maps a row of the API's own `budgets` table and is strict: a
  column or type that does not match is an error.
- Response models are the API contract the client consumes.

Money is integer minor units (grosze/cents), like `transactions.amount_minor`.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# `budgets.limit_minor` is a Postgres `integer` with CHECK (limit_minor > 0).
MAX_LIMIT_MINOR = 2_147_483_647

LimitMinor = Annotated[int, Field(strict=True, ge=1, le=MAX_LIMIT_MINOR)]
CategoryId = Annotated[str, Field(min_length=1)]


class BudgetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    category_id: CategoryId
    limit_minor: LimitMinor


class BudgetUpdate(BaseModel):
    """PATCH body: at least one field. A field may be omitted but never
    null: `category_id: null` would orphan the budget, which only a category
    delete may do (spec C17)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    category_id: CategoryId | None = None
    limit_minor: LimitMinor | None = None

    @field_validator("category_id", "limit_minor")
    @classmethod
    def _not_null(cls, value: object) -> object:
        # Runs only for fields present in the body (defaults are not validated).
        if value is None:
            raise ValueError("must not be null")
        return value

    @model_validator(mode="after")
    def _at_least_one(self) -> BudgetUpdate:
        if not self.model_fields_set:
            raise ValueError("at least one of category_id, limit_minor is required")
        return self


class BudgetRow(BaseModel):
    """`budgets` columns plus `spent_minor`, computed by the same query."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: str
    category_id: str | None
    limit_minor: int
    created_at: datetime
    updated_at: datetime
    spent_minor: int  # SUM over integer rows: bigint, may exceed limit_minor's range


class Budget(BaseModel):
    id: str
    category_id: str | None  # None: the category was deleted (orphan)
    limit_minor: int
    spent_minor: int
    remaining_minor: int  # negative when over budget
    over_budget: bool  # strictly greater than the limit

    @classmethod
    def from_row(cls, row: BudgetRow) -> Budget:
        return cls(
            id=row.id,
            category_id=row.category_id,
            limit_minor=row.limit_minor,
            spent_minor=row.spent_minor,
            remaining_minor=row.limit_minor - row.spent_minor,
            over_budget=row.spent_minor > row.limit_minor,
        )


class BudgetList(BaseModel):
    period: date  # first day of the current month, "YYYY-MM-01"
    max_budgets: int | None  # the token's maxBudgets; None = unlimited
    budgets: list[Budget]


class ExportBudget(BaseModel):
    """A `budgets` row as stored, for the GDPR export (spec E5). No
    computed fields and no `user_id`."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: str
    category_id: str | None
    limit_minor: int
    created_at: datetime
    updated_at: datetime


class ExportAlert(BaseModel):
    """A `budget_alerts` row as stored, for the GDPR export (spec E5)."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    budget_id: str
    period: date  # "YYYY-MM-01"
    spent_minor: int  # bigint (G1)
    limit_minor: int
    created_at: datetime
    sent_at: datetime | None  # None until the email was sent


class Export(BaseModel):
    budgets: list[ExportBudget]
    budget_alerts: list[ExportAlert]
