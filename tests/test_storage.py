"""Store persistence: restore, age gating, isolation, and cleanup."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from custom_components.neighborhue.const import DOMAIN, STORAGE_VERSION
from custom_components.neighborhue.coordinator import NeighborhueCoordinator
from custom_components.neighborhue.api import NeighborhueClient
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.test_api import BASE, PAYLOAD, URL, UUID, make_payload
from tests.test_coordinator import SAFETY

OTHER_UUID = "11111111-2222-4333-8444-555555555555"


def build_with_entry(
    hass: HomeAssistant, entry: MockConfigEntry, uuid: str = UUID
) -> NeighborhueCoordinator:
    """Build a coordinator whose entry is ready for the first refresh.

    async_config_entry_first_refresh raises ConfigEntryError unless the entry is
    SETUP_IN_PROGRESS, and it is the ONLY path that runs _async_setup (and so
    _async_restore). A plain async_refresh() restores nothing.
    """
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    client = NeighborhueClient(async_get_clientsession(hass), BASE, "neighborhue-ha/test")
    return NeighborhueCoordinator(hass, entry, client, uuid, SAFETY)


def storage_doc(uuid: str, fetched_at: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": f"{DOMAIN}.{uuid}-entry",
        "data": {
            "neighborhood_id": uuid,
            "fetched_at": fetched_at,
            "last_event_hex": payload["color"]["hex"].upper(),
            "last_event_day_index": payload["day_index"],
            "payload": {
                "id": uuid,
                "name": payload["name"],
                "timezone": payload["timezone"],
                "rotation_hour": payload["rotation_hour"],
                "hex": payload["color"]["hex"].upper(),
                "rgb": payload["color"]["rgb"],
                "hsl": payload["color"]["hsl"],
                "color_name": payload["color"]["name"],
                "palette": payload["palette"],
                "rotated_at": payload["rotated_at"],
                "next_rotation_at": payload["next_rotation_at"],
                "seconds_until_rotation": payload["seconds_until_rotation"],
                "day_index": payload["day_index"],
            },
        },
    }


async def test_successful_fetch_persists(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=make_payload())

    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    # The write is immediate; there is nothing to flush.
    stored = hass_storage[f"{DOMAIN}.entry1"]["data"]
    assert stored["neighborhood_id"] == UUID
    assert stored["payload"]["hex"] == "#E4572E"


async def test_cold_start_during_outage_serves_the_stored_payload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """The whole point: entities must come up populated, not SETUP_RETRY."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    doc = storage_doc(UUID, dt_util.utcnow().isoformat(), make_payload())
    doc["key"] = f"{DOMAIN}.entry1"
    hass_storage[f"{DOMAIN}.entry1"] = doc

    aioclient_mock.get(URL, status=500, text="boom")
    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"
    assert coordinator.retained_source == "store"


async def test_payload_older_than_the_age_gate_is_discarded(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """A three-week-old fetch must not be served as a confident value."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    old = (dt_util.utcnow() - timedelta(days=21)).isoformat()
    doc = storage_doc(UUID, old, make_payload())
    doc["key"] = f"{DOMAIN}.entry1"
    hass_storage[f"{DOMAIN}.entry1"] = doc

    aioclient_mock.get(URL, status=500, text="boom")
    coordinator = build_with_entry(hass, entry)
    # first_refresh, not async_refresh: only first_refresh runs _async_setup, and
    # it raises ConfigEntryNotReady when the refresh fails.
    with pytest.raises(ConfigEntryNotReady):
        await coordinator.async_config_entry_first_refresh()

    assert coordinator.last_update_success is False
    # Assert the restore was actively rejected, not merely absent.
    assert coordinator.retained is None
    assert coordinator.retained_source is None


async def test_payload_for_a_different_neighborhood_is_discarded(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """Guards a hand-edited or half-migrated .storage file."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    doc = storage_doc(OTHER_UUID, dt_util.utcnow().isoformat(), make_payload())
    doc["key"] = f"{DOMAIN}.entry1"
    hass_storage[f"{DOMAIN}.entry1"] = doc

    aioclient_mock.get(URL, status=500, text="boom")
    coordinator = build_with_entry(hass, entry)
    with pytest.raises(ConfigEntryNotReady):
        await coordinator.async_config_entry_first_refresh()

    assert coordinator.last_update_success is False
    assert coordinator.retained is None
    assert coordinator.retained_source is None


@pytest.mark.parametrize(
    "corrupt_payload",
    [{"hex": "banana"}, "not-an-object", None],
    ids=["bad-hex", "payload-not-an-object", "no-payload"],
)
async def test_corrupt_storage_degrades_gracefully(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict,
    corrupt_payload: Any,
) -> None:
    """_async_setup must never raise — a raise becomes SETUP_RETRY with no entities.

    fetched_at MUST be valid here: _async_restore returns early on an unparseable
    fetched_at, so without it Neighborhood.from_dict is never reached and the
    try/except in _async_setup is never exercised.
    """
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    hass_storage[f"{DOMAIN}.entry1"] = {
        "version": STORAGE_VERSION,
        "key": f"{DOMAIN}.entry1",
        "data": {
            "neighborhood_id": UUID,
            "fetched_at": dt_util.utcnow().isoformat(),
            "payload": corrupt_payload,
        },
    }

    aioclient_mock.get(URL, json=make_payload())
    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"


async def test_two_entries_do_not_share_storage(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """A shared key would put one neighbourhood's colour on the other's lights."""
    entry_a = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="a", data={})
    entry_b = MockConfigEntry(domain=DOMAIN, unique_id=OTHER_UUID, entry_id="b", data={})
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)

    other_url = f"{BASE}/v1/neighborhoods/{OTHER_UUID}"
    aioclient_mock.get(URL, json=make_payload())
    aioclient_mock.get(
        other_url,
        json=make_payload(
            id=OTHER_UUID,
            color={**PAYLOAD["color"], "hex": "#00FF00"},
        ),
    )

    coord_a = build_with_entry(hass, entry_a, UUID)
    coord_b = build_with_entry(hass, entry_b, OTHER_UUID)
    await coord_a.async_config_entry_first_refresh()
    await coord_b.async_config_entry_first_refresh()

    assert hass_storage[f"{DOMAIN}.a"]["data"]["payload"]["hex"] == "#E4572E"
    assert hass_storage[f"{DOMAIN}.b"]["data"]["payload"]["hex"] == "#00FF00"


