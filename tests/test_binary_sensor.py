"""The stale problem sensor."""

from __future__ import annotations

from datetime import timedelta

from custom_components.neighborhue.binary_sensor import NeighborhueStaleSensor
from custom_components.neighborhue.const import DOMAIN, NOT_FOUND_MIN_SPAN, STALE_GRACE
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform as ep
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.conftest import setup_integration
from tests.test_api import URL, make_payload
from tests.test_coordinator import build

STALE = "binary_sensor.sunset_hill_stale"
COLOR = "sensor.sunset_hill_color"


def _get_live_entity(hass: HomeAssistant, entity_id: str):
    """Fetch the real, added-to-hass entity object behind `entity_id`.

    Needed for tests that must exercise the actual `async_added_to_hass`
    lifecycle (listener registration, `async_on_remove`) rather than a
    hand-built entity that was never wired into a platform -- constructing
    an entity and calling `async_added_to_hass()` on it directly registers a
    real coordinator listener without ever tearing it down, which leaks the
    coordinator's own refresh timer past the test.
    """
    for platform in ep.async_get_platforms(hass, DOMAIN):
        if entity_id in platform.entities:
            return platform.entities[entity_id]
    raise AssertionError(f"{entity_id} is not registered in any platform")


def _force_definitive_404(coordinator) -> None:
    """Fast-forward a coordinator straight to the definitive-404 gates.

    Mirrors tests/test_sensor.py::test_last_updated_is_diagnostic_and_survives_a_hard_failure:
    both the count and the span gate must be crossed, or the next 404 merely
    retains instead of raising.
    """
    coordinator._not_found_count = 99
    coordinator._not_found_since = (
        dt_util.utcnow() - NOT_FOUND_MIN_SPAN - timedelta(seconds=1)
    )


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


async def test_initial_add_arms_the_timer(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Kills a mutant that drops the initial `self._schedule_check()` call in

    `async_added_to_hass` -- without it, no timer exists until the FIRST
    coordinator update, and on the definitive-404 path (see
    test_alarm_survives_the_silent_coordinator below) there may never be one.
    Goes through the real setup so the entity's listener registration is
    properly torn down afterward instead of leaking the coordinator's own
    refresh timer.
    """
    await setup_integration(hass, aioclient_mock, make_payload(60))

    entity = _get_live_entity(hass, STALE)

    assert entity._unsub_timer is not None


async def test_alarm_survives_the_silent_coordinator(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """The scenario this entity exists for.

    update_coordinator.py's `_async_refresh` contains:

        if not self.last_update_success and not previous_update_success:
            return          # async_update_listeners() never reached

    so on a definitive 404, only the FIRST consecutive failure notifies
    listeners; every one after that is silent. This entity's own timer is the
    only thing that can still raise the alarm afterward -- proven here by
    forcing two consecutive definitive failures, confirming the second one
    does not notify, then advancing 45 minutes with no further coordinator
    help and checking the sensor still turns on.
    """
    entry = await setup_integration(hass, aioclient_mock, make_payload(60))
    coordinator = entry.runtime_data

    notified = 0
    real_notify = coordinator.async_update_listeners

    def _counting_notify() -> None:
        nonlocal notified
        notified += 1
        real_notify()

    coordinator.async_update_listeners = _counting_notify

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    _force_definitive_404(coordinator)

    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.last_update_success is False
    assert notified == 1, "the first consecutive failure must still notify"

    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.last_update_success is False
    assert notified == 1, "a second consecutive failure must NOT notify"

    freezer.tick(timedelta(minutes=45))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(STALE).state == STATE_ON


async def test_stale_sensor_stays_available_through_a_definitive_404(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """entity.py's whole justification for NeighborhueDiagnosticEntity: "a

    problem sensor that becomes unavailable exactly when there is a problem
    is worse than no sensor at all". Swapping the base class to plain
    NeighborhueEntity gates availability on last_update_success instead of
    `retained is not None`, which would make this entity go unavailable in
    exactly the scenario it exists to report.
    """
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    _force_definitive_404(coordinator)

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    # The contrast is the point: the primary entity goes away, the diagnostic
    # does not.
    assert hass.states.get(COLOR).state == STATE_UNAVAILABLE
    assert hass.states.get(STALE).state != STATE_UNAVAILABLE
