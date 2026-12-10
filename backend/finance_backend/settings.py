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
from typing import Annotated, Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

MIN_SECRET_LENGTH = 32

DEFAULT_CORS_ORIGINS = ["http://localhost:3000"]
DEFAULT_PORT = 3001
DEFAULT_APP_BASE_URL = "http://localhost:3000"

# scheme://host[:port], nothing else: no wildcard, path or trailing slash.
_ORIGIN = re.compile(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?")

# A From address in either form Resend accepts: "a@b.c" or "Name <a@b.c>".
_ADDRESS = r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+"
_BASE_URL = re.compile(r"https?://[^\s/]+(/\S*)?")
_FROM_ADDRESS = re.compile(rf"{_ADDRESS}|[^<>]*[^\s<>][^<>]*\s<{_ADDRESS}>")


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


class EmailSettings(BaseSettings):
    """What the alert worker needs to send the over-budget email
    (docs/contracts/email.md, spec Q29). The API does not read these.

    `ALERT_EMAIL_PROVIDER` has no default and must be set explicitly. The
    Python side has no notion of "production", so an unset mode cannot be
    told apart from a production worker missing its config; defaulting to
    `console` there would print recipients' addresses and amounts to the
    worker's stdout instead of sending. `console` never sends; `resend`
    requires the key, the From address and APP_BASE_URL. The worker checks
    these when it opens (`worker._pool`), so a misconfigured worker refuses
    to start. Node's `EMAIL_FROM` is never read.
    """

    model_config = SettingsConfigDict(
        env_file=BACKEND_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    # Required, no default: see the class docstring.
    alert_email_provider: Literal["console", "resend"]
    resend_api_key: SecretStr | None = None
    alert_email_from: str | None = None
    # Base of the link in the email, never requested by the worker. Same
    # variable as Node's `env.email.baseUrl` (src/server/env.ts). Required in
    # resend mode, so real emails never link to localhost; console mode falls
    # back to Node's development default (`base_url`).
    app_base_url: str | None = None

    @property
    def base_url(self) -> str:
        return self.app_base_url or DEFAULT_APP_BASE_URL

    @field_validator("resend_api_key", "alert_email_from", "app_base_url", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("alert_email_from")
    @classmethod
    def _valid_from(cls, value: str | None) -> str | None:
        if value is not None and not _FROM_ADDRESS.fullmatch(value.strip()):
            raise ValueError('must be "name@domain" or "Name <name@domain>"')
        return value.strip() if value is not None else None

    @field_validator("app_base_url")
    @classmethod
    def _valid_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip().rstrip("/")
        if not _BASE_URL.fullmatch(text):
            raise ValueError("must be an http:// or https:// URL")
        return text

    @model_validator(mode="after")
    def _resend_needs_key_and_from(self) -> EmailSettings:
        if self.alert_email_provider == "resend":
            missing = [
                name
                for name in ("resend_api_key", "alert_email_from", "app_base_url")
                if getattr(self, name) is None
            ]
            if missing:
                raise ValueError(
                    f"ALERT_EMAIL_PROVIDER=resend requires {', '.join(missing)}"
                )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
