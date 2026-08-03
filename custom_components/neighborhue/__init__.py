"""The Neighborhue integration."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform, __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_integration

from .api import NeighborhueClient
from .const import (
    CONF_BASE_URL,
    CONF_NEIGHBORHOOD_ID,
    CONF_SAFETY_INTERVAL,
    DEFAULT_BASE_URL,
    DEFAULT_SAFETY_INTERVAL_MINUTES,
    DOMAIN,
    STORAGE_VERSION,
)
from .coordinator import NeighborhueCoordinator, storage_key

type NeighborhueConfigEntry = ConfigEntry[NeighborhueCoordinator]

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_user_agent(hass: HomeAssistant) -> str:
    """The one User-Agent every outbound request must carry (spec §5).

    Shared with config_flow.py rather than duplicated there. The config flow's
    validation fetch is the FIRST request an upstream operator ever sees from
    an install, so it is the worst possible place to send a version-less
    identifier: a spike of traffic from a build with a known bug would be
    indistinguishable from any other, and there would be nothing to correlate
    against a release.
    """
    integration = await async_get_integration(hass, DOMAIN)
    return f"neighborhue-ha/{integration.version} (HomeAssistant/{HA_VERSION})"


async def async_setup_entry(hass: HomeAssistant, entry: NeighborhueConfigEntry) -> bool:
    """Set up one neighbourhood."""
    user_agent = await async_user_agent(hass)

    coordinator = NeighborhueCoordinator(
        hass,
        entry,
        NeighborhueClient(
            async_get_clientsession(hass),
            entry.data.get(CONF_BASE_URL) or DEFAULT_BASE_URL,
            user_agent,
        ),
        entry.data[CONF_NEIGHBORHOOD_ID],
        timedelta(
            minutes=entry.options.get(
                CONF_SAFETY_INTERVAL, DEFAULT_SAFETY_INTERVAL_MINUTES
            )
        ),
    )

    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: NeighborhueConfigEntry
) -> bool:
    """Unload one neighbourhood.

    Store writes are immediate — every http_ok awaits async_save directly,
    with no async_delay_save and no change gate — so there is nothing pending
    to flush here and no async_shutdown override is needed. (The change gate
    was deliberately dropped during design: it made `fetched_at` mean "last
    colour change" rather than "last contact". See _persist's docstring.)
    DataUpdateCoordinator registers async_shutdown via
    config_entry.async_on_unload (we passed config_entry=entry), which only
    cancels the scheduled refresh.
    """
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the persisted payload when the entry is removed.

    Without this, every removed entry leaves an orphan .storage file, and
    re-adding the same neighbourhood restores a pre-deletion colour.

    The coordinator is already gone by the time this runs: runtime_data is
    cleared on unload, which always precedes removal. Store is rebuilt
    directly, but the key comes from coordinator.storage_key() rather than
    being re-derived inline, so this and the coordinator's own Store
    construction cannot drift apart.
    """
    await Store(hass, STORAGE_VERSION, storage_key(entry.entry_id)).async_remove()
