"""Apply the Budgets API's own SQL migrations (ADR 0002, decision 5).

Usage (from backend/):  uv run python -m finance_backend.migrate

Ordering rule: Drizzle migrations always run first. This runner refuses to
run until the Drizzle-owned tables it references exist, so a wrong order is a
clear error rather than a half-applied migration.

Each pending migration file runs in its own transaction together with its
bookkeeping row, so a failure leaves no partial state. Applied files are
tracked in `python_migrations` with a checksum; editing an applied file is an
error (add a new migration instead).
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
REPO_ROOT = MIGRATIONS_DIR.parent.parent

# Tables owned by Drizzle that Python migrations may reference.
REQUIRED_DRIZZLE_TABLES = ("users", "categories")

# Arbitrary constant: serializes concurrent runners on one database.
ADVISORY_LOCK_KEY = 7_204_001


def load_database_url() -> str:
    """DATABASE_URL from the environment, else from the repo's .env.local/.env."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        for name in (".env.local", ".env"):
            path = REPO_ROOT / name
            if not path.is_file():
                continue
            for line in path.read_text().splitlines():
                key, sep, value = line.partition("=")
                if sep and key.strip() == "DATABASE_URL":
                    url = value.strip().strip("\"'")
                    break
            if url:
                break
    if not url:
        raise SystemExit(
            "DATABASE_URL is not set (environment, .env.local or .env)."
        )
    if not url.startswith("postgres"):
        raise SystemExit("DATABASE_URL must be a postgres:// connection string.")
    return url


def discover() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def assert_drizzle_tables(conn: psycopg.Connection) -> None:
    missing = [
        table
        for table in REQUIRED_DRIZZLE_TABLES
        if conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone()[0]
        is None
    ]
    if missing:
        raise SystemExit(
            f"Missing Drizzle-owned table(s): {', '.join(missing)}. Drizzle "
            "migrations must run first (start the app once, or "
            "`pnpm run db:migrate`), then re-run this."
        )


def run(url: str) -> list[str]:
    applied_now: list[str] = []
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK_KEY,))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS python_migrations (
                    name       text PRIMARY KEY,
                    checksum   text NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            applied = dict(
                conn.execute("SELECT name, checksum FROM python_migrations").fetchall()
            )
            pending: list[Path] = []
            for path in discover():
                if path.name in applied:
                    if applied[path.name] != checksum(path):
                        raise SystemExit(
                            f"{path.name} was modified after being applied. "
                            "Add a new migration instead of editing it."
                        )
                else:
                    pending.append(path)
            if not pending:
                return applied_now

            assert_drizzle_tables(conn)

            for path in pending:
                with conn.transaction():
                    conn.execute(path.read_text())
                    conn.execute(
                        "INSERT INTO python_migrations (name, checksum) "
                        "VALUES (%s, %s)",
                        (path.name, checksum(path)),
                    )
                applied_now.append(path.name)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
    return applied_now


def main() -> None:
    applied = run(load_database_url())
    if applied:
        print("Applied: " + ", ".join(applied))
    else:
        print("Nothing to apply.")


if __name__ == "__main__":
    sys.exit(main())