async def test_remove_store_deletes_the_file(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """async_remove_store must delete the stored document."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=make_payload())

    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    assert f"{DOMAIN}.entry1" in hass_storage

    await coordinator.async_remove_store()
    assert f"{DOMAIN}.entry1" not in hass_storage


async def test_fetched_at_tracks_contact_not_colour_change(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict,
    freezer,
) -> None:
    """`fetched_at` means "when we last reached the service".

    It is deliberately NOT gated on the payload having changed. A change gate
    would freeze it at the last rotation, so after a restart mid-outage the
    last_updated sensor would under-report by up to a whole rotation period —
    in exactly the scenario this persistence exists for.

    Do NOT call async_shutdown() first: it sets _shutdown_requested and every
    later _async_refresh returns immediately, which would make this vacuous.
    """
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=make_payload())

    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    stored = hass_storage[f"{DOMAIN}.entry1"]["data"]
    first_contact = stored["fetched_at"]
    colour = stored["payload"]["hex"]

    freezer.tick(timedelta(minutes=5))
    await coordinator.async_refresh()

    stored = hass_storage[f"{DOMAIN}.entry1"]["data"]
    # Prove the second fetch really happened before asserting on its effect.
    assert aioclient_mock.call_count == 2
    assert stored["fetched_at"] > first_contact
    assert stored["payload"]["hex"] == colour


async def test_not_modified_branch_also_persists(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict,
    freezer,
) -> None:
    """`_persist` is called on BOTH success branches, not only on a fresh fetch.

    A 304 still means we reached the service, so `fetched_at` must advance even
    though the body (and so the colour) did not change. Deleting the
    `await self._persist()` call from the NotModified branch left the rest of
    the suite green until this test existed — nothing else in the suite drives
    a 304 while asserting on `hass_storage`.
    """
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=make_payload(), headers={"ETag": 'W/"a"'})

    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    first_contact = hass_storage[f"{DOMAIN}.entry1"]["data"]["fetched_at"]

    freezer.tick(timedelta(minutes=5))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=304, text="", headers={"ETag": 'W/"a"'})
    await coordinator.async_refresh()

    assert coordinator.serving_retained is False  # a 304 is a success, not a retain
    stored = hass_storage[f"{DOMAIN}.entry1"]["data"]
    assert stored["fetched_at"] > first_contact
    assert stored["payload"]["hex"] == "#E4572E"


async def test_persist_is_a_noop_without_a_retained_payload(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    """`_persist` must never write a document with no payload to attach.

    Neither call site in `_async_update_data` can currently reach `_persist`
    with `self._retained` still `None` (both follow a branch that just set
    it), so this guard is otherwise dead code by the rest of the suite's
    lights. Calling `_persist` directly is the only way to exercise it, and it
    matters because a future call site (Task 9 also touches this file) could
    invoke it before a payload is held.
    """
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    coordinator = build_with_entry(hass, entry)

    await coordinator._persist()

    assert f"{DOMAIN}.entry1" not in hass_storage


async def test_restore_with_unparseable_fetched_at_does_not_raise(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    """`_async_restore` must return cleanly on a missing/unparseable `fetched_at`.

    Calling `_async_restore` directly (bypassing `_async_setup`'s bare
    `except Exception`) is the only way this guard has teeth: through
    `_async_setup` the outer catch-all also swallows the `AttributeError` that
    `dt_util.as_utc(None)` would otherwise raise, so a black-box test via
    `async_config_entry_first_refresh` cannot tell "the guard returned early"
    from "an exception escaped and was caught one frame up".
    """
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    hass_storage[f"{DOMAIN}.entry1"] = {
        "version": STORAGE_VERSION,
        "key": f"{DOMAIN}.entry1",
        "data": {
            "neighborhood_id": UUID,
            "fetched_at": None,
            "payload": {"id": UUID},
        },
    }
    coordinator = build_with_entry(hass, entry)

    await coordinator._async_restore()

    assert coordinator.retained is None
    assert coordinator.retained_source is None
