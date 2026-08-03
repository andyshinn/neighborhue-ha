# Neighborhue — Home Assistant Custom Integration (HACS)

**Status:** approved design, ready for implementation planning
**Date:** 2026-08-01
**Repo:** `andyshinn/neighborhue-ha` · **License:** MIT · **Codeowner:** `@andyshinn`
**Domain:** `neighborhue` · **Initial version:** `0.1.0`

All Home Assistant API claims in this document were verified against Home Assistant core
`2026.9.0.dev0`, HACS `@main`, and the current developer documentation on 2026-08-01. Where a
claim could not be verified live it is marked **UNVERIFIED**.

---

## 1. What we are building

Neighborhue gives a neighbourhood one shared colour that rotates once a day at a locally chosen
hour. The colour for a given day is a deterministic function of `(neighborhood_id, day_index)`,
computed on read and never stored. Polling the same neighbourhood repeatedly within one colour-day
returns an identical colour.

That determinism is the property the whole design rests on. It is what lets us decouple *how often
we poll* from *when the entity changes state*, and what makes a stale-but-same-day cached value
still exactly correct.

### 1.1 Primary use case

At sunset, set a porch light to today's neighbourhood colour. The automation triggers on `sun`, not
on the colour change (rotation happens in the morning). It reads the colour from an entity and hands
it to `light.turn_on` with zero parsing.

Two requirements follow, in priority order:

1. **The colour entity holds today's colour and is readable at any moment.** Practically never
   `unavailable`; see §7.4 for the one window that cannot be closed.
2. **The colour entity changes state once per rotation, at the rotation instant**, so recorder
   history lines up with the neighbourhood's actual rotation hour.

### 1.2 Non-goals for v0.1.0

Management/CRUD of neighbourhoods, palette browsing, YAML configuration, a template/preview `light`
entity, Jinja template-filter registration (unsupported by HA core), and any write to the upstream
API. The integration is strictly read-only.

---

## 2. Upstream API contract

Base URL `https://api.neighborhue.app`, configurable. One endpoint is used:

```
GET {base_url}/v1/neighborhoods/{uuid}
```

Public, unauthenticated, read-only. `200 OK`:

```json
{
  "id": "51fbbdef-62a7-4d19-b1b2-c91e1d721d20",
  "name": "Sunset Hill",
  "timezone": "America/Chicago",
  "rotation_hour": 7,
  "color": { "hex": "#E4572E", "rgb": [228, 87, 46], "hsl": [14, 78, 54], "name": "Sunset Orange" },
  "rotated_at": "2026-07-15T12:00:00.000Z",
  "next_rotation_at": "2026-07-16T12:00:00.000Z",
  "seconds_until_rotation": 51230,
  "palette": "rainbow",
  "day_index": 9692
}
```

`name`, `palette` and `color.name` may be `null`. `404` returns
`{"error": "neighborhood_not_found", "message": "..."}`.

**Verified live 2026-08-01:** `GET /v1/palettes` returns 200 with slugs `rainbow` (default),
`rainbow-warm-white`, `warm`, `cool`, `vivid`, `primary`, `mixed`. An unknown id returns 404 with the
documented body. CORS is open on public GETs.

**Verified live 2026-08-01** against demo neighbourhood `6e2cd395-4d85-4ee5-9eca-f4739b4b68c1`:

- The 200 body matches the documented shape exactly.
- `ETag: W/"1956f5adefd99ae4"` — a **weak**, body-derived validator (see §2.1; the original
  `"<id>-<day_index>"` form was replaced by an upstream deploy on 2026-08-01).
- `Cache-Control: public, max-age=60, stale-while-revalidate=60`.
- `If-None-Match` with the current validator returns **304 with an empty body**, carrying both the
  same `ETag` and a recomputed `Cache-Control`. A non-matching validator returns 200.
- `?format=hex` → `#FFD700`, `?format=rgb` → `255,215,0`.
- `seconds_until_rotation` and `next_rotation_at` agree; `rotation_hour: 7` in `America/Chicago`
  resolves to `12:00:00Z`, i.e. the rotation lands exactly on the minute.

Two observations from that probe carry design weight:

1. **The UUID path segment is case-sensitive.** The same id in uppercase returns **404**. This makes
   the lowercase normalisation in §8 load-bearing rather than tidy — a user pasting an uppercase UUID
   would otherwise be told their neighbourhood does not exist.
2. **`name` is `null` on the demo neighbourhood.** The fallback naming path is a normal experience,
   not an edge case, so it must be correct rather than merely defensive (§6).

The implementation must still treat `ETag` and `Cache-Control` as optional and tolerate their
absence — they are correct today but are not part of the guaranteed contract.

### 2.1 ETag correctness — RESOLVED upstream 2026-08-01

The original ETag was `"<neighborhood_id>-<day_index>"`, which did not cover `palette`. An admin
changing the palette mid-day changed the rendered colour without changing `day_index`, so every
conditional request returned `304` and a conditional client served a colour it knew might be wrong
until the next rotation. Conditional requests were kept on the condition that this be fixed upstream.

**It has been.** Verified live:

- The validator is now `W/"<16 hex>"` — a weak, body-derived hash.
- The JSON, `?format=hex` and `?format=rgb` representations return **three different ETags** for the
  same neighbourhood on the same colour-day. An `(id, day_index)`-derived validator cannot do that;
  this is direct proof the hash covers the response body.
- An `If-None-Match` carrying the old `"<id>-<day_index>"` form now returns `200`, confirming the
  validator genuinely changed rather than being shadowed.
- A `304` echoes the same `ETag` and a recomputed `Cache-Control`.

A palette change altering the ETag within a colour-day therefore follows **by construction** —
`palette` is in the body, and the validator is a hash of the body. It needs no separate test, which
is fortunate because confirming it directly would require admin credentials.

Weak validators are correct here: `If-None-Match` uses the weak comparison function, so `W/` is fully
valid for this purpose. §5 already requires the client to hold the validator as an opaque string with
any `W/` prefix preserved verbatim, so no change is needed.

