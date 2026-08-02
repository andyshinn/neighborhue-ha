"""Constants for the Neighborhue integration."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Final

DOMAIN: Final = "neighborhue"
LOGGER: Final = logging.getLogger(__package__)

DEFAULT_BASE_URL: Final = "https://api.neighborhue.app"

CONF_NEIGHBORHOOD_ID: Final = "neighborhood_id"
CONF_BASE_URL: Final = "base_url"
CONF_SAFETY_INTERVAL: Final = "safety_interval"

DEFAULT_SAFETY_INTERVAL_MINUTES: Final = 360
MIN_SAFETY_INTERVAL_MINUTES: Final = 15

# Floor on any computed update_interval, so a past next_rotation_at can never
# produce a hot loop.
MIN_UPDATE_INTERVAL: Final = timedelta(seconds=30)

# Deterministic per-neighbourhood rotation offset, in seconds: 5..25 inclusive.
ROTATION_OFFSET_MIN: Final = 5
ROTATION_OFFSET_SPAN: Final = 21

# Retry ladder used when a rotation-anchored fetch returns a stale colour-day
# (routine: upstream serves stale-while-revalidate=60 on top of max-age=60).
# Spec §7.1: "capped at 15 min, max 10 attempts".
ROTATION_RETRY_LADDER: Final = (30, 60, 120, 300, 900)
ROTATION_RETRY_MAX_ATTEMPTS: Final = 10

# Backoff ladder for failed fetches, in seconds. Each step gets full jitter.
BACKOFF_LADDER: Final = (30, 60, 120, 300, 900, 1800)
BACKOFF_GIVE_UP_AFTER: Final = timedelta(hours=2)

# A 404 is only definitive after this many consecutive confirmed responses
# spanning at least this much wall-clock time.
NOT_FOUND_THRESHOLD: Final = 3
NOT_FOUND_MIN_SPAN: Final = timedelta(hours=1)

# Payloads fetched longer ago than this are discarded on load. The gate is on
# the persisted fetch time, not on the payload's rotated_at.
MAX_RESTORE_AGE: Final = timedelta(days=7)

# binary_sensor.stale only reports a problem once the held colour is this far
# past due. Without the grace it would alarm every single morning.
STALE_GRACE: Final = timedelta(minutes=30)

STORAGE_VERSION: Final = 1

EVENT_NEIGHBORHUE: Final = "neighborhue_event"
EVENT_TYPE_COLOR_CHANGED: Final = "color_changed"
