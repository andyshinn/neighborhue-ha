"""Diagnostics for Neighborhue."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import NeighborhueConfigEntry
from .const import CONF_NEIGHBORHOOD_ID

TO_REDACT = {CONF_NEIGHBORHOOD_ID, "name", "id"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: NeighborhueConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    payload = coordinator.retained.as_dict() if coordinator.retained else None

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
            "last_error": coordinator.last_error,
            "serving_retained": coordinator.serving_retained,
            "retained_source": coordinator.retained_source,
            "last_etag": coordinator.last_etag,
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