The same deploy changed `Cache-Control` from `public, max-age=<seconds_until_rotation>` to
`public, max-age=60, stale-while-revalidate=60`. This closes the second half of the hole — a shared
cache can no longer serve a pre-change body for most of a day — and bounds origin load per PoP
independently of client count. The integration never used `Cache-Control` for scheduling (it
schedules from `seconds_until_rotation` in the body, §7.1), so nothing in the design depends on the
old value. One consequence does propagate: see §7.1.

---

## 3. Design principles

### 3.1 Decouple polling frequency from state changes

The coordinator polls several times a day. The colour sensor must change state only when the colour
actually changes. Because the colour is deterministic per day, repeated polls return identical data,
and HA emits no state event when state *and* attributes compare equal
(`StateMachine.async_set_internal`: `same_state and same_attr` mutates the existing object and fires
`EVENT_STATE_REPORTED` rather than `EVENT_STATE_CHANGED`).

This only holds if nothing volatile reaches the entity. **No attribute on the colour sensor may
change between two polls within the same colour-day.** A bare `platform: state` trigger fires on
attribute changes too, so a single volatile attribute would break both history and any state
trigger. All volatile data lives on the diagnostic entities (§6.4).

Attribute equality is compared by **key set and value**, so optional keys must always be present with
value `None` rather than omitted on some code paths (§6.2).

### 3.2 Retain last-known-good on failure

On any failure to obtain a valid payload, if a payload is already held, `_async_update_data` returns
the retained value instead of raising. Verified: this keeps `last_update_success` True, so
`CoordinatorEntity.available` stays True and listeners are still notified
(`always_update` defaults to True).

This is safe *because the colour is deterministic*: any value fetched earlier the same colour-day is
still exactly today's correct colour. Across a rotation boundary during an outage it is stale, but
every other integration instance is stalled on the same value, so the neighbourhood stays in sync
with itself.

Retention is not silence. §7.3 specifies logging, and §6.4 specifies the entities that make the
condition visible.

### 3.3 `rgb` is first-class

`rgb` is a native `list[int]` of exactly 3 elements on every code path, including the
Store-restored path, so `rgb_color: "{{ state_attr(...,'rgb') }}"` needs no parsing. Prefer `rgb`
over `hs_color` in docs — HA's `hs_color` drops lightness and is not a clean drop-in for the API's
HSL triple.

---

## 4. Repository layout

```
neighborhue-ha/
├── custom_components/
│   ├── __init__.py                    # REQUIRED — without it the package cannot be imported in tests
│   └── neighborhue/
│       ├── __init__.py                # setup/unload/remove, runtime_data, PLATFORMS
│       ├── api.py                     # NeighborhueClient, Neighborhood model, exceptions
│       ├── coordinator.py             # scheduling, failure policy, persistence, events
│       ├── entity.py                  # NeighborhueEntity base (DeviceInfo, has_entity_name)
│       ├── sensor.py                  # colour, next_rotation, last_updated
│       ├── binary_sensor.py           # stale
│       ├── config_flow.py             # user, reconfigure, OptionsFlowWithReload
│       ├── device_trigger.py          # color_changed
│       ├── diagnostics.py
│       ├── const.py
│       ├── manifest.json
│       ├── icons.json
│       ├── translations/en.json       # authoritative — read at runtime
│       └── brand/icon.png             # NOTE: singular `brand/`, inside the integration directory
├── tests/
│   ├── __init__.py
│   ├── conftest.py
│   ├── test_api.py  test_init.py  test_coordinator.py  test_config_flow.py
│   ├── test_sensor.py  test_binary_sensor.py  test_device_trigger.py
│   ├── test_diagnostics.py  test_translations.py
│   └── snapshots/
├── .github/workflows/{validate,test,release}.yml
├── .github/dependabot.yml
├── hacs.json  pyproject.toml  requirements_test.txt
├── README.md  CHANGELOG.md  LICENSE  .gitignore
```

`strings.json` is **not** shipped. HA's own documentation states plainly: *"Do not use `strings.json`
for custom components… Custom integrations do not run through the internal translation build
script."* Only `translations/<lang>.json` is read at runtime. hassfest validates each file it finds
independently and performs no cross-file comparison, so a second copy would add drift risk and no
value.

---

## 5. `api.py` — HTTP contract

A pure module with no Home Assistant coupling beyond the injected session, unit-testable in
isolation.

```python
class NeighborhueClient:
    def __init__(self, session: ClientSession, base_url: str, user_agent: str) -> None: ...
    async def async_get_neighborhood(
        self, neighborhood_id: str, etag: str | None = None
    ) -> FetchResult: ...
```

`FetchResult` is one of: `Fetched(neighborhood, etag)` · `NotModified(etag)`.

**Requirements:**

- Session is always `homeassistant.helpers.aiohttp_client.async_get_clientsession(hass)`. A
  self-constructed `ClientSession` would leak across reloads and silently bypass `aioclient_mock`,
  making tests hit pytest-socket instead of asserting behaviour.
- `aiohttp.ClientTimeout(total=10, connect=5)` for both the coordinator and the config flow. Without
  an explicit timeout a hung connection blocks `async_config_entry_first_refresh` for the client
  default, stretching startup and delaying entity creation.
- `User-Agent: neighborhue-ha/<manifest version> (HomeAssistant/<ha version>)`.
- Redirects followed, but a final URL whose host differs from the configured base URL host is a
  failure — a `base_url` typo or host move can otherwise yield a 301 to an HTML page that parses as
  a malformed 200.
- Response body capped at 64 KiB before parsing.
- `If-None-Match` is sent **only** when the caller supplies an ETag. A `200` without an `ETag` header
  clears any stored validator.
- The parsed `payload["id"].lower()` must equal the requested UUID, else the response is malformed.
- **Strict shape validation** before any payload is accepted: `color.hex` matches `^#[0-9A-Fa-f]{6}$`;
  `color.rgb` and `color.hsl` are lists of exactly 3 ints in range; `day_index` is an int;
  `rotated_at` / `next_rotation_at` parse to aware datetimes; `seconds_until_rotation` is an int.
  A partially valid payload never overwrites a good retained one and is never written to the Store.

