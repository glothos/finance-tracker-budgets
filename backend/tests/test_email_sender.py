"""Email dispatch for the alert worker (spec R39, Q27, Q29;
docs/contracts/email.md).

Dispatch only: these tests hand a ready message to a sender and check what
leaves the process. Building the message and claiming the alert are tested in
test_alerts.py.

Two modes, chosen by `ALERT_EMAIL_PROVIDER`:
- `console`: writes the message to a stream, makes no HTTP request.

There is no default: an unset `ALERT_EMAIL_PROVIDER` is refused.
- `resend`: `POST https://api.resend.com/emails`, needs `RESEND_API_KEY` and
  `ALERT_EMAIL_FROM`.

No real HTTP request is made: Resend is replaced by `httpx.MockTransport`.
The sender is async (the worker is a Procrastinate async task), so each test
runs it with `asyncio.run`.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from finance_backend.email_sender import (
    RESEND_EMAILS_URL,
    ConsoleSender,
    EmailMessage,
    EmailSendError,
    ResendSender,
    alert_idempotency_key,
    make_sender,
)
from finance_backend.settings import EmailSettings

API_KEY = "re_test_0123456789abcdef"
FROM = "Finance Tracker <alerts@finance.example>"
TO = "owner@example.com"
BUDGET_ID = "budget-123"
PERIOD = date(2027, 1, 1)
KEY = "budget-alert/budget-123/2027-01-01"

MESSAGE = EmailMessage(
    to=TO,
    subject="Groceries: monthly budget exceeded",
    text="You spent 512.30 of 500.00 on Groceries in January 2027.\n"
    "http://localhost:3000/budgets",
)

BASE_URL = "https://finance.example"

EMAIL_VARS = (
    "ALERT_EMAIL_PROVIDER",
    "RESEND_API_KEY",
    "ALERT_EMAIL_FROM",
    "EMAIL_FROM",
    "APP_BASE_URL",
)


@pytest.fixture(autouse=True)
def no_process_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in EMAIL_VARS:
        monkeypatch.delenv(name, raising=False)


def write_env(tmp_path: Path, **values: str) -> Path:
    path = tmp_path / ".env"
    path.write_text("".join(f'{k}="{v}"\n' for k, v in values.items()))
    return path


class FakeResend:
    """Records every request; answers with `status` and `body`, or raises."""

    def __init__(
        self,
        status: int = 200,
        body: Any = None,
        raises: Exception | None = None,
    ) -> None:
        self.status = status
        self.body = {"id": "email-id-1"} if body is None else body
        self.raises = raises
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.raises is not None:
            raise self.raises
        return httpx.Response(self.status, json=self.body)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


def resend_sender(fake: FakeResend) -> ResendSender:
    return ResendSender(api_key=API_KEY, from_address=FROM, client=fake.client())


def send(sender: Any, message: EmailMessage = MESSAGE, key: str = KEY) -> Any:
    return asyncio.run(sender.send(message, idempotency_key=key))


def no_http() -> httpx.AsyncClient:
    def fail(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected HTTP request to {request.url}")

    return httpx.AsyncClient(transport=httpx.MockTransport(fail))


# --------------------------------------------------------------------------
# Idempotency key (Q27)


def test_idempotency_key_is_the_claim_key() -> None:
    assert alert_idempotency_key(BUDGET_ID, PERIOD) == KEY


def test_idempotency_key_differs_per_budget_and_per_month() -> None:
    keys = {
        alert_idempotency_key("a", date(2027, 1, 1)),
        alert_idempotency_key("b", date(2027, 1, 1)),
        alert_idempotency_key("a", date(2027, 2, 1)),
    }
    assert len(keys) == 3


def test_idempotency_key_rejects_a_period_that_is_not_a_month_start() -> None:
    """`period` is always the first of the month (database check); any other
    date would make a key that no claim row has."""
    with pytest.raises(ValueError):
        alert_idempotency_key(BUDGET_ID, date(2027, 1, 15))


# --------------------------------------------------------------------------
# Resend mode (R39)


def test_resend_sender_uses_from_env_and_never_sends_in_test_mode(
    tmp_path: Path,
) -> None:
    """R39, end to end through the settings: Resend mode sends one request
    with ALERT_EMAIL_FROM and the idempotency key; console mode sends none."""
    fake = FakeResend()
    env_file = write_env(
        tmp_path,
        ALERT_EMAIL_PROVIDER="resend",
        RESEND_API_KEY=API_KEY,
        ALERT_EMAIL_FROM=FROM,
        APP_BASE_URL=BASE_URL,
    )
    sender = make_sender(EmailSettings(_env_file=env_file), client=fake.client())
    send(sender)

    assert len(fake.requests) == 1
    request = fake.requests[0]
    body = json.loads(request.content)
    assert body["from"] == FROM
    assert body["to"] == TO
    assert "512.30" not in body["subject"] and "500.00" not in body["subject"]
    assert request.headers["Idempotency-Key"] == KEY

    console = make_sender(
        EmailSettings(_env_file=write_env(tmp_path, ALERT_EMAIL_PROVIDER="console")),
        client=no_http(),
        stream=io.StringIO(),
    )
    send(console)


def test_resend_request_shape() -> None:
    """Same request as Node's `sendEmail` (src/server/email.ts), plus the
    idempotency key."""
    fake = FakeResend()
    send(resend_sender(fake))

    request = fake.requests[0]
    assert request.method == "POST"
    assert str(request.url) == RESEND_EMAILS_URL == "https://api.resend.com/emails"
    assert request.headers["Authorization"] == f"Bearer {API_KEY}"
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["Idempotency-Key"] == KEY
    assert json.loads(request.content) == {
        "from": FROM,
        "to": TO,
        "subject": MESSAGE.subject,
        "text": MESSAGE.text,
    }


def test_resend_success_returns_the_provider_message_id() -> None:
    """The id is safe to log (no address, no amount) and lets support find
    the message in Resend."""
    fake = FakeResend(body={"id": "4ef9a417-02e9-4d39-ad75-9611e0fcc33c"})
    assert send(resend_sender(fake)) == "4ef9a417-02e9-4d39-ad75-9611e0fcc33c"


def test_resend_retry_with_same_key_is_a_normal_success() -> None:
    """Within Resend's key window a repeated key with the same payload returns
    the original response (2xx). The worker must treat it as sent, so it can
    set `sent_at` after a crash."""
    fake = FakeResend()
    sender = resend_sender(fake)
    first = send(sender)
    second = send(sender)
    assert first == second
    assert [r.headers["Idempotency-Key"] for r in fake.requests] == [KEY, KEY]


@pytest.mark.parametrize("status", [400, 401, 403, 409, 422, 429, 500, 503])
def test_non_2xx_raises_email_send_error(status: int) -> None:
    fake = FakeResend(status=status, body={"name": "error", "message": "nope"})
    with pytest.raises(EmailSendError) as exc:
        send(resend_sender(fake))
    assert exc.value.status == status


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("connection refused"),
        httpx.ReadTimeout("timed out"),
        httpx.RemoteProtocolError("server disconnected"),
    ],
)
def test_network_failure_raises_email_send_error(error: Exception) -> None:
    """One error type for the worker to catch: a failed send leaves `sent_at`
    NULL and must not fail the run (spec "Failure handling")."""
    with pytest.raises(EmailSendError) as exc:
        send(resend_sender(FakeResend(raises=error)))
    assert exc.value.status is None


def test_send_error_carries_no_address_key_or_body() -> None:
    """Resend error bodies can echo the recipient. The error text ends up in
    logs, and logs carry ids and counts only."""
    fake = FakeResend(
        status=422,
        body={"name": "validation_error", "message": f"Invalid `to` field: {TO}"},
    )
    with pytest.raises(EmailSendError) as exc:
        send(resend_sender(fake))
    text = f"{exc.value!s} {exc.value!r}"
    assert TO not in text
    assert API_KEY not in text
    assert MESSAGE.subject not in text
    assert "512.30" not in text


def test_resend_sender_logs_no_address_amount_or_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        send(resend_sender(FakeResend()))
        with pytest.raises(EmailSendError):
            send(resend_sender(FakeResend(status=500)))
    logged = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (TO, API_KEY, "512.30", "500.00", MESSAGE.subject):
        assert secret not in logged


def test_resend_sender_repr_hides_the_api_key() -> None:
    sender = resend_sender(FakeResend())
    assert API_KEY not in repr(sender)
    assert API_KEY not in str(sender)


def test_message_is_exactly_to_subject_text() -> None:
    """Same shape as Node's `EmailMessage`: one address, plain text, no
    HTML."""
    assert set(EmailMessage.__dataclass_fields__) == {"to", "subject", "text"}


# --------------------------------------------------------------------------
# Console mode


def test_console_sender_writes_the_message_and_makes_no_http_request() -> None:
    stream = io.StringIO()
    result = send(ConsoleSender(stream=stream))
    out = stream.getvalue()
    assert TO in out
    assert MESSAGE.subject in out
    assert MESSAGE.text in out
    assert KEY in out
    assert result is None


def test_console_sender_does_not_use_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Like Node's console provider: printing the body is the delivery
    mechanism in development. It must not go through `logging`, which is
    shipped to log storage and must carry no addresses or amounts."""
    with caplog.at_level(logging.DEBUG):
        send(ConsoleSender(stream=io.StringIO()))
    assert [r for r in caplog.records if r.name.startswith("finance_backend")] == []


