"""Coordinator failure-policy tests."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from custom_components.neighborhue.api import NeighborhueClient
from custom_components.neighborhue.const import DOMAIN
from custom_components.neighborhue.coordinator import NeighborhueCoordinator
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.test_api import BASE, URL, UUID, make_payload

SAFETY = timedelta(hours=6)


def build(hass: HomeAssistant) -> NeighborhueCoordinator:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, data={})
    entry.add_to_hass(hass)
    client = NeighborhueClient(async_get_clientsession(hass), BASE, "neighborhue-ha/test")
    return NeighborhueCoordinator(hass, entry, client, UUID, SAFETY)


async def test_first_success_populates_data(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=make_payload(), headers={"ETag": 'W/"a"'})
    coordinator = build(hass)
    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"
    assert coordinator.last_http_ok is not None
    assert coordinator.serving_retained is False
    assert coordinator.retained_source == "network"


async def test_failure_before_any_success_raises(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, status=500, text="boom")
    coordinator = build(hass)
    await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert isinstance(coordinator.last_exception, UpdateFailed)


@pytest.mark.parametrize(
    "failure",
    [
        {"status": 500, "text": "boom"},
        {"status": 502, "text": "boom"},
        {"status": 429, "text": ""},
        {"status": 403, "text": "nope"},
        {"status": 404, "text": "<html>proxy</html>"},
        {"text": "<html>captive portal</html>"},
        {"json": {"id": UUID}},
        {"exc": TimeoutError()},
    ],
    ids=["500", "502", "429", "403", "bare-404", "html-200", "partial-200", "timeout"],
)
async def test_every_failure_mode_retains(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, failure: dict[str, Any]
) -> None:
    """The retain path must be total — one good fetch then anything at all."""
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()
    assert coordinator.data.hex == "#E4572E"

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, **failure)
    await coordinator.async_refresh()

    # Entities must stay available: last_update_success True, data unchanged.
    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"
    assert coordinator.serving_retained is True
    assert coordinator.consecutive_failures == 1


async def test_unanticipated_exception_from_the_client_also_retains(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The bare `except Exception` in `_async_update_data` is deliberate, not sloppy.

    None of `test_every_failure_mode_retains`'s cases actually exercise it: every
    one of them is turned into a `NeighborhueError` subclass inside api.py — even
    the injected `TimeoutError` is caught there and re-raised as
    `NeighborhueConnectionError`. Deleting the bare `except Exception` clause
    from the coordinator leaves every other test in this file green. An
    exception type api.py does not anticipate must still retain rather than
    blank the entities.
    """
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()
    assert coordinator.data.hex == "#E4572E"

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, exc=RuntimeError("unanticipated"))
    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"
    assert coordinator.serving_retained is True


async def test_last_http_ok_does_not_advance_on_failure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """`last_updated` must reflect http_ok, never the retained-return path."""
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()
    stamp = coordinator.last_http_ok

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")
    for _ in range(10):
        await coordinator.async_refresh()

    assert coordinator.last_http_ok == stamp
    assert coordinator.consecutive_failures == 10


async def test_304_keeps_data_and_advances_http_ok(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=make_payload(), headers={"ETag": 'W/"a"'})
    coordinator = build(hass)
    await coordinator.async_refresh()
    first = coordinator.last_http_ok

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=304, text="", headers={"ETag": 'W/"a"'})
    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"
    assert coordinator.serving_retained is False
    assert coordinator.last_http_ok >= first


async def test_304_without_retained_payload_is_a_failure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A shared cache echoing a validator we do not hold must never look like success."""
    aioclient_mock.get(URL, status=304, text="")
    coordinator = build(hass)
    await coordinator.async_refresh()

    assert coordinator.last_update_success is False


async def test_if_none_match_only_sent_with_retained_payload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=make_payload(), headers={"ETag": 'W/"a"'})
    coordinator = build(hass)

    await coordinator.async_refresh()
    assert "If-None-Match" not in aioclient_mock.mock_calls[0][3]

    await coordinator.async_refresh()
    assert aioclient_mock.mock_calls[-1][3]["If-None-Match"] == 'W/"a"'


async def test_transient_404_retains_and_does_not_blank_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A 45-second upstream route flap must not take the colour away."""
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    for _ in range(2):
        await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"


async def test_404_becomes_definitive_past_threshold_and_span(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})

    # Three refreshes so NOT_FOUND_THRESHOLD is genuinely reached: with only two
    # the assertion below would hold because of the count gate and the span half
    # of the rule would never be exercised.
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True  # count reached but span has not

    freezer.tick(timedelta(hours=1, minutes=1))
    await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert isinstance(coordinator.last_exception, UpdateFailed)


async def test_404_spanning_an_hour_is_not_definitive_on_its_own(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """The count half of the AND must be discriminating too.

    Without this, deleting `count >= NOT_FOUND_THRESHOLD` leaves every other 404
    test green, and a single transient 404 arriving an hour after an unrelated
    earlier one would blank the entities.
    """
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})

    await coordinator.async_refresh()
    freezer.tick(timedelta(hours=1, minutes=1))
    await coordinator.async_refresh()

    # Span crossed, but only two confirmed 404s — below the threshold.
    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"


async def test_success_resets_the_404_counter(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    await coordinator.async_refresh()
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload())
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    freezer.tick(timedelta(hours=2))
    await coordinator.async_refresh()

    # Counter restarted, so one 404 after a success is not definitive.
    assert coordinator.last_update_success is True


async def test_first_failure_logs_warning_then_debug(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Retention must not look like health in the log."""
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")

    caplog.clear()
    with caplog.at_level("WARNING"):
        await coordinator.async_refresh()
        assert len(caplog.records) == 1
        caplog.clear()
        await coordinator.async_refresh()
        await coordinator.async_refresh()
        assert not caplog.records