**Normalisation, applied once at parse time and therefore identical on every path including Store
restore:** `hex` uppercased with a leading `#`; `rgb`/`hsl` coerced to `list[int]`; `name`,
`palette`, `color.name` preserved as `str | None`.

**Exceptions:** `NeighborhueConnectionError` (transport, timeout, 5xx, redirect-host mismatch),
`NeighborhueInvalidResponse` (any shape/parse/id-mismatch failure, and an oversized body — it is
a body we cannot trust, not a transport fault; §7.2's table groups it with malformed for the same
reason, and the two said different things until this was corrected),
`NeighborhoodNotFound` (**only** when the response is 404 *and* the JSON body carries
`error == "neighborhood_not_found"`), `NeighborhueRateLimited` (429/503, carrying `Retry-After`).

A bare 404, or a 404 with an HTML body, is `NeighborhueConnectionError` — it indicates a proxy, a
captive portal, or a CDN route flap, not a deleted neighbourhood.

---

## 6. Entities

One device per config entry. `identifiers={(DOMAIN, neighborhood_id)}`, `has_entity_name = True`.

```python
DeviceInfo(
    identifiers={(DOMAIN, neighborhood_id)},
    name=resolved_name,          # override → API name → f"Neighborhue {uuid[:8]}"
    default_name=fallback_name,  # device.name is never None
    manufacturer="Neighborhue",
    model="Neighborhood",
    entry_type=DeviceEntryType.SERVICE,
    serial_number=neighborhood_id,
)
```

`resolved_name` must reach `DeviceInfo.name`, not only the config entry title. It is the *device*
name that drives `has_entity_name` friendly names and entity_id generation. A `None` device name is
skipped entirely during entity_id composition, collapsing the id to `sensor.color` and, for a second
entry, `sensor.color_2`.

An upstream `name` of `null` is **normal, not exceptional** — the verified demo neighbourhood has one
(§2). Such a neighbourhood yields `sensor.neighborhue_6e2cd395_color`: unique and correct, but not
pleasant. The README should therefore present the config-flow `name` override as the ordinary way to
get a readable id, not as an advanced option, and note that naming the neighbourhood in the web app
achieves the same thing for every device pointed at it.

All four entities use `_attr_translation_key`; `_attr_name` is forbidden anywhere in the codebase.
`unique_id` is `f"{neighborhood_id}_{key}"` for `key in {color, next_rotation, last_updated, stale}`
— stable across renames, reinstalls and `base_url` changes.

### 6.1 Entity table

| Entity | key | Category | State |
|---|---|---|---|
| Colour | `color` | — | `#E4572E` (uppercase hex) |
| Next rotation | `next_rotation` | — | aware datetime, `device_class: timestamp` |
| Last updated | `last_updated` | diagnostic | aware datetime, `device_class: timestamp` |
| Stale | `stale` | diagnostic | `binary_sensor`, `device_class: problem` |

`binary_sensor.stale` **must** set `_attr_translation_key = "stale"`. `BinarySensorEntity` sets
`_default_to_device_class_name()` → True, so an unnamed `PROBLEM` binary sensor is auto-named
"Problem", producing `binary_sensor.<device>_problem`.

Icons come from `icons.json` keyed by `entity.<platform>.<translation_key>.default`, with a `state`
block giving `stale` distinct on/off icons. `_attr_icon` is forbidden so hassfest's icons plugin can
validate them.

### 6.2 Field mapping — authoritative

Every API field has exactly one destination. Nothing else may appear on the colour sensor.

| API field | Destination |
|---|---|
| `color.hex` | colour sensor **state** + `hex` attribute |
| `color.rgb` | `rgb` attribute — `list[int]`, length 3 |
| `color.hsl` | `hsl` attribute — `list[int]`, length 3 |
| `color.name` | `color_name` attribute |
| `palette` | `palette` attribute |
| `day_index` | `day_index` attribute |
| `rotated_at` | `rotated_at` attribute |
| `next_rotation_at` | `next_rotation_at` attribute + next-rotation sensor state |
| `name` | device name (via `resolved_name`) — **never** a colour-sensor attribute |
| `id` | device identifier, event payload, diagnostics (redacted) |
| `timezone`, `rotation_hour` | diagnostics + event payload only |
| `seconds_until_rotation` | scheduling input + diagnostics only — **never** an attribute (volatile) |

The colour attribute key set is exactly
`{rgb, hsl, hex, color_name, palette, day_index, rotated_at, next_rotation_at}`. Every key is
**always present**, with value `None` when upstream is null. All eight are colour-day-stable, so none
violates §3.1.

The colour name is `color_name` in both the attributes and the event payload, so it can never be
confused with the neighbourhood `name`.

### 6.3 Availability and the state matrix

`sensor.color` and `sensor.next_rotation` use
`return super().available and self.coordinator.data is not None`. Never hard-code `available = True`:
`Entity.__async_calculate_state` merges `extra_state_attributes` only `if available`, so on the
definitive-failure path the state becomes `unavailable` *and* every attribute is dropped.

The two **diagnostic** entities override `available` to be independent of `last_update_success`,
returning True whenever any payload — retained or restored — exists. A `problem` binary sensor that
goes `unavailable` exactly when there is a problem is worse than no sensor at all, and any alerting
automation wired to `to: 'on'` would never fire.

| | Fresh 200/304 | Store-restored, no fetch yet | Retained during outage | Confirmed 404 |
|---|---|---|---|---|
| `sensor.color` | colour, available | colour, available | colour, available | **unavailable** |
| `sensor.next_rotation` | timestamp, available | timestamp, available | timestamp, available | **unavailable** |
| `sensor.last_updated` | fetch time | persisted fetch time | last real fetch time | last real fetch time, **available** |
| `binary_sensor.stale` | `off` | per grace rule | per grace rule | per grace rule, **available** |

`last_updated` reflects only a real HTTP 200 or 304 (`http_ok`), never the retained-return path. It
is persisted, so it survives restart, and is `unknown` only when no fetch has ever succeeded.

### 6.4 Staleness

