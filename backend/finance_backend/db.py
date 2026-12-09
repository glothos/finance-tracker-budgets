"""Connection pool (ADR 0002 §2: async psycopg, raw SQL, no ORM).

One `AsyncConnectionPool` per app, opened in the lifespan. Connections:

- return rows as dicts, which the Pydantic models in `models.py` validate;
- run with `TimeZone=UTC`, so no timestamp the database renders depends on the
  server's zone (the dev database runs America/Sao_Paulo). "Which month is
  current" is still never asked of the database: it comes from the injected
  clock (`periods.py`) as bound parameters.

`pool.connection()` is one transaction: committed when the block exits
normally, rolled back on an exception.
"""

from __future__ import annotations

from fastapi import Request
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

Pool = AsyncConnectionPool[AsyncConnection[DictRow]]


def create_pool(database_url: str) -> Pool:
    return AsyncConnectionPool(
        database_url,
        connection_class=AsyncConnection[DictRow],
        kwargs={"row_factory": dict_row, "options": "-c TimeZone=UTC"},
        min_size=1,
        max_size=10,
        open=False,
        name="budgets-api",
    )


def get_pool(request: Request) -> Pool:
    return request.app.state.pool
