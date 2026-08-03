"""Change event and device trigger."""

from __future__ import annotations

import asyncio

from custom_components.neighborhue.const import (
    CONF_NEIGHBORHOOD_ID,
    DOMAIN,
    EVENT_NEIGHBORHUE,
    EVENT_TYPE_COLOR_CHANGED,
)
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_get_device_automations,
    async_mock_service,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_unordered import unordered

from tests.conftest import setup_integration
from tests.test_api import BASE, PAYLOAD, URL, UUID, make_payload

OTHER_UUID = "11111111-2222-4333-8444-555555555555"


def green_payload() -> dict:
    """Tomorrow's colour-day, built against the clock at call time.

    Must be a function, not a module constant: make_payload reads the clock, and
    a constant would freeze it at import time. A payload whose next_rotation_at
    is already past sends the coordinator down the stale-colour-day branch and
    no event is ever fired.
    """
    return make_payload(
        day_index=9693,
        color={**PAYLOAD["color"], "hex": "#00FF00", "rgb": [0, 255, 0]},
    )


async def test_no_event_on_first_install(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)
    await setup_integration(hass, aioclient_mock)
    assert events == []


async def test_event_fires_once_on_a_colour_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload())
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(events) == 1
    data = events[0].data
    assert data["type"] == EVENT_TYPE_COLOR_CHANGED
    assert data["hex"] == "#00FF00"
    assert data["rgb"] == [0, 255, 0]
    assert data["day_index"] == 9693
    assert data["id"] == UUID
    assert data["device_id"] == dr.async_get(hass).async_get_device(
        identifiers={(DOMAIN, UUID)}
    ).id
    # The rest of the payload, so a future edit cannot silently drop or
    # scramble a field without a test noticing.
    assert data["name"] == "Sunset Hill"
    assert data["hsl"] == [14, 78, 54]
    assert data["color_name"] == "Sunset Orange"
    assert data["palette"] == "rainbow"
    assert data["timezone"] == "America/Chicago"
    assert data["rotation_hour"] == 7
    assert data["rotated_at"] == entry.runtime_data.data.rotated_at.isoformat()


async def test_no_event_when_the_colour_is_unchanged(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)

    for _ in range(5):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    assert events == []


async def test_palette_change_without_a_new_day_still_fires(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Keying on day_index would miss exactly this case."""
    entry = await setup_integration(hass, aioclient_mock)
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        URL,
        json=make_payload(
            palette="vivid",
            color={**PAYLOAD["color"], "hex": "#39FF14", "rgb": [57, 255, 20]},
        ),
    )
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["hex"] == "#39FF14"


async def test_rotation_during_downtime_is_announced_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """HA was down across the rotation; the user must still be told, exactly once.

    No async_shutdown() flush: Store writes are immediate, so the document is
    already on disk when setup returns.
    """
    entry = await setup_integration(hass, aioclient_mock)
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload())
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["hex"] == "#00FF00"


async def test_reload_without_a_rotation_is_silent(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    entry = await setup_integration(hass, aioclient_mock)

    events = async_capture_events(hass, EVENT_NEIGHBORHUE)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert events == []


async def test_device_trigger_is_discovered(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    # Filter by domain: async_get_device_automations also collects triggers from
    # the domains of the entities on the device, and Task 8's PROBLEM binary
    # sensor contributes binary_sensor's own "problem"/"no_problem" triggers.
    assert [t for t in triggers if t["domain"] == DOMAIN] == unordered(
        [
            {
                "platform": "device",
                "domain": DOMAIN,
                "device_id": device.id,
                "type": EVENT_TYPE_COLOR_CHANGED,
                "metadata": {},
            }
        ]
    )


async def test_device_trigger_fires_an_automation(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {
                    "platform": "device",
                    "domain": DOMAIN,
                    "device_id": device.id,
                    "type": EVENT_TYPE_COLOR_CHANGED,
                },
                "action": {
                    "service": "test.automation",
                    "data": {"hex": "{{ trigger.event.data.hex }}"},
                },
            }
        },
    )
    await hass.async_block_till_done()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload())
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data["hex"] == "#00FF00"


async def test_device_trigger_ignores_a_colour_change_on_another_device(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A device trigger bound to device A must not fire on device B's event.

    Guards the CONF_DEVICE_ID filter that async_attach_trigger builds into the
    delegated event trigger's event_data: without it, ANY neighborhue_event on
    the bus -- regardless of which neighbourhood produced it -- would satisfy
    every device trigger for every Neighborhue device.
    """
    entry_a = await setup_integration(hass, aioclient_mock)

    other_url = f"{BASE}/v1/neighborhoods/{OTHER_UUID}"
    aioclient_mock.get(other_url, json=make_payload(id=OTHER_UUID))
    entry_b = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OTHER_UUID,
        entry_id="entry2",
        title="Other Hill",
        data={CONF_NEIGHBORHOOD_ID: OTHER_UUID},
    )
    entry_b.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry_b.entry_id)
    await hass.async_block_till_done()

    device_a = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {
                    "platform": "device",
                    "domain": DOMAIN,
                    "device_id": device_a.id,
                    "type": EVENT_TYPE_COLOR_CHANGED,
                },
                "action": {
                    "service": "test.automation",
                    "data": {"hex": "{{ trigger.event.data.hex }}"},
                },
            }
        },
    )
    await hass.async_block_till_done()

    # Change device B's colour: device A's trigger must stay silent.
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        other_url,
        json=make_payload(id=OTHER_UUID, color={**PAYLOAD["color"], "hex": "#00FF00"}),
    )
    await entry_b.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert calls == []

    # Change device A's own colour: NOW its trigger must fire.
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload())
    await entry_a.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].data["hex"] == "#00FF00"