`binary_sensor.stale` is on when `utcnow() > held.next_rotation_at + timedelta(minutes=30)`.

The 30-minute grace is load-bearing. Without it the sensor turns on at the rotation instant and off
seconds later **every single day**, rendering as "Problem detected", producing a daily false alarm in
any blanket problem-alerting automation and two recorder rows a day.

`should_poll` is False, so the entity re-evaluates only when written. During healthy operation the
coordinator's next refresh *is* at rotation, and during an outage the backoff cadence is short, so
coordinator notifications are sufficient in both cases — with one exception: on the confirmed-404
path `UpdateFailed` is raised repeatedly and `_async_refresh` returns early without notifying
listeners after the first failure. The entity therefore also arms its own
`async_track_point_in_utc_time` at `next_rotation_at + grace`, re-armed in
`_handle_coordinator_update` and registered via `self.async_on_remove`.

---

## 7. `coordinator.py`

`NeighborhueCoordinator(DataUpdateCoordinator[Neighborhood])`, constructed with `config_entry=entry`.

Passing `config_entry` is not merely stylistic: it auto-registers `async_shutdown` on entry unload,
honours the user's `pref_disable_polling` system option, and names the background refresh task.

### 7.1 Scheduling — one timer

**The coordinator schedules no timers of its own.** The only other timer anywhere in the integration
is the stale entity's display timer (§6.4), which exists to flip a boolean and never fetches.
`_schedule_refresh()` reads `update_interval` at
call time, from `_async_refresh`'s `finally` block, so reassigning it at the end of
`_async_update_data` is picked up by the very next reschedule:

```python
self.update_interval = max(
    MIN_INTERVAL,                                     # 30 s
    min(self.safety_interval, seconds_until_rotation + self.offset),
)
```

This converges on the rotation instant by itself. With a 6 h safety interval and rotation 20 h away:
6 h → 6 h → 6 h → 2 h → fires at rotation. Intermediate polls are the safety net; the final hop lands
on the rotation.

Three reasons this beats a separate `async_track_point_in_utc_time` one-shot:

1. An independent timer bypasses `if self.config_entry.pref_disable_polling: return` and bypasses the
   subscriber gate, so a paused entry with every entity disabled would keep hitting the API.
2. phcc's autouse `verify_cleanup` fails any test with a lingering timer. Its
   `expected_lingering_timers` escape applies only to paths under `tests/components/`, and
   `_TrackPointUTCTime.async_attach` schedules with no args so the `cancel_on_shutdown` bypass never
   applies. Every test reaching a successful fetch would fail at teardown.
3. It is one mechanism to reason about instead of three interacting ones.

**Schedule off `seconds_until_rotation`, not `next_rotation_at`.** `next_rotation_at` is an instant on
the *server's* clock and `async_track_point_in_utc_time` resolves it against the *local* clock, so
the scheduling error is the full host-to-server skew — minutes to hours on a Pi with no RTC or a
restored VM snapshot. `seconds_until_rotation` is relative; its only error term is one-way network
latency. `next_rotation_at` is retained for display and for the staleness rule.

`skew = next_rotation_at - (fetched_at + seconds_until_rotation)` is computed on every successful
fetch and surfaced in diagnostics. It is the single most useful number for triaging "my colour
changed at the wrong time".

**Offset**, replacing random jitter: `offset = 5 + (int(uuid.hex, 16) % 21)` seconds, i.e. 5–25 s,
deterministic per neighbourhood. Every day's state change lands at the same sub-minute offset, so
history lines up, while the herd is still spread across the id space. It is recomputed, never
redrawn, and is never applied to the safety-net hops.

**Pre-rotation guard.** If a refresh returns a `day_index` equal to the held value on what should have
been the rotation hop, the payload is *not* assigned to `self.data` — the retained object is returned
unchanged and only the interval is rearmed. This prevents an attribute-only state change (which a
bare `platform: state` trigger fires on) caused by ordinary clock skew or a stale shared-cache entry.
Rearm in that case uses a bounded ladder — 30 s, 60 s, 120 s, 300 s, capped at 15 min, max 10
attempts — then falls through to the safety interval, with `Cache-Control: no-cache` on those retries
so a stale intermediary is forced to revalidate. Never derive a schedule from a
`next_rotation_at` already in the past.

**This path is routine, not exceptional.** Upstream now serves
`max-age=60, stale-while-revalidate=60` (§2.1), so a shared cache may legitimately return a body up
to **120 s old** — and the deterministic 5–25 s offset places the rotation fetch squarely inside that
window. A first rotation fetch returning yesterday's `day_index` is therefore an expected outcome,
not a clock-skew anomaly, and the ladder above is what makes the design correct rather than merely
defensive. Its early steps are sized for exactly this: 30 s → 60 s → 120 s clears the SWR window, so
the state change lands at the 5–25 s offset whenever the edge is warm, and within ~220 s of the
true rotation in the worst case. That figure is the ladder simulated against a full 120 s edge lag:
the polls land at +10, +40, +100 and +220 s, and it is the +220 s one that first sees the new
colour-day. (An earlier draft said “~30–120 s”, which is the width of the SWR window rather than
the sum of the ladder steps needed to outlast it.)

The alternative — sending `Cache-Control: no-cache` on the *first* rotation fetch to guarantee a
5–25 s landing — is deliberately rejected: it makes every client in a neighbourhood bypass the edge
within the same 20 s window once a day, which is precisely the herd the cache exists to absorb. The
retry ladder achieves near-identical history alignment without that cost. `no-cache` is used only on
the retries, where the population is already small.

**Terminology, used consistently throughout the implementation:** `http_ok` = a 200 or 304 was
actually served. `refresh_ok` = `_async_update_data` returned without raising. Retain-on-failure makes
these differ. `last_updated`, the Store write, and the rotation rearm are driven by `http_ok` only.

### 7.2 Failure policy

Retain on **anything** that is not a confirmed deletion. The whole fetch-and-parse is wrapped, and
only one case re-raises:

