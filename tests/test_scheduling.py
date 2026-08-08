"""Rotation-anchored scheduling and backoff."""

from __future__ import annotations

from datetime import timedelta

from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.neighborhue.const import (
    BACKOFF_GIVE_UP_AFTER,
    MIN_UPDATE_INTERVAL,
    ROTATION_OFFSET_MIN,
    ROTATION_OFFSET_SPAN,
    ROTATION_RETRY_MAX_ATTEMPTS,
)
from homeassistant.core import HomeAssistant

from tests.test_api import PAYLOAD, URL, UUID, make_payload
from tests.test_coordinator import SAFETY, build

# Use tests.test_api.make_payload, never the raw PAYLOAD: make_payload keeps
# next_rotation_at / rotated_at correlated with seconds_until_rotation against
# the (possibly frozen) clock. A fixed absolute next_rotation_at in the past
# makes _is_stale_colour_day fire on every same-day refresh and silently drags
# these tests through the rotation-retry branch.


async def test_offset_is_deterministic_and_in_range(hass: HomeAssistant) -> None:
    """A stable per-day offset keeps recorder history aligned across days.

    Asserting only against the fixture UUID with hardcoded bounds (5, 25) is
    silent to `ROTATION_OFFSET_MIN + (...)` mutated to `0 + (...)`: the fixture
    UUID's hex happens to give `% ROTATION_OFFSET_SPAN == 6`, which still
    satisfies `5 <= offset <= 25` even with the MIN floor dropped entirely.
    Looping over several ids -- including the all-zero UUID, which pins
    `int(hex, 16) % ROTATION_OFFSET_SPAN == 0` and so is the one id that
    actually exercises the MIN floor -- and asserting against the constants
    closes that gap.
    """
    ids = [
        UUID,
        "00000000-0000-0000-0000-000000000000",
        "ffffffff-ffff-ffff-ffff-ffffffffffff",
        "11111111-1111-1111-1111-111111111111",
    ]
    for neighborhood_id in ids:
        first = build(hass, neighborhood_id).rotation_offset
        second = build(hass, neighborhood_id).rotation_offset
        assert first == second
        assert ROTATION_OFFSET_MIN <= first <= ROTATION_OFFSET_MIN + ROTATION_OFFSET_SPAN - 1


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


