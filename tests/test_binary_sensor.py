"""The stale problem sensor."""

from __future__ import annotations

from datetime import timedelta

from custom_components.neighborhue.binary_sensor import NeighborhueStaleSensor
from custom_components.neighborhue.const import STALE_GRACE
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.conftest import setup_integration
from tests.test_api import URL, make_payload
from tests.test_coordinator import build

STALE = "binary_sensor.sunset_hill_stale"


async def test_entity_id_uses_the_translation_key(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Without _attr_translation_key this would be ..._problem."""
    await setup_integration(hass, aioclient_mock)
    assert hass.states.get(STALE) is not None
    assert hass.states.get("binary_sensor.sunset_hill_problem") is None


async def test_is_diagnostic(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    entry = er.async_get(hass).async_get(STALE)
    assert entry.entity_category == er.EntityCategory.DIAGNOSTIC


async def test_device_class_is_problem(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A different device class (or none) changes both icon and voice-assistant framing."""
    await setup_integration(hass, aioclient_mock)
    assert hass.states.get(STALE).attributes.get("device_class") == "problem"


async def test_fresh_colour_is_not_stale(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    # make_payload keeps next_rotation_at and seconds_until_rotation consistent;
    # a hand-edited next_rotation_at would disagree with the scheduler.
    await setup_integration(hass, aioclient_mock, make_payload(5 * 3600))
    assert hass.states.get(STALE).state == STATE_OFF


async def test_no_alarm_during_the_grace_period(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """Without the grace this fires every single morning.

    6 minutes past a 60-second rotation is well past due, but still well
    inside the 30-minute grace -- a grace mutated to zero would flip this ON.
    """
    await setup_integration(hass, aioclient_mock, make_payload(60))

    freezer.tick(timedelta(minutes=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(STALE).state == STATE_OFF


async def test_turns_on_once_materially_stale(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    await setup_integration(hass, aioclient_mock, make_payload(60))

    freezer.tick(timedelta(minutes=45))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(STALE).state == STATE_ON


async def test_is_on_none_without_a_retained_payload(hass: HomeAssistant) -> None:
    """Guards `if (data := self.coordinator.retained) is None: return None`.

    A coordinator that has never successfully fetched (and restored nothing)
    holds no payload at all; without the guard this would crash on
    `None.next_rotation_at` instead of reporting unknown.
    """
    coordinator = build(hass)
    entity = NeighborhueStaleSensor(coordinator)
    assert coordinator.retained is None
    assert entity.is_on is None


async def test_stays_off_exactly_at_the_grace_boundary_then_flips(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """Pins the `>` in `now > next_rotation_at + STALE_GRACE`.

    A mutation to `>=` would turn this ON at the exact boundary instant
    instead of one tick later -- exactly the kind of daily-false-alarm bug
    the grace period exists to prevent.
    """
    aioclient_mock.get(URL, json=make_payload(60))
    coordinator = build(hass)
    await coordinator.async_refresh()
    entity = NeighborhueStaleSensor(coordinator)

    deadline = coordinator.retained.next_rotation_at + STALE_GRACE

    freezer.move_to(deadline)
    assert entity.is_on is False

    freezer.move_to(deadline + timedelta(microseconds=1))
    assert entity.is_on is True


async def test_on_deadline_pushes_a_state_write(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The whole point of the timer: without this call nothing re-evaluates

    the entity on the definitive-404 path, where the coordinator stops
    notifying listeners after the first failure.
    """
    aioclient_mock.get(URL, json=make_payload(60))
    coordinator = build(hass)
    await coordinator.async_refresh()
    entity = NeighborhueStaleSensor(coordinator)

    written = False

    def _fake_write() -> None:
        nonlocal written
        written = True

    entity.async_write_ha_state = _fake_write
    entity._unsub_timer = lambda: None  # pretend a timer is live

    entity._on_deadline(None)

    assert written is True
    assert entity._unsub_timer is None


async def test_a_coordinator_update_reschedules_the_deadline(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A payload that arrives mid-flight must move the alarm, not leave it

    pinned to the previous colour-day's deadline. Without rescheduling on
    every `_handle_coordinator_update`, only the very first `async_added_to_hass`
    call ever arms a timer, and the entity goes permanently silent the moment
    a second payload lands. Calling `_handle_coordinator_update` directly (as
    the coordinator itself does on every listener notification) isolates this
    from the coordinator's OWN background refresh cadence, which -- because
    DataUpdateCoordinator defaults to always_update=True -- would otherwise
    also poke `async_write_ha_state` on an unrelated schedule and mask a
    missing reschedule here.
    """
    aioclient_mock.get(URL, json=make_payload(60))
    coordinator = build(hass)
    await coordinator.async_refresh()
    entity = NeighborhueStaleSensor(coordinator)
    entity.async_write_ha_state = lambda: None

    scheduled = []
    entity._schedule_check = lambda: scheduled.append(True)

    entity._handle_coordinator_update()

    assert scheduled == [True]
