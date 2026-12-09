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

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

MIN_SECRET_LENGTH = 32

DEFAULT_CORS_ORIGINS = ["http://localhost:3000"]
DEFAULT_PORT = 3001

# scheme://host[:port], nothing else: no wildcard, path or trailing slash.
_ORIGIN = re.compile(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?")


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

    # Browser origins allowed to call the API (CORS). Comma-separated or a
    # JSON list. Credentials are never allowed: the token travels in the
    # Authorization header, not in a cookie.
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_CORS_ORIGINS)
    )

    # Port of `python -m finance_backend`. The Node app uses 3000.
    port: int = Field(default=DEFAULT_PORT, ge=1, le=65535)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("["):
                return json.loads(text)
            return [part.strip() for part in text.split(",") if part.strip()]
        return value

    @field_validator("cors_origins")
    @classmethod
    def _valid_origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            if not _ORIGIN.fullmatch(origin):
                raise ValueError(
                    f"{origin!r} is not an origin (scheme://host[:port], no '*' or path)"
                )
        return origins


@lru_cache
def get_settings() -> Settings:
    return Settings()
