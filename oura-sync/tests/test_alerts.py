"""Wear alerts: when they go, what they say, and the Twilio provider behind them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from twilio.base.exceptions import TwilioRestException

from app.clients.notifications import NotificationError, TwilioNotificationProvider
from app.models.config import ConfigurationError, TwilioConfig, WearConfig, bind_section
from app.models.wear import WearStatus
from app.services.alert_service import wear_message
from tests.conftest import FakeDatabase, FakeNotifier
from tests.test_wear_service import DAY_START, StubOura, activity, at_slot, service

# at_slot(100) is 16:20 UTC on 2026-10-07: 12:20 PM EDT.
REMOVAL_TEXT = "Did You Forget Your Ring?\n\nOura last saw your ring at 12:20 PM EDT."


async def poll_through(database, notifier, steps, **config):
    """Poll once per (classes, slot) step, as the ring syncs more of the day."""
    oura = StubOura()
    wear = service(database, oura, notifier, **config)
    for classes, slot in steps:
        oura.activity = [activity(classes)]
        await wear.poll(now=at_slot(slot))
    return wear, oura


REMOVED_THEN_BACK = [
    ("1" * 100, 100),
    ("1" * 100 + "0" * 8, 108),
    ("1" * 100 + "0" * 8 + "1" * 2, 110),
]


# ── When alerts go ────────────────────────────────────────────────────────


async def test_a_removal_texts_once_in_eastern_time_and_putting_it_back_on_does_not(database):
    notifier = FakeNotifier()

    await poll_through(database, notifier, REMOVED_THEN_BACK)

    assert notifier.sent == [REMOVAL_TEXT]


async def test_put_back_on_texts_too_when_asked_for(database):
    notifier = FakeNotifier()

    await poll_through(database, notifier, REMOVED_THEN_BACK, alert_on=["NOT_WORN", "WORN"])

    assert notifier.sent == [
        REMOVAL_TEXT,
        "Your Oura ring is back on, at 1:00 PM EDT, after 40 min off.",
    ]


async def test_the_first_judgement_ever_is_not_alerted(database):
    notifier = FakeNotifier()

    await poll_through(database, notifier, [("1" * 100 + "0" * 8, 108)])

    assert notifier.sent == []


async def test_repeated_polls_do_not_repeat_an_alert(database):
    notifier = FakeNotifier()
    steps = [*REMOVED_THEN_BACK[:2], REMOVED_THEN_BACK[1], ("1" * 100 + "0" * 9, 109)]

    await poll_through(database, notifier, steps)

    assert notifier.sent == [REMOVAL_TEXT]


async def test_an_empty_alert_on_turns_alerts_off(database):
    notifier = FakeNotifier()

    await poll_through(database, notifier, REMOVED_THEN_BACK, alert_on=[])

    assert notifier.sent == []


async def test_an_unconfigured_provider_sends_nothing_and_breaks_nothing(database):
    notifier = FakeNotifier(enabled=False)

    wear, _ = await poll_through(database, notifier, REMOVED_THEN_BACK)

    assert notifier.sent == []
    assert (await wear.current(now=at_slot(110))).status is WearStatus.WORN


async def test_a_failed_send_is_retried_on_the_next_poll(database):
    notifier = FakeNotifier(failing=True)
    wear, oura = await poll_through(database, notifier, REMOVED_THEN_BACK[:2])
    (removal,) = [t for t in database["wear_transitions"].documents if t["status"] == "NOT_WORN"]
    assert "503" in removal["alert_error"]

    notifier.failing = False
    await wear.poll(now=at_slot(111))

    assert notifier.sent == [REMOVAL_TEXT]
    assert removal["alerted_at"] == at_slot(111)


async def test_an_alert_that_fails_for_an_hour_is_dropped_as_stale(database):
    notifier = FakeNotifier(failing=True)
    wear, oura = await poll_through(database, notifier, REMOVED_THEN_BACK[:2])

    notifier.failing = False
    await wear.poll(now=at_slot(108) + timedelta(hours=1, minutes=5))

    assert notifier.sent == []


# ── Removals that were over before anyone could know ──────────────────────


async def test_a_removal_that_ended_before_it_synced_texts_nothing(database):
    notifier = FakeNotifier()

    await poll_through(
        database, notifier, [("1" * 100, 100), ("1" * 100 + "0" * 8 + "1" * 20, 128)], alert_on=["NOT_WORN", "WORN"]
    )

    # Neither the stale removal nor a "back on" for a removal never texted.
    assert notifier.sent == []


async def test_a_removal_text_that_has_not_gone_yet_is_dropped_once_the_ring_is_back_on(database):
    notifier = FakeNotifier(failing=True)
    wear, oura = await poll_through(database, notifier, REMOVED_THEN_BACK)

    notifier.failing = False
    await wear.poll(now=at_slot(111))

    assert notifier.sent == []
    removal = next(t for t in database["wear_transitions"].documents if t["status"] == "NOT_WORN")
    assert removal["resolved_at"] == at_slot(110)
    assert removal.get("alerted_at") is None


# ── The 9:30 PM sync ──────────────────────────────────────────────────────
# Worn from 4 AM, off at 8:00 PM (slot 192); the phone opens the Oura app at
# 9:30 PM (slot 210), so Oura's data runs through 9:30 and no further.

OFF_AT_8PM = "1" * 192 + "0" * 18
EIGHT_PM_TEXT = "Did You Forget Your Ring?\n\nOura last saw your ring at 8:00 PM EDT."


async def sync_at_930(database, notifier, poll_slot):
    oura = StubOura()
    wear = service(database, oura, notifier)
    oura.activity = [activity("1" * 100)]
    await wear.poll(now=at_slot(100))  # worn, earlier in the day
    oura.activity = [activity(OFF_AT_8PM)]
    return await wear.poll(now=at_slot(poll_slot))


async def test_the_poll_after_the_evening_sync_texts_about_the_removal(database):
    notifier = FakeNotifier()

    state = await sync_at_930(database, notifier, poll_slot=213)  # 9:45 PM

    assert state.status is WearStatus.NOT_WORN
    assert notifier.sent == [EIGHT_PM_TEXT]


async def test_a_sync_that_reaches_oura_late_still_texts_the_removal(database):
    notifier = FakeNotifier()

    # 11:00 PM: the data ends 90 minutes ago, too old to say what is happening now.
    state = await sync_at_930(database, notifier, poll_slot=228)

    assert state.status is WearStatus.UNKNOWN
    assert notifier.sent == [EIGHT_PM_TEXT]
    (removal,) = [t for t in database["wear_transitions"].documents if t["status"] == "NOT_WORN"]
    assert removal["at"] == at_slot(192)


async def test_evidence_older_than_the_transition_age_is_history_not_an_alert(database):
    notifier = FakeNotifier()

    # 1:20 AM: the data ends 230 minutes ago, past the 180-minute limit.
    await sync_at_930(database, notifier, poll_slot=256)

    assert notifier.sent == []
    (removal,) = database["wear_transitions"].documents
    assert (removal["status"], removal["at"], removal["live"]) == ("NOT_WORN", at_slot(192), False)


def test_the_transition_age_never_undercuts_the_status_age():
    config = WearConfig(max_evidence_age_minutes=240, transition_max_age_minutes=60)
    wear = service(FakeDatabase(), StubOura(), FakeNotifier(), **config.model_dump())

    assert wear._transition_max_age == timedelta(minutes=240)  # noqa: SLF001


# ── What they say ─────────────────────────────────────────────────────────

EASTERN = ZoneInfo("America/New_York")


def transition(status, at, previous_at=None) -> dict:
    return {"status": status, "at": at, "detected_at": at, "previous_at": previous_at}


def test_winter_times_read_est():
    at = datetime(2026, 1, 15, 17, 5, tzinfo=UTC)

    message = wear_message(transition("NOT_WORN", at), EASTERN, at + timedelta(minutes=30))

    assert message == "Did You Forget Your Ring?\n\nOura last saw your ring at 12:05 PM EST."


def test_a_removal_seen_after_midnight_names_its_day():
    # 11:50 PM EDT Wednesday, texted at 12:20 AM Thursday.
    at = datetime(2026, 10, 8, 3, 50, tzinfo=UTC)

    message = wear_message(transition("NOT_WORN", at), EASTERN, at + timedelta(minutes=30))

    assert message == "Did You Forget Your Ring?\n\nOura last saw your ring on Wed at 11:50 PM EDT."


def test_the_alert_zone_is_configurable():
    message = wear_message(transition("NOT_WORN", DAY_START), ZoneInfo("Asia/Tokyo"), DAY_START)

    assert message == "Did You Forget Your Ring?\n\nOura last saw your ring at 5:00 PM JST."


def test_back_on_counts_the_time_off():
    message = wear_message(
        transition("WORN", at_slot(100), previous_at=at_slot(100) - timedelta(hours=27)), EASTERN, at_slot(100)
    )

    assert message == "Your Oura ring is back on, at 12:20 PM EDT, after 27 h off."


# ── The Twilio provider ───────────────────────────────────────────────────

TWILIO = {
    "account_sid": "AC00000000000000000000000000000000",
    "auth_token": "token",  # noqa: S106 - fixture value
    "from_number": "+15555550100",
    "to_numbers": ["+15555550111", "+15555550122"],
}


class FakeMessages:
    def __init__(self, fail_for: str | None = None) -> None:
        self.created: list[dict] = []
        self.fail_for = fail_for

    async def create_async(self, *, to, from_, body):
        if to == self.fail_for:
            raise TwilioRestException(400, "https://api.twilio.com", msg=f"bad number {to}", code=21211)
        self.created.append({"to": to, "from_": from_, "body": body})
        return type("Message", (), {"sid": f"SM{len(self.created)}"})()


def twilio(messages: FakeMessages) -> TwilioNotificationProvider:
    provider = TwilioNotificationProvider(TwilioConfig(**TWILIO))
    provider._client = type("Client", (), {"messages": messages})()  # noqa: SLF001
    return provider


async def test_twilio_texts_every_recipient_from_the_configured_number():
    messages = FakeMessages()

    await twilio(messages).send("Oura: ring off since 12:20 PM.")

    assert messages.created == [
        {"to": "+15555550111", "from_": "+15555550100", "body": "Oura: ring off since 12:20 PM."},
        {"to": "+15555550122", "from_": "+15555550100", "body": "Oura: ring off since 12:20 PM."},
    ]


async def test_a_rejected_recipient_is_reported_without_its_number_and_the_rest_still_go():
    messages = FakeMessages(fail_for="+15555550111")

    with pytest.raises(NotificationError) as raised:
        await twilio(messages).send("hello")

    assert [m["to"] for m in messages.created] == ["+15555550122"]
    assert "***0111" in raised.value.message and "21211" in raised.value.message
    assert "+15555550111" not in raised.value.message


async def test_twilio_without_configuration_is_disabled_and_refuses_to_send():
    provider = TwilioNotificationProvider(TwilioConfig())

    assert provider.enabled is False
    with pytest.raises(NotificationError):
        await provider.send("hello")


def test_a_configured_twilio_provider_is_enabled():
    assert TwilioNotificationProvider(TwilioConfig(**TWILIO)).enabled is True


# ── Configuration ─────────────────────────────────────────────────────────


def test_half_a_twilio_section_fails_at_startup_without_echoing_secrets():
    with pytest.raises(ConfigurationError) as raised:
        bind_section(TwilioConfig, "twilio", {"account_sid": "AC123", "auth_token": "s3cret"})

    assert "from_number" in str(raised.value) and "to_numbers" in str(raised.value)
    assert "s3cret" not in str(raised.value)


def test_unknown_cannot_be_alerted_on():
    with pytest.raises(ConfigurationError):
        bind_section(WearConfig, "wear", {"alert_on": ["UNKNOWN"]})


def test_by_default_only_a_removal_alerts_in_eastern_time():
    config = WearConfig()

    assert config.alert_on == [WearStatus.NOT_WORN]
    assert config.alert_zone == ZoneInfo("America/New_York")


def test_an_unknown_alert_timezone_fails_at_startup():
    with pytest.raises(ConfigurationError):
        bind_section(WearConfig, "wear", {"alert_timezone": "Eastern Standard"})


def test_the_fixture_times_are_what_the_messages_assume():
    # at_slot is UTC; every EDT rendering above depends on this.
    assert at_slot(100) == datetime(2026, 10, 7, 16, 20, tzinfo=UTC)
