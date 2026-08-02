"""HTTP client and data model for the Neighborhue API.

This module deliberately has no Home Assistant coupling beyond dt_util, so it
can be reasoned about and tested in isolation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import json
import re
from typing import Any, Final

import aiohttp
from yarl import URL

from homeassistant.util import dt as dt_util

HEX_RE: Final = re.compile(r"^#[0-9A-Fa-f]{6}$")
MAX_BODY_BYTES: Final = 64 * 1024
REQUEST_TIMEOUT: Final = aiohttp.ClientTimeout(total=10, connect=5)


class NeighborhueError(Exception):
    """Base error."""


class NeighborhueConnectionError(NeighborhueError):
    """Transport failure, 5xx, non-404 4xx, or an unconfirmed 404.

    Everything in this class is retryable and must take the retain path.
    """


class NeighborhueRateLimited(NeighborhueConnectionError):
    """429 or 503, optionally carrying the server's Retry-After."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class NeighborhueInvalidResponse(NeighborhueError):
    """A 200 whose body is missing, malformed, oversized, or for another id."""


class NeighborhoodNotFound(NeighborhueError):
    """A 404 whose JSON body confirms error == neighborhood_not_found.

    This is the ONLY definitive failure. Everything else retains.
    """


def _require_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise NeighborhueInvalidResponse(f"{field} is not an int: {value!r}")
    return value


def _require_triple(value: Any, field: str) -> list[int]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise NeighborhueInvalidResponse(f"{field} is not a 3-element list: {value!r}")
    return [_require_int(v, field) for v in value]


