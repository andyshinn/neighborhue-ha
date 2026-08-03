"""Config flow, id normalisation, options and reconfigure."""

from __future__ import annotations

import re

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.neighborhue import async_user_agent
from custom_components.neighborhue.config_flow import SECTION_ADVANCED, extract_uuid
from custom_components.neighborhue.const import (
    CONF_BASE_URL,
    CONF_NEIGHBORHOOD_ID,
    CONF_SAFETY_INTERVAL,
    DEFAULT_SAFETY_INTERVAL_MINUTES,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.loader import async_get_integration

from tests.test_api import BASE, PAYLOAD, URL, UUID, make_payload

ALT_BASE = "https://alt.neighborhue.app"
ALT_URL = f"{ALT_BASE}/v1/neighborhoods/{UUID}"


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
    # unique_id must be the normalised value too, or the same neighbourhood
    # pasted in a different case later would not be recognised as a duplicate.
    assert result["result"].unique_id == UUID

    result2 = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result2 = await hass.config_entries.flow.async_configure(
        result2["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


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
    # Padded on purpose: a bare "Home Block" cannot tell a missing .strip()
    # apart from a correct one.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID, "name": "  Home Block  "}
    )
    assert result["title"] == "Home Block"
    assert result["data"]["name"] == "Home Block"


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
        # No etag is ever sent by the config flow, so a bare 304 (a caching
        # proxy or CDN being unhelpful, same class of thing api.py already
        # defends against for 404s) must not reach `result.neighborhood`.
        ({"status": 304, "text": ""}, {CONF_NEIGHBORHOOD_ID: UUID}, "unknown"),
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


async def test_invalid_base_url_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Spec §8: base_url is normalised by stripping trailing slashes and requiring https."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_NEIGHBORHOOD_ID: UUID,
            SECTION_ADVANCED: {CONF_BASE_URL: "http://api.neighborhue.app"},
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_base_url"}

    # The form must remain usable after an error.
    aioclient_mock.get(URL, json=make_payload())
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_base_url_is_normalised_and_stored(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A padded, slash-terminated base_url must be stored trimmed and bare."""
    aioclient_mock.get(URL, json=make_payload())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_NEIGHBORHOOD_ID: UUID,
            SECTION_ADVANCED: {CONF_BASE_URL: f"  {BASE}/  "},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_BASE_URL] == BASE


async def test_base_url_override_is_actually_used(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The advanced-section value must be the one used, not a hardcoded default.

    Uses a different host than DEFAULT_BASE_URL so a mutation that ignores the
    section and always fetches DEFAULT_BASE_URL cannot pass by coincidence.
    """
    aioclient_mock.get(ALT_URL, json=make_payload())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_NEIGHBORHOOD_ID: UUID,
            SECTION_ADVANCED: {CONF_BASE_URL: f"  {ALT_BASE}/  "},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_BASE_URL] == ALT_BASE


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

    # Padded on purpose: a bare "Home Block" cannot tell a missing .strip()
    # apart from a correct one.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID, "name": "  Home Block  "}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # async_update_reload_and_abort fire-and-forget schedules a reload, which
    # (now that __init__.py has a real async_setup_entry) builds a coordinator
    # and schedules a refresh timer. Without draining it here, phcc's autouse
    # verify_cleanup races that timer against teardown and fails intermittently
    # under load.
    await hass.async_block_till_done()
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
    # Drain the fire-and-forget reload's coordinator/timer setup; see the note
    # in test_reconfigure_updates_name_and_title.
    await hass.async_block_till_done()


async def test_reconfigure_null_name_falls_back_to_a_readable_title(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The reconfigure title chain must fall back the same way async_step_user does.

    All other reconfigure tests either pass a name override or fail before the
    title is computed, so the null-name fallback — the NORMAL case, since the
    live demo neighbourhood has name: null — was previously exercised only in
    async_step_user.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UUID,
        title="Sunset Hill",
        data={CONF_NEIGHBORHOOD_ID: UUID},
    )
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=make_payload(name=None))

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # Drain the fire-and-forget reload's coordinator/timer setup; see the note
    # in test_reconfigure_updates_name_and_title.
    await hass.async_block_till_done()
    assert entry.title == f"Neighborhue {UUID[:8]}"


async def test_reconfigure_uppercase_uuid_is_normalised(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Re-submitting the SAME neighbourhood in uppercase must not mismatch,
    and the stored id must stay the lowercase canonical form."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UUID, data={CONF_NEIGHBORHOOD_ID: UUID}
    )
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=make_payload())

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID.upper()}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # Drain the fire-and-forget reload's coordinator/timer setup; see the note
    # in test_reconfigure_updates_name_and_title.
    await hass.async_block_till_done()
    assert entry.data[CONF_NEIGHBORHOOD_ID] == UUID
    # No override was given, so the title must come from the upstream name
    # (make_payload()'s default "Sunset Hill"), not the id-derived fallback.
    assert entry.title == "Sunset Hill"


