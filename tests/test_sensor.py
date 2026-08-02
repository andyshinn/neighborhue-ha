"""Sensor entities and the state-change contract that history depends on."""

from __future__ import annotations

from datetime import timedelta

from custom_components.neighborhue.const import (
    CONF_BASE_URL,
    CONF_NEIGHBORHOOD_ID,
    CONF_SAFETY_INTERVAL,
    DOMAIN,
    NOT_FOUND_MIN_SPAN,
)
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.conftest import setup_integration
from tests.test_api import PAYLOAD, URL, UUID, make_payload

COLOR = "sensor.sunset_hill_color"

EXPECTED_ATTRS = {
    "rgb", "hsl", "hex", "color_name", "palette",
    "day_index", "rotated_at", "next_rotation_at",
}


async def test_color_sensor_state_and_attributes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    state = hass.states.get(COLOR)

    assert state.state == "#E4572E"
    assert state.attributes["hex"] == "#E4572E"
    assert state.attributes["rgb"] == [228, 87, 46]
    assert isinstance(state.attributes["rgb"], list)
    assert len(state.attributes["rgb"]) == 3
    assert all(isinstance(v, int) for v in state.attributes["rgb"])
    assert state.attributes["hsl"] == [14, 78, 54]
    assert state.attributes["color_name"] == "Sunset Orange"
    assert state.attributes["day_index"] == 9692
    # rotated_at/next_rotation_at must be ISO strings, not raw datetimes: a
    # bare datetime attribute is not JSON-serialisable by the recorder/
    # websocket API, so the isoformat() call in sensor.py is load-bearing.
    assert isinstance(state.attributes["rotated_at"], str)
    assert dt_util.parse_datetime(state.attributes["rotated_at"]) is not None
    assert isinstance(state.attributes["next_rotation_at"], str)
    assert dt_util.parse_datetime(state.attributes["next_rotation_at"]) is not None


async def test_color_sensor_has_no_volatile_attributes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Anything that changes between polls would break history and state triggers."""
    await setup_integration(hass, aioclient_mock)
    attrs = set(hass.states.get(COLOR).attributes)
    # friendly_name and icon are added by HA itself.
    assert attrs - {"friendly_name", "icon"} == EXPECTED_ATTRS


async def test_null_fields_are_present_as_none(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Omitting a key on one path and emitting it on another fires a false change."""
    payload = make_payload(
        palette=None, color={**PAYLOAD["color"], "name": None}
    )
    await setup_integration(hass, aioclient_mock, payload)

    attrs = hass.states.get(COLOR).attributes
    assert attrs["palette"] is None
    assert attrs["color_name"] is None
    assert set(attrs) - {"friendly_name", "icon"} == EXPECTED_ATTRS


async def test_identical_refresh_emits_no_state_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """THE core requirement: one state object per colour change, not per poll."""
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data

    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    for _ in range(5):
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    assert [e for e in events if e.data["entity_id"] == COLOR] == []


async def test_rotation_emits_exactly_one_state_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data

    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        URL,
        json=make_payload(
            day_index=9693,
            color={**PAYLOAD["color"], "hex": "#00FF00", "rgb": [0, 255, 0]},
        ),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    changes = [e for e in events if e.data["entity_id"] == COLOR]
    assert len(changes) == 1
    assert hass.states.get(COLOR).state == "#00FF00"
    assert hass.states.get(COLOR).attributes["rgb"] == [0, 255, 0]


