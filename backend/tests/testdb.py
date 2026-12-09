"""Throwaway Postgres database for the tests (ADR 0001: never the dev data).

One database per pytest session, named `budgets_test_<random>`, created on the
same server as `TEST_DATABASE_URL` (or, if unset, `DATABASE_URL` from the
environment / backend/.env). Only CREATE DATABASE and DROP DATABASE run against
that server's maintenance database; every test query goes to the new one.

Migrations are applied in the fixed order (CLAUDE.md): the Drizzle SQL files
from `drizzle/` first, read in journal order and only read, then the Python
migrations through the real runner, then the Procrastinate schema.
"""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg

from finance_backend import migrate, queue_schema
from finance_backend.settings import DatabaseSettings

REPO_ROOT = Path(__file__).resolve().parents[2]
DRIZZLE_DIR = REPO_ROOT / "drizzle"
STATEMENT_BREAKPOINT = "--> statement-breakpoint"
TEST_DB_PREFIX = "budgets_test_"


def server_url() -> str:
    return os.environ.get("TEST_DATABASE_URL") or DatabaseSettings().database_url


def dbname_of(url: str) -> str:
    return urlsplit(url).path.lstrip("/")


def with_dbname(url: str, dbname: str) -> str:
    # Keeps the postgres:// form, which the API settings require.
    return urlunsplit(urlsplit(url)._replace(path=f"/{dbname}"))


def drizzle_statements() -> list[str]:
    journal = json.loads((DRIZZLE_DIR / "meta/_journal.json").read_text())
    statements: list[str] = []
    for entry in sorted(journal["entries"], key=lambda e: e["idx"]):
        sql = (DRIZZLE_DIR / f"{entry['tag']}.sql").read_text()
        statements += [s for s in sql.split(STATEMENT_BREAKPOINT) if s.strip()]
    return statements


def apply_drizzle(url: str) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        for statement in drizzle_statements():
            conn.execute(statement)


def create_test_database() -> str:
    """Creates and migrates a fresh database; returns its URL."""
    server = server_url()
    dev_dbname = dbname_of(server)
    name = TEST_DB_PREFIX + secrets.token_hex(6)
    assert name != dev_dbname
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    url = with_dbname(server, name)
    apply_drizzle(url)
    migrate.run(url)
    queue_schema.run(url)
    return url


def drop_test_database(url: str) -> None:
    name = dbname_of(url)
    assert name.startswith(TEST_DB_PREFIX), f"refusing to drop {name!r}"
    with psycopg.connect(server_url(), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
