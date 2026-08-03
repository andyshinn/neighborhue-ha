# Neighborhue

[![Test](https://github.com/andyshinn/neighborhue-ha/actions/workflows/test.yml/badge.svg)](https://github.com/andyshinn/neighborhue-ha/actions/workflows/test.yml)
[![Validate](https://github.com/andyshinn/neighborhue-ha/actions/workflows/validate.yml/badge.svg)](https://github.com/andyshinn/neighborhue-ha/actions/workflows/validate.yml)
[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)

A [Home Assistant](https://www.home-assistant.io/) custom integration for
[Neighborhue](https://neighborhue.app) — a service that assigns every
neighbourhood a colour that rotates once a day. Add a neighbourhood, and this
integration tracks today's colour, when it next changes, when it was last
confirmed, and whether it's overdue.

## Quick start

Once installed and configured (see below), the headline use case is driving a
light from today's colour:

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

**Copy `sensor.sunset_hill_color` from your own dashboard or Developer
Tools → States — do not type an entity id from this README into an
automation.** Entity ids are not a contract:

- As of Home Assistant core 2026.6, the entity's **area name** is a component
  of the id core generates, so the same device produces a different id
  depending on which area you've assigned it to.
- 2026.8 adds a user-facing **"Entity ID Format"** picker in the entity
  settings dialog, so a user can change the generated id shape entirely.
- If you add two neighbourhoods that report the same upstream name (or leave
  the name field blank on both), the second one gets a `_2` suffix.
- Ids are generated from the **English** device/entity name, while
  `friendly_name` (what you see in the UI) is localised — on a non-English
  install the two can read completely differently.

This is why the automation above also carries `or [255,180,120]`: if the
entity id is ever wrong, unavailable, or the attribute is momentarily absent,
`state_attr` returns `None` and the light falls back to a warm default
instead of the service call failing outright.

**Do not add a `homeassistant.update_entity` call (to "force a refresh") plus
a `delay` (to "make sure it landed") before the `light.turn_on` step above**,
even though this pattern is common folklore for "poll then act" automations.
Neither helps here, and together they're actively misleading:

- `homeassistant.update_entity` already *awaits* the coordinator refresh it
  triggers before the service call returns — a `delay` after it waits out
  nothing.
- Worse, `DataUpdateCoordinator` — the Home Assistant helper this integration
  is built on — debounces refresh requests for 10 seconds. Call
  `homeassistant.update_entity` again inside that window (e.g. right after
  the entity's own scheduled poll near the rotation) and it returns
  immediately **without actually fetching**. A `delay` added "to be safe"
  then just reads that same pre-refresh data a moment later, while making
  the automation look more careful than it is.
- None of it is necessary anyway: today's colour is a pure function of
  `(neighbourhood id, day index)`. A forced fetch at sunset cannot return
  anything other than the colour this integration already holds for today —
  there is nothing to "catch up" on.

One genuine limitation: an operator can change a neighbourhood's *palette*
mid-day without advancing `day_index`, which does change the rendered colour
before the next scheduled rotation. This is rare, but unlike the folklore
above it's real — the integration handles it correctly (the colour sensor's
state and the `color_changed` trigger are both keyed on the colour itself,
not on `day_index`, so they still update/fire), it just means `day_index` is
not a perfect proxy for "the colour on screen right now," only for "which
rotation cycle this is." See the `day_index` guidance further down for the
inverse case.

## Installation

Not yet in the default HACS store. Add it as a custom repository:

1. HACS → the `⋮` menu (top right) → **Custom repositories**.
2. Repository: `https://github.com/andyshinn/neighborhue-ha`, category:
   **Integration**.
3. Install **Neighborhue**, then restart Home Assistant.
4. Settings → Devices & Services → **Add Integration** → search for
   *Neighborhue*.

## Configuration

Adding a neighbourhood asks for:

| Field | Required | Notes |
| --- | --- | --- |
| Neighborhood ID or link | Yes | Paste the UUID you were given, or the full URL — either works. |
| Name | No | Overrides the name reported by the service and names the device. Leave blank to use the upstream name, or a `Neighborhue <id prefix>` fallback if the upstream name is also blank. |
| API base URL *(under "Advanced")* | No | Defaults to `https://api.neighborhue.app`. Only change this if you run your own Neighborhue-compatible instance — it must be `https://`. |

The API base URL lives inside a collapsed **Advanced** section on the add
flow — expand it if you need to change it. (**Reconfigure**, below, shows all
three fields together, without the collapsed section.)

You can add more than one neighbourhood; each becomes its own device. Adding
the same neighbourhood id twice is rejected as already configured.

### Naming

A neighbourhood with no upstream name — the normal case; the live demo
neighbourhood itself has a blank name — falls back to an id-derived device
name, which in turn feeds every entity id for that device. For neighbourhood
id `6e2cd395-4d85-4ee5-9eca-f4739b4b68c1` with no name set anywhere, that
looks like:

```
device name:                       Neighborhue 6e2cd395
sensor.neighborhue_6e2cd395_color
sensor.neighborhue_6e2cd395_next_rotation
sensor.neighborhue_6e2cd395_last_updated
binary_sensor.neighborhue_6e2cd395_stale
```

Two ways to get a readable name instead: set it once in the Neighborhue web
app — this fixes the name for every Home Assistant instance (or anything
else) pointed at that neighbourhood, since it changes what the service itself
reports — or set the **Name** field in the config flow above, which only
overrides it locally, for this installation.

### Reconfigure

Every entry has a **Reconfigure** action (device page, or the entry's `⋮`
menu) that lets you change the id, name, or base URL after the fact. Pointing
an existing entry at a *different* neighbourhood id than the one it was
originally set up with is rejected — add a new entry instead.

### Options

Settings → Devices & Services → Neighborhue entry → **Configure** exposes one
option:

| Option | Default | Notes |
| --- | --- | --- |
| Safety check interval (minutes) | 360 (6 hours), minimum 15 | The colour is always refreshed right at the daily rotation regardless of this setting; the safety interval only exists to catch a rotation-time refresh that got missed (e.g. Home Assistant was offline). You will rarely need to change it. |

Changing an option reloads the entry automatically.

## Entities

Each neighbourhood is one device with four entities, named
`<device>_<key>` (see the entity-id warning above for why the exact id shown
below is only an example, taken from this repo's own test fixtures):

| Entity | Example id | Category | What it is |
| --- | --- | --- | --- |
| Color | `sensor.sunset_hill_color` | primary | State is today's colour as hex (e.g. `#E4572E`, uppercase). Attributes: `rgb`, `hsl`, `hex`, `color_name`, `palette`, `day_index`, `rotated_at`, `next_rotation_at` — always present as a fixed set, never conditionally omitted. |
| Next rotation | `sensor.sunset_hill_next_rotation` | primary | Timestamp of the next scheduled colour change. |
| Last updated | `sensor.sunset_hill_last_updated` | diagnostic | Timestamp of the last time the service was *actually reached* (HTTP 200 or 304) — not merely the last poll attempt, and not updated while serving a retained colour during an outage. |
| Stale | `binary_sensor.sunset_hill_stale` | diagnostic | Problem sensor. Turns on when the held colour is more than 30 minutes past its scheduled rotation with no successful refresh — a grace period so a routine few-second scheduling lag doesn't alarm every single day. |

Only **Color** and **Next rotation** go `unavailable` — either when the
integration has never successfully fetched anything, *or* after a
neighbourhood is confirmed deleted upstream (several confirmed 404s spread
over more than an hour; see "Persistence and resilience" below), even if it
had been fetching successfully for months beforehand. **Last updated** and
**Stale** are diagnostic entities that deliberately stay available (reporting
`off`/a past timestamp) through both of those, since a "there's a problem"
sensor that itself goes unavailable exactly when there's a problem defeats an
automation wired to `to: 'on'`.

### The optional change trigger

You do **not** need a trigger at all for the sunset use case above — a
`sun`/`time` trigger that simply *reads* the color sensor's `rgb` attribute
whenever it fires is sufficient, because the colour only changes once a day.

If you do want to react the moment the colour actually changes, two
equivalent options exist:

**Device trigger** (Settings → Automations → New Automation → Add Trigger →
Device → your Neighborhue device → *Color changed*):

```yaml
trigger:
  - platform: device
    domain: neighborhue
    device_id: <copy from the device trigger picker>
    type: color_changed
```

**State trigger**, filtering out the momentary `unavailable`/`unknown` a
restart or outage can otherwise cause the state machine to report as a
"change":

```yaml
trigger:
  - platform: state
    entity_id: sensor.sunset_hill_color
    not_to: ["unavailable", "unknown"]
```

Either way, **two consecutive days can land on the same colour** — the
underlying palette can repeat. A trigger keyed on `to:`/`from:` (or on the
event firing at all) will not fire on a repeat, since nothing changed. If you
need a signal for *every* day regardless of whether the colour repeats,
trigger on the `day_index` attribute instead:

```yaml
trigger:
  - platform: state
    entity_id: sensor.sunset_hill_color
    attribute: day_index
```

The device trigger and the `neighborhue_event` event it wraps only fire on a
genuine colour change (different `hex`) and never on attribute-only churn.
They also never fire on the very first fetch of a brand-new install, before
anything has ever been announced. They **do** fire on the first fetch after
a restart if the colour rotated while Home Assistant was down — that's
deliberate, not a bug: the last announced colour is persisted to disk
alongside the colour itself, so a rotation that happened while you were
offline is still reported as the real change it is, once Home Assistant
comes back and confirms it.

## Persistence and resilience

The last successfully fetched colour is retained in memory and persisted to
disk, so a Home Assistant restart or a Neighborhue outage doesn't blank your
entities — because the colour is a pure function of the id and the day, an
old value is still exactly correct until the next real rotation. A
persisted value older than 7 days is discarded on restore rather than shown
as current. Fetch failures back off with jitter (so many neighbourhoods
rotating at the same moment don't retry in a synchronised wave), and a 404
is only treated as "this neighbourhood was deleted upstream" after several
confirmed occurrences spread over more than an hour — a single transient 404
never removes your data.

## Diagnostics

Every entry supports Home Assistant's built-in diagnostics download
(device page → **Download diagnostics**). It includes fetch/backoff state,
the current effective poll interval, an estimated clock-skew figure, and the
last raw payload — with the neighbourhood id and name redacted throughout
(including out of free-form error strings, not just structured fields) so a
diagnostics file is safe to attach to a bug report.

## Brand icon

`custom_components/neighborhue/brand/icon.png` ships a placeholder icon so
HACS has something to show immediately. For the polished icon experience
(the icon Home Assistant itself uses in Settings → Devices & Services, and
HACS's own listing once this is in the default store), submit a proper logo
to [home-assistant/brands](https://github.com/home-assistant/brands) — that
repository, not this one, is what ultimately drives the icon shown inside
Home Assistant.

## Contributing / development

**Python 3.14 or newer is required.** `pytest-homeassistant-custom-component`
declares `requires-python >= 3.14`; on 3.12 or 3.13 the install below does not
say so, it fails with an opaque pip resolver error about being unable to find a
compatible version. Check with `python --version` before opening an issue about
the install.

```console
$ python3.14 -m venv .venv && .venv/bin/pip install -r requirements_test.txt
$ .venv/bin/python -m pytest tests/ -v
```

Linting uses [ruff](https://docs.astral.sh/ruff/), pinned in CI and configured
in `pyproject.toml`:

```console
$ uvx ruff check .
```

The client never talks to the live Neighborhue API in tests — sockets are
disabled at the test-session level, and every test drives a mocked HTTP
response.

## License

[MIT](LICENSE)
