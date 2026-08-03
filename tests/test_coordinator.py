"""Coordinator failure-policy tests."""

from __future__ import annotations

from datetime import timedelta
import errno
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.neighborhue.api import NeighborhueClient
from custom_components.neighborhue.const import (
    DOMAIN,
    EVENT_NEIGHBORHUE,
    MIN_UPDATE_INTERVAL,
)
from custom_components.neighborhue.coordinator import NeighborhueCoordinator
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed

from tests.conftest import setup_integration
from tests.test_api import BASE, URL, UUID, make_payload

SAFETY = timedelta(hours=6)


def build(hass: HomeAssistant, neighborhood_id: str = UUID) -> NeighborhueCoordinator:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=neighborhood_id, data={})
    entry.add_to_hass(hass)
    client = NeighborhueClient(async_get_clientsession(hass), BASE, "neighborhue-ha/test")
    return NeighborhueCoordinator(hass, entry, client, neighborhood_id, SAFETY)


async def test_coordinator_is_bound_to_its_config_entry(hass: HomeAssistant) -> None:
    """`config_entry=` must be passed explicitly, and it degrades SILENTLY.

    It is load-bearing: core uses it to auto-register `async_shutdown` via
    `config_entry.async_on_unload` (without it the refresh timer outlives the
    entry), to honour the `pref_disable_polling` system option, and to name the
    background refresh task. `device_name` also reads
    `self.config_entry.data["name"]` for the user's override.

    Omitting it does not raise and does not even warn here. Core's
    `DataUpdateCoordinator.__init__` calls `frame.report_usage(...,
    custom_integration_behavior=frame.ReportBehavior.IGNORE)` and falls back to
    `config_entries.current_entry.get()` — so for a CUSTOM integration the only
    signal is silence.

    That fallback is also why this test builds the coordinator directly rather
    than going through `setup_integration`: inside `async_setup_entry` the
    `current_entry` ContextVar is set, so the fallback returns the right entry
    anyway and an assertion made there would pass with or without the argument.
    Constructed outside any entry-setup context, the ContextVar is unset and
    the fallback yields None, which is what makes this discriminating.
    """
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, data={})
    entry.add_to_hass(hass)
    client = NeighborhueClient(async_get_clientsession(hass), BASE, "neighborhue-ha/test")
    coordinator = NeighborhueCoordinator(hass, entry, client, UUID, SAFETY)

    assert coordinator.config_entry is entry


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
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """`last_http_ok` must genuinely advance on a 304, not merely fail to regress.

    A plain `>=` is satisfied by "unchanged", so the clock is ticked between the
    two refreshes and the assertion is strict `>`. `last_http_ok` drives the
    last_updated sensor and the stale binary sensor, so a neighbourhood that is
    legitimately served 304 all day must not look stale.
    """
    aioclient_mock.get(URL, json=make_payload(), headers={"ETag": 'W/"a"'})
    coordinator = build(hass)
    await coordinator.async_refresh()
    first = coordinator.last_http_ok

    freezer.tick(timedelta(minutes=5))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=304, text="", headers={"ETag": 'W/"a"'})
    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"
    assert coordinator.serving_retained is False
    assert coordinator.last_http_ok > first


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