async def test_jitter_applies_from_the_first_backoff_step(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Jitter must apply per-call, including the very first backoff step.

    `test_backoff_ladder_is_jittered_and_capped`'s uniqueness check samples
    only indices 5-7, all the same capped (1800 s) rung -- it proves jitter
    exists SOMEWHERE, not that every step applies it independently. These are
    all silent against it: jitter applied only when
    `index == len(BACKOFF_LADDER) - 1`; the first step
    (`consecutive_failures == 1`) left unjittered; and an asymmetric range
    like `uniform(0.99, 1.01)` or `uniform(1.0, 1.5)` (no downward jitter).
    Building independent coordinators and comparing each one's FIRST backoff
    kills all of these: if the first step were unjittered, or jittered from a
    near-zero-width or one-sided range, independent draws would collapse to
    (at most) one or two distinct values with overwhelming probability.

    `len(firsts) > 1` alone is silent to two more variants, caught only by the
    two extra assertions below: `random.uniform(0.99, 1.01)` (a near-fixed
    jitter, technically nonzero-width) and `random.uniform(1.0, 1.5)` (upside
    jitter only, no downward jitter at all). Both still satisfy
    `len(firsts) > 1` -- the near-fixed range spans a sliver above and below
    30 * 1.0, and the one-sided range spans widely upward -- so a bare
    "more than one distinct value" check does not pin down width or
    sidedness.

    base = 30.0 (== MIN_UPDATE_INTERVAL, the first ladder rung and the value
    `_schedule_backoff` floors to). Correct code computes
    `max(MIN_UPDATE_INTERVAL, base * uniform(0.5, 1.5))`:

      - u <= 1.0 (half the [0.5, 1.5] range, i.e. P = 0.5) floors to exactly
        `base`.
      - u > 1.25 (the top quarter of the range, i.e. P = 0.25) exceeds
        `base * 1.25` = 37.5, unfloored.

    So with n draws:
      - `min(firsts) == base` fails only if EVERY draw misses the floor:
        P(false failure) = 0.5 ** n.
      - `max(firsts) > base * 1.25` fails only if EVERY draw stays <= 37.5:
        P(false failure) = 0.75 ** n.

    At n = 60: 0.5**60 ~= 8.7e-19 and 0.75**60 ~= 3.2e-8 -- the worse of the
    two is already a false-failure rate of roughly 1 in 30 million, several
    orders of magnitude below the ~1.6% (0.5**6) flake fix round 1 had to
    chase down in this exact test with only 6 draws.

    Both target variants then fail DETERMINISTICALLY, not probabilistically:
      - `uniform(1.0, 1.5)`: every draw is strictly > base except the
        measure-zero point u == 1.0, so `min(firsts) == base` fails with
        probability ~1 in practice.
      - `uniform(0.99, 1.01)`: every draw is <= base * 1.01 = 30.3, so
        `max(firsts) > base * 1.25` (37.5) fails with probability 1.
    """
    aioclient_mock.get(URL, status=500, text="boom")
    base = MIN_UPDATE_INTERVAL.total_seconds()
    firsts = set()
    for _ in range(60):
        c = build(hass)
        await c.async_refresh()  # _schedule_backoff runs before the raise
        assert c.consecutive_failures == 1
        firsts.add(c.update_interval.total_seconds())
    assert len(firsts) > 1
    assert min(firsts) == base
    assert max(firsts) > base * 1.25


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
    and scheduling must fall through to the safety interval (spec §7.1: "...
    capped at 15 min, max 10 attempts [...] falls through to the safety
    interval") -- not merely floor at MIN_UPDATE_INTERVAL via the normal
    formula, which would restart the ladder on the very next refresh and cycle
    forever. Also confirms the give-up is sticky (steady state, not a one-off)
    and that no-cache stops being sent once given up.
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

    # This refresh's OWN outgoing request still carries no-cache: headers are
    # built from state as of the START of the call (retries=10, not yet given
    # up), and the give-up decision is only made once the response is in. The
    # no-cache-off effect is only observable starting with the NEXT request.
    await coordinator.async_refresh()
    assert coordinator.data.seconds_until_rotation == -60  # given up, committed
    assert coordinator.update_interval == SAFETY

    # Steady state: further same-day refreshes must not restart the ladder,
    # and must not carry no-cache.
    for _ in range(5):
        await coordinator.async_refresh()
        assert coordinator.update_interval == SAFETY
        assert "Cache-Control" not in aioclient_mock.mock_calls[-1][3]


async def test_304_stale_colour_day_gives_up_after_max_attempts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """The 304 branch has its own, separate ROTATION_RETRY_MAX_ATTEMPTS guard.

    Deleting `and self._rotation_retries < ROTATION_RETRY_MAX_ATTEMPTS` from
    the NotModified branch leaves every brief test green -- none of them sends
    more than one post-rotation 304. Past the cap, a stuck shared cache that
    keeps validating the same pre-rotation ETag must stop being rearmed on the
    short ladder and fall through to the safety interval (spec §7.1) -- NOT to
    the normal per-rotation formula computed from the stale, never-decremented
    retained seconds_until_rotation, which would produce a short interval and
    then immediately re-detect staleness, restarting the ladder forever. The
    give-up must also be sticky (steady state) and turn no-cache back off.
    """
    aioclient_mock.get(URL, json=make_payload(30), headers={"ETag": 'W/"a"'})
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=304, text="", headers={"ETag": 'W/"a"'})

    for _ in range(ROTATION_RETRY_MAX_ATTEMPTS):
        await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=900)  # still on the ladder
    assert aioclient_mock.mock_calls[-1][3]["Cache-Control"] == "no-cache"

    # As above: this call's own outgoing request still carries no-cache
    # (built from pre-call state); the no-cache-off effect starts with the
    # NEXT request.
    await coordinator.async_refresh()
    assert coordinator.update_interval == SAFETY  # given up

    # Steady state: further post-rotation 304s must not restart the ladder,
    # and must not carry no-cache.
    for _ in range(5):
        await coordinator.async_refresh()
        assert coordinator.update_interval == SAFETY
        assert "Cache-Control" not in aioclient_mock.mock_calls[-1][3]


async def test_new_day_after_give_up_resumes_rotation_scheduling(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """Giving up on one stale colour-day must not poison scheduling forever.

    `_rotation_gave_up` clears whenever a commit is NOT a stale echo of the
    retained colour-day -- a new day_index is one way that happens, but not
    the only one (see test_mid_day_palette_change_while_given_up_clears_the_flag
    for the other: a same-day hex change). Neither give-up test above ever
    exercises clearing at all -- both stay on the SAME stale day, same hex,
    for their whole steady-state loop, so a mutant that never clears the flag
    (or clears it unconditionally every commit, which would just mask the
    intended stickiness) is silent against them. This drives the ladder to
    exhaustion, confirms the pinned safety-interval steady state, and then
    lets a genuinely new day arrive: only then should normal rotation-anchored
    scheduling resume, landing on the new day's own seconds_until_rotation
    rather than staying pinned to SAFETY.
    """
    aioclient_mock.get(URL, json=make_payload(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload(-60, day_index=9692))
    for _ in range(ROTATION_RETRY_MAX_ATTEMPTS + 1):
        await coordinator.async_refresh()
    assert coordinator.update_interval == SAFETY  # given up

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload(2 * 3600, day_index=9693))
    await coordinator.async_refresh()

    assert coordinator.data.day_index == 9693
    assert coordinator.update_interval == timedelta(
        seconds=2 * 3600 + coordinator.rotation_offset
    )


async def test_mid_day_palette_change_while_given_up_clears_the_flag(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """A same-day palette change must resume rotation scheduling immediately.

    Concrete failure this guards against: a stuck CDN edge exhausts the ladder
    on day 9692 -> `_rotation_gave_up` sticks True, update_interval pinned at
    SAFETY. Later THE SAME DAY, a genuine mid-day palette change arrives 10
    minutes before the real 9692 -> 9693 rotation. It is not a cache echo
    (different hex), so it commits -- but the OLD clear condition
    (`fresh.day_index != retained.day_index`) never fires because the day
    hasn't rolled, so the flag stays set and the schedule stays pinned at
    SAFETY (6 h) instead of the ~610 s `_schedule_from` should compute. Day
    9693 would then go undetected for up to ~6 h after it was actually
    fetchable.

    The fix clears `_rotation_gave_up` whenever the commit is proven NOT to be
    a stale echo (`_is_stale_colour_day` is False) -- which is true here
    because the hex differs, independent of day_index.
    """
    aioclient_mock.get(URL, json=make_payload(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=make_payload(-60, day_index=9692))
    for _ in range(ROTATION_RETRY_MAX_ATTEMPTS + 1):
        await coordinator.async_refresh()
    assert coordinator.update_interval == SAFETY  # given up
    assert coordinator._rotation_gave_up is True

    # Same day, new hex, arriving 10 minutes before the real rotation.
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        URL,
        json=make_payload(
            600, day_index=9692, color={**PAYLOAD["color"], "hex": "#123456"}
        ),
    )
    await coordinator.async_refresh()

    assert coordinator.data.day_index == 9692
    assert coordinator.data.hex == "#123456"
    assert coordinator._rotation_gave_up is False
    assert coordinator.update_interval == timedelta(
        seconds=600 + coordinator.rotation_offset
    )


async def test_backoff_floor_applies_even_with_full_jitter(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """MIN_UPDATE_INTERVAL is a floor on ANY computed update_interval (const.py).

    The first backoff rung is 30 s, exactly MIN_UPDATE_INTERVAL, and full
    jitter is uniform(0.5, 1.5) -- so `30 * uniform(0.5, 1.5)` can legitimately
    draw as low as ~15 s without the floor. 30 independent coordinators make it
    all but certain at least one draw would violate the floor if it were
    missing (each draw is independently < 30 with probability ~0.5).
    """
    aioclient_mock.get(URL, status=500, text="boom")
    for _ in range(30):
        c = build(hass)
        await c.async_refresh()
        assert c.consecutive_failures == 1
        assert c.update_interval >= MIN_UPDATE_INTERVAL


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


async def test_retry_after_is_honoured_when_it_exceeds_the_ladder(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Spec §7.2's 429/503 row: "retain + backoff, honouring `Retry-After`".

    api.py has always parsed the header into
    `NeighborhueRateLimited.retry_after`; until this fix nothing ever read it,
    so a server explicitly asking for a five-minute pause was retried on the
    first ladder rung (30 s, jittered to 15-45 s) — the precise behaviour the
    header exists to prevent, aimed at a service that has just told us it is
    shedding load.

    300 s is chosen because it is far outside the jitter band of the first
    rung (max 45 s), so no draw of `random.uniform(0.5, 1.5)` can produce it
    by chance.
    """
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=429, text="", headers={"Retry-After": "300"})
    await coordinator.async_refresh()

    assert coordinator.serving_retained is True  # sanity: still retaining
    assert coordinator.update_interval == timedelta(seconds=300)