async def test_device_trigger_ignores_an_event_of_a_different_type(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Guards the CONF_TYPE filter, not just CONF_DEVICE_ID.

    TRIGGER_TYPES has exactly one member today, so no *real* second event type
    exists to prove the filter discriminates on type. Firing a hand-built
    neighborhue_event with the right device_id but a foreign "type" is the
    only way to exercise that half of the filter now, and it must matter for
    whatever second trigger type a future task adds.
    """
    await setup_integration(hass, aioclient_mock)
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {
                    "platform": "device",
                    "domain": DOMAIN,
                    "device_id": device.id,
                    "type": EVENT_TYPE_COLOR_CHANGED,
                },
                "action": {
                    "service": "test.automation",
                    "data": {"hex": "{{ trigger.event.data.hex }}"},
                },
            }
        },
    )
    await hass.async_block_till_done()

    hass.bus.async_fire(
        EVENT_NEIGHBORHUE,
        {"type": "not_a_real_type", "device_id": device.id, "hex": "#123456"},
    )
    await hass.async_block_till_done()

    assert calls == []


async def test_no_event_and_rollback_when_persist_fails(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """A refresh that fails to persist must not announce an uncommitted colour.

    HA calls _async_refresh_finished unconditionally -- including when
    _async_update_data raised -- because that call sits after the
    try/except/finally in DataUpdateCoordinator._async_refresh
    (update_coordinator.py ~line 574). `await self._persist()` is the last
    statement able to raise in the Fetched branch: if it does, `self.data` is
    never committed to the new colour (core's own
    `self.data = await self._async_update_data()` assignment never
    completes), so firing the queued event would announce a colour no entity
    actually reports yet, and -- because the persisted last_event_hex would
    still be the old value -- announce it AGAIN on the next restart.

    This also proves the rollback: last_event_hex must revert to what is
    actually on disk, so the SAME colour change is detected -- and
    announced -- again once persistence starts working, rather than being
    dropped for the rest of the session.
    """
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)
    original_save = coordinator._store.async_save

    async def failing_save(data: dict) -> None:
        raise OSError("simulated .storage write failure")

    coordinator._store.async_save = failing_save

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload())
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    # A failed persist is a failed FETCH, not a reason to blank the colour:
    # after the rollback the coordinator retains, exactly like any other
    # failure (spec §7.2), so the refresh still succeeds and the entities keep
    # reporting the last known colour.
    assert coordinator.last_update_success is True
    assert coordinator.serving_retained is True
    assert events == []
    assert coordinator.data.hex == "#E4572E"  # unchanged: never committed
    assert coordinator.last_event_hex == "#E4572E"  # rolled back, not "#00FF00"
    # day_index must roll back in lockstep with hex: deleting
    # `self.last_event_day_index = previous_event_day_index` leaves every
    # other assertion in this test passing, since nothing else in the suite
    # checks day_index after a failed persist.
    assert coordinator.last_event_day_index == 9692  # rolled back, not 9693

    # Once persistence works again, the SAME colour change must still be
    # detected and announced -- not silently dropped.
    coordinator._store.async_save = original_save
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["hex"] == "#00FF00"
    assert coordinator.data.hex == "#00FF00"
    assert coordinator.last_event_day_index == 9693


async def test_failed_persist_rolls_back_retained_state_not_just_the_event_fields(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """A failed persist must roll back `_retained`/`_etag`/`retained_source`
    too, or a later 304 can smuggle the never-announced colour into
    coordinator.data behind last_event_hex's back.

    The `_async_update_data` Fetched branch assigns `self._retained`,
    `self._etag`, and `retained_source` to the new colour BEFORE `await
    self._persist()` runs. If only `last_event_hex`/`last_event_day_index`
    roll back on a failed persist (as round 1 did), those three keep pointing
    at the new, uncommitted colour. Reproduces the exact sequence that makes
    that reachable:

      1. clean install (establishes a retained payload)
      2. a colour-change fetch whose persist fails -- last_event_hex rolls
         back correctly, but (pre-fix) _retained/_etag would leak the new
         colour
      3. persistence recovers
      4. a 304 arrives carrying the SAME ETag the leaked fetch would have
         set -- entirely realistic, since the edge still holds that content
         and our own leaked validator genuinely matches it
      5. the 304 branch commits whatever `self._retained` holds into
         `self.data` unconditionally

    After step 5, sensors and the event bus must never disagree: either the
    colour change was announced, or coordinator.data still holds the old
    colour. Before the fix, step 5 flips coordinator.data to the new colour
    while last_event_hex stays old and zero events ever fire for it.
    """
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)
    original_save = coordinator._store.async_save

    async def failing_save(data: dict) -> None:
        raise OSError("simulated .storage write failure")

    coordinator._store.async_save = failing_save

    # Step 2: a colour-change fetch whose persist fails. The response carries
    # an ETag -- this is what would leak into self._etag pre-fix.
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload(), headers={"ETag": 'W/"leaked"'})
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is True  # retained, not blanked
    assert coordinator.serving_retained is True
    assert events == []
    assert coordinator.data.hex == "#E4572E"
    # The Important-1 assertions: not just the event fields, but the
    # retained payload itself must not have leaked the new colour.
    assert coordinator.retained.hex == "#E4572E"
    # Direct check on the ETag itself: the 304 below doesn't discriminate
    # this on its own (AiohttpClientMocker matches by URL, not by which
    # If-None-Match we actually sent), so it needs its own assertion.
    assert coordinator._etag is None  # rolled back, not the leaked ETag

    # Step 3: persistence recovers.
    coordinator._store.async_save = original_save

    # Step 4: a 304 arrives carrying the leaked ETag.
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=304, text="", headers={"ETag": 'W/"leaked"'})
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    # Step 5: sensors and the event bus must never disagree.
    if coordinator.data.hex == "#00FF00":
        assert len(events) == 1
        assert events[0].data["hex"] == "#00FF00"
    else:
        assert coordinator.data.hex == "#E4572E"
        assert events == []


async def test_cancelled_error_mid_persist_does_not_corrupt_state(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """`except BaseException` (not `except Exception`) is deliberate:
    asyncio.CancelledError is a BaseException, not an Exception, and a
    cancellation landing mid-`_persist` is one of the two ways this method
    has actually been observed to fail. Narrowing the clause to `Exception`
    would let a CancelledError skip the rollback entirely, permanently
    leaking last_event_hex (and, after the Important-1 fix,
    _retained/_etag/retained_source) forward and silently dropping this
    colour change for good.

    Modeled directly on test_no_event_and_rollback_when_persist_fails, with
    OSError swapped for CancelledError. DataUpdateCoordinator._async_refresh
    catches asyncio.CancelledError itself and does not re-raise unless the
    current task was actually asked to cancel (task.cancelling() > 0), which
    it was not here -- so this awaits cleanly, exactly like the OSError case.
    """
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)
    original_save = coordinator._store.async_save

    async def cancelled_save(data: dict) -> None:
        raise asyncio.CancelledError()

    coordinator._store.async_save = cancelled_save

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload())
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    assert events == []
    assert coordinator.data.hex == "#E4572E"
    assert coordinator.last_event_hex == "#E4572E"
    assert coordinator.last_event_day_index == 9692
    assert coordinator.retained.hex == "#E4572E"

    # Once persistence works again, the SAME colour change must still be
    # detected and announced -- not silently dropped by the cancellation.
    coordinator._store.async_save = original_save
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["hex"] == "#00FF00"
    assert coordinator.data.hex == "#00FF00"


async def test_failed_persist_rolls_back_retained_source_too(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """`retained_source` must roll back on a failed persist just like
    `_retained`/`_etag`/the event fields do.

    Starting from a fresh `setup_integration` steady state would not
    discriminate this: retained_source is already "network" there, and the
    Fetched branch (bug or no bug) sets it to "network" unconditionally
    before persist runs, so a missing rollback and a correct rollback would
    look identical. Forcing a different prior value ("store", as a restore
    would leave it) makes a missing rollback observable.
    """
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data
    coordinator.retained_source = "store"  # simulate a restored, not fetched, state

    async def failing_save(data: dict) -> None:
        raise OSError("simulated .storage write failure")

    coordinator._store.async_save = failing_save

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload())
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is True  # retained, not blanked
    assert coordinator.serving_retained is True
    assert coordinator.retained_source == "store"  # rolled back, not "network"


async def test_event_persisted_and_dispatched_after_data_is_committed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """Persist must land before dispatch, and self.data must be committed
    before the bus fires -- not merely "the two happen to look ordered".

    hass.bus.async_fire runs @callback listeners SYNCHRONOUSLY, so a listener
    that reads coordinator.data at fire time observes whatever _async_update_data
    actually returned by then. Combined with a spy on Store.async_save, one
    ordered log discriminates two distinct mutants:
      - firing inline from _async_update_data (before persist) instead of
        queuing for _async_refresh_finished (after persist): would put "fire"
        before "save" in `order`.
      - firing from _async_update_data itself rather than from
        _async_refresh_finished, which core only calls once self.data has
        been assigned: would make coordinator.data.hex still the OLD value at
        fire time.
    """
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data

    order: list[tuple[str, str | None]] = []
    original_save = coordinator._store.async_save

    async def spy_save(data: dict) -> None:
        order.append(("save", data.get("last_event_hex")))
        await original_save(data)

    coordinator._store.async_save = spy_save

    seen: dict[str, str] = {}

    @callback
    def _listener(event) -> None:
        order.append(("fire", event.data["hex"]))
        seen["data_hex_at_fire"] = coordinator.data.hex

    hass.bus.async_listen(EVENT_NEIGHBORHUE, _listener)

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload())
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert [step for step, _ in order] == ["save", "fire"], order
    assert order[0][1] == "#00FF00"  # the new hex was persisted before dispatch
    assert seen["data_hex_at_fire"] == "#00FF00"  # self.data was committed by fire time


async def test_event_fires_only_once_across_later_no_op_refreshes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """'Fires once' must hold across SUBSEQUENT refreshes, not just the one
    that changed the colour.

    A dispatch that forgets to clear _pending_event after firing would pass
    every other test in this file (each does exactly one refresh after the
    change) yet re-announce the same colour on every later refresh forever.
    """
    entry = await setup_integration(hass, aioclient_mock)
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload())
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(events) == 1

    for _ in range(3):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    assert len(events) == 1


async def test_trigger_schema_rejects_an_unknown_type(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """TRIGGER_SCHEMA's vol.In(TRIGGER_TYPES) is the ONLY validation here.

    async_validate_trigger_config is deliberately absent (core applies the
    module-level TRIGGER_SCHEMA automatically instead), so a bogus "type"
    must be caught by the schema itself: the automation fails config
    validation and its entity ends up unavailable, and no action ever runs.
    """
    await setup_integration(hass, aioclient_mock)
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {
                    "platform": "device",
                    "domain": DOMAIN,
                    "device_id": device.id,
                    "type": "bogus_type",
                },
                "action": {"service": "test.automation"},
            }
        },
    )
    await hass.async_block_till_done()

    states = [hass.states.get(e) for e in hass.states.async_entity_ids("automation")]
    assert states and all(state.state == "unavailable" for state in states)
    assert calls == []