async def test_if_none_match_withheld_when_no_retained_payload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The `and self._retained` half of the etag gate must be load-bearing.

    `test_if_none_match_only_sent_with_retained_payload` never exercises this
    half: its "no ETag" assertion happens when `self._etag` is also None, so
    mutating the guard to plain `etag = self._etag` still leaves that test
    green. This matters starting Task 5: a Store restore that keeps a
    validator while the age gate discards the payload must not send
    If-None-Match — that would earn a 304 with nothing to return, which is the
    "304 with no retained payload" failure path, on every single poll.
    """
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    coordinator._etag = 'W/"stale"'  # simulate a restored etag with no payload held

    await coordinator.async_refresh()

    assert "If-None-Match" not in aioclient_mock.mock_calls[-1][3]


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


async def test_404_count_requires_consecutive_confirmations(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """The threshold counts CONSECUTIVE confirmed 404s, not cumulative ones (spec §7.2).

    A 500 interleaved between two 404s must break the run, exactly like a
    success does — otherwise a partially-deployed backend flapping between 404
    and 500 could accumulate to the threshold and blank every entity without
    ever producing three confirmed 404s in a row.
    """
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    await coordinator.async_refresh()
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    freezer.tick(timedelta(hours=1, minutes=1))
    await coordinator.async_refresh()

    # Four confirmed 404s total, but the 500 broke the run, so only one
    # consecutive 404 has been seen since — nowhere near the threshold.
    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"


async def test_definitive_404_records_failure_state_and_rearms_the_safety_interval(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """Past the threshold, the poll interval must not freeze forever.

    `_handle_not_found`'s threshold branch raises `UpdateFailed` directly
    instead of returning through `_handle_failure`, so it is the one failure
    path that assigns none of the §7.3 state and — critically — never touches
    `update_interval`. Nothing else in the integration assigns it on a failed
    refresh, so without an explicit assignment here the interval stays frozen
    at whatever jittered backoff step the LAST pre-threshold 404 happened to
    draw, for the entire life of the entry: `random.uniform(0.5, 1.5)` off
    `BACKOFF_LADDER[2]` can land as low as 30 s, which is ~2900 requests a day
    aimed forever at a resource we have positively concluded is deleted, on a
    public unauthenticated API.

    The three state fields are asserted alongside it because they share the
    same root cause (the bypassed `_handle_failure`) and the same symptom:
    diagnostics reporting a frozen, pre-threshold snapshot while the entities
    are unavailable. `serving_retained` in particular is actively wrong there
    — it says the last known colour is being served at the exact moment it
    stopped being served.
    """
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    for _ in range(3):
        await coordinator.async_refresh()

    # Pre-threshold: retaining, and parked on a short jittered backoff. That
    # short interval is exactly what freezes if the threshold branch does not
    # reassign it.
    assert coordinator.last_update_success is True
    assert coordinator.serving_retained is True
    backoff = coordinator.update_interval
    assert backoff is not None and backoff < SAFETY

    # The threshold branch's own `last_error` write cannot be discriminated on
    # message content: the pre-threshold 404s go through `_handle_failure`,
    # which records the repr of the SAME NeighborhoodNotFound message, so a
    # branch that never assigns `last_error` at all looks identical to one that
    # does. Overwriting it with a sentinel first is what makes the assignment
    # observable — without this, dropping the line leaves the suite green.
    coordinator.last_error = "sentinel: not written by the threshold branch"

    freezer.tick(timedelta(hours=1, minutes=1))
    await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.update_interval == SAFETY
    assert coordinator.consecutive_failures == 4
    assert coordinator.serving_retained is False
    assert coordinator.last_error is not None
    assert "NeighborhoodNotFound" in coordinator.last_error

    # And it must stay that way rather than drifting or re-freezing: every
    # subsequent refresh takes the same branch, so each one has to keep the
    # interval at the safety net and keep counting.
    for expected in (5, 6, 7):
        await coordinator.async_refresh()
        assert coordinator.update_interval == SAFETY
        assert coordinator.consecutive_failures == expected
        assert coordinator.serving_retained is False


async def test_failed_store_write_retains_the_colour_instead_of_blanking_it(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """A full disk must not take the colour away for a whole safety interval.

    The Fetched branch wraps `await self._persist()` so a failed write rolls
    the whole commit back (see test_device_trigger.py). Rolling back is
    correct; propagating afterwards is not. A `.storage` write failure —
    ENOSPC, a read-only filesystem, a permissions change — is a local fault
    that says nothing at all about the colour we are already holding, and the
    colour is a pure function of (id, day_index), so retaining it is exactly
    as safe as retaining through any transport error. Spec §7.2 retains on
    ANYTHING that is not a confirmed deletion.

    Propagating instead is the worst of both worlds, and this test pins all
    four halves of that:
      * the colour sensor goes `unavailable` although a perfectly good colour
        is held in memory;
      * `_handle_failure` is bypassed, so `_schedule_backoff()` never runs and
        `update_interval` keeps whatever `_schedule_from(fresh)` computed for
        the payload just rolled away from — up to a six-hour safety interval
        before anything is retried;
      * none of the §7.3 failure state is recorded, so diagnostics reports
        `consecutive_failures: 0`, `last_error: null`,
        `serving_retained: false` — everything is fine — while the entity is
        unavailable;
      * and the recovery path must still announce the colour change exactly
        once, which is what makes retaining safe rather than merely quiet.
    """
    # Imported inside the test: tests.test_device_trigger imports
    # tests.test_coordinator's siblings, and a module-level import here would
    # tie two test modules together for one fixture.
    from tests.test_device_trigger import green_payload

    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)

    original_save = coordinator._store.async_save

    async def enospc(data: dict) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    coordinator._store.async_save = enospc

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=green_payload())
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    # The colour survives, in the coordinator AND on the entity.
    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"
    state = hass.states.get("sensor.sunset_hill_color")
    assert state is not None
    assert state.state == "#E4572E"

    # The failure is recorded, not silently swallowed.
    assert coordinator.serving_retained is True
    assert coordinator.consecutive_failures == 1
    assert coordinator.last_error is not None
    assert "No space left on device" in coordinator.last_error
    assert coordinator.first_failure_at is not None

    # And it is retried on the backoff ladder's first step (30 s, full
    # jitter), not left on the six-hour safety interval the rolled-away
    # payload's schedule had just installed.
    assert coordinator.update_interval is not None
    assert MIN_UPDATE_INTERVAL <= coordinator.update_interval <= timedelta(seconds=45)

    # Nothing was announced for a colour that was never committed.
    assert events == []

    # On recovery the same change is announced exactly once.
    coordinator._store.async_save = original_save
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["hex"] == "#00FF00"
    assert coordinator.data.hex == "#00FF00"
    assert coordinator.serving_retained is False
    assert coordinator.consecutive_failures == 0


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


async def test_recovery_resets_failure_state_and_logs_once(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failure -> success must fully reset the failure state, not just the colour.

    Neutering `_note_http_ok` down to only `last_http_ok = utcnow()` leaves the
    rest of the suite green, because no other test ever does failure -> success.
    The mutant with teeth: if `first_failure_at` survives a recovery, the first
    failure of every SUBSEQUENT run logs DEBUG instead of WARNING, and
    retention silently stops looking like a problem in the log.
    """
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert coordinator.serving_retained is True  # sanity: genuinely retaining first

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload())

    caplog.clear()
    with caplog.at_level("INFO"):
        await coordinator.async_refresh()

    assert coordinator.consecutive_failures == 0
    assert coordinator.first_failure_at is None
    assert coordinator.last_error is None
    assert coordinator.serving_retained is False

    info_records = [r for r in caplog.records if r.levelname == "INFO"]
    assert len(info_records) == 1
    assert "recovered" in info_records[0].message


async def test_failure_after_recovery_logs_warning_again(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A second run's first failure must log WARNING, not DEBUG.

    This only fails if `first_failure_at` (or `consecutive_failures`) is not
    cleared on recovery — otherwise the coordinator "remembers" the earlier run
    forever and every future failure looks like a continuation, at DEBUG.
    """
    aioclient_mock.get(URL, json=make_payload())
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload())
    await coordinator.async_refresh()
    assert coordinator.first_failure_at is None  # recovered

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")

    caplog.clear()
    with caplog.at_level("WARNING"):
        await coordinator.async_refresh()
        assert len(caplog.records) == 1
        assert caplog.records[0].levelname == "WARNING"