# --------------------------------------------------------------------------
# Settings (Q29) and sender selection


def test_provider_has_no_default(tmp_path: Path) -> None:
    """An unset mode is refused, even with Resend variables present: Python
    cannot tell a dev worker from a production worker missing its config,
    and a silent `console` default would print addresses instead of sending."""
    with pytest.raises(ValidationError, match="alert_email_provider"):
        EmailSettings(_env_file=tmp_path / "missing.env")
    env_file = write_env(
        tmp_path, RESEND_API_KEY=API_KEY, ALERT_EMAIL_FROM=FROM, APP_BASE_URL=BASE_URL
    )
    with pytest.raises(ValidationError, match="alert_email_provider"):
        EmailSettings(_env_file=env_file)


def test_console_mode_set_explicitly_builds_a_console_sender(tmp_path: Path) -> None:
    settings = EmailSettings(_env_file=write_env(tmp_path, ALERT_EMAIL_PROVIDER="console"))
    assert settings.alert_email_provider == "console"
    sender = make_sender(settings, client=no_http(), stream=io.StringIO())
    assert isinstance(sender, ConsoleSender)


def test_resend_mode_builds_a_resend_sender(tmp_path: Path) -> None:
    env_file = write_env(
        tmp_path,
        ALERT_EMAIL_PROVIDER="resend",
        RESEND_API_KEY=API_KEY,
        ALERT_EMAIL_FROM=FROM,
        APP_BASE_URL=BASE_URL,
    )
    settings = EmailSettings(_env_file=env_file)
    assert isinstance(make_sender(settings, client=no_http()), ResendSender)