async def test_retry_after_never_shortens_the_ladder(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """`Retry-After` is a floor, never a replacement.

    RFC 9110 §10.2.3 defines it as the MINIMUM the client is asked to wait, so
    waiting longer is conformant and waiting less is not. Taking it as a
    replacement would let a server (buggy, or simply misconfigured) answering
    `Retry-After: 1` to every request pin this integration at
    MIN_UPDATE_INTERVAL indefinitely against a public unauthenticated API that
    is actively rate-limiting it — turning a fix for over-polling into a cause
    of it.

    Six consecutive failures walk the ladder to its 1800 s rung, which is
    three orders of magnitude above the header's value.
    """
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=429, text="", headers={"Retry-After": "1"})
    for _ in range(6):
        await coordinator.async_refresh()

    assert coordinator.update_interval >= timedelta(seconds=900)


async def test_retry_after_does_not_override_the_two_hour_give_up(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """The §7.2 give-up rule outranks a short `Retry-After`.

    After two hours of continuous failure the ladder yields to the safety
    interval. A rate-limited server still emitting `Retry-After: 30` at that
    point must not drag the integration back to a 30 s poll for the rest of
    the outage; honouring the header as a floor keeps both rules true at once.
    """
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=503, text="", headers={"Retry-After": "30"})
    await coordinator.async_refresh()

    freezer.tick(BACKOFF_GIVE_UP_AFTER + timedelta(minutes=1))
    await coordinator.async_refresh()

    assert coordinator.update_interval == SAFETY


