"""Budgets API settings (docs/contracts/shared-config.md).

Sources, highest priority first:
1. the process environment;
2. backend/.env, by absolute path, so the working directory does not matter.

No other file is read: the repo-root .env.local belongs to the Node app. The
API validates everything once at startup (see `app.lifespan`) and refuses to
start on a missing or invalid value; the migration runner validates only what
it needs (`DatabaseSettings`).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

MIN_SECRET_LENGTH = 32


class DatabaseSettings(BaseSettings):
    """What the migration runner needs."""

    model_config = SettingsConfigDict(
        env_file=BACKEND_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        # Validation errors end up in startup logs; never echo a value (the
        # secret, or the password inside DATABASE_URL).
        hide_input_in_errors=True,
    )

    database_url: str

    @field_validator("database_url")
    @classmethod
    def _postgres_only(cls, value: str) -> str:
        if not value.startswith(("postgres://", "postgresql://")):
            raise ValueError("must be a postgres:// or postgresql:// URL")
        return value


class Settings(DatabaseSettings):
    """Everything the API needs."""

    # Same value as the Node app's BUDGETS_TOKEN_SECRET (repo-root .env.local).
    budgets_token_secret: SecretStr = Field(min_length=MIN_SECRET_LENGTH)


@lru_cache
def get_settings() -> Settings:
    return Settings()
