"""The Procrastinate app for the alert worker (spec "Alert worker").

Run the worker with:
    uv run python -m procrastinate --app=finance_backend.worker.app worker

(`python -m`, not the `procrastinate` script: backend/ is not an installed
package, so only `-m` puts it on the import path.)

The database URL is read when the app is opened, not on import, so importing
this module needs no settings.
"""

from __future__ import annotations

from typing import Any

import procrastinate
from psycopg_pool import AsyncConnectionPool

from finance_backend.settings import DatabaseSettings


def _pool(**kwargs: Any) -> AsyncConnectionPool:
    return AsyncConnectionPool(DatabaseSettings().database_url, **kwargs)


app = procrastinate.App(connector=procrastinate.PsycopgConnector(pool_factory=_pool))