async def test_retry_after_massive_value_does_not_crash_the_retain_path(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """`Retry-After: 1e15` must not reach an unclamped `timedelta(seconds=...)`.

    1e15 parses as finite and positive, so `_parse_retry_after` lets it
    through -- it is not `inf` or `nan`. But `timedelta` cannot represent it
    either: ~8.64e13 s is its underlying C-int limit, so constructing
    `timedelta(seconds=1e15)` itself raises OverflowError, from inside
    `_handle_failure`, on the retain path. HA's DataUpdateCoordinator
    swallows that with a bare `except Exception`, so it never reaches this
    test as a raised exception; instead it corrupts the coordinator's state
    silently: `last_update_success` goes False, and `serving_retained` is
    left at whatever it was before the crash cut `_handle_failure` off one
    line before it would have set `serving_retained = True`. The colour is
    still sitting in `self._retained`, held in memory, but no longer
    reachable through `serving_retained` -- retained but not served, for as
    long as the server keeps sending the header.
    """
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=429, text="", headers={"Retry-After": "1e15"})
    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.serving_retained is True
    assert coordinator.update_interval == SAFETY


async def test_retry_after_millisecond_mixup_is_clamped_to_the_safety_interval(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A finite but oversized `Retry-After` must not outrun the safety interval.

    `Retry-After: 300000` is representable -- no OverflowError -- and a
    plausible real-world value: a backend emitting milliseconds where the
    spec calls for seconds (300000 ms == 300 s). Honoured unclamped it parks
    `update_interval` at 3.5 days, far past the 6 h safety interval that
    spec §7.2 establishes as the terminal cadence for continuous failure. An
    untrusted header must never be able to push the poll interval further
    out than that ceiling.
    """
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=429, text="", headers={"Retry-After": "300000"})
    await coordinator.async_refresh()

    assert coordinator.serving_retained is True
    assert coordinator.update_interval == SAFETY


async def test_unusable_retry_after_falls_through_to_the_ladder(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """`Retry-After: inf` must not reach `timedelta(seconds=...)`.

    `float("inf")` parses, and `timedelta(seconds=inf)` raises OverflowError —
    from inside `_handle_failure`, i.e. on the retain path, converting a
    routine 429 into an unhandled exception that blanks every entity. api.py's
    `_parse_retry_after` rejects it so the normal jittered ladder applies
    instead.
    """
    aioclient_mock.get(URL, json=make_payload(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=429, text="", headers={"Retry-After": "inf"})
    await coordinator.async_refresh()

    assert coordinator.serving_retained is True
    assert MIN_UPDATE_INTERVAL <= coordinator.update_interval <= timedelta(seconds=45)