| Condition | Behaviour |
|---|---|
| Transport error, timeout, 5xx, redirect-host mismatch | retain + backoff |
| Malformed/partial 200, HTML body, `id` mismatch, oversized body | retain + backoff |
| 429 / 503 | retain + backoff, honouring `Retry-After` |
| 4xx other than 404 (400, 403, 410, 451) | retain + backoff |
| Bare 404, or 404 without `error == "neighborhood_not_found"` | retain + backoff |
| 304 with a retained payload | `http_ok`; refresh `last_updated` only |
| **304 with no retained payload** | treated as a failed fetch — never success |
| Confirmed `neighborhood_not_found`, ≥3 consecutive, spanning ≥1 h | `UpdateFailed` (see repairs note below) |
| Any failure with no retained payload at all | `UpdateFailed` |

`UpdateFailed` behaves differently depending on when it is raised. After setup it marks the
coordinator failed and entities go unavailable while the entry stays loaded. **During the first
refresh it is converted to `ConfigEntryNotReady`**, putting the entry in `SETUP_RETRY` with core's own
`min(2**tries * 5, 600)` s ladder — the entry is *not* loaded and no platform entities are created at
all. The coordinator's backoff state does not survive that path; core owns the retry cadence there.

The 404 threshold matters: a 45-second upstream route flap would otherwise blank every entity, and —
because the coordinator only rearms its normal interval on the failure path — recovery could take up
to a full safety interval.

**Backoff** is expressed as `update_interval`, not a separate timer: 30 s → 1 m → 2 m → 5 m → 15 m →
30 m cap, each multiplied by `random.uniform(0.5, 1.5)` full jitter, including the first step. Jitter
here is not optional: every neighbourhood in a timezone rotates at the same wall-clock second, so
without it every failing instance would retry in synchronised waves precisely while the service is
recovering. After 2 h of continuous failure the ladder yields to the safety interval. On recovery the
interval reverts to the §7.1 formula.

### 7.3 Observability

Retention must not look like health. Reproduce the coordinator's own once-per-transition logging on
top of the retained-success path:

- First failure of a run: **WARNING**, with the exception.
- Subsequent consecutive failures: DEBUG.
- Recovery: INFO.
- Held colour more than 48 h stale: surfaced by `binary_sensor.<name>_stale`, which is a PROBLEM
  device class and stays available precisely when the primary entities do not.

> **Repairs are out of scope for 0.1.0.** Earlier drafts of this section and of the §7.2 table
> promised repair issues via `homeassistant.helpers.issue_registry` for the confirmed-deletion and
> stale-colour cases. They were descoped during implementation and never built — there is no
> `issue_registry` import anywhere in `custom_components/`, and no `issues` block in
> `translations/en.json`. Both conditions are already observable without them: a confirmed deletion
> makes the primary entities unavailable and is logged at ERROR, and a stale held colour is exactly
> what the stale binary sensor reports. Recorded here so the contract matches the code rather than
> describing an integration that was never shipped.

Coordinator failure state, all exposed in diagnostics: `consecutive_failures`, `first_failure_at`,
`last_error` (repr + status), `serving_retained`, `retained_source` (`store` | `network`),
`last_successful_fetch`, `last_etag`, `clock_skew`, `effective_update_interval`.

### 7.4 Persistence

`Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")` — **per entry**. A single shared key
would let two neighbourhoods overwrite each other's payload; on a cold start during an outage both
coordinators would restore the same payload and `sensor.riverside_color` would report Sunset Hill's
colour, available, with no error and nothing above debug.

Document shape, `STORAGE_VERSION = 1`:

```json
{
  "neighborhood_id": "<uuid>",
  "fetched_at": "<iso8601>",
  "last_event_hex": "#E4572E",
  "last_event_day_index": 9692,
  "payload": { "<verbatim normalised API fields>": "..." }
}
```

- Loaded in `_async_setup()`, which runs exactly once per setup, strictly before the first
  `_async_update_data`.
- **`_async_setup` must never raise.** Any exception escaping it — including `UpdateFailed` and every
  `aiohttp` error — is swallowed by `__wrap_async_setup`, which skips the fetch entirely and converts
  the entry straight to `ConfigEntryNotReady`/`SETUP_RETRY`: the exact failure the persistence exists
  to avoid. Any missing key, type mismatch, or `neighborhood_id` mismatch is discarded silently,
  continuing with an empty retained slot.
- **Age gate:** discard if `utcnow() - rotated_at` exceeds 7 days. Without it, a user returning from
  a three-week trip during an outage gets a three-week-old colour served as a fully available,
  confident value.
- Written with `async_delay_save`, and only when the payload actually differs (compare `day_index`,
  `hex`, `palette`) — so 304s and retained no-ops cost nothing.
- `async_remove_entry` cancels or flushes any pending delayed save **before** calling
  `store.async_remove()`. Otherwise a pending write recreates the file after deletion, and re-adding
  the same neighbourhood later restores a pre-deletion payload as authoritative.

**The startup window that cannot be closed.** Entities do not exist until `async_setup_entry`
completes. Before that, `entity_registry._write_unavailable_states` writes `unavailable` with
`restored: True` for every registry entry on `EVENT_HOMEASSISTANT_START`. If HA is mid-restart when
the sunset automation fires, `state_attr(...,'rgb')` returns `None`. No amount of persistence closes
this — the gap is before entity creation, not before data availability. The 10-second client timeout
bounds it; the README's `default(...)` fallback (§10) makes it a no-op instead of a traceback. The
acceptance criterion is therefore "one state change per rotation, plus one per HA restart or entry
reload", not "exactly one per day".

### 7.5 Change event

Fired from `_async_refresh_finished`, where `self.data` is committed — not from inside
`_async_update_data`. Note `async_set_updated_data` does **not** call `_async_refresh_finished`, so
every path that should emit must go through `async_refresh()` / `async_request_refresh()`.

**Keyed on `hex`, not `day_index`.** A mid-day palette change alters the colour while `day_index`
stays the same; keying on `day_index` would produce no event in exactly the case a user most wants to
be told about, and would leave the bus event and the entity state disagreeing about what "changed"
means.