@pytest.mark.parametrize(
    ("values", "missing"),
    [
        ({}, {"resend_api_key", "alert_email_from"}),
        ({"RESEND_API_KEY": API_KEY}, {"alert_email_from"}),
        ({"ALERT_EMAIL_FROM": FROM}, {"resend_api_key"}),
        ({"RESEND_API_KEY": "", "ALERT_EMAIL_FROM": FROM}, {"resend_api_key"}),
        ({"RESEND_API_KEY": API_KEY, "ALERT_EMAIL_FROM": ""}, {"alert_email_from"}),
    ],
)
def test_resend_mode_requires_key_and_from(
    tmp_path: Path, values: dict[str, str], missing: set[str]
) -> None:
    """Fail at startup, not on the first alert of the month."""
    env_file = write_env(
        tmp_path, ALERT_EMAIL_PROVIDER="resend", APP_BASE_URL=BASE_URL, **values
    )
    with pytest.raises(ValidationError) as exc:
        EmailSettings(_env_file=env_file)
    for field in missing:
        assert field in str(exc.value)


def test_resend_mode_does_not_fall_back_to_nodes_email_from(tmp_path: Path) -> None:
    """`EMAIL_FROM` is Node's. Python reads only `ALERT_EMAIL_FROM` (Q29)."""
    env_file = write_env(
        tmp_path,
        ALERT_EMAIL_PROVIDER="resend",
        RESEND_API_KEY=API_KEY,
        EMAIL_FROM=FROM,
        APP_BASE_URL=BASE_URL,
    )
    with pytest.raises(ValidationError, match="alert_email_from"):
        EmailSettings(_env_file=env_file)


