"""Diagnostics for Neighborhue."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.core import HomeAssistant

from . import NeighborhueConfigEntry
from .const import CONF_NEIGHBORHOOD_ID

TO_REDACT = {CONF_NEIGHBORHOOD_ID, "name", "id"}

# Shortest secret `_scrub` will substring-replace. Short user-chosen names
# collide with ordinary words and hostnames in the very messages the scrub is
# meant to keep readable; see _scrub's docstring.
MIN_SECRET_LEN = 8


def _scrub(value: str | None, *secrets: str | None) -> str | None:
    """Redact any of `secrets` found as a SUBSTRING of `value`.

    `async_redact_data` only matches dict KEYS -- it never looks inside a
    string VALUE. That misses the UUID and name when they are embedded in a
    larger free-form string rather than holding a field of their own. The one
    field that happens to today: `last_error` is `repr()` of a raw exception,
    and several of api.py's messages interpolate the request URL or the id
    directly (e.g. "transport error fetching
    https://.../v1/neighborhoods/<uuid>", "neighborhood <uuid> not found").
    `last_error` is also the field most likely to appear in a "stuck colour"
    bug report, since it is populated only once something is already wrong.

    Substring replacement, not a wholesale swap to REDACTED: the surrounding
    message ("transport error fetching ...") is itself useful for triage and
    carries no identifying information on its own.

    Secrets shorter than MIN_SECRET_LEN are skipped. Blind substring
    replacement of a short, user-chosen `name` mangles the message it is
    supposed to be preserving: a neighbourhood named "api" rewrites
    `https://api.neighborhue.app/...` to `https://**REDACTED**.neighborhue.app/...`,
    and one named "error" turns "transport error fetching" into
    "transport **REDACTED** fetching" -- destroying exactly the triage value
    this function exists to keep, in exchange for hiding a three-letter string
    that identifies nobody. The UUID (36 chars) is unaffected, and so is any
    name long enough to actually be identifying.
    """
    if value is None:
        return None
    for secret in secrets:
        if secret and len(secret) >= MIN_SECRET_LEN:
            value = value.replace(secret, REDACTED)
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: NeighborhueConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    payload = coordinator.retained.as_dict() if coordinator.retained else None
    secrets = (coordinator.neighborhood_id, entry.data.get("name"))

    clock_skew: int | None = None
    if (data := coordinator.retained) is not None and coordinator.last_http_ok:
        expected = data.next_rotation_at.timestamp()
        observed = coordinator.last_http_ok.timestamp() + data.seconds_until_rotation
        # Truncated to whole seconds, not rounded: the field promises
        # "_seconds" resolution, and ordinary network/scheduling jitter
        # (routinely a few hundred ms in this integration's own test suite)
        # would otherwise flip round() to +-1 on pure noise. int() truncates
        # toward zero, so sub-second jitter reads as 0 and only skew that
        # actually clears a full second -- the only scale worth triaging a
        # host clock over -- shows up here.
        clock_skew = int(expected - observed)

    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "state": {
            "last_http_ok": (
                coordinator.last_http_ok.isoformat()
                if coordinator.last_http_ok
                else None
            ),
            "consecutive_failures": coordinator.consecutive_failures,
            "first_failure_at": (
                coordinator.first_failure_at.isoformat()
                if coordinator.first_failure_at
                else None
            ),
            "last_error": _scrub(coordinator.last_error, *secrets),
            "serving_retained": coordinator.serving_retained,
            "retained_source": coordinator.retained_source,
            # Defensive, not confirmed-necessary: this integration's own
            # ETags are opaque server tokens, but nothing stops an upstream
            # from building one out of the resource id (e.g. W/"<uuid>-v3"),
            # and scrubbing costs nothing when the secret isn't present.
            "last_etag": _scrub(coordinator.last_etag, *secrets),
            "rotation_offset_seconds": coordinator.rotation_offset,
            "effective_update_interval": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None
            ),
            "clock_skew_seconds": clock_skew,
            "last_event_day_index": coordinator.last_event_day_index,
        },
        "payload": async_redact_data(payload, TO_REDACT) if payload else None,
    }