def _require_datetime(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise NeighborhueInvalidResponse(f"{field} is not a string: {value!r}")
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        raise NeighborhueInvalidResponse(f"{field} is not a datetime: {value!r}")
    if parsed.tzinfo is None:
        # dt_util.as_utc assumes DEFAULT_TIME_ZONE for a naive value, which would
        # silently shift the rotation by up to 14 hours on a real install.
        raise NeighborhueInvalidResponse(f"{field} has no timezone: {value!r}")
    return dt_util.as_utc(parsed)


@dataclass(frozen=True)
class Neighborhood:
    """One neighbourhood's state for one colour-day, fully normalised."""

    id: str
    name: str | None
    timezone: str
    rotation_hour: int
    hex: str
    rgb: list[int]
    hsl: list[int]
    color_name: str | None
    palette: str | None
    rotated_at: datetime
    next_rotation_at: datetime
    seconds_until_rotation: int
    day_index: int

    @classmethod
    def from_json(cls, data: Any, expected_id: str) -> Neighborhood:
        """Build from a decoded API response, validating strictly."""
        if not isinstance(data, dict):
            raise NeighborhueInvalidResponse(f"body is not an object: {type(data)}")

        got_id = data.get("id")
        if not isinstance(got_id, str) or got_id.lower() != expected_id.lower():
            raise NeighborhueInvalidResponse(
                f"response id {got_id!r} does not match requested {expected_id!r}"
            )

        color = data.get("color")
        if not isinstance(color, dict):
            raise NeighborhueInvalidResponse(f"color is not an object: {color!r}")

        hex_value = color.get("hex")
        if not isinstance(hex_value, str) or not HEX_RE.match(hex_value):
            raise NeighborhueInvalidResponse(f"color.hex is invalid: {hex_value!r}")

        timezone = data.get("timezone")
        if not isinstance(timezone, str):
            raise NeighborhueInvalidResponse(f"timezone is invalid: {timezone!r}")

        return cls(
            id=got_id.lower(),
            name=_optional_str(data.get("name"), "name"),
            timezone=timezone,
            rotation_hour=_require_int(data.get("rotation_hour"), "rotation_hour"),
            hex=hex_value.upper(),
            rgb=_require_triple(color.get("rgb"), "color.rgb"),
            hsl=_require_triple(color.get("hsl"), "color.hsl"),
            color_name=_optional_str(color.get("name"), "color.name"),
            palette=_optional_str(data.get("palette"), "palette"),
            rotated_at=_require_datetime(data.get("rotated_at"), "rotated_at"),
            next_rotation_at=_require_datetime(
                data.get("next_rotation_at"), "next_rotation_at"
            ),
            seconds_until_rotation=_require_int(
                data.get("seconds_until_rotation"), "seconds_until_rotation"
            ),
            day_index=_require_int(data.get("day_index"), "day_index"),
        )

    def as_dict(self) -> dict[str, Any]:
        """Serialise for the Store. Datetimes become ISO strings."""
        data = asdict(self)
        data["rotated_at"] = self.rotated_at.isoformat()
        data["next_rotation_at"] = self.next_rotation_at.isoformat()
        return data

    @classmethod
    def from_dict(cls, data: Any) -> Neighborhood:
        """Rebuild from a Store document, validating as strictly as from_json."""
        if not isinstance(data, dict):
            raise NeighborhueInvalidResponse("stored payload is not an object")
        hex_value = data.get("hex")
        if not isinstance(hex_value, str) or not HEX_RE.match(hex_value):
            raise NeighborhueInvalidResponse(f"stored hex is invalid: {hex_value!r}")
        neighborhood_id = data.get("id")
        if not isinstance(neighborhood_id, str):
            raise NeighborhueInvalidResponse("stored id is invalid")
        timezone = data.get("timezone")
        if not isinstance(timezone, str):
            raise NeighborhueInvalidResponse("stored timezone is invalid")
        return cls(
            id=neighborhood_id.lower(),
            name=_optional_str(data.get("name"), "name"),
            timezone=timezone,
            rotation_hour=_require_int(data.get("rotation_hour"), "rotation_hour"),
            hex=hex_value.upper(),
            rgb=_require_triple(data.get("rgb"), "rgb"),
            hsl=_require_triple(data.get("hsl"), "hsl"),
            color_name=_optional_str(data.get("color_name"), "color_name"),
            palette=_optional_str(data.get("palette"), "palette"),
            rotated_at=_require_datetime(data.get("rotated_at"), "rotated_at"),
            next_rotation_at=_require_datetime(
                data.get("next_rotation_at"), "next_rotation_at"
            ),
            seconds_until_rotation=_require_int(
                data.get("seconds_until_rotation"), "seconds_until_rotation"
            ),
            day_index=_require_int(data.get("day_index"), "day_index"),
        )


def _optional_str(value: Any, field: str) -> str | None:
    if value is None or isinstance(value, str):
        return value
    raise NeighborhueInvalidResponse(f"{field} is not a string or null: {value!r}")


@dataclass(frozen=True)
class Fetched:
    """A 200 carrying a fresh, validated payload."""

    neighborhood: Neighborhood
    etag: str | None


@dataclass(frozen=True)
class NotModified:
    """A 304. Carries no body; the caller must already hold a payload."""

    etag: str | None


class NeighborhueClient:
    """Thin async client for the one endpoint the integration uses."""

    def __init__(
        self, session: aiohttp.ClientSession, base_url: str, user_agent: str
    ) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._user_agent = user_agent

    async def async_get_neighborhood(
        self,
        neighborhood_id: str,
        *,
        etag: str | None = None,
        no_cache: bool = False,
    ) -> Fetched | NotModified:
        """Fetch one neighbourhood.

        The id must already be lowercased — the upstream path segment is
        case-sensitive and an uppercase UUID returns 404.
        """
        url = f"{self._base_url}/v1/neighborhoods/{neighborhood_id}"
        headers = {"User-Agent": self._user_agent, "Accept": "application/json"}
        if etag:
            headers["If-None-Match"] = etag
        if no_cache:
            headers["Cache-Control"] = "no-cache"

        # The whole response lifecycle lives inside the try AND inside the
        # `async with`. REQUEST_TIMEOUT covers the body read too, and a server
        # that sends headers then stalls raises a bare TimeoutError /
        # ClientPayloadError during the read; outside the try that escapes as a
        # non-NeighborhueError and blanks every entity. The context manager also
        # releases the connection on the 304/429/404/non-200/oversized paths,
        # which otherwise leak until ClientResponse.__del__.
        try:
            async with self._session.get(
                url, headers=headers, timeout=REQUEST_TIMEOUT, allow_redirects=True
            ) as response:
                expected_host = URL(self._base_url).host
                if response.url.host != expected_host:
                    raise NeighborhueConnectionError(
                        f"redirected off-host: {response.url.host} != {expected_host}"
                    )

                if response.status == 304:
                    return NotModified(etag=response.headers.get("ETag", etag))

                if response.status in (429, 503):
                    raise NeighborhueRateLimited(
                        f"rate limited ({response.status})",
                        retry_after=_parse_retry_after(
                            response.headers.get("Retry-After")
                        ),
                    )

                if response.status == 404:
                    if await _is_confirmed_not_found(response):
                        raise NeighborhoodNotFound(
                            f"neighborhood {neighborhood_id} not found"
                        )
                    raise NeighborhueConnectionError("unconfirmed 404 (proxy or CDN)")

                if response.status != 200:
                    raise NeighborhueConnectionError(
                        f"unexpected status {response.status}"
                    )

                raw = await _read_capped(response)
                if len(raw) > MAX_BODY_BYTES:
                    raise NeighborhueInvalidResponse("response body exceeds 64 KiB")

                try:
                    data = json.loads(raw)
                except (ValueError, UnicodeDecodeError) as err:
                    raise NeighborhueInvalidResponse(
                        "response body is not JSON"
                    ) from err

                return Fetched(
                    neighborhood=Neighborhood.from_json(data, neighborhood_id),
                    etag=response.headers.get("ETag"),
                )
        except TimeoutError as err:
            raise NeighborhueConnectionError(f"timeout fetching {url}") from err
        except aiohttp.ClientError as err:
            raise NeighborhueConnectionError(f"transport error fetching {url}") from err


def _parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


async def _read_capped(response: aiohttp.ClientResponse) -> bytes:
    """Read at most MAX_BODY_BYTES + 1 bytes, across chunk boundaries.

    StreamReader.read(n) returns whatever is buffered right now, up to n — NOT n
    bytes or EOF. A single read() on a chunked/multi-segment response returns
    only the first segment, and json.loads then fails with a spurious
    "not JSON". The mocked stream in tests is always single-chunk, so no test
    can catch this: do not "simplify" the loop away.

    Bind `response.content` to a local FIRST. Under
    pytest-homeassistant-custom-component `.content` is a *property* that builds a
    brand-new StreamReader pre-fed with the whole body on every access, so
    re-reading it inside the loop never reaches EOF — it concatenates the body to
    itself until the cap trips, turning every 200 into "exceeds 64 KiB" and every
    confirmed 404 into an unconfirmed one. Against real aiohttp `.content` is a
    plain attribute, so binding once is correct there too.
    """
    stream = response.content
    chunks: list[bytes] = []
    remaining = MAX_BODY_BYTES + 1
    while remaining > 0:
        chunk = await stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


async def _is_confirmed_not_found(response: aiohttp.ClientResponse) -> bool:
    """True only when the 404 body is JSON with error == neighborhood_not_found.

    TimeoutError and ClientError are deliberately NOT caught here: the caller
    wraps this call and turns them into NeighborhueConnectionError.
    """
    try:
        raw = await _read_capped(response)
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return False
    return isinstance(data, dict) and data.get("error") == "neighborhood_not_found"