def test_resend_mode_requires_app_base_url(tmp_path: Path) -> None:
    """Real emails must not link to localhost: no default in resend mode."""
    env_file = write_env(
        tmp_path, ALERT_EMAIL_PROVIDER="resend", RESEND_API_KEY=API_KEY, ALERT_EMAIL_FROM=FROM
    )
    with pytest.raises(ValidationError, match="app_base_url"):
        EmailSettings(_env_file=env_file)


def test_console_mode_defaults_the_base_url_like_node(tmp_path: Path) -> None:
    console = write_env(tmp_path, ALERT_EMAIL_PROVIDER="console")
    assert EmailSettings(_env_file=console).base_url == "http://localhost:3000"
    env_file = write_env(
        tmp_path, ALERT_EMAIL_PROVIDER="console", APP_BASE_URL="https://finance.example/"
    )
    assert EmailSettings(_env_file=env_file).base_url == "https://finance.example"


@pytest.mark.parametrize("base_url", ["finance.example", "ftp://finance.example", "http://"])
def test_app_base_url_must_be_http(tmp_path: Path, base_url: str) -> None:
    env_file = write_env(tmp_path, APP_BASE_URL=base_url)
    with pytest.raises(ValidationError, match="app_base_url"):
        EmailSettings(_env_file=env_file)


@pytest.mark.parametrize("from_address", ["alerts", "Finance <alerts>", "@example.com"])
def test_from_address_must_be_an_email(tmp_path: Path, from_address: str) -> None:
    env_file = write_env(
        tmp_path,
        ALERT_EMAIL_PROVIDER="resend",
        RESEND_API_KEY=API_KEY,
        ALERT_EMAIL_FROM=from_address,
        APP_BASE_URL=BASE_URL,
    )
    with pytest.raises(ValidationError, match="alert_email_from"):
        EmailSettings(_env_file=env_file)


@pytest.mark.parametrize("provider", ["test", "smtp", "RESEND", ""])
def test_unknown_provider_is_rejected(tmp_path: Path, provider: str) -> None:
    env_file = write_env(tmp_path, ALERT_EMAIL_PROVIDER=provider)
    with pytest.raises(ValidationError, match="alert_email_provider"):
        EmailSettings(_env_file=env_file)


def test_console_mode_ignores_resend_variables(tmp_path: Path) -> None:
    """A key left in backend/.env does not switch sending on: only
    ALERT_EMAIL_PROVIDER=resend does (contract: never `resend` in dev/tests)."""
    env_file = write_env(
        tmp_path, ALERT_EMAIL_PROVIDER="console", RESEND_API_KEY=API_KEY, ALERT_EMAIL_FROM=FROM
    )
    settings = EmailSettings(_env_file=env_file)
    assert settings.alert_email_provider == "console"
    assert isinstance(
        make_sender(settings, client=no_http(), stream=io.StringIO()), ConsoleSender
    )


def test_api_key_is_never_shown_in_repr_or_errors(tmp_path: Path) -> None:
    env_file = write_env(
        tmp_path,
        ALERT_EMAIL_PROVIDER="resend",
        RESEND_API_KEY=API_KEY,
        ALERT_EMAIL_FROM=FROM,
        APP_BASE_URL=BASE_URL,
    )
    settings = EmailSettings(_env_file=env_file)
    assert API_KEY not in repr(settings)
    assert API_KEY not in str(settings)

    env_file = write_env(
        tmp_path,
        ALERT_EMAIL_PROVIDER="resend",
        RESEND_API_KEY=API_KEY,
        ALERT_EMAIL_FROM="not-an-address",
        APP_BASE_URL=BASE_URL,
    )
    with pytest.raises(ValidationError) as exc:
        EmailSettings(_env_file=env_file)
    assert API_KEY not in str(exc.value)


def test_api_settings_do_not_need_email_variables(tmp_path: Path) -> None:
    """Only the worker sends email; the API must start without these."""
    from finance_backend.settings import Settings

    env_file = write_env(
        tmp_path,
        DATABASE_URL="postgres://u:p@127.0.0.1:5432/db",
        BUDGETS_TOKEN_SECRET="s" * 32,
        ALERT_EMAIL_PROVIDER="resend",
    )
    Settings(_env_file=env_file)
