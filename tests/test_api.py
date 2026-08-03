"""Unit tests for the Neighborhue HTTP client."""

from __future__ import annotations

from datetime import timedelta
import json
from typing import Any

from aiohttp import ClientError
import pytest

from custom_components.neighborhue.api import (
    Fetched,
    NeighborhoodNotFound,
    NeighborhueClient,
    NeighborhueConnectionError,
    NeighborhueInvalidResponse,
    NeighborhueRateLimited,
    NotModified,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

UUID = "6e2cd395-4d85-4ee5-9eca-f4739b4b68c1"
BASE = "https://api.neighborhue.app"
URL = f"{BASE}/v1/neighborhoods/{UUID}"

PAYLOAD: dict[str, Any] = {
    "id": UUID,
    "name": "Sunset Hill",
    "timezone": "America/Chicago",
    "rotation_hour": 7,
    "color": {
        "hex": "#e4572e",
        "rgb": [228, 87, 46],
        "hsl": [14, 78, 54],
        "name": "Sunset Orange",
    },
    "rotated_at": "2026-07-15T12:00:00.000Z",
    "next_rotation_at": "2026-07-16T12:00:00.000Z",
    "seconds_until_rotation": 51230,
    "palette": "rainbow",
    "day_index": 9692,
}


def make_payload(
    seconds_until_rotation: int = 51230, day_index: int = 9692, **overrides
) -> dict:
    """A payload whose rotation is N seconds from the CURRENT (possibly frozen) clock.

    PAYLOAD above is a frozen literal on purpose: the pure parsing tests in this
    file want a fixed fixture and do not care about the clock. Everything above
    api.py DOES care — the coordinator branches on
    `utcnow() >= retained.next_rotation_at` and on the persisted fetch age — so
    every HA-level test must use this factory instead, or it silently runs
    through the wrong branch and rots a little more every day.

    `**overrides` stays last so a test can still force an absurd
    next_rotation_at or a different colour.
    """
    # Truncate microseconds: HA renders a TIMESTAMP sensor with
    # isoformat(timespec="seconds"), so a sub-second component would make every
    # timestamp-state assertion downstream fail on precision alone.
    rotation = (
        dt_util.utcnow() + timedelta(seconds=seconds_until_rotation)
    ).replace(microsecond=0)
    return {
        **PAYLOAD,
        "seconds_until_rotation": seconds_until_rotation,
        "day_index": day_index,
        "rotated_at": (rotation - timedelta(days=1)).isoformat(),
        "next_rotation_at": rotation.isoformat(),
        **overrides,
    }


def make_client(hass: HomeAssistant) -> NeighborhueClient:
    return NeighborhueClient(async_get_clientsession(hass), BASE, "neighborhue-ha/test")


async def test_parses_a_valid_payload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD, headers={"ETag": 'W/"abc123"'})
    result = await make_client(hass).async_get_neighborhood(UUID)

    assert isinstance(result, Fetched)
    assert result.etag == 'W/"abc123"'
    n = result.neighborhood
    assert n.hex == "#E4572E"  # normalised to uppercase on every path
    assert n.rgb == [228, 87, 46]
    assert isinstance(n.rgb, list) and all(isinstance(v, int) for v in n.rgb)
    assert n.hsl == [14, 78, 54]
    assert n.color_name == "Sunset Orange"
    assert n.palette == "rainbow"
    assert n.day_index == 9692
    assert n.seconds_until_rotation == 51230
    assert n.rotated_at.tzinfo is not None
    assert n.next_rotation_at.tzinfo is not None


