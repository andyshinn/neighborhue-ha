# Changelog

All notable changes to this project are documented here. HACS renders this
file to users at upgrade time, so entries describe user-visible behaviour,
not internal refactors.

## 0.1.0

Initial release.

### Added

- Config flow to add a neighbourhood by UUID or pasted link, with an
  optional display-name override and a collapsed "Advanced" section for a
  custom API base URL. Supports multiple neighbourhoods as separate config
  entries, and rejects adding the same neighbourhood twice.
- Reconfigure flow to change a neighbourhood's id, name, or base URL without
  removing and re-adding the entry.
- Options flow to adjust the safety-net poll interval (default 6 hours,
  minimum 15 minutes); the colour itself always refreshes right at the daily
  rotation regardless of this setting.
- Four entities per neighbourhood device: **Color** (today's colour as hex,
  with `rgb`/`hsl`/`hex`/`color_name`/`palette`/`day_index`/`rotated_at`/
  `next_rotation_at` attributes), **Next rotation** (timestamp), **Last
  updated** (diagnostic; last confirmed contact with the service), and
  **Stale** (diagnostic binary sensor, on when the held colour is more than
  30 minutes overdue for rotation).
- `neighborhue_event` event and a matching `color_changed` device trigger,
  fired only on a genuine colour change — never on first install, never on
  attribute-only churn.
- Config-entry diagnostics download, with the neighbourhood id and name
  redacted from both structured fields and free-form error/ETag strings.
- Resilience: the last known colour is retained through fetch failures and
  persisted to disk (restored on restart, discarded if the persisted fetch
  is more than 7 days old), because the colour is a pure function of the
  neighbourhood id and the day. Failures back off with jitter; a 404 is only
  treated as "deleted upstream" after repeated confirmation over more than
  an hour.
- Rotation-anchored scheduling: polling converges on the neighbourhood's
  actual daily rotation instant (with a small per-neighbourhood jitter, and
  a bounded retry ladder for a shared cache still serving yesterday's
  colour), falling back to the safety interval if the rotation can't be
  pinned down.
- HACS packaging: manifest, `hacs.json`, and a placeholder brand icon at
  `custom_components/neighborhue/brand/icon.png`. See the README for how to
  get the polished icon via `home-assistant/brands`.
- CI: HACS/hassfest validation and pytest run on every push and pull
  request; a release workflow that fails a GitHub release if the tag and
  `manifest.json` version disagree.