async def test_reconfigure_base_url_is_normalised_and_stored(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Also closes the "CONF_BASE_URL never written into data_updates" gap:
    the entry starts with no base_url in its data at all."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UUID, data={CONF_NEIGHBORHOOD_ID: UUID}
    )
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=make_payload())

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NEIGHBORHOOD_ID: UUID, CONF_BASE_URL: f"  {BASE}/  "},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # Drain the fire-and-forget reload's coordinator/timer setup; see the note
    # in test_reconfigure_updates_name_and_title.
    await hass.async_block_till_done()
    assert entry.data[CONF_BASE_URL] == BASE


async def test_reconfigure_invalid_base_url_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UUID, data={CONF_NEIGHBORHOOD_ID: UUID}
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NEIGHBORHOOD_ID: UUID, CONF_BASE_URL: "http://api.neighborhue.app"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_base_url"}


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


async def test_options_flow_default_is_the_configured_default(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The pre-filled value must be DEFAULT_SAFETY_INTERVAL_MINUTES, not a stray constant."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UUID, data={CONF_NEIGHBORHOOD_ID: UUID}
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"]({}) == {
        CONF_SAFETY_INTERVAL: DEFAULT_SAFETY_INTERVAL_MINUTES
    }


async def test_options_flow_rejects_below_the_floor(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UUID, data={CONF_NEIGHBORHOOD_ID: UUID}
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_SAFETY_INTERVAL: 5}
        )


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
    for key in (
        "invalid_id",
        "invalid_base_url",
        "cannot_connect",
        "neighborhood_not_found",
        "unknown",
    ):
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


async def test_config_flow_sends_the_versioned_user_agent(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Spec §5: `neighborhue-ha/<manifest version> (HomeAssistant/<ha version>)`.

    The config flow's validation fetch is the FIRST request an upstream
    operator ever sees from an install, and it used to send a flat
    `neighborhue-ha/config-flow` with no versions in it at all — the one
    request where being identifiable matters most was the one request that
    was not. Now it shares `async_user_agent()` with the coordinator, so the
    two cannot drift.

    Asserted against the manifest and the running HA version rather than a
    literal, so a version bump does not require editing this test, and against
    the shape too — a helper that silently returned "" would satisfy a bare
    `in` check against nothing.
    """
    aioclient_mock.get(URL, json=make_payload())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY

    integration = await async_get_integration(hass, DOMAIN)
    expected = f"neighborhue-ha/{integration.version} (HomeAssistant/{HA_VERSION})"
    # mock_calls entries are (method, url, data, headers).
    sent = aioclient_mock.mock_calls[0][3]["User-Agent"]
    assert sent == expected
    assert re.fullmatch(
        r"neighborhue-ha/\d+\.\d+\.\d+ \(HomeAssistant/[^)]+\)", sent
    ), sent


async def test_coordinator_sends_the_same_user_agent_as_the_config_flow(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """One User-Agent for the whole integration, not one per call site.

    Pins the other half of the shared helper: setup and the config flow must
    send byte-identical values, so an operator correlating traffic to a
    release sees one string, not two.
    """
    from tests.conftest import setup_integration

    aioclient_mock.get(URL, json=make_payload())
    await setup_integration(hass, aioclient_mock)

    expected = await async_user_agent(hass)
    assert aioclient_mock.mock_calls[-1][3]["User-Agent"] == expected
    assert "config-flow" not in expected
