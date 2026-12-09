"""Sending the over-budget email (docs/contracts/email.md; spec "Alert
worker", R39, Q27, Q29).

Dispatch only: the worker builds the message and claims the alert; this
module gets the message out of the process. Two senders, chosen once at
startup by `ALERT_EMAIL_PROVIDER` (`EmailSettings`):

- `ConsoleSender` (default): prints the message to stdout, never sends.
- `ResendSender`: `POST https://api.resend.com/emails`, the same request as
  the Node app's `sendEmail` (src/server/email.ts), plus the claim key as
  `Idempotency-Key`, so a retry after a crash is dropped by Resend (Q27).

Logging rule shared with the Node app: ids and counts only. Neither the
recipient, the subject, the body (amounts) nor the API key is ever logged or
put into an exception message.
"""

from __future__ import annotations

import logging
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol, TextIO

import httpx
from pydantic import SecretStr

from finance_backend.settings import EmailSettings

log = logging.getLogger(__name__)

RESEND_EMAILS_URL = "https://api.resend.com/emails"

# The retry path holds a row lock across the send (spec G3 option a), so the
# call must not hang.
SEND_TIMEOUT = httpx.Timeout(10.0)

# Resend error names are fixed codes such as "validation_error"; anything
# else in the error body (it can echo the recipient) is never kept.
_ERROR_NAME = re.compile(r"[a-z_]{1,64}")


@dataclass(frozen=True)
class EmailMessage:
    """Same shape as Node's `EmailMessage`: one address, plain text.

    Fields are left out of `repr` so that logging a message by mistake does
    not write the address or the amounts.
    """

    to: str = field(repr=False)
    subject: str = field(repr=False)
    text: str = field(repr=False)


class EmailSendError(Exception):
    """The provider did not accept the message. `status` is the HTTP status,
    or None when no response arrived. The message carries no address, body or
    key, so it is safe to log."""

    def __init__(self, reason: str, *, status: int | None = None) -> None:
        super().__init__(f"alert email not sent: {reason}")
        self.status = status


class EmailSender(Protocol):
    async def send(
        self, message: EmailMessage, *, idempotency_key: str
    ) -> str | None: ...

    async def aclose(self) -> None: ...


def alert_idempotency_key(budget_id: str, period: date) -> str:
    """The claim key of a `budget_alerts` row: `budget-alert/<id>/<period>`."""
    if period.day != 1:
        raise ValueError("period must be the first day of a month")
    return f"budget-alert/{budget_id}/{period.isoformat()}"


class ConsoleSender:
    """Development and tests: prints the message, sends nothing.

    Writes to a stream, not through `logging`: printing the body is the
    delivery mechanism here, like Node's console provider, and log storage
    must not receive addresses or amounts.
    """

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream

    async def send(self, message: EmailMessage, *, idempotency_key: str) -> None:
        stream = self._stream if self._stream is not None else sys.stdout
        stream.write(
            f"[email] To: {message.to}\n"
            f"[email] Subject: {message.subject}\n"
            f"[email] Idempotency-Key: {idempotency_key}\n"
            f"{message.text}\n"
        )
        stream.flush()
        return None

    async def aclose(self) -> None:
        return None


class ResendSender:
    def __init__(
        self,
        *,
        api_key: str | SecretStr,
        from_address: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key if isinstance(api_key, SecretStr) else SecretStr(api_key)
        self.from_address = from_address
        self._owns_client = client is None
        self._client = client if client is not None else httpx.AsyncClient(timeout=SEND_TIMEOUT)

    def __repr__(self) -> str:
        return f"ResendSender(from_address={self.from_address!r})"

    async def send(self, message: EmailMessage, *, idempotency_key: str) -> str | None:
        """Returns Resend's message id. Raises `EmailSendError` on any
        failure; a repeated key within Resend's window is a normal success."""
        try:
            response = await self._client.post(
                RESEND_EMAILS_URL,
                headers={
                    "Authorization": f"Bearer {self._api_key.get_secret_value()}",
                    "Idempotency-Key": idempotency_key,
                },
                json={
                    "from": self.from_address,
                    "to": message.to,
                    "subject": message.subject,
                    "text": message.text,
                },
            )
        except httpx.HTTPError as exc:
            log.warning(
                "alert email failed: key=%s error=%s", idempotency_key, type(exc).__name__
            )
            raise EmailSendError(type(exc).__name__) from None

        if not response.is_success:
            name = _error_name(response)
            log.warning(
                "alert email rejected: key=%s status=%s name=%s",
                idempotency_key,
                response.status_code,
                name,
            )
            reason = f"Resend returned {response.status_code}"
            if name:
                reason += f" ({name})"
            raise EmailSendError(reason, status=response.status_code)

        message_id = _message_id(response)
        log.info("alert email accepted: key=%s resend_id=%s", idempotency_key, message_id)
        return message_id

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def make_sender(
    settings: EmailSettings,
    *,
    client: httpx.AsyncClient | None = None,
    stream: TextIO | None = None,
) -> EmailSender:
    if settings.alert_email_provider == "resend":
        # EmailSettings guarantees both are set in resend mode.
        assert settings.resend_api_key is not None
        assert settings.alert_email_from is not None
        return ResendSender(
            api_key=settings.resend_api_key,
            from_address=settings.alert_email_from,
            client=client,
        )
    return ConsoleSender(stream=stream)


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _error_name(response: httpx.Response) -> str | None:
    body = _json(response)
    name = body.get("name") if isinstance(body, dict) else None
    return name if isinstance(name, str) and _ERROR_NAME.fullmatch(name) else None


def _message_id(response: httpx.Response) -> str | None:
    body = _json(response)
    message_id = body.get("id") if isinstance(body, dict) else None
    return message_id if isinstance(message_id, str) else None
