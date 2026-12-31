"""Text the user when the ring comes off.

`WearService` marks each new transition in `wear.alert_on` (the removal, by
default) for alerting as it records it; this sends what is marked and not
yet sent, through whichever `NotificationProvider` DI supplies (Twilio SMS):

    Did You Forget Your Ring?

    Oura last saw your ring at 12:20 PM EDT.

* **Once per transition.** A transition is stored once, and `alerted_at` is
  set when the send succeeds, so repeated polls never re-send.
* **Only live ones.** `WearService` marks only a transition that is still the
  current state; one reconstructed from a late sync is never marked, and one
  resolved by a later change (`resolved_at`) is no longer sent.
* **Retried, briefly.** A failed send is retried on the next polls for
  `RETRY_WINDOW`; past that the news is stale and it is dropped (the
  transition and its `alert_error` stay on record).
* **Eastern time** by default -- `wear.alert_timezone`.
* **Never fatal.** A delivery failure is logged; the poll carries on.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from app.clients.notifications import NotificationError, NotificationProvider
from app.models.config import OuraConfig, WearConfig
from app.models.wear import WearStatus
from app.repositories.wear_repository import WearRepository
from app.utilities.logging import get_logger

logger = get_logger(__name__)

#: How long an unsent alert is retried before it is too old to be worth sending.
RETRY_WINDOW = timedelta(hours=1)


class AlertService:
    def __init__(
        self,
        notifications: NotificationProvider,
        repository: WearRepository,
        config: WearConfig,
        oura: OuraConfig,
    ) -> None:
        self._notifications = notifications
        self._repository = repository
        self._zone = config.alert_zone
        self._account_id = oura.account_id

    @property
    def enabled(self) -> bool:
        return self._notifications.enabled

    async def send_pending(self, now: datetime | None = None) -> int:
        """Send every marked, unsent transition from the last `RETRY_WINDOW`. Returns how many went."""
        if not self.enabled:
            return 0

        now = now or datetime.now(UTC)
        sent = 0
        for transition in await self._repository.pending_alerts(self._account_id, since=now - RETRY_WINDOW):
            key = {"status": transition["status"], "at": transition["at"]}
            try:
                await self._notifications.send(wear_message(transition, self._zone, now))
            except NotificationError as exc:
                logger.warning(
                    "wear alert not delivered; retrying on the next poll",
                    extra={"status": transition["status"], "error": exc.message},
                )
                await self._repository.update_transition(self._account_id, **key, alert_error=exc.message)
                continue
            await self._repository.update_transition(self._account_id, **key, alerted_at=now, alert_error=None)
            sent += 1
        return sent

    async def send_test(self) -> None:
        """Send a test message. Raises `NotificationError` if it does not go."""
        await self._notifications.send("Oura: test alert from oura-sync. Ring alerts will arrive like this.")


def wear_message(transition: dict[str, Any], zone: tzinfo, now: datetime) -> str:
    """The SMS text for one transition document.

    For a removal, `at` is the first non-wear slot -- the last moment the
    ring was known to be on.
    """
    at = _aware(transition["at"]).astimezone(zone)
    today = now.astimezone(zone)

    if transition["status"] == WearStatus.NOT_WORN:
        return f"Did You Forget Your Ring?\n\nOura last saw your ring {_when(at, today)}."

    text = f"Your Oura ring is back on, {_when(at, today)}"
    if previous := transition.get("previous_at"):
        text += f", after {_duration(at - _aware(previous))} off"
    return text + "."


def _when(moment: datetime, today: datetime) -> str:
    """'at 12:20 PM EDT', or 'on Thu at 12:20 PM EDT' when it is not today."""
    clock = f"{moment:%I:%M %p}".lstrip("0") + f" {moment:%Z}"
    return f"at {clock}" if moment.date() == today.date() else f"on {moment:%a} at {clock}"


def _duration(delta: timedelta) -> str:
    minutes = max(0, round(delta.total_seconds() / 60))
    hours, minutes = divmod(minutes, 60)
    if hours and minutes:
        return f"{hours} h {minutes} min"
    return f"{hours} h" if hours else f"{minutes} min"


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)
