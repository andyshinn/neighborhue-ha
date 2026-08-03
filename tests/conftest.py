"""Fixtures for Neighborhue tests."""

# ruff: noqa: I001 - import ORDER in this file is load-bearing, see below.
# `ruff check --fix` sorts the pytest_homeassistant_custom_component imports
# above `import custom_components`, which is the one reordering in this repo
# that touches a documented constraint rather than pure style. Left pinned
# rather than reformatted: nothing about a green suite proves the reordered
# form is safe under a different collection order, and there is no upside to
# trading that for alphabetical tidiness in a nineteen-line import block.

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import pytest

# Bind sys.modules["custom_components"] to THIS repo before HA's
# loader._async_mount_config_dir binds it to phcc's testing_config copy.
# Without this a test module that never imports custom_components.* at module
# scope sees an empty custom-integration set.
import custom_components  # noqa: F401
from custom_components.neighborhue.const import CONF_NEIGHBORHOOD_ID, DOMAIN
from homeassistant.core import HomeAssistant

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

# pytest-homeassistant-custom-component registers itself via its pytest11 entry
# point. Do NOT add a pytest_plugins line.


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    enable_custom_integrations: None,
) -> Generator[None]:
    """Enable loading of custom_components/ in every test."""
    yield


async def setup_integration(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    payload: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Register a mocked response and bring one config entry to LOADED.

    payload=None means make_payload(): a payload whose rotation is relative to
    the current (possibly frozen) clock. Never default to the frozen literal
    PAYLOAD here — its absolute next_rotation_at is in the past, which sends
    every refresh down the coordinator's stale-colour-day branch.
    """
    from tests.test_api import URL, UUID, make_payload

    aioclient_mock.get(URL, json=payload if payload is not None else make_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UUID,
        entry_id="entry1",
        title="Sunset Hill",
        data={CONF_NEIGHBORHOOD_ID: UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