The comparison is against the **persisted** `last_event_hex`, not an in-memory previous value — that
is what makes the rule restart-safe. Fire when `new.hex != last_event_hex`, suppressed only when no
persisted record exists at all (genuine first install). Both `last_event_hex` and
`last_event_day_index` are persisted **before** the event is dispatched, so a crash between the two
cannot double-fire.

This resolves a direct contradiction in the original brief. "No event after restart" combined with
Store persistence is unimplementable as written: either the restored value counts as `previous` (and
an event fires at restart, contradicting the rule) or it does not (and a rotation that happened while
HA was down is silently never announced). Persisting the fired-for day index gives the correct
behaviour in both cases — a rotation missed during downtime is announced exactly once, and a reload
without a rotation is silent.

Event type **`neighborhue_event`**, following HA's documented convention of one event type per
integration with the variant in a `type` key:

```json
{
  "type": "color_changed",
  "device_id": "<HA device registry id>",
  "id": "<neighborhood uuid>",
  "name": "Sunset Hill",
  "hex": "#E4572E", "rgb": [228, 87, 46], "hsl": [14, 78, 54],
  "color_name": "Sunset Orange", "palette": "rainbow",
  "day_index": 9692, "rotated_at": "...", "timezone": "...", "rotation_hour": 7
}
```

`device_id` is the HA device registry id, required so the device trigger can use the canonical
`{device_id, type}` filter. Look it up with
`dr.async_get(hass).async_get_device_by_identifier((DOMAIN, neighborhood_id), entry.entry_id)` and
handle `None` — the device does not exist until the first entity is added, i.e. during
`async_config_entry_first_refresh`.

---

## 8. Config flow

`ConfigFlow(domain=DOMAIN)`, `VERSION = 1`.

**Fields:** `neighborhood_id` (required), `name` (optional override), `base_url` (optional, gated
behind `if self.show_advanced_options:`, normalised by stripping trailing slashes and requiring
https).

**Id normalisation** — a full contract, not a sentence. Extract with a single regex for the canonical
8-4-4-4-12 hex form anywhere in the input, so a bare UUID, an app URL, an API URL, a share link with
query and fragment, and pasted whitespace all work. Accept any UUID version (upstream may change
generators). Lowercase once at extraction. Store **only** the lowercased canonical UUID in
`entry.data["neighborhood_id"]`, and use that same value for `unique_id`, the request URL, the Store
cross-check and the device identifier. Reject with `invalid_id` when zero or more than one distinct
UUID is found.

Lowercasing is **required for the request to succeed**, not just for stable dedupe: the upstream path
segment is case-sensitive and an uppercase UUID returns 404 (verified §2). Without normalisation a
user who pastes an uppercase id is told their neighbourhood does not exist. `test_config_flow.py`
covers this with an uppercase-input case asserting the entry is created and the stored id is
lowercase.

**Validation on submit** uses `async_get_clientsession` with the same 10 s timeout.

**Error keys:** `invalid_id`, `cannot_connect`, `neighborhood_not_found`, `unknown`.
**Abort keys:** `already_configured`, `reconfigure_successful`, `unique_id_mismatch`.

`already_configured` is not optional. `_abort_if_unique_id_configured()` raises
`AbortFlow("already_configured")`, and its docstring requires a matching translation entry; nothing
back-fills it for a custom integration, so the user would otherwise see the raw key.

**Title:** `name` override → API `name` → `Neighborhue <first 8 of uuid>`.

**Reconfigure:** `async_step_reconfigure` using `self._get_reconfigure_entry()`,
`self._abort_if_unique_id_mismatch()` and `self.async_update_reload_and_abort(...)`. This is a
gold-tier quality-scale rule whose only exemption is integrations with no settings in their config
flow — this one stores `name` and `base_url`, so it is not exempt.

**Options:** `OptionsFlowWithReload` carrying the safety-net interval (default 360 min, floor 15 min).

`OptionsFlow.config_entry` assignment is **removed**, not deprecated — it is a read-only property and
assignment raises `AttributeError`. `OptionsFlowWithReload` also cannot be combined with
`entry.add_update_listener`; core raises `ValueError` at runtime if both are used. Mutating
`coordinator.update_interval` from an options listener is not an alternative: the setter does not
call `_schedule_refresh()`, so an already-armed timer keeps the old interval until it next fires —
up to 6 hours.

### 8.1 Multiple entries

Every mutable object — coordinator, `Store`, ETag, backoff state, device — is per-entry. There is no
module-level state and no `hass.data[DOMAIN]`; the coordinator lives in `entry.runtime_data`. Entries
are fully independent for setup, failure, reload and unload. `unique_id` is the UUID alone, so the
same neighbourhood cannot be added twice under different `base_url` values — documented, not
accidental. The per-entry rotation offset is derived from the UUID, so two entries never fire
simultaneously.

### 8.2 Unload, reload, removal

`PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]`, forwarded with `async_forward_entry_setups`.

`async_unload_entry` returns `await hass.config_entries.async_unload_platforms(entry, PLATFORMS)`.
Teardown order: cancel the stale entity's timer (via `async_on_remove`) → flush or cancel the pending
Store save → unload platforms. The coordinator's `async_shutdown` is auto-registered because
`config_entry` is passed. An in-flight fetch is discarded when the entry is no longer `LOADED`, so it
cannot write to the Store after teardown.

Because `OptionsFlowWithReload` makes reload a routine user action, note that entities are removed
from the state machine entirely during the reload gap — state is `None`, not `unavailable`. This is
a second reason the README automation needs a fallback.

---

## 9. Device trigger and diagnostics

`device_trigger.py` exposes one trigger type, `color_changed`, delegating to
`homeassistant.components.homeassistant.triggers.event` with an event filter of
`{device_id, type}` on `neighborhue_event`.

- Define `TRIGGER_SCHEMA` as a module constant and **omit** `async_validate_trigger_config`. Core
  applies the static schema only when the dynamic validator is absent; defining both means you must
  call the schema yourself. No dynamic validation is needed here.
- Nothing needs registering. Discovery is registry-driven from the device's config entry domain. The
  one hard requirement — that the device carries a config entry whose domain is `neighborhue` — is
  satisfied by the `DeviceInfo` above.
