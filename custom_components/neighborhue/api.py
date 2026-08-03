"""HTTP client and data model for the Neighborhue API.

This module deliberately has no Home Assistant coupling beyond dt_util, so it
can be reasoned about and tested in isolation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import json
import math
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


def _coerce_int_component(value: Any, field: str) -> int:
    """Coerce one rgb/hsl component to int, tolerating a whole-number float.

    Spec §5 requires rgb/hsl "coerced to list[int]", not merely validated as
    already-int — a Store document that has round-tripped through a
    serialisation layer that does not preserve the int/float distinction (or a
    tuple instead of a list) must still normalise cleanly. A non-whole float,
    a bool, or any other type is rejected, same as `_require_int`.
    """
    if isinstance(value, bool):
        raise NeighborhueInvalidResponse(f"{field} is not an int: {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise NeighborhueInvalidResponse(f"{field} is not an int: {value!r}")


def _require_triple(
    value: Any, field: str, bounds: tuple[tuple[int, int], ...] | None = None
) -> list[int]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise NeighborhueInvalidResponse(f"{field} is not a 3-element list: {value!r}")
    result = [_coerce_int_component(v, field) for v in value]
    if bounds is not None:
        for component, (low, high) in zip(result, bounds, strict=True):
            if not (low <= component <= high):
                raise NeighborhueInvalidResponse(
                    f"{field} component {component!r} out of range [{low}, {high}]"
                )
    return result


def _require_datetime(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise NeighborhueInvalidResponse(f"{field} is not a string: {value!r}")
    try:
        parsed = dt_util.parse_datetime(value)
    except ValueError as err:
        # dt_util.parse_datetime only guards ValueError around its ciso8601 fast
        # path; the regex fallback ends in dt.datetime(**kws) / dt.timezone(offset),
        # which raise a bare ValueError for well-formed-but-out-of-range components
        # (month 13, day 30 in February, hour 25, a +99:00 offset, ...). That is
        # not a NeighborhueError, so left uncaught it escapes both `except` clauses
        # in async_get_neighborhood and defeats the coordinator's retain-on-failure
        # policy entirely, and crashes the Store restore path via from_dict.
        raise NeighborhueInvalidResponse(f"{field} is not a datetime: {value!r}") from err
    if parsed is None:
        raise NeighborhueInvalidResponse(f"{field} is not a datetime: {value!r}")
    if parsed.tzinfo is None:
        # dt_util.as_utc assumes DEFAULT_TIME_ZONE for a naive value, which would
        # silently shift the rotation by up to 14 hours on a real install.
        raise NeighborhueInvalidResponse(f"{field} has no timezone: {value!r}")
    return dt_util.as_utc(parsed)


RGB_BOUNDS: Final = ((0, 255), (0, 255), (0, 255))
HSL_BOUNDS: Final = ((0, 360), (0, 100), (0, 100))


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
            rgb=_require_triple(color.get("rgb"), "color.rgb", RGB_BOUNDS),
            hsl=_require_triple(color.get("hsl"), "color.hsl", HSL_BOUNDS),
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
            rgb=_require_triple(data.get("rgb"), "rgb", RGB_BOUNDS),
            hsl=_require_triple(data.get("hsl"), "hsl", HSL_BOUNDS),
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
    """Parse a delta-seconds `Retry-After`, or None if it is unusable.

    The coordinator turns this straight into an `update_interval`, so anything
    it cannot act on must come back as None and let the normal jittered backoff
    apply. Bare `float()` is not enough of a filter: it happily accepts "inf",
    "nan" and "-5". `timedelta(seconds=inf)` raises OverflowError from inside
    the failure handler — turning a routine 429 into an unhandled crash on the
    retain path — `nan` makes every comparison False so `max()` silently
    returns the wrong operand, and a zero or negative delay means "retry
    immediately", the exact opposite of what a 429 is asking for.

    The HTTP-date form of `Retry-After` is deliberately not parsed. It is
    unusable here for the same reason `_schedule_from` is anchored on
    `seconds_until_rotation` rather than `next_rotation_at`: an absolute
    server timestamp makes host clock skew the dominant term, and a skewed
    clock would turn "wait 30 s" into "wait until a moment that has already
    passed" (hot retry) or "wait several hours". Falling through to the
    jittered ladder is strictly better than acting on a mis-derived delay.
    """
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return seconds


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
