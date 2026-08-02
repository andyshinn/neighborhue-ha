"""Change event and device trigger."""

from __future__ import annotations

from custom_components.neighborhue.const import (
    CONF_NEIGHBORHOOD_ID,
    DOMAIN,
    EVENT_NEIGHBORHUE,
    EVENT_TYPE_COLOR_CHANGED,
)
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.core import HomeAssistant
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