- Do **not** add `device_automation` or `homeassistant` to manifest `dependencies`. Both are already
  allowed implicit imports, and declaring them would make HA set up an unneeded integration at
  runtime. Core references (deconz, hue) declare none.
- Trigger display strings live under `device_automation.trigger_type` in `translations/en.json`.
  hassfest validates the *shape* of that block but does **not** cross-check that every member of
  `TRIGGER_TYPES` has a string — hence the translation test in §11.

Device triggers carry a docs warning that new ones are not accepted *into core*; that gate does not
apply to a HACS custom integration, and the mechanism is fully supported. `EventEntity` is the
doc-preferred alternative but is deliberately not used here: it adds a fifth entity whose state is a
timestamp rather than the colour, and it would not replace the bus event for users who write `event:`
triggers.

**`diagnostics.py`** provides config-entry diagnostics only (one device per entry makes device
diagnostics redundant). Diagnostics are routinely pasted into public issues and this integration's
data is location-identifying: the UUID is a durable handle to a real neighbourhood, and
`name` + `timezone` narrow it to a city. Redact `neighborhood_id` and `name` via `async_redact_data`;
include everything from §7.3 unredacted. A snapshot test pins the redaction set.

---

## 10. README

Leads with the sunset pattern, written defensively:

```yaml
automation:
  - alias: "Porch light — neighborhue at sunset"
    trigger:
      - platform: sun
        event: sunset
    action:
      - service: light.turn_on
        target: { entity_id: light.porch }
        data:
          rgb_color: "{{ state_attr('sensor.sunset_hill_color','rgb') or [255,180,120] }}"
```

No `homeassistant.update_entity`, no `delay`. The service already awaits its refresh, so the delay is
superstition; worse, inside the coordinator's 10-second debounce cooldown `update_entity` returns
*without* fetching, so the delay reads pre-refresh data while appearing to work. And since the colour
is a pure function of `(id, day_index)`, a forced fetch at sunset can only ever return what the
integration already holds.

The README must tell users to **copy the entity id from the UI rather than trusting the documented
one**. Entity ids are not a contract: as of core 2026.6 the area name is a component of generated
entity ids (`EntityNamePart.AREA`), 2026.8 exposes a user-facing "Entity ID Format" picker, two
neighbourhoods with the same upstream name produce a `_2` suffix, and `entity_id` is generated from
the *English* name while `friendly_name` is localised.

Also documented: the optional device trigger and the equivalent
`platform: state` trigger (with `not_to: ['unavailable','unknown']` to filter restart churn), both
stated plainly as **not needed** for the sunset use case; that two consecutive days can map to the
same colour, so consumers wanting a per-day signal should trigger on the `day_index` attribute rather
than `to:`/`from:` on the state; the mid-day palette limitation from §2.1; and the
`home-assistant/brands` submission for the official icon experience.

---

## 11. Packaging

**`manifest.json`** — hassfest enforces key order: `domain`, `name`, then strictly alphabetical.

```json
{
  "domain": "neighborhue",
  "name": "Neighborhue",
  "codeowners": ["@andyshinn"],
  "config_flow": true,
  "documentation": "https://github.com/andyshinn/neighborhue-ha",
  "integration_type": "service",
  "iot_class": "cloud_polling",
  "issue_tracker": "https://github.com/andyshinn/neighborhue-ha/issues",
  "requirements": [],
  "version": "0.1.0"
}
```

`quality_scale` is omitted — the hassfest plugin returns early for non-core integrations.

**`hacs.json`**

```json
{ "name": "Neighborhue", "content_in_root": false, "homeassistant": "2025.12.0" }
```

`render_readme` is omitted: it is absent from the current key table and no production code reads it.
The `2025.12.0` floor covers `runtime_data`, `_async_setup`, the coordinator `config_entry` kwarg and
`OptionsFlowWithReload`; **confirm at implementation time**.

**Brand asset:** `custom_components/neighborhue/brand/icon.png` — singular `brand/`, inside the
integration directory. HACS probes exactly `{content_path}/brand/icon.png`; `logo.png` is never
checked. If absent it falls back to requiring the domain in `brands.home-assistant.io/domains.json`.

**LICENSE is required** and must be OSI-approved — HACS validation fails on a missing, unrecognised
or non-OSI license. MIT.

**Workflows.** `validate.yml` runs `hacs/action@main` with `category: integration` (no `GITHUB_TOKEN`
needed — the action defaults `github_token` to `${{ github.token }}`) and
`home-assistant/actions/hassfest@master`. `test.yml` runs pytest on **Python 3.14** — phcc declares
`requires_python >= 3.14`. `release.yml` fires on `release: published` and FAILS the release if the manifest `version` and the
tag (any leading `v` stripped) disagree. It deliberately does not rewrite the manifest, and so runs
with no write permission: a rewrite would happen after the release is published, putting the
corrected commit on the branch but NOT in the tag HACS installs from — the shipped artifact would
be exactly as wrong, with the branch now disagreeing with the tag too. (An earlier draft asked for
both a rewrite and a disagreement check, which cannot both happen.) a PR check asserts the manifest
version is not below the latest published release. HACS resolves the installable version from the
release tag while HA reports the manifest version, and nothing otherwise keeps them in sync.

`CHANGELOG.md` is maintained — HACS renders release notes to users at upgrade time.

---

## 12. Tests

`pytest` + `pytest-homeassistant-custom-component`, Python 3.14. The plugin auto-registers via its
`pytest11` entry point, so **no `pytest_plugins` line** is needed. `pyproject.toml` sets
`asyncio_mode = auto` and `asyncio_default_fixture_loop_scope = function`. `conftest.py` provides the
autouse `enable_custom_integrations` wrapper.

Two harness facts that shape how tests must be written:

- **`aioclient_mock` never consumes mocks** — `match_request` returns the first match, so registering
  three responses for one URL yields the first every time. A 200 → 304 → 200 sequence requires
  `side_effect=`. The side_effect signature does not receive headers, but `mock_calls` is appended
  *before* it runs, so `aioclient_mock.mock_calls[-1][3]` gives the current request's headers — this
  is how the conditional-request server is emulated.