async def test_outage_keeps_the_colour_available(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(COLOR)
    assert state.state == "#E4572E"
    assert state.attributes["rgb"] == [228, 87, 46]


async def test_next_rotation_sensor(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    payload = make_payload()
    await setup_integration(hass, aioclient_mock, payload)
    state = hass.states.get("sensor.sunset_hill_next_rotation")
    assert state.attributes["device_class"] == "timestamp"
    expected = dt_util.parse_datetime(payload["next_rotation_at"])
    assert state.state == dt_util.as_utc(expected).isoformat()


async def test_last_updated_is_diagnostic_and_survives_a_hard_failure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A diagnostic that vanishes exactly when you need it is worse than none."""
    entry = await setup_integration(hass, aioclient_mock)
    registry = er.async_get(hass)
    assert (
        registry.async_get("sensor.sunset_hill_last_updated").entity_category
        == er.EntityCategory.DIAGNOSTIC
    )

    coordinator = entry.runtime_data
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    # BOTH gates must be crossed. The successful setup refresh reset
    # _not_found_since to None, and _handle_not_found would then set it to `now`,
    # making the span term timedelta(0) — the definitive path would never be
    # reached and the assertion below would be tautological.
    coordinator._not_found_count = 99
    coordinator._not_found_since = (
        dt_util.utcnow() - NOT_FOUND_MIN_SPAN - timedelta(seconds=1)
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    # The contrast is the point: the primary entity goes away, the diagnostic
    # does not.
    assert hass.states.get(COLOR).state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.sunset_hill_last_updated").state != STATE_UNAVAILABLE


async def test_last_updated_sensor_reports_last_http_ok(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Not just "some non-unavailable value" — the actual last_http_ok instant."""
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data
    assert coordinator.last_http_ok is not None

    state = hass.states.get("sensor.sunset_hill_last_updated")
    assert state.attributes["device_class"] == "timestamp"
    # HA renders a TIMESTAMP sensor's state with isoformat(timespec="seconds"),
    # dropping the microseconds a fresh dt_util.utcnow() carries.
    expected = dt_util.as_utc(coordinator.last_http_ok).isoformat(timespec="seconds")
    assert state.state == expected


async def test_device_registry_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})

    assert device is not None
    assert device.name == "Sunset Hill"
    assert device.manufacturer == "Neighborhue"
    assert device.model == "Neighborhood"
    assert device.serial_number == UUID
    assert device.entry_type is dr.DeviceEntryType.SERVICE


async def test_unique_ids_are_stable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    registry = er.async_get(hass)
    assert registry.async_get(COLOR).unique_id == f"{UUID}_color"


