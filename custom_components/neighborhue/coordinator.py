"""Coordinator for the Neighborhue integration."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    Fetched,
    Neighborhood,
    NeighborhoodNotFound,
    NeighborhueClient,
    NeighborhueError,
    NeighborhueInvalidResponse,
    NotModified,
)
from .const import DOMAIN, LOGGER, NOT_FOUND_MIN_SPAN, NOT_FOUND_THRESHOLD


class NeighborhueCoordinator(DataUpdateCoordinator[Neighborhood]):
    """Fetch one neighbourhood, retaining the last good colour through failures.

    Retain-on-failure is safe here precisely because the colour is a pure
    function of (id, day_index): any value fetched earlier the same colour-day
    is still exactly today's correct colour.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: NeighborhueClient,
        neighborhood_id: str,
        safety_interval: timedelta,
    ) -> None:
        """Initialise the coordinator.

        Passing config_entry is load-bearing: it auto-registers async_shutdown
        on unload, honours the pref_disable_polling system option, and names
        the background refresh task.
        """
        super().__init__(
            hass,
            LOGGER,
            name=f"{DOMAIN} {neighborhood_id[:8]}",
            config_entry=entry,
            update_interval=safety_interval,
        )
        self._client = client
        self._safety_interval = safety_interval
        self.neighborhood_id = neighborhood_id

        self._etag: str | None = None
        self._retained: Neighborhood | None = None

        # Observability state, surfaced by diagnostics and the last_updated sensor.
        self.last_http_ok: datetime | None = None
        self.consecutive_failures = 0
        self.first_failure_at: datetime | None = None
        self.last_error: str | None = None
        self.serving_retained = False
        self.retained_source: str | None = None

        self._not_found_count = 0
        self._not_found_since: datetime | None = None

    @property
    def retained(self) -> Neighborhood | None:
        """The last payload we hold, if any."""
        return self._retained

    async def _async_update_data(self) -> Neighborhood:
        """Fetch, or fall back to the retained payload.

        Only a confirmed deletion past the threshold raises. Everything else
        retains, including errors we did not anticipate.
        """
        etag = self._etag if (self._etag and self._retained) else None

        try:
            result = await self._client.async_get_neighborhood(
                self.neighborhood_id, etag=etag
            )
        except NeighborhoodNotFound as err:
            return self._handle_not_found(err)
        except NeighborhueError as err:
            return self._handle_failure(err)
        except Exception as err:  # noqa: BLE001 - the retain path must be total
            return self._handle_failure(err)

        self._not_found_count = 0
        self._not_found_since = None

        if isinstance(result, NotModified):
            if self._retained is None:
                # A cache echoed a validator we do not hold. There is nothing
                # to return, so this is a failed fetch, not a success.
                return self._handle_failure(
                    NeighborhueInvalidResponse("304 with no retained payload")
                )
            self._etag = result.etag or self._etag
            self._note_http_ok()
            return self._retained

        assert isinstance(result, Fetched)
        self._etag = result.etag
        self._note_http_ok()
        self._retained = result.neighborhood
        self.retained_source = "network"
        return result.neighborhood

    def _note_http_ok(self) -> None:
        """Record that a 200 or 304 was actually served."""
        if self.consecutive_failures:
            LOGGER.info(
                "Neighborhue %s recovered after %s failed attempt(s)",
                self.neighborhood_id[:8],
                self.consecutive_failures,
            )
        self.consecutive_failures = 0
        self.first_failure_at = None
        self.last_error = None
        self.serving_retained = False
        self.last_http_ok = dt_util.utcnow()

    def _handle_failure(self, err: Exception) -> Neighborhood:
        """Retain the held payload, or raise if we have never succeeded."""
        if not isinstance(err, NeighborhoodNotFound):
            # The 404 threshold requires CONSECUTIVE confirmed 404s (spec
            # §7.2). Any other failure interleaved between them — a 500, a
            # transport error — breaks the run exactly like a success does,
            # so a partially-deployed backend flapping between 404 and 500
            # can never accumulate toward the threshold.
            self._not_found_count = 0
            self._not_found_since = None

        self.consecutive_failures += 1
        self.last_error = repr(err)

        if self.first_failure_at is None:
            self.first_failure_at = dt_util.utcnow()
            LOGGER.warning(
                "Neighborhue %s fetch failed, serving the last known colour: %s",
                self.neighborhood_id[:8],
                err,
            )
        else:
            LOGGER.debug(
                "Neighborhue %s fetch failed again (%s consecutive): %s",
                self.neighborhood_id[:8],
                self.consecutive_failures,
                err,
            )

        if self._retained is None:
            raise UpdateFailed(str(err)) from err

        self.serving_retained = True
        return self._retained

    def _handle_not_found(self, err: NeighborhoodNotFound) -> Neighborhood:
        """Treat 404 as definitive only after repeated confirmation over time."""
        now = dt_util.utcnow()
        self._not_found_count += 1
        if self._not_found_since is None:
            self._not_found_since = now

        if (
            self._not_found_count >= NOT_FOUND_THRESHOLD
            and now - self._not_found_since >= NOT_FOUND_MIN_SPAN
        ):
            LOGGER.error(
                "Neighborhue %s has returned neighborhood_not_found %s times over %s; "
                "treating it as deleted upstream",
                self.neighborhood_id[:8],
                self._not_found_count,
                now - self._not_found_since,
            )
            raise UpdateFailed("neighborhood_not_found") from err

        return self._handle_failure(err)
