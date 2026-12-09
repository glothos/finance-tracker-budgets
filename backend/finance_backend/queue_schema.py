"""Apply Procrastinate's schema once (spec G14).

Usage (from backend/):  uv run python -m finance_backend.queue_schema

Runs after the Python migrations (migrate-all.sh). Procrastinate's schema
cannot be applied twice, so this applies it only when `procrastinate_jobs`
does not exist yet, and otherwise does nothing. Not tracked in
`python_migrations`. Applied in one transaction under an advisory lock, so a
failure leaves nothing behind and two concurrent runs apply it once.
"""

from __future__ import annotations

import sys

import psycopg
from procrastinate.schema import SchemaManager

from finance_backend.migrate import load_database_url

# Arbitrary constant, distinct from migrate.ADVISORY_LOCK_KEY.
ADVISORY_LOCK_KEY = 7_204_002


def run(url: str) -> bool:
    """Returns True if the schema was applied now, False if it already existed."""
    with psycopg.connect(url) as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK_KEY,))
        exists = conn.execute("SELECT to_regclass('public.procrastinate_jobs')").fetchone()[0]
        if exists is not None:
            return False
        conn.execute(SchemaManager.get_schema())
        return True


def main() -> None:
    if run(load_database_url()):
        print("Applied the Procrastinate schema.")
    else:
        print("Procrastinate schema already present.")


if __name__ == "__main__":
    sys.exit(main())
