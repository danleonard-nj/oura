"""Outbound notifications: a protocol, and Twilio SMS behind it.

Callers depend on `NotificationProvider`; which implementation they get is a
DI decision (`utilities/provider.py`):

    services.add_singleton(NotificationProvider, TwilioNotificationProvider)

Twilio is called directly through its SDK -- not through the old Twilio
gateway service -- using the SDK's asyncio client, so a send never blocks
the event loop. Credentials come from the `twilio` section of config.json.
"""

from __future__ import annotations

import asyncio
from typing import Protocol

from aiohttp import ClientError
from twilio.base.exceptions import TwilioException, TwilioRestException
from twilio.http.async_http_client import AsyncTwilioHttpClient
from twilio.rest import Client

from app.models.config import TwilioConfig
from app.utilities.logging import get_logger

logger = get_logger(__name__)


class NotificationError(Exception):
    """A notification could not be delivered. `message` is safe to log."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotificationProvider(Protocol):
    @property
    def enabled(self) -> bool:
        """Whether sends go anywhere. False when the provider is not configured."""
        ...

    async def send(self, message: str) -> None:
        """Deliver `message` to every configured recipient.

        Raises `NotificationError` if any recipient could not be reached.
        """
        ...


class TwilioNotificationProvider:
    """SMS through Twilio's Messages API, one message per recipient."""

    def __init__(self, config: TwilioConfig) -> None:
        self._from = config.from_number
        self._recipients = list(config.to_numbers)
        self._client: Client | None = None
        if config.configured:
            # A session per request rather than a pooled one: alerts are a
            # handful a day, and nothing gets bound to an event loop here.
            self._client = Client(
                config.account_sid,
                config.auth_token.get_secret_value(),
                http_client=AsyncTwilioHttpClient(
                    pool_connections=False, timeout=config.request_timeout_seconds
                ),
            )

    @property
    def enabled(self) -> bool:
        return self._client is not None

    async def send(self, message: str) -> None:
        # TODO: "sent" here means Twilio accepted the message, not that it
        # reached the phone -- carrier failures surface only through Twilio's
        # status callbacks, which nothing reads. And a failure for one
        # recipient raises for the whole send, so AlertService's retry texts
        # the recipients who already got it again. Fine for one number; track
        # delivery per recipient if that changes.
        if self._client is None:
            raise NotificationError("Twilio is not configured; set the twilio section of config.json.")

        failures = []
        for recipient in self._recipients:
            try:
                sent = await self._client.messages.create_async(to=recipient, from_=self._from, body=message)
            except TwilioRestException as exc:
                failures.append(f"{_masked(recipient)}: Twilio returned {exc.status} (code {exc.code})")
            except (TwilioException, ClientError, asyncio.TimeoutError) as exc:
                failures.append(f"{_masked(recipient)}: {type(exc).__name__}")
            else:
                logger.info("sms sent", extra={"to": _masked(recipient), "sid": sent.sid})

        if failures:
            raise NotificationError(f"SMS not delivered to {len(failures)} of {len(self._recipients)}: {'; '.join(failures)}")


def _masked(number: str) -> str:
    """Enough of a phone number to tell recipients apart in logs, no more."""
    return f"***{number[-4:]}" if len(number) > 4 else "***"
