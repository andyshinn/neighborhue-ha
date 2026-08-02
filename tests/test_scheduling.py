"""Rotation-anchored scheduling and backoff."""

from __future__ import annotations

from datetime import timedelta

from custom_components.neighborhue.const import (
    BACKOFF_GIVE_UP_AFTER,
    MIN_UPDATE_INTERVAL,
    ROTATION_RETRY_MAX_ATTEMPTS,
)
from homeassistant.core import HomeAssistant

from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.test_api import PAYLOAD, URL, UUID, make_payload
from tests.test_coordinator import SAFETY, build

# Use tests.test_api.make_payload, never the raw PAYLOAD: make_payload keeps
# next_rotation_at / rotated_at correlated with seconds_until_rotation against
# the (possibly frozen) clock. A fixed absolute next_rotation_at in the past
# makes _is_stale_colour_day fire on every same-day refresh and silently drags
# these tests through the rotation-retry branch.


async def test_offset_is_deterministic_and_in_range(hass: HomeAssistant) -> None:
    """A stable per-day offset keeps recorder history aligned across days."""
    first = build(hass).rotation_offset
    second = build(hass).rotation_offset
    assert first == second
    assert 5 <= first <= 25


async def test_far_rotation_clamps_to_the_safety_interval(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()
    assert coordinator.update_interval == SAFETY


async def test_near_rotation_lands_on_the_rotation_instant(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The final hop before rotation is the rotation itself, plus the offset."""
    aioclient_mock.get(URL, json=make_payload(2 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(
        seconds=2 * 3600 + coordinator.rotation_offset
    )


async def test_scheduling_uses_seconds_not_next_rotation_at(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Host-vs-server clock skew must not be the dominant error term.

    next_rotation_at here is deliberately absurd; only seconds_until_rotation
    may influence the schedule.
    """
    aioclient_mock.get(
        URL,
        json=make_payload(600, next_rotation_at="2099-01-01T00:00:00.000Z"),
    )
    coordinator = build(hass)
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(
        seconds=600 + coordinator.rotation_offset
    )


async def test_past_rotation_never_produces_a_hot_loop(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=make_payload(-5000))
    coordinator = build(hass)
    await coordinator.async_refresh()
    assert coordinator.update_interval >= MIN_UPDATE_INTERVAL


async def test_stale_cache_at_rotation_uses_the_retry_ladder(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """Upstream serves stale-while-revalidate=60, so this path is routine.

    A rotation fetch that comes back with the previous colour-day must not be
    committed to self.data (that would emit an attribute-only state change),
    and must retry on a short bounded ladder.
    """
    aioclient_mock.get(URL, json=make_payload(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()
    original = coordinator.data

    # Move past the rotation; the edge still serves the old colour-day.
    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload(-60, day_index=9692))
    await coordinator.async_refresh()

    assert coordinator.data is original  # identity: nothing was committed
    assert coordinator.update_interval == timedelta(seconds=30)

    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=60)

    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=120)


async def test_retry_ladder_sends_no_cache(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    aioclient_mock.get(URL, json=make_payload(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    # clear_requests is mandatory: match_request returns the FIRST registered
    # match, so without it the new registration is dead code.
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload(-60, day_index=9692))
    await coordinator.async_refresh()
    await coordinator.async_refresh()

    # The first retry after detecting staleness must force revalidation.
    assert aioclient_mock.mock_calls[-1][3]["Cache-Control"] == "no-cache"


async def test_new_day_clears_the_retry_state(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    aioclient_mock.get(URL, json=make_payload(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload(-60, day_index=9692))
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        URL,
        json=make_payload(
            86400,
            day_index=9693,
            color={**PAYLOAD["color"], "hex": "#00FF00"},
        ),
    )
    await coordinator.async_refresh()

    assert coordinator.data.day_index == 9693
    assert coordinator.data.hex == "#00FF00"
    assert coordinator.update_interval == SAFETY


async def test_304_after_the_rotation_uses_the_retry_ladder(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """A stale edge answers our If-None-Match with a 304 at the rotation.

    Rescheduling from the retained (pre-rotation) seconds_until_rotation would
    defer the next poll by the whole interval again — up to the safety interval
    — and miss the colour change entirely.
    """
    aioclient_mock.get(URL, json=make_payload(2 * 3600), headers={"ETag": 'W/"a"'})
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=2 * 3600 + coordinator.rotation_offset))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=304, text="", headers={"ETag": 'W/"a"'})
    await coordinator.async_refresh()

    assert coordinator.update_interval == timedelta(seconds=30)


async def test_backoff_ladder_is_jittered_and_capped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")

    seen = []
    for _ in range(8):
        await coordinator.async_refresh()
        seen.append(coordinator.update_interval.total_seconds())

    # Full jitter is uniform(0.5, 1.5) on each ladder step.
    for observed, base in zip(seen, [30, 60, 120, 300, 900, 1800, 1800, 1800]):
        assert base * 0.5 <= observed <= base * 1.5

    # The bounds check above is necessary but not sufficient: a fixed,
    # unjittered value (e.g. base itself) also satisfies
    # `base * 0.5 <= observed <= base * 1.5` for every step, so deleting
    # `random.uniform(0.5, 1.5)` entirely still passes the loop above. The
    # ladder caps at 1800 for the last three steps, so three independent draws
    # from the same base must differ from one another if jitter is genuinely
    # applied per call rather than a memoised or absent jitter term.
    assert len({seen[5], seen[6], seen[7]}) > 1


async def test_recovery_restores_rotation_scheduling(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")
    await coordinator.async_refresh()
    assert coordinator.update_interval < SAFETY

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    await coordinator.async_refresh()
    assert coordinator.update_interval == SAFETY


# ---------------------------------------------------------------------------
# The tests below are additional to the brief and close gaps found by mutation
# testing: deleting the corresponding guard left the brief's own test suite
# fully green. See task-4-report.md for the mutation table.
# ---------------------------------------------------------------------------


async def test_mid_day_palette_change_is_committed_not_swallowed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """A same-day, different-colour payload must be committed, not treated as a cache echo.

    _is_stale_colour_day requires day_index equality AND hex equality before it
    withholds a payload. Deleting only the hex check leaves every brief test
    green, because none of them exercises a same-day payload whose colour
    actually changed -- exactly the case Task 9's change event exists to
    announce (spec §7.1 subtlety, "mid-day palette change").
    """
    aioclient_mock.get(URL, json=make_payload(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        URL,
        json=make_payload(
            -60, day_index=9692, color={**PAYLOAD["color"], "hex": "#123456"}
        ),
    )
    await coordinator.async_refresh()

    assert coordinator.data.hex == "#123456"
    assert coordinator.data.day_index == 9692


async def test_new_day_with_a_repeated_colour_is_still_committed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """day_index, not hex alone, gates the stale-cache-echo check.

    A palette can repeat a colour across days. Deleting the day_index
    comparison from _is_stale_colour_day leaves every brief test green,
    because none of them gives a new day the same hex as the day before. If
    only the hex check gated the guard, that new day would look like a stale
    echo forever and never commit.
    """
    aioclient_mock.get(URL, json=make_payload(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload(86400, day_index=9693))  # same hex as PAYLOAD

    await coordinator.async_refresh()

    assert coordinator.data.day_index == 9693
    assert coordinator.update_interval == SAFETY


async def test_rotation_retry_counter_resets_after_a_new_day_commits(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """No lingering Cache-Control: no-cache once a fresh colour-day is committed.

    test_new_day_clears_the_retry_state (the brief's test with this name) only
    asserts on coordinator.data and update_interval, both of which flip
    correctly even if `self._rotation_retries = 0` is deleted from the commit
    branch -- the new day_index already bypasses `_is_stale_colour_day`
    regardless of the retry counter's value. Deleting that reset line leaves
    every brief test green, but every future poll for the rest of the
    neighbourhood's life would keep sending no-cache, defeating the shared-edge
    design the whole ladder exists to protect.
    """
    aioclient_mock.get(URL, json=make_payload(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload(-60, day_index=9692))
    await coordinator.async_refresh()  # one rotation retry: _rotation_retries -> 1

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        URL,
        json=make_payload(
            86400, day_index=9693, color={**PAYLOAD["color"], "hex": "#00FF00"}
        ),
    )
    await coordinator.async_refresh()  # commits the new day

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        URL,
        json=make_payload(
            86400, day_index=9693, color={**PAYLOAD["color"], "hex": "#00FF00"}
        ),
    )
    await coordinator.async_refresh()

    assert "Cache-Control" not in aioclient_mock.mock_calls[-1][3]


async def test_stale_colour_day_gives_up_after_max_attempts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """The retry ladder is bounded: it must not withhold the payload forever.

    Deleting the `self._rotation_retries >= ROTATION_RETRY_MAX_ATTEMPTS` guard
    from _is_stale_colour_day leaves every brief test green -- none of them
    retries past the ladder's own length. After ROTATION_RETRY_MAX_ATTEMPTS
    confirmations of the same colour-day, the payload must be accepted anyway
    (spec §7.1: "... capped at 15 min, max 10 attempts").
    """
    aioclient_mock.get(URL, json=make_payload(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload(-60, day_index=9692))

    for _ in range(ROTATION_RETRY_MAX_ATTEMPTS):
        await coordinator.async_refresh()
    assert coordinator.data.seconds_until_rotation == 30  # still withheld

    await coordinator.async_refresh()
    assert coordinator.data.seconds_until_rotation == -60  # given up, committed


async def test_304_stale_colour_day_gives_up_after_max_attempts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """The 304 branch has its own, separate ROTATION_RETRY_MAX_ATTEMPTS guard.

    Deleting `and self._rotation_retries < ROTATION_RETRY_MAX_ATTEMPTS` from
    the NotModified branch leaves every brief test green -- none of them sends
    more than one post-rotation 304. Past the cap, a stuck shared cache that
    keeps validating the same pre-rotation ETag must stop being rearmed on the
    short ladder and fall back to the normal (safety-interval-bounded)
    schedule.
    """
    aioclient_mock.get(URL, json=make_payload(30), headers={"ETag": 'W/"a"'})
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=304, text="", headers={"ETag": 'W/"a"'})

    for _ in range(ROTATION_RETRY_MAX_ATTEMPTS):
        await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=300)  # still on the ladder

    await coordinator.async_refresh()
    # Given up: reschedules from the stale retained seconds_until_rotation (30s,
    # captured before the rotation) via the normal formula, not the ladder.
    assert coordinator.update_interval == timedelta(
        seconds=30 + coordinator.rotation_offset
    )


async def test_backoff_gives_up_to_the_safety_interval_after_two_hours(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """Spec §7.2: after 2 h of continuous failure the ladder yields to the safety interval.

    Deleting the BACKOFF_GIVE_UP_AFTER check from _schedule_backoff leaves
    every brief test green -- test_recovery_restores_rotation_scheduling only
    exercises a single failed refresh, never 2 h of continuous failure.
    """
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")
    await coordinator.async_refresh()

    freezer.tick(BACKOFF_GIVE_UP_AFTER + timedelta(minutes=1))
    await coordinator.async_refresh()

    assert coordinator.update_interval == SAFETY