async def test_nullable_fields_become_none(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The live demo neighbourhood has name: null — this is normal, not exotic."""
    payload = {**PAYLOAD, "name": None, "palette": None}
    payload["color"] = {**PAYLOAD["color"], "name": None}
    aioclient_mock.get(URL, json=payload)

    n = (await make_client(hass).async_get_neighborhood(UUID)).neighborhood
    assert n.name is None
    assert n.palette is None
    assert n.color_name is None


async def test_missing_etag_header_yields_none(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD)
    assert (await make_client(hass).async_get_neighborhood(UUID)).etag is None


async def test_sends_if_none_match_only_when_given(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD)
    client = make_client(hass)

    await client.async_get_neighborhood(UUID)
    assert "If-None-Match" not in aioclient_mock.mock_calls[-1][3]

    await client.async_get_neighborhood(UUID, etag='W/"abc123"')
    assert aioclient_mock.mock_calls[-1][3]["If-None-Match"] == 'W/"abc123"'


async def test_no_cache_header_is_opt_in(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD)
    client = make_client(hass)

    await client.async_get_neighborhood(UUID)
    assert "Cache-Control" not in aioclient_mock.mock_calls[-1][3]

    await client.async_get_neighborhood(UUID, no_cache=True)
    assert aioclient_mock.mock_calls[-1][3]["Cache-Control"] == "no-cache"


async def test_304_returns_not_modified(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, status=304, text="", headers={"ETag": 'W/"abc123"'})
    result = await make_client(hass).async_get_neighborhood(UUID, etag='W/"abc123"')
    assert isinstance(result, NotModified)
    assert result.etag == 'W/"abc123"'


async def test_confirmed_404_raises_not_found(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(
        URL, status=404, json={"error": "neighborhood_not_found", "message": "Unknown"}
    )
    with pytest.raises(NeighborhoodNotFound):
        await make_client(hass).async_get_neighborhood(UUID)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": 404, "text": "<html>404 Not Found</html>"},
        {"status": 404, "text": ""},
        {"status": 404, "json": {"error": "something_else"}},
    ],
    ids=["proxy-html", "empty-body", "other-error-code"],
)
async def test_unconfirmed_404_is_a_transport_failure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, kwargs: dict
) -> None:
    """A CDN/captive-portal 404 must never be mistaken for a deleted neighbourhood."""
    aioclient_mock.get(URL, **kwargs)
    with pytest.raises(NeighborhueConnectionError):
        await make_client(hass).async_get_neighborhood(UUID)


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_5xx_is_a_connection_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    aioclient_mock.get(URL, status=status, text="upstream boom")
    with pytest.raises(NeighborhueConnectionError):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_429_carries_retry_after(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, status=429, text="", headers={"Retry-After": "42"})
    with pytest.raises(NeighborhueRateLimited) as err:
        await make_client(hass).async_get_neighborhood(UUID)
    assert err.value.retry_after == 42.0


@pytest.mark.parametrize(
    "header",
    ["inf", "-inf", "nan", "NaN", "-5", "0", "0.0", "Wed, 21 Oct 2026 07:28:00 GMT", ""],
    ids=["inf", "-inf", "nan", "NaN", "negative", "zero", "zero-float", "http-date", "empty"],
)
async def test_unusable_retry_after_is_dropped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, header: str
) -> None:
    """An unusable Retry-After must come back as None, not as a number.

    The coordinator turns `retry_after` straight into an `update_interval`, so
    every value here is actively dangerous if it survives parsing:
    `timedelta(seconds=inf)` raises OverflowError on the retain path, `nan`
    makes every comparison False so `max()` silently returns the wrong
    operand, and `<= 0` means "retry immediately" — the opposite of what a 429
    asks for. `float()` on its own accepts the first six of these. The
    HTTP-date form is valid HTTP but deliberately unsupported (see
    `_parse_retry_after`), and must degrade to None rather than to a parse
    crash.
    """
    aioclient_mock.get(URL, status=429, text="", headers={"Retry-After": header})
    with pytest.raises(NeighborhueRateLimited) as err:
        await make_client(hass).async_get_neighborhood(UUID)
    assert err.value.retry_after is None


async def test_missing_retry_after_is_none(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """No header at all is the common case and must not be an error."""
    aioclient_mock.get(URL, status=503, text="")
    with pytest.raises(NeighborhueRateLimited) as err:
        await make_client(hass).async_get_neighborhood(UUID)
    assert err.value.retry_after is None


@pytest.mark.parametrize("status", [400, 403, 410, 451])
async def test_other_4xx_is_a_connection_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    aioclient_mock.get(URL, status=status, text="nope")
    with pytest.raises(NeighborhueConnectionError):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_transport_error_is_wrapped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, exc=ClientError("boom"))
    with pytest.raises(NeighborhueConnectionError):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_timeout_is_wrapped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, exc=TimeoutError())
    with pytest.raises(NeighborhueConnectionError):
        await make_client(hass).async_get_neighborhood(UUID)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.pop("color"),
        lambda p: p.update(color=None),
        lambda p: p["color"].update(hex="not-a-colour"),
        lambda p: p["color"].update(rgb=[1, 2]),
        lambda p: p["color"].update(rgb=[1, 2, "x"]),
        lambda p: p["color"].update(hsl=None),
        lambda p: p.update(day_index="tomorrow"),
        lambda p: p.update(next_rotation_at="not-a-date"),
        lambda p: p.update(rotated_at="2026-07-15T12:00:00"),
        lambda p: p.pop("seconds_until_rotation"),
        lambda p: p.update(next_rotation_at="2026-02-30T12:00:00Z"),
        lambda p: p["color"].update(rgb=[999, -5, 100000]),
        lambda p: p["color"].update(hsl=[999, -5, 100000]),
    ],
    ids=[
        "no-color", "null-color", "bad-hex", "short-rgb", "non-int-rgb",
        "null-hsl", "non-int-day-index", "bad-datetime", "naive-datetime",
        "no-seconds", "out-of-range-datetime", "out-of-range-rgb",
        "out-of-range-hsl",
    ],
)
async def test_malformed_payloads_are_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mutate
) -> None:
    payload = json.loads(json.dumps(PAYLOAD))
    mutate(payload)
    aioclient_mock.get(URL, json=payload)
    with pytest.raises(NeighborhueInvalidResponse):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_html_body_with_200_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A captive portal returning 200 text/html must not blow up as a raw exception."""
    aioclient_mock.get(URL, text="<html>sign in</html>")
    with pytest.raises(NeighborhueInvalidResponse):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_id_mismatch_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A proxy serving a neighbouring cached response must never be accepted."""
    aioclient_mock.get(URL, json={**PAYLOAD, "id": "00000000-0000-4000-8000-000000000000"})
    with pytest.raises(NeighborhueInvalidResponse):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_oversized_body_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Valid JSON, so only the size cap can reject it.

    An unparseable blob would hit the "not JSON" branch and the test would pass
    with the cap deleted.
    """
    aioclient_mock.get(URL, json={**PAYLOAD, "pad": "x" * (64 * 1024)})
    with pytest.raises(NeighborhueInvalidResponse, match="exceeds"):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_storage_roundtrip_preserves_types(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """from_dict(as_dict(n)) must be identical — the Store path shares normalisation."""
    from custom_components.neighborhue.api import Neighborhood

    aioclient_mock.get(URL, json=PAYLOAD)
    n = (await make_client(hass).async_get_neighborhood(UUID)).neighborhood
    assert Neighborhood.from_dict(n.as_dict()) == n


async def test_from_dict_normalises_a_denormalised_document(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A round-trip through already-normalised data cannot prove from_dict normalises.

    `as_dict()` only ever emits already-normalised values (uppercase hex,
    `list[int]` rgb/hsl), so deleting `.upper()` from `from_dict`, or replacing
    `_require_triple(...)` with a raw `data.get(...)`, leaves
    `test_storage_roundtrip_preserves_types` green. Feed `from_dict` a document
    that is NOT already normalised — a lowercase hex, a tuple instead of a
    list, and whole-number floats standing in for ints, as a stored document
    that round-tripped through a lossy serialiser might contain — and assert
    the output is normalised.
    """
    from custom_components.neighborhue.api import Neighborhood

    aioclient_mock.get(URL, json=PAYLOAD)
    n = (await make_client(hass).async_get_neighborhood(UUID)).neighborhood

    denormalised = {
        **n.as_dict(),
        "hex": "#e4572e",
        "rgb": [228.0, 87.0, 46],
        "hsl": (14, 78, 54),
    }
    rebuilt = Neighborhood.from_dict(denormalised)

    assert rebuilt.hex == "#E4572E"
    assert rebuilt.rgb == [228, 87, 46]
    assert isinstance(rebuilt.rgb, list) and all(isinstance(v, int) for v in rebuilt.rgb)
    assert rebuilt.hsl == [14, 78, 54]
    assert isinstance(rebuilt.hsl, list) and all(isinstance(v, int) for v in rebuilt.hsl)


async def test_redirect_off_host_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A redirect to a different host must be rejected even with a valid 200 body.

    `aioclient_mock.match_request` requires the registered URL's host to equal
    the actual request's host, so a genuine cross-host redirect cannot be
    expressed by simply registering a second URL — it would never be selected.
    A `side_effect` can still hand back a response object whose `.url` reports
    an off-host location, which is exactly (and the only) attribute
    `async_get_neighborhood` inspects to detect a redirect that landed
    somewhere other than the configured base_url's host.
    """
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMockResponse,
    )
    from yarl import URL as YarlURL

    async def redirected(method, url, data):
        response = AiohttpClientMockResponse(method=method, url=url, status=200, json=PAYLOAD)
        response._url = YarlURL(f"https://evil.example.com/v1/neighborhoods/{UUID}")
        return response

    aioclient_mock.get(URL, side_effect=redirected)
    with pytest.raises(NeighborhueConnectionError, match="redirected off-host"):
        await make_client(hass).async_get_neighborhood(UUID)
