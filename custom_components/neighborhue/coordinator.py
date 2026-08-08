"""Coordinator for the Neighborhue integration."""

from __future__ import annotations

from datetime import datetime, timedelta
import random
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    Fetched,
    Neighborhood,
    NeighborhoodNotFound,
    NeighborhueClient,
    NeighborhueError,
    NeighborhueInvalidResponse,
    NeighborhueRateLimited,
    NotModified,
)
from .const import (
    BACKOFF_GIVE_UP_AFTER,
    BACKOFF_LADDER,
    DOMAIN,
    EVENT_NEIGHBORHUE,
    EVENT_TYPE_COLOR_CHANGED,
    LOGGER,
    MAX_RESTORE_AGE,
    MIN_UPDATE_INTERVAL,
    NOT_FOUND_MIN_SPAN,
    NOT_FOUND_THRESHOLD,
    ROTATION_OFFSET_MIN,
    ROTATION_OFFSET_SPAN,
    ROTATION_RETRY_LADDER,
    ROTATION_RETRY_MAX_ATTEMPTS,
    STORAGE_VERSION,
)


def storage_key(entry_id: str) -> str:
    """The Store key for one config entry's persisted payload.

    Shared by the coordinator (which owns the Store) and __init__.py's
    async_remove_entry (which cannot reach the coordinator — runtime_data is
    already gone by the time an entry is removed, so it re-derives the Store
    directly). Keeping the derivation in one place means the two can never
    drift apart and silently stop deleting the right file.
    """
    return f"{DOMAIN}.{entry_id}"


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

        # Deterministic per-neighbourhood offset, so the daily state change
        # lands at the same sub-minute mark every day while still spreading
        # the herd across the id space. Never redrawn.
        self.rotation_offset = ROTATION_OFFSET_MIN + (
            int(neighborhood_id.replace("-", ""), 16) % ROTATION_OFFSET_SPAN
        )
        self._rotation_retries = 0
        # Sticky: set once the retry ladder is exhausted for a given
        # colour-day, so we stop sending Cache-Control: no-cache and stop
        # re-entering the ladder every safety interval for the SAME stale
        # colour-day. Only clears when a commit brings a genuinely new
        # day_index (see the Fetched branch in _async_update_data).
        self._rotation_gave_up = False

        self._etag: str | None = None
        self._retained: Neighborhood | None = None

        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, storage_key(entry.entry_id)
        )
        self.last_event_hex: str | None = None
        self.last_event_day_index: int | None = None
        # Set by _async_update_data when a colour change is detected, consumed
        # (and cleared) by _async_refresh_finished once self.data is committed.
        # Queuing rather than firing immediately keeps the dispatch out of
        # _async_update_data, whose return value core may route through
        # non-committing paths (e.g. async_set_updated_data never calls
        # _async_refresh_finished).
        self._pending_event: dict[str, Any] | None = None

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

    @property
    def last_etag(self) -> str | None:
        """The ETag from the most recent 200/304, or None before the first fetch.

        Public so diagnostics.py (a different module) does not need to reach
        into a private attribute to report it; mirrors the `retained` property
        above, which exists for the same reason.
        """
        return self._etag

    @property
    def device_name(self) -> str:
        """Name override, else the upstream name, else a readable fallback.

        This must reach DeviceInfo.name, not only the config entry title: it is
        the device name that drives has_entity_name friendly names and
        entity_id generation. A null upstream name is normal (the live demo
        neighbourhood has one), so the fallback is a routine path.
        """
        override = ""
        if self.config_entry is not None:
            override = (self.config_entry.data.get("name") or "").strip()
        if override:
            return override
        if self._retained is not None and self._retained.name:
            return self._retained.name
        return f"Neighborhue {self.neighborhood_id[:8]}"

    async def _async_setup(self) -> None:
        """Load the persisted payload before the first fetch.

        Runs exactly once per setup, strictly before _async_update_data. This
        method MUST NOT raise: core's __wrap_async_setup swallows any exception,
        skips the fetch entirely, and converts the entry to SETUP_RETRY with no
        entities at all.
        """
        try:
            await self._async_restore()
        except Exception:  # noqa: BLE001 - a bad file must never block setup
            LOGGER.debug(
                "Neighborhue %s could not restore stored state; starting empty",
                self.neighborhood_id[:8],
                exc_info=True,
            )

    async def _async_restore(self) -> None:
        stored = await self._store.async_load()
        if not isinstance(stored, dict):
            return

        if stored.get("neighborhood_id") != self.neighborhood_id:
            LOGGER.debug("Stored payload belongs to another neighbourhood; discarding")
            return

        fetched_at = dt_util.parse_datetime(stored.get("fetched_at") or "")
        if fetched_at is None:
            return

        # Gate on the persisted FETCH time, not on the payload's rotated_at:
        # rotated_at is an upstream value the caller does not control, and a
        # rotated_at gate silently discards a payload fetched five minutes ago.
        fetched_at = dt_util.as_utc(fetched_at)
        age = dt_util.utcnow() - fetched_at
        if age > MAX_RESTORE_AGE:
            LOGGER.debug("Stored colour was fetched %s ago; discarding", age)
            return

        neighborhood = Neighborhood.from_dict(stored.get("payload"))

        self._retained = neighborhood
        self.retained_source = "store"
        self.last_http_ok = dt_util.as_utc(fetched_at)
        self.last_event_hex = stored.get("last_event_hex")
        self.last_event_day_index = stored.get("last_event_day_index")

    async def _persist(self) -> None:
        """Write the current payload and the time we last reached the service.

        Called on every http_ok (200 AND 304), never on the retained-on-failure
        path. Deliberately NOT gated on the payload having changed: `fetched_at`
        must mean "when we last actually reached the service", and a change gate
        would freeze it at the last colour change — so after a restart mid-outage
        the last_updated sensor would under-report by up to a whole rotation
        period, in exactly the scenario this persistence exists for.

        The cost is ~4-5 small writes a day (one per successful refresh), which
        is not worth engineering around. The write is immediate, so there is no
        pending state to flush and NO async_shutdown override is needed.
        """
        if self._retained is None:
            return

        await self._store.async_save(
            {
                "neighborhood_id": self.neighborhood_id,
                "fetched_at": (self.last_http_ok or dt_util.utcnow()).isoformat(),
                "last_event_hex": self.last_event_hex,
                "last_event_day_index": self.last_event_day_index,
                "payload": self._retained.as_dict(),
            }
        )

    async def _async_update_data(self) -> Neighborhood:
        """Fetch, or fall back to the retained payload.

        Only a confirmed deletion past the threshold raises. Everything else
        retains, including errors we did not anticipate.
        """
        etag = self._etag if (self._etag and self._retained) else None

        try:
            result = await self._client.async_get_neighborhood(
                self.neighborhood_id,
                etag=etag,
                no_cache=self._rotation_retries > 0 and not self._rotation_gave_up,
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
            # A 304 at or after the rotation means the edge revalidated its
            # pre-rotation entry against our ETag. self._retained's
            # seconds_until_rotation is the count captured BEFORE the rotation
            # and is never decremented, so rescheduling from it here would defer
            # the next poll by that whole interval again and miss the change.
            past_rotation = dt_util.utcnow() >= self._retained.next_rotation_at
            if self._rotation_gave_up:
                # Already gave up waiting for this colour-day to turn over via
                # a 304. Stay quiet at the safety interval; only a 200 with a
                # genuinely new day_index (the Fetched branch below) can clear
                # this and resume rotation-anchored scheduling.
                self.update_interval = self._safety_interval
            elif not past_rotation:
                self._schedule_from(self._retained)
            elif self._rotation_retries < ROTATION_RETRY_MAX_ATTEMPTS:
                self._rotation_retries += 1
                self._schedule_rotation_retry()
            else:
                # Cap reached: the edge keeps revalidating the same
                # pre-rotation ETag. Stop hammering it with no-cache and fall
                # through to the safety interval (spec §7.1) rather than
                # looping the ladder forever every safety interval.
                self._rotation_gave_up = True
                self._rotation_retries = 0
                self.update_interval = self._safety_interval
            await self._persist()
            return self._retained

        assert isinstance(result, Fetched)
        # Captured here, before the overwrite two lines down, so the Fetched
        # branch's rollback (below) can restore it precisely. The stale-echo
        # early return and the 304 branch never touch self._retained, so they
        # have no need of this value and it is harmless there.
        previous_etag = self._etag
        self._etag = result.etag
        self._note_http_ok()
        fresh = result.neighborhood

        # Evaluated once: the flag-clearing decision below must see the same
        # verdict the ladder-retry branch acted on, not a second, potentially
        # different, call (the method is pure, but re-deriving the same fact
        # twice invites the two call sites drifting apart under future edits).
        stale = self._is_stale_colour_day(fresh)

        if stale and not self._rotation_gave_up:
            if self._rotation_retries < ROTATION_RETRY_MAX_ATTEMPTS:
                # The edge is still serving the previous colour-day (upstream
                # sets max-age=60 with stale-while-revalidate=60, so a body up
                # to 120 s old is legitimate). Committing this would emit an
                # attribute-only state change, which a bare `platform: state`
                # trigger fires on.
                self._rotation_retries += 1
                self._schedule_rotation_retry()
                assert self._retained is not None
                # This is a confirmed 200 (http_ok already noted above), just
                # one whose body is a stale echo of the retained colour-day.
                # Persist here for the same reason _persist()'s docstring
                # gives for the 304 path: fetched_at must track actual last
                # contact, not the last COMMITTED payload, or a restart mid
                # retry-ladder makes the last_updated sensor under-report by
                # up to ~98.5 minutes (the full ladder) plus one safety
                # interval. self._retained is unchanged, so this is a cheap,
                # bounded burst of writes confined to the retry window, not a
                # new steady-state cost.
                await self._persist()
                return self._retained
            # Cap reached: give up on THIS colour-day rather than restarting
            # the ladder every safety interval forever (spec §7.1 "falls
            # through to the safety interval"). Still accept whatever we're
            # served below; only the schedule and the no-cache header change.
            self._rotation_gave_up = True

        if not stale:
            # The flag guards against a STUCK EDGE. The proof the edge is no
            # longer stuck is that we are about to commit a payload that is
            # NOT a stale echo of the retained colour-day -- whether or not
            # the day itself rolled over. Gating this on day_index alone (as
            # opposed to staleness) left a mid-day palette change that arrives
            # while the flag is set pinned at the safety interval for up to
            # that whole interval, even though the edge had plainly recovered.
            self._rotation_gave_up = False

        # Captured before the reassignments two lines down, so a failed
        # persist (below) can restore exactly what was on disk/in memory
        # before this fetch, not just the event-tracking fields.
        previous_retained = self._retained
        previous_retained_source = self.retained_source
        self._rotation_retries = 0
        self._retained = fresh
        self.retained_source = "network"
        if self._rotation_gave_up:
            self.update_interval = self._safety_interval
        else:
            self._schedule_from(fresh)

        changed = self.last_event_hex != fresh.hex
        # Suppress only the genuine first install: a persisted value means we
        # have announced something before, so a difference is a real change,
        # even if it happened while Home Assistant was down.
        should_fire = self.last_event_hex is not None and changed
        previous_event_hex = self.last_event_hex
        previous_event_day_index = self.last_event_day_index
        if changed:
            self.last_event_hex = fresh.hex
            self.last_event_day_index = fresh.day_index
        if should_fire:
            self._pending_event = self._build_event(fresh)
        # Persist BEFORE the event is dispatched, so a crash between the two
        # cannot double-fire. _persist is an async def -- a bare call would
        # create a never-awaited coroutine and write nothing.
        try:
            await self._persist()
        except BaseException as exc:
            # The write never landed, so the new colour must not be committed.
            # Roll back EVERYTHING this branch reassigned above --
            # not just last_event_hex/day_index, but also
            # _retained/_etag/retained_source -- to what is actually on disk,
            # and drop the queued event. Leaving _retained/_etag pointing at
            # the new, uncommitted colour is reachable and has been observed:
            # a later 304 can carry an ETag that genuinely matches what the
            # edge still serves (it is, after all, our own leaked validator),
            # and the 304 branch commits `self._retained` into `self.data`
            # unconditionally -- silently moving the sensors to a colour that
            # was never announced, while last_event_hex stays on the old
            # value forever. Rolling all five fields back together keeps the
            # commit atomic: either the whole transition lands, or none of it
            # does, so THIS SAME colour change is detected again -- and
            # re-announced -- on the next successful refresh, rather than
            # being silently dropped for the rest of the session (the
            # in-memory value would otherwise already equal fresh.hex, so a
            # later successful, unchanged fetch would never re-trigger
            # `changed`). `except BaseException` (not Exception) is
            # deliberate: asyncio.CancelledError is a BaseException and a
            # cancellation landing mid-_persist is one of the two ways this
            # method has actually been observed to fail.
            self._retained = previous_retained
            self._etag = previous_etag
            self.retained_source = previous_retained_source
            self.last_event_hex = previous_event_hex
            self.last_event_day_index = previous_event_day_index
            self._pending_event = None
            # Having rolled back, this is just another failed fetch, and spec
            # §7.2's "retain on ANYTHING that is not a confirmed deletion"
            # applies to it like any other. Letting it propagate instead would
            # blank the colour sensor for a whole safety interval and record
            # none of the §7.3 failure state: _handle_failure is what sets
            # consecutive_failures / first_failure_at / last_error /
            # serving_retained AND what calls _schedule_backoff(), so a bare
            # `raise` here leaves update_interval on whatever _schedule_from()
            # computed for the payload just rolled away from -- up to six
            # hours before the next attempt, with the integration's own
            # observability reporting that nothing is wrong.
            #
            # CancelledError must still propagate untouched: it is a
            # BaseException, not an Exception, and swallowing a cancellation
            # (returning a value from a coroutine that was asked to stop)
            # corrupts task shutdown. It is also not a service failure, so
            # recording it as one would be wrong on its own terms.
            if isinstance(exc, Exception):
                return self._handle_failure(exc)
            raise
        return fresh

    def _build_event(self, neighborhood: Neighborhood) -> dict[str, Any]:
        device_id = None
        if self.config_entry is not None:
            device = dr.async_get(self.hass).async_get_device(
                identifiers={(DOMAIN, self.neighborhood_id)}
            )
            # The device does not exist until the first entity is added, i.e.
            # it is absent during async_config_entry_first_refresh.
            device_id = device.id if device else None
        return {
            "type": EVENT_TYPE_COLOR_CHANGED,
            "device_id": device_id,
            "id": self.neighborhood_id,
            "name": neighborhood.name,
            "hex": neighborhood.hex,
            "rgb": list(neighborhood.rgb),
            "hsl": list(neighborhood.hsl),
            "color_name": neighborhood.color_name,
            "palette": neighborhood.palette,
            "day_index": neighborhood.day_index,
            "rotated_at": neighborhood.rotated_at.isoformat(),
            "timezone": neighborhood.timezone,
            "rotation_hour": neighborhood.rotation_hour,
        }

    @callback
    def _async_refresh_finished(self) -> None:
        """Dispatch the queued event once self.data is committed.

        Core calls this unconditionally after the try/except/finally in
        DataUpdateCoordinator._async_refresh (update_coordinator.py ~line
        574) -- including when _async_update_data raised, i.e. when
        last_update_success is False and self.data was never updated. Without
        the guard below, an event queued moments before `await
        self._persist()` raised would still fire here, announcing a colour
        no entity has actually committed to, and -- because the persisted
        last_event_hex is still the old value -- announcing it AGAIN on the
        next restart. _async_update_data's own `except BaseException` already
        clears `_pending_event` on that path, so this is a second, cheap line
        of defense against the same bug for any future code path that queues
        an event without that same rollback.

        This guard is currently DEAD CODE by the repo's own tests -- deleting
        the `if not self.last_update_success:` branch leaves the whole suite
        green, including after the `_retained`/`_etag`/`retained_source`
        rollback added alongside `last_event_hex`/`last_event_day_index`
        (Task 9 fix round 2): `_pending_event` is only ever set in
        `_async_update_data`'s Fetched-branch commit path, immediately before
        the very `try: await self._persist()` whose `except BaseException`
        already clears it on any failure, so within THIS coordinator's code
        there is no reachable call path that leaves `_pending_event` non-None
        while `last_update_success` is False -- no synchronous unit test can
        isolate a guard whose only job is to survive a fault between two
        `await` points inside a single already-returned coroutine, without
        fault-injection tooling this suite doesn't have. Kept anyway, as
        cheap defence-in-depth: it is the only thing standing between a
        future code path (e.g. a second call site that queues an event
        without wrapping its own persist in the same rollback) and firing an
        event for data nothing has actually committed to.
        """
        if self._pending_event is None:
            return
        if not self.last_update_success:
            self._pending_event = None
            return
        payload, self._pending_event = self._pending_event, None
        self.hass.bus.async_fire(EVENT_NEIGHBORHUE, payload)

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

        self._schedule_backoff()
        self._honour_retry_after(err)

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
            # This branch bypasses _handle_failure, so it must record the
            # §7.3 failure state and set a schedule itself. Without this,
            # NOTHING assigns update_interval again for the life of the entry:
            # it freezes on whatever jittered backoff step the LAST
            # pre-threshold 404 drew (as little as ~30 s), so a resource we
            # have positively concluded is deleted keeps being polled up to
            # ~2900 times a day, forever, against a public unauthenticated
            # API. The safety interval is the right cadence here: the
            # neighbourhood could be recreated, so we must not stop entirely,
            # but there is nothing left to be timely about.
            self.consecutive_failures += 1
            self.last_error = repr(err)
            # Entities are about to go unavailable, so we are emphatically NOT
            # serving the retained payload any more, whatever the last
            # pre-threshold failure left this at.
            self.serving_retained = False
            self.update_interval = self._safety_interval
            raise UpdateFailed("neighborhood_not_found") from err

        return self._handle_failure(err)

    def _is_stale_colour_day(self, fresh: Neighborhood) -> bool:
        """True when `fresh` looks like a cached echo of the retained payload.

        Byte-identical day_index AND hex, at or after the rotation instant.
        The ROTATION_RETRY_MAX_ATTEMPTS cap is NOT checked here — the caller
        needs to distinguish "still within the ladder" from "cap just
        reached" to drive the give-up transition, so it re-tests
        `self._rotation_retries` itself instead of asking this method to
        swallow that distinction.
        """
        if self._retained is None:
            return False
        if fresh.day_index != self._retained.day_index:
            return False
        if fresh.hex != self._retained.hex:
            # Same colour-day, different colour: a mid-day palette change, not a
            # cache echo. Task 9 must be allowed to announce it — a cache echo
            # is byte-identical by definition.
            return False
        return dt_util.utcnow() >= self._retained.next_rotation_at

    def _schedule_from(self, neighborhood: Neighborhood) -> None:
        """Point update_interval at the rotation, bounded by the safety net.

        This is the whole scheduler. DataUpdateCoordinator._schedule_refresh
        reads update_interval at call time from _async_refresh's finally block,
        so assigning it here is picked up by the very next reschedule. It
        converges: 20h -> 6h -> 6h -> 6h -> 2h -> lands on the rotation.

        Anchored on seconds_until_rotation (relative) rather than
        next_rotation_at (absolute, server clock), so host clock skew does not
        become the dominant scheduling error.
        """
        target = timedelta(
            seconds=neighborhood.seconds_until_rotation + self.rotation_offset
        )
        self.update_interval = max(
            MIN_UPDATE_INTERVAL, min(self._safety_interval, target)
        )

    def _schedule_rotation_retry(self) -> None:
        """Short bounded ladder to outlast a stale shared-cache entry."""
        index = min(self._rotation_retries - 1, len(ROTATION_RETRY_LADDER) - 1)
        self.update_interval = timedelta(seconds=ROTATION_RETRY_LADDER[index])

    def _honour_retry_after(self, err: Exception) -> None:
        """Never retry sooner than a 429/503 explicitly asked us to.

        Spec §7.2 requires the 429/503 row to honour `Retry-After`; api.py has
        always parsed it into `NeighborhueRateLimited.retry_after` and, until
        now, nothing read it, so a server asking for a five-minute pause got
        retried on the 30 s ladder step instead.

        Applied as a FLOOR on top of the ladder, not as a replacement for it.
        `Retry-After` is defined as the MINIMUM the client is asked to wait
        (RFC 9110 §10.2.3), so waiting longer is fully conformant while
        waiting less is not — and taking it as a replacement would be a real
        regression in two directions this integration cares about. It would
        let `Retry-After: 1`, repeated, pin us to MIN_UPDATE_INTERVAL forever
        against a public unauthenticated API that is actively rate-limiting
        us; and it would override the §7.2 rule that two hours of continuous
        failure yields to the safety interval. As a floor it can only ever
        make us gentler, which is the only direction a rate-limit response
        should be able to push a client.
        """
        if not isinstance(err, NeighborhueRateLimited) or err.retry_after is None:
            return
        # _schedule_backoff always assigns, and already floors at
        # MIN_UPDATE_INTERVAL, so this max() cannot drop below that floor.
        assert self.update_interval is not None
        # Clamp the raw seconds to the safety interval BEFORE constructing a
        # timedelta. _parse_retry_after only rejects inf/nan/non-positive, so
        # any other finite value reaches here -- including something like
        # 1e15, which timedelta itself cannot represent (~8.64e13 s is its
        # underlying C-int limit) and raises OverflowError constructing
        # timedelta(seconds=1e15), from inside this method, on the retain
        # path -- the one path this architecture exists to protect. A merely
        # large but representable value (e.g. "300000", a plausible
        # seconds/milliseconds mixup) is just as untrustworthy: honoured
        # unclamped it would park update_interval days past the §7.2 safety
        # interval, the terminal cadence this integration ever settles on
        # during continuous failure. self._safety_interval is the right
        # bound for both: it is already the ceiling every other scheduling
        # path here converges to (_schedule_from, _schedule_backoff's
        # two-hour give-up), so a header can now only ever move
        # update_interval somewhere between its current value and that same
        # ceiling -- never past it, and never anywhere timedelta can't
        # represent. Clamped here rather than in api.py's
        # _parse_retry_after because that function has no visibility into
        # the per-entry safety_interval; hardcoding an unrelated cap there
        # would be redundant at best and wrong the day the two values
        # diverge.
        bounded_retry_after = min(
            err.retry_after, self._safety_interval.total_seconds()
        )
        self.update_interval = max(
            self.update_interval, timedelta(seconds=bounded_retry_after)
        )

    def _schedule_backoff(self) -> None:
        """Jittered backoff. Jitter is mandatory, not cosmetic.

        Every neighbourhood in a timezone rotates at the same wall-clock second,
        so unjittered retries would arrive in synchronised waves precisely while
        the service is recovering.
        """
        if (
            self.first_failure_at is not None
            and dt_util.utcnow() - self.first_failure_at >= BACKOFF_GIVE_UP_AFTER
        ):
            self.update_interval = self._safety_interval
            return
        index = min(self.consecutive_failures - 1, len(BACKOFF_LADDER) - 1)
        base = BACKOFF_LADDER[index]
        # MIN_UPDATE_INTERVAL is documented in const.py as a floor on ANY
        # computed update_interval: 30 * uniform(0.5, 1.5) can otherwise
        # produce as little as 15 s, hammering a service that is already sick.
        self.update_interval = max(
            MIN_UPDATE_INTERVAL,
            timedelta(seconds=base * random.uniform(0.5, 1.5)),
        )