- **`last_changed` is not sufficient** to prove no state object was emitted. If the state matches but
  attributes differ, a new `State` is built and `EVENT_STATE_CHANGED` fires while `last_changed` is
  carried over. Assert on `last_updated`, or capture `EVENT_STATE_CHANGED` and count.

Required coverage:

- **`test_api.py`** — null `name`/`palette`/`color.name`; missing ETag and Cache-Control headers;
  malformed colour arrays; `{}` body; `text/html` body; id mismatch; oversized body; redirect to a
  different host; 404 with and without the JSON error body; timeout classification.
- **`test_coordinator.py`** — retain on every row of the §7.2 table; 304 with and without a retained
  payload; the 404 threshold (2 confirmed 404s retain, the 3rd past 1 h raises); backoff ladder with
  jitter bounds; refresh lands at the computed rotation instant and **not** on an interval grid, under
  `freezer`; request count over a simulated 24 h with a stuck-cache side_effect stays bounded; two
  consecutive identical-day polls emit **zero** `EVENT_STATE_CHANGED` for the colour sensor; a
  rotation emits exactly one; a same-`day_index` payload with a changed palette on the rotation path
  emits none; during a mocked outage `last_updated` and the stored payload are unchanged across ten
  backoff cycles.
- **`test_init.py`** — setup, unload, reload, remove; **no lingering timers** (free to assert, but must
  be exercised on a path that reached a successful fetch); Store removed on entry removal; the
  delayed-save-versus-remove race; two-entry isolation — two devices, eight distinct entities and
  unique_ids, a hard failure on one leaves the other available and polling, unloading one leaves the
  other polling; corrupt or version-mismatched storage degrades to an empty retained slot rather than
  `ConfigEntryNotReady`; reload produces identical entity_ids and unique_ids, no duplicate device and
  no event.
- **`test_config_flow.py`** — table-driven id normalisation (bare uuid, uppercase, app URL, API URL,
  URL with query and fragment, trailing whitespace, two UUIDs, 31 hex chars); each error key followed
  by a successful retry; `already_configured` abort; reconfigure success and `unique_id_mismatch`;
  options flow updates the interval and the coordinator picks it up.
- **`test_sensor.py` / `test_binary_sensor.py`** — `snapshot_platform` with `PLATFORMS` patched to one
  platform; `rgb` is `list[int]` length 3; the exact attribute key set for an all-null payload;
  `next_rotation` has `device_class == timestamp` and an aware datetime; every cell of the §6.3 state
  matrix; `stale` stays off through the rotation instant and turns on only past the grace period.
- **`test_device_trigger.py`** — `async_get_device_automations` + `pytest_unordered.unordered`
  (`assert_lists_same` no longer exists in core); the event fires once on a colour transition with
  correct `rgb`/`hex`; not on identical polls; not on first install; once after a restart spanning a
  rotation; not on a reload without a rotation.
- **`test_translations.py`** — walk the modules for every `errors[...]`, `async_abort(reason=...)`,
  `_attr_translation_key` and trigger type, asserting each resolves in `translations/en.json`.
  Nothing in hassfest cross-checks emitted keys against the file, so the first user-visible symptom
  would be a raw key in the UI.
- **`test_diagnostics.py`** — redaction snapshot.

Note hassfest rejects URLs, HTML, single-quoted placeholders and leading/trailing whitespace in
translation values, and requires every `data_description` key to exist under `data` for the same step.

Unmocked requests fail hard: phcc disables sockets and patches DNS resolution, and
`AiohttpClientMocker.match_request` raises on an unregistered URL.

---

## 13. Acceptance criteria

1. Installs via HACS as a custom repository; `hacs/action` and hassfest both pass.
2. UI config flow adds a neighbourhood by UUID or pasted URL; multiple neighbourhoods supported and
   isolated; reconfigure and options flows work.
3. The colour sensor holds today's colour with an `rgb` `list[int]` attribute, changes state only on
   a colour change, and survives API blips, malformed responses, 404 flaps and restarts without going
   unavailable — given a prior success within the age gate.
4. Recorder history shows the state change within the deterministic 5–25 s offset of the
   neighbourhood's actual rotation instant.
5. The documented sunset automation applies today's colour in one unparsed line and degrades to a
   fallback colour rather than erroring during the startup window.
6. `neighborhue_event` and the device trigger exist, are opt-in, fire on genuine colour changes
   including one missed during downtime, and never perturb the colour sensor.
7. Full test suite green, with no lingering timers.

---

## 14. Assumptions and open items

- **Assumed, override if wrong:** repo `andyshinn/neighborhue-ha`, codeowner `@andyshinn`, MIT
  license. Confirmed by directory path, not stated by the user.
- **Resolved 2026-08-01:** the API contract is verified live against demo neighbourhood
  `6e2cd395-4d85-4ee5-9eca-f4739b4b68c1` (§2). Body shape, `ETag`, `Cache-Control`, `304` and the
  `format=` variants all behave as documented. Use this id for manual end-to-end testing; do not bake
  it into automated tests, which must mock all HTTP.
- **Still unverifiable without admin access:** that changing `palette` changes the ETag within a
  colour-day. That is the acceptance check on the §2.1 upstream fix and can only be confirmed after
  it ships.
- **Closed 2026-08-01:** the §2.1 ETag fix shipped. The validator is now a weak, body-derived hash,
  so a mid-day palette change is visible to conditional clients by construction. Conditional requests
  are correct and stay in scope.
- **Minor upstream nit, not blocking:** `Vary: Origin` is returned on `HEAD` but not on `GET` for the
  same URL. Since the public GET returns `Access-Control-Allow-Origin: *` unconditionally, this looks
  benign, but the asymmetry suggests two code paths and is worth a look — a shared cache storing the
  GET response without `Vary` while the origin varies CORS headers by request origin is the shape of
  a real cache-poisoning bug.
- **Confirm at implementation time:** the `hacs.json` `homeassistant` floor of `2025.12.0`, and that
  `OptionsFlowWithReload` is present in that release.
