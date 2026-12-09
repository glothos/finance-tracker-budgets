"""Settings (finance_backend/settings.py): backend/.env by absolute path,
process environment overrides it, validated once at startup.

Every test passes its own temporary env file (`_env_file=`), so the real
backend/.env is never read.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from finance_backend.settings import (
    BACKEND_ENV_FILE,
    DatabaseSettings,
    Settings,
    get_settings,
)

URL = "postgres://user:pw@127.0.0.1:5432/finance_test"
SECRET = "s" * 32


@pytest.fixture(autouse=True)
def no_process_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_URL", "BUDGETS_TOKEN_SECRET", "CORS_ORIGINS", "PORT"):
        monkeypatch.delenv(name, raising=False)


def write_env(tmp_path: Path, **values: str) -> Path:
    path = tmp_path / ".env"
    path.write_text("".join(f'{k}="{v}"\n' for k, v in values.items()))
    return path


# --------------------------------------------------------------------------
# Source and precedence


def test_env_file_is_backend_dot_env_by_absolute_path() -> None:
    assert BACKEND_ENV_FILE.is_absolute()
    assert BACKEND_ENV_FILE == Path(__file__).resolve().parents[1] / ".env"
    assert Settings.model_config["env_file"] == BACKEND_ENV_FILE
    assert DatabaseSettings.model_config["env_file"] == BACKEND_ENV_FILE


def test_loads_values_from_the_env_file(tmp_path: Path) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET=SECRET)
    settings = Settings(_env_file=env_file)
    assert settings.database_url == URL
    assert settings.budgets_token_secret.get_secret_value() == SECRET


def test_process_environment_overrides_the_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET=SECRET)
    monkeypatch.setenv("DATABASE_URL", "postgresql://other@db:5432/x")
    monkeypatch.setenv("BUDGETS_TOKEN_SECRET", "e" * 40)
    settings = Settings(_env_file=env_file)
    assert settings.database_url == "postgresql://other@db:5432/x"
    assert settings.budgets_token_secret.get_secret_value() == "e" * 40


def test_works_from_the_process_environment_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setenv("BUDGETS_TOKEN_SECRET", SECRET)
    settings = Settings(_env_file=tmp_path / "missing.env")
    assert settings.database_url == URL


def test_unrelated_variables_in_the_file_are_ignored(tmp_path: Path) -> None:
    env_file = write_env(
        tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET=SECRET, SOMETHING_ELSE="x"
    )
    Settings(_env_file=env_file)


# --------------------------------------------------------------------------
# Validation


def test_missing_values_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=tmp_path / "missing.env")
    fields = {err["loc"][0] for err in exc.value.errors()}
    assert fields == {"database_url", "budgets_token_secret"}


@pytest.mark.parametrize("secret", ["", "short", "x" * 31])
def test_short_secret_is_rejected(tmp_path: Path, secret: str) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET=secret)
    with pytest.raises(ValidationError, match="budgets_token_secret"):
        Settings(_env_file=env_file)


def test_secret_of_exactly_32_characters_is_accepted(tmp_path: Path) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET="y" * 32)
    Settings(_env_file=env_file)


@pytest.mark.parametrize(
    "url", ["", "mysql://u@h/db", "sqlite:///x.db", "127.0.0.1:5432/finance"]
)
def test_non_postgres_database_url_is_rejected(tmp_path: Path, url: str) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=url, BUDGETS_TOKEN_SECRET=SECRET)
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=env_file)


@pytest.mark.parametrize("url", [URL, "postgresql://u@h:5432/db"])
def test_postgres_schemes_are_accepted(tmp_path: Path, url: str) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=url, BUDGETS_TOKEN_SECRET=SECRET)
    assert Settings(_env_file=env_file).database_url == url


def test_secret_is_never_shown_in_repr_or_errors(tmp_path: Path) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET=SECRET)
    settings = Settings(_env_file=env_file)
    assert SECRET not in repr(settings)
    assert SECRET not in str(settings)

    short = "z" * 31
    env_file = write_env(tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET=short)
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=env_file)
    assert short not in str(exc.value)


def test_migrations_need_only_the_database_url(tmp_path: Path) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=URL)
    assert DatabaseSettings(_env_file=env_file).database_url == URL
    with pytest.raises(ValidationError):
        DatabaseSettings(_env_file=tmp_path / "missing.env")


# --------------------------------------------------------------------------
# CORS and port


def test_cors_origins_default_to_the_local_app(tmp_path: Path) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET=SECRET)
    assert Settings(_env_file=env_file).cors_origins == ["http://localhost:3000"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://app.example", ["https://app.example"]),
        (
            "https://app.example, http://localhost:3000",
            ["https://app.example", "http://localhost:3000"],
        ),
        ('["https://a.example","https://b.example"]', ["https://a.example", "https://b.example"]),
        ("", []),
    ],
)
def test_cors_origins_are_a_comma_separated_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str, expected: list[str]
) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET=SECRET)
    monkeypatch.setenv("CORS_ORIGINS", raw)
    assert Settings(_env_file=env_file).cors_origins == expected


@pytest.mark.parametrize(
    "origin", ["*", "localhost:3000", "http://localhost:3000/", "http://x/path", "ftp://x"]
)
def test_invalid_cors_origin_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    """An origin is scheme://host[:port]: no wildcard (the API sends no
    credentials, but `*` would open it to every site), no path."""
    env_file = write_env(tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET=SECRET)
    monkeypatch.setenv("CORS_ORIGINS", origin)
    with pytest.raises(ValidationError):
        Settings(_env_file=env_file)


def test_port_defaults_to_3001(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = write_env(tmp_path, DATABASE_URL=URL, BUDGETS_TOKEN_SECRET=SECRET)
    assert Settings(_env_file=env_file).port == 3001
    monkeypatch.setenv("PORT", "4001")
    assert Settings(_env_file=env_file).port == 4001


# --------------------------------------------------------------------------
# Startup


def test_app_refuses_to_start_with_invalid_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validated once at startup (lifespan), not on the first request."""
    from finance_backend.app import create_app

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            with TestClient(create_app()):
                pass
    finally:
        get_settings.cache_clear()


def test_app_starts_with_valid_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from finance_backend.app import create_app

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setenv("BUDGETS_TOKEN_SECRET", SECRET)
    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as client:
            assert client.get("/budgets-api/v1/budgets/me").status_code == 401
    finally:
        get_settings.cache_clear()
