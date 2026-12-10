"""The alert worker refuses to start without an explicit ALERT_EMAIL_PROVIDER.

The Python side has no notion of "production", so the email mode has no
default (spec Q29, docs/contracts/email.md). A worker started without it
must fail when it starts, not on its first run and never by silently
printing addresses in `console` mode.

`procrastinate worker` opens the app (`app.open_async()`) before it runs
anything; opening calls the connector's pool factory, `worker._pool`, which
validates the email settings. These tests open the real `worker.app`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import psycopg
import pytest
from pydantic import ValidationError

from finance_backend import worker
from finance_backend.settings import EmailSettings

EMAIL_VARS = ("ALERT_EMAIL_PROVIDER", "RESEND_API_KEY", "ALERT_EMAIL_FROM", "APP_BASE_URL")


@pytest.fixture
def worker_env(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> pytest.MonkeyPatch:
    """Test database, no email variables in the environment, and no
    backend/.env (whatever the developer's file holds)."""
    monkeypatch.setenv("DATABASE_URL", database_url)
    for name in EMAIL_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(EmailSettings.model_config, "env_file", tmp_path / "missing.env")
    return monkeypatch


def jobs(db: psycopg.Connection) -> int:
    row = db.execute("SELECT count(*) AS n FROM procrastinate_jobs").fetchone()
    assert row is not None
    return row["n"]


async def _open_and_close() -> None:
    async with worker.app.open_async():
        pass


async def _start_worker() -> None:
    """What `procrastinate --app=finance_backend.worker.app worker` does."""
    async with worker.app.open_async():
        await worker.app.run_worker_async(
            wait=False, listen_notify=False, install_signal_handlers=False
        )


def test_worker_refuses_to_start_without_alert_email_provider(
    worker_env: pytest.MonkeyPatch, db: psycopg.Connection
) -> None:
    before = jobs(db)

    with pytest.raises(ValidationError, match="alert_email_provider"):
        asyncio.run(_start_worker())

    assert jobs(db) == before  # nothing ran, nothing was deferred


def test_worker_refuses_to_start_with_resend_variables_but_no_mode(
    worker_env: pytest.MonkeyPatch,
) -> None:
    """A key in the environment does not pick a mode either."""
    worker_env.setenv("RESEND_API_KEY", "re_test_0123456789abcdef")
    worker_env.setenv("ALERT_EMAIL_FROM", "alerts@finance.example")
    worker_env.setenv("APP_BASE_URL", "https://finance.example")

    with pytest.raises(ValidationError, match="alert_email_provider"):
        asyncio.run(_open_and_close())


def test_worker_refuses_to_start_with_incomplete_resend_config(
    worker_env: pytest.MonkeyPatch,
) -> None:
    worker_env.setenv("ALERT_EMAIL_PROVIDER", "resend")

    with pytest.raises(ValidationError, match="resend_api_key"):
        asyncio.run(_open_and_close())


@pytest.mark.parametrize("provider", ["console", "resend"])
def test_worker_starts_with_an_explicit_mode(worker_env: pytest.MonkeyPatch, provider: str) -> None:
    worker_env.setenv("ALERT_EMAIL_PROVIDER", provider)
    if provider == "resend":
        worker_env.setenv("RESEND_API_KEY", "re_test_0123456789abcdef")
        worker_env.setenv("ALERT_EMAIL_FROM", "alerts@finance.example")
        worker_env.setenv("APP_BASE_URL", "https://finance.example")

    asyncio.run(_open_and_close())  # opens the pool, sends nothing
