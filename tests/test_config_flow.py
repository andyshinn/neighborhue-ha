"""Config flow, id normalisation, options and reconfigure."""

from __future__ import annotations

import pytest

from custom_components.neighborhue.config_flow import extract_uuid
from custom_components.neighborhue.const import (
    CONF_BASE_URL,
    CONF_NEIGHBORHOOD_ID,
    CONF_SAFETY_INTERVAL,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.test_api import PAYLOAD, URL, UUID, make_payload


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (UUID, UUID),
        (UUID.upper(), UUID),
        (f"  {UUID}  ", UUID),
        (f"https://neighborhue.app/n/{UUID}", UUID),
        (f"https://api.neighborhue.app/v1/neighborhoods/{UUID}", UUID),
        (f"https://neighborhue.app/n/{UUID}?utm=x#frag", UUID),
        (f"https://neighborhue.app/n/{UUID}/", UUID),
        ("not-a-uuid", None),
        ("", None),
        ("6e2cd395-4d85-4ee5-9eca-f4739b4b68c", None),  # 31 hex chars
        (f"{UUID} and 11111111-2222-4333-8444-555555555555", None),  # ambiguous
    ],
)
def test_extract_uuid(raw: str, expected: str | None) -> None:
    assert extract_uuid(raw) == expected


async def test_user_flow_creates_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=make_payload())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Sunset Hill"
    assert result["data"][CONF_NEIGHBORHOOD_ID] == UUID
    assert result["result"].unique_id == UUID


async def test_uppercase_uuid_is_normalised_and_succeeds(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The upstream path segment is case-sensitive; uppercase would 404."""
    aioclient_mock.get(URL, json=make_payload())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID.upper()}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_NEIGHBORHOOD_ID] == UUID


async def test_null_name_falls_back_to_a_readable_title(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The live demo neighbourhood has name: null."""
    aioclient_mock.get(URL, json=make_payload(name=None))
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["title"] == f"Neighborhue {UUID[:8]}"


async def test_name_override_wins(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=make_payload())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID, "name": "Home Block"}
    )
    assert result["title"] == "Home Block"


@pytest.mark.parametrize(
    ("mock", "user_input", "error"),
    [
        ({"json": PAYLOAD}, {CONF_NEIGHBORHOOD_ID: "nonsense"}, "invalid_id"),
        (
            {"status": 404, "json": {"error": "neighborhood_not_found"}},
            {CONF_NEIGHBORHOOD_ID: UUID},
            "neighborhood_not_found",
        ),
        ({"exc": TimeoutError()}, {CONF_NEIGHBORHOOD_ID: UUID}, "cannot_connect"),
        ({"status": 500, "text": "boom"}, {CONF_NEIGHBORHOOD_ID: UUID}, "cannot_connect"),
        ({"text": "<html>"}, {CONF_NEIGHBORHOOD_ID: UUID}, "unknown"),
    ],
)
async def test_error_paths_then_recovery(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock: dict,
    user_input: dict,
    error: str,
) -> None:
    aioclient_mock.get(URL, **mock)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    # The form must remain usable after an error.
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload())
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_duplicate_aborts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id=UUID, data={}).add_to_hass(hass)
    aioclient_mock.get(URL, json=make_payload())

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure_updates_name_and_title(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The reconfigure step is 40 lines of control flow; drive it, do not assume."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UUID,
        title="Sunset Hill",
        data={CONF_NEIGHBORHOOD_ID: UUID},
    )
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=make_payload())

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID, "name": "Home Block"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["name"] == "Home Block"
    # The entry card must not keep showing the old title while the device renames.
    assert entry.title == "Home Block"


async def test_reconfigure_rejects_a_different_neighborhood(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UUID, data={CONF_NEIGHBORHOOD_ID: UUID}
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NEIGHBORHOOD_ID: "11111111-2222-4333-8444-555555555555"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"


async def test_reconfigure_error_then_retry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UUID, data={CONF_NEIGHBORHOOD_ID: UUID}
    )
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, status=500, text="boom")

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload())
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


async def test_options_flow_updates_the_interval(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """OptionsFlowWithReload reloads the entry in the background.

    The mock registration and the block_till_done are what stop that reload from
    firing an unmocked request once Task 7 adds async_setup_entry, which would
    push the entry to SETUP_RETRY and leave a retry timer for verify_cleanup to
    trip over. Do not remove them just because the assertions do not read them.
    """
    aioclient_mock.get(URL, json=make_payload())
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UUID, data={CONF_NEIGHBORHOOD_ID: UUID}
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SAFETY_INTERVAL: 60}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_SAFETY_INTERVAL] == 60


async def test_translation_keys_exist_for_every_error_and_abort() -> None:
    """hassfest does not cross-check emitted keys; a miss shows a raw key in the UI."""
    import json
    from pathlib import Path

    path = (
        Path(__file__).parent.parent
        / "custom_components/neighborhue/translations/en.json"
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    errors = data["config"]["error"]
    for key in ("invalid_id", "cannot_connect", "neighborhood_not_found", "unknown"):
        assert key in errors
    aborts = data["config"]["abort"]
    # already_in_progress is reachable: async_set_unique_id defaults to
    # raise_on_progress=True, and custom integrations get no core fallback string.
    for key in (
        "already_configured",
        "already_in_progress",
        "reconfigure_successful",
        "unique_id_mismatch",
    ):
        assert key in aborts