async def test_unload_leaves_no_lingering_timers(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """phcc's verify_cleanup fails the test if any timer survives teardown."""
    entry = await setup_integration(hass, aioclient_mock)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    # The entity registry writes a restored placeholder for a registered-but-
    # unloaded entity, so the state object still exists and is `unavailable` —
    # it is not None. The lingering-timer guarantee this test is named for is
    # enforced by phcc's autouse verify_cleanup, not by this assertion.
    assert hass.states.get(COLOR).state == STATE_UNAVAILABLE


async def test_color_sensor_unavailable_when_coordinator_data_is_none(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Direct proof of the `available` guard in entity.py.

    CoordinatorEntity.available alone is `coordinator.last_update_success`,
    which the current coordinator never leaves True while `.data` is None —
    but the entity explicitly guards against that combination too (see
    entity.py). Poke `.data` directly rather than relying on a code path that
    cannot currently produce this state, so the guard itself is exercised.
    """
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data
    assert coordinator.last_update_success is True

    coordinator.data = None
    coordinator.async_update_listeners()
    await hass.async_block_till_done()

    assert hass.states.get(COLOR).state == STATE_UNAVAILABLE


async def test_last_updated_diagnostic_unavailable_when_retained_is_none(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """NeighborhueDiagnosticEntity.available is keyed on `retained`, not `data`.

    Poke `_retained` directly (as the ladder/404 tests above already poke
    other private coordinator state) since nothing in the current coordinator
    ever clears it back to None on its own. Color's availability is
    unaffected, because it is keyed on `data`, which this does not touch.
    """
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data
    assert coordinator.retained is not None

    coordinator._retained = None
    coordinator.async_update_listeners()
    await hass.async_block_till_done()

    assert hass.states.get("sensor.sunset_hill_last_updated").state == STATE_UNAVAILABLE
    assert hass.states.get(COLOR).state != STATE_UNAVAILABLE


async def test_device_name_override_reaches_device_info(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """entry.data['name'] must reach DeviceInfo.name, not just the entry title.

    Deliberately gives the entry a title different from the override so a bug
    that reads entry.title instead of coordinator.device_name cannot pass by
    coincidence. Also pads the stored value with whitespace: config_flow.py
    already strips on write, so an entry written any other way (manual
    storage edit, a future import path) must still be handled by
    device_name's own .strip() — asserting on unpadded input alone would
    pass even if that .strip() were removed.
    """
    aioclient_mock.get(URL, json=make_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UUID,
        entry_id="entry-override",
        title="Some Other Title",
        data={CONF_NEIGHBORHOOD_ID: UUID, "name": "  My Custom Name  "},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})
    assert device is not None
    assert device.name == "My Custom Name"


async def test_device_name_falls_back_to_id_when_upstream_name_is_null(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """No override AND no upstream name is the NORMAL case, not an edge case —
    the live demo neighbourhood has name: null. Two mutations (replacing the
    fallback literal, and making only this specific branch return something
    else) both survived the full suite before this test existed: nothing
    previously drove a setup where BOTH override and retained().name are
    absent. Because device_name feeds has_entity_name-derived entity_ids, a
    silent regression here renames every entity for exactly these users.
    """
    aioclient_mock.get(URL, json=make_payload(name=None))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UUID,
        entry_id="entry-null-name",
        title="Irrelevant Title",
        data={CONF_NEIGHBORHOOD_ID: UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    expected_name = f"Neighborhue {UUID[:8]}"
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})
    assert device is not None
    assert device.name == expected_name

    slug = slugify(expected_name)
    assert hass.states.get(f"sensor.{slug}_color") is not None
    assert hass.states.get(f"sensor.{slug}_next_rotation") is not None
    assert hass.states.get(f"sensor.{slug}_last_updated") is not None


async def test_removing_the_entry_deletes_the_store(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """async_remove_entry must delete the persisted payload.

    Without this, every removed entry leaves an orphan .storage file, and
    re-adding the same neighbourhood silently restores a pre-deletion colour.
    """
    entry = await setup_integration(hass, aioclient_mock)
    assert f"{DOMAIN}.{entry.entry_id}" in hass_storage

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage


async def test_base_url_override_is_actually_used(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """entry.data[CONF_BASE_URL] must reach the client, not just DEFAULT_BASE_URL.

    Registers the mock ONLY at the custom host. If __init__.py ever falls
    back to DEFAULT_BASE_URL regardless of entry.data, aioclient_mock raises
    for the unregistered default URL and first refresh fails, so setup itself
    fails and this assertion is never reached.
    """
    custom_base = "https://self-hosted.example.org"
    aioclient_mock.get(f"{custom_base}/v1/neighborhoods/{UUID}", json=make_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UUID,
        entry_id="entry-custom-base",
        title="Sunset Hill",
        data={CONF_NEIGHBORHOOD_ID: UUID, CONF_BASE_URL: custom_base},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(COLOR).state == "#E4572E"


async def test_safety_interval_option_reaches_the_coordinator(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """entry.options[CONF_SAFETY_INTERVAL] must reach the coordinator's schedule.

    make_payload()'s default rotation is ~14h out, well past any of these
    intervals, so update_interval clamps to the safety interval itself
    (_schedule_from: min(safety_interval, target)) — the resulting
    update_interval is thus a direct readout of which interval was wired in.
    A wrong wiring (default 360 min always used) would leave update_interval
    at 6h instead of the configured 45 min.
    """
    aioclient_mock.get(URL, json=make_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UUID,
        entry_id="entry-custom-safety",
        title="Sunset Hill",
        data={CONF_NEIGHBORHOOD_ID: UUID},
        options={CONF_SAFETY_INTERVAL: 45},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.runtime_data.update_interval == timedelta(minutes=45)
