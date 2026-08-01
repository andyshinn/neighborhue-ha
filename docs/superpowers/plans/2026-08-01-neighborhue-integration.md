# Neighborhue Home Assistant Integration — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a HACS-installable, read-only Home Assistant custom integration that exposes a Neighborhue neighbourhood's once-daily rotating colour as entities, changing state only when the colour actually changes and staying readable through API outages.

**Architecture:** A pure `aiohttp` client (`api.py`) with no Home Assistant coupling feeds a single `DataUpdateCoordinator` that owns all scheduling by reassigning its own `update_interval` at the end of each fetch. Failures retain the last-known-good payload rather than raising, and that payload is persisted to a per-entry `Store` so a cold start during an outage still populates entities. Four entities hang off one device per config entry; volatile data is quarantined onto diagnostic entities so the colour sensor emits exactly one state object per colour change.

**Tech Stack:** Python 3.14, Home Assistant ≥ 2025.12.0, `aiohttp` (bundled with HA — no third-party runtime dependencies), `pytest` + `pytest-homeassistant-custom-component`, `syrupy` snapshots, `freezegun` via the `freezer` fixture.

**Spec:** `docs/superpowers/specs/2026-08-01-neighborhue-ha-integration-design.md`. Read it before starting. Section references below (§5, §7.2, …) point into it.

## Global Constraints

Every task's requirements implicitly include this section.

- **Python 3.14.x.** `pytest-homeassistant-custom-component` declares `requires_python >= 3.14`.
- **Home Assistant floor `2025.12.0`** — declared in `hacs.json`. Confirm this release contains `OptionsFlowWithReload` before shipping.
- **`requirements: []`** in the manifest. No third-party runtime dependencies, ever. Use HA's bundled `aiohttp` via `homeassistant.helpers.aiohttp_client.async_get_clientsession`.
- **No `strings.json`.** Custom integrations do not run through HA's translation build script. `custom_components/neighborhue/translations/en.json` is the only translation file, containing full flat English text with no `[%key:…%]` placeholders.
- **`manifest.json` key order is enforced by hassfest:** `domain`, `name`, then strictly alphabetical. A wrong order fails CI.
- **No `_attr_name` anywhere.** Every entity uses `_attr_translation_key`; names live in `translations/en.json`.
- **No `_attr_icon` anywhere.** Icons live in `icons.json` so hassfest's icons plugin validates them.
- **Translation values may not contain URLs, HTML, or leading/trailing whitespace**, and every `data_description` key must also exist under `data` for the same step. hassfest rejects all of these.
- **No module-level or `hass.data[DOMAIN]` state.** The coordinator lives in `entry.runtime_data`. Everything mutable is per-entry.
- **No timers outside the coordinator's own `update_interval`**, with exactly one exception: the stale binary sensor's display timer (Task 9), which never fetches and is registered via `self.async_on_remove`. phcc's autouse `verify_cleanup` fails any test with a lingering timer, and its escape hatch only applies to paths under `tests/components/`.
- **All HTTP is mocked in tests.** phcc disables sockets and patches DNS; an unmocked request is a hard failure. Never call the live API from a test.
- **`custom_components/__init__.py` must exist** (empty file) or the integration cannot be imported in tests.
- **Commit after every task.** Conventional commit prefixes (`feat:`, `test:`, `chore:`, `docs:`).

## File Structure

| File | Responsibility |
|---|---|
| `custom_components/neighborhue/const.py` | Domain, config keys, tunables. No logic. |
| `custom_components/neighborhue/api.py` | `Neighborhood` model, `Fetched`/`NotModified` results, exception hierarchy, `NeighborhueClient`. Zero HA imports except `dt_util`. Independently unit-testable. |
| `custom_components/neighborhue/coordinator.py` | `NeighborhueCoordinator`: fetch, failure taxonomy, retain-on-failure, `update_interval` scheduling, `Store` persistence, change-event dispatch. |
| `custom_components/neighborhue/entity.py` | `NeighborhueEntity` base — `DeviceInfo`, `has_entity_name`, `unique_id`, `translation_key`. |
| `custom_components/neighborhue/sensor.py` | Colour, next-rotation, last-updated sensors. |
| `custom_components/neighborhue/binary_sensor.py` | Stale problem sensor and its display timer. |
| `custom_components/neighborhue/config_flow.py` | User step, UUID normalisation, reconfigure step, `OptionsFlowWithReload`. |
| `custom_components/neighborhue/device_trigger.py` | `color_changed` device trigger over `neighborhue_event`. |
| `custom_components/neighborhue/diagnostics.py` | Redacted config-entry diagnostics. |
| `custom_components/neighborhue/__init__.py` | `async_setup_entry` / `async_unload_entry` / `async_remove_entry`, `PLATFORMS`. |
| `tests/conftest.py` | `enable_custom_integrations`, shared fixtures, canonical payload factory. |

Task order follows the dependency graph: `api.py` has no dependencies; `config_flow` and `coordinator` depend on it; entities depend on the coordinator; `device_trigger` depends on the coordinator's event.

---

### Task 1: Repository scaffolding and a green test harness

**Files:**
- Create: `LICENSE`, `.gitignore`, `pyproject.toml`, `requirements_test.txt`, `hacs.json`
- Create: `custom_components/__init__.py`, `custom_components/neighborhue/__init__.py`, `custom_components/neighborhue/const.py`, `custom_components/neighborhue/manifest.json`
- Create: `tests/__init__.py`, `tests/conftest.py`
- Test: `tests/test_packaging.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `custom_components.neighborhue.const.DOMAIN` (`"neighborhue"`), `DEFAULT_BASE_URL`, `CONF_NEIGHBORHOOD_ID`, `CONF_BASE_URL`, `CONF_SAFETY_INTERVAL`, and the tunable constants listed in Step 3. A working `pytest` invocation.

Note `manifest.json` deliberately omits `config_flow` in this task — Task 6 adds it alongside the actual `config_flow.py`. Declaring it before the module exists would break integration loading.

- [ ] **Step 1: Create the packaging files**

`.gitignore`:
```
__pycache__/
*.py[cod]
.pytest_cache/
.venv/
venv/
.coverage
htmlcov/
```

`requirements_test.txt`:
```
pytest-homeassistant-custom-component==0.13.351
```

`pyproject.toml`:
```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
asyncio_mode = "auto"
asyncio_default_fixture_loop_scope = "function"

[tool.ruff]
target-version = "py314"
line-length = 100
```

`LICENSE`: the standard MIT license text, `Copyright (c) 2026 Andy Shinn`. HACS validation fails without an OSI-approved license.

`hacs.json`:
```json
{
  "name": "Neighborhue",
  "content_in_root": false,
  "homeassistant": "2025.12.0"
}
```

`render_readme` is deliberately absent — it is undocumented and no HACS production code reads it.

- [ ] **Step 2: Create the integration package files**

`custom_components/__init__.py` and `custom_components/neighborhue/__init__.py`: both empty for now.

`custom_components/neighborhue/manifest.json` — keys in `domain`, `name`, then alphabetical order:
```json
{
  "domain": "neighborhue",
  "name": "Neighborhue",
  "codeowners": ["@andyshinn"],
  "documentation": "https://github.com/andyshinn/neighborhue-ha",
  "integration_type": "service",
  "iot_class": "cloud_polling",
  "issue_tracker": "https://github.com/andyshinn/neighborhue-ha/issues",
  "requirements": [],
  "version": "0.1.0"
}
```

- [ ] **Step 3: Create `const.py`**

```python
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
ROTATION_RETRY_LADDER: Final = (30, 60, 120, 300)
ROTATION_RETRY_MAX_ATTEMPTS: Final = 10

# Backoff ladder for failed fetches, in seconds. Each step gets full jitter.
BACKOFF_LADDER: Final = (30, 60, 120, 300, 900, 1800)
BACKOFF_GIVE_UP_AFTER: Final = timedelta(hours=2)

# A 404 is only definitive after this many consecutive confirmed responses
# spanning at least this much wall-clock time.
NOT_FOUND_THRESHOLD: Final = 3
NOT_FOUND_MIN_SPAN: Final = timedelta(hours=1)

# Persisted payloads older than this are discarded on load.
MAX_RESTORE_AGE: Final = timedelta(days=7)

# binary_sensor.stale only reports a problem once the held colour is this far
# past due. Without the grace it would alarm every single morning.
STALE_GRACE: Final = timedelta(minutes=30)

STORAGE_VERSION: Final = 1

EVENT_NEIGHBORHUE: Final = "neighborhue_event"
EVENT_TYPE_COLOR_CHANGED: Final = "color_changed"

ISSUE_STALE_COLOR: Final = "stale_color"
STALE_ISSUE_AFTER: Final = timedelta(hours=48)
```

- [ ] **Step 4: Create the test harness**

`tests/__init__.py`: empty.

`tests/conftest.py`:
```python
"""Fixtures for Neighborhue tests."""

from __future__ import annotations

from collections.abc import Generator

import pytest

# pytest-homeassistant-custom-component registers itself via its pytest11 entry
# point. Do NOT add a pytest_plugins line.


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    enable_custom_integrations: None,
) -> Generator[None]:
    """Enable loading of custom_components/ in every test."""
    yield
```

- [ ] **Step 5: Write the failing packaging test**

`tests/test_packaging.py`:
```python
"""Static checks on the files HACS and hassfest validate."""

from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).parent.parent
INTEGRATION = REPO / "custom_components" / "neighborhue"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_manifest_keys_are_sorted() -> None:
    """hassfest requires domain, name, then strict alphabetical order."""
    keys = list(_load(INTEGRATION / "manifest.json"))
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])


def test_manifest_required_keys() -> None:
    manifest = _load(INTEGRATION / "manifest.json")
    assert manifest["domain"] == "neighborhue"
    assert manifest["version"] == "0.1.0"
    assert manifest["integration_type"] == "service"
    assert manifest["iot_class"] == "cloud_polling"
    # No third-party runtime dependencies, ever.
    assert manifest["requirements"] == []
    for key in ("documentation", "issue_tracker", "codeowners"):
        assert manifest[key]


def test_hacs_json() -> None:
    hacs = _load(REPO / "hacs.json")
    assert hacs["name"] == "Neighborhue"
    assert hacs["content_in_root"] is False
    assert hacs["homeassistant"] == "2025.12.0"
    # Undocumented no-op; must not be reintroduced.
    assert "render_readme" not in hacs


def test_license_exists() -> None:
    """HACS validation fails without an OSI-approved license."""
    assert (REPO / "LICENSE").is_file()


def test_no_strings_json() -> None:
    """Custom integrations must ship translations/en.json only."""
    assert not (INTEGRATION / "strings.json").exists()


def test_custom_components_is_a_package() -> None:
    """Without this file the integration cannot be imported in tests."""
    assert (REPO / "custom_components" / "__init__.py").is_file()
```

- [ ] **Step 6: Run the tests**

Run: `python -m pytest tests/test_packaging.py -v`
Expected: all 6 tests PASS. If `test_manifest_keys_are_sorted` fails, the manifest key order is wrong — fix the JSON, not the test.

- [ ] **Step 7: Commit**

```bash
git add -A
git commit -m "chore: scaffold repo, manifest, and test harness"
```

---

### Task 2: `api.py` — model, exceptions, and HTTP client

**Files:**
- Create: `custom_components/neighborhue/api.py`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `const.DEFAULT_BASE_URL`.
- Produces:
  - `Neighborhood` frozen dataclass with fields `id: str`, `name: str | None`, `timezone: str`, `rotation_hour: int`, `hex: str`, `rgb: list[int]`, `hsl: list[int]`, `color_name: str | None`, `palette: str | None`, `rotated_at: datetime`, `next_rotation_at: datetime`, `seconds_until_rotation: int`, `day_index: int`
  - `Neighborhood.from_json(data: Any, expected_id: str) -> Neighborhood` (classmethod)
  - `Neighborhood.as_dict() -> dict[str, Any]` / `Neighborhood.from_dict(data: Any) -> Neighborhood`
  - `Fetched(neighborhood: Neighborhood, etag: str | None)`, `NotModified(etag: str | None)`
  - `NeighborhueError`, `NeighborhueConnectionError`, `NeighborhueInvalidResponse`, `NeighborhoodNotFound`, `NeighborhueRateLimited(retry_after: float | None)`
  - `NeighborhueClient(session, base_url, user_agent)` with
    `async_get_neighborhood(neighborhood_id: str, *, etag: str | None = None, no_cache: bool = False) -> Fetched | NotModified`

Read spec §5 in full before writing this. Every requirement there is load-bearing.

- [ ] **Step 1: Write the failing tests**

`tests/test_api.py`:
```python
"""Unit tests for the Neighborhue HTTP client."""

from __future__ import annotations

import json
from typing import Any

from aiohttp import ClientError
import pytest

from custom_components.neighborhue.api import (
    Fetched,
    NeighborhoodNotFound,
    NeighborhueClient,
    NeighborhueConnectionError,
    NeighborhueInvalidResponse,
    NeighborhueRateLimited,
    NotModified,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

UUID = "6e2cd395-4d85-4ee5-9eca-f4739b4b68c1"
BASE = "https://api.neighborhue.app"
URL = f"{BASE}/v1/neighborhoods/{UUID}"

PAYLOAD: dict[str, Any] = {
    "id": UUID,
    "name": "Sunset Hill",
    "timezone": "America/Chicago",
    "rotation_hour": 7,
    "color": {
        "hex": "#e4572e",
        "rgb": [228, 87, 46],
        "hsl": [14, 78, 54],
        "name": "Sunset Orange",
    },
    "rotated_at": "2026-07-15T12:00:00.000Z",
    "next_rotation_at": "2026-07-16T12:00:00.000Z",
    "seconds_until_rotation": 51230,
    "palette": "rainbow",
    "day_index": 9692,
}


def make_client(hass: HomeAssistant) -> NeighborhueClient:
    return NeighborhueClient(async_get_clientsession(hass), BASE, "neighborhue-ha/test")


async def test_parses_a_valid_payload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD, headers={"ETag": 'W/"abc123"'})
    result = await make_client(hass).async_get_neighborhood(UUID)

    assert isinstance(result, Fetched)
    assert result.etag == 'W/"abc123"'
    n = result.neighborhood
    assert n.hex == "#E4572E"  # normalised to uppercase on every path
    assert n.rgb == [228, 87, 46]
    assert isinstance(n.rgb, list) and all(isinstance(v, int) for v in n.rgb)
    assert n.hsl == [14, 78, 54]
    assert n.color_name == "Sunset Orange"
    assert n.palette == "rainbow"
    assert n.day_index == 9692
    assert n.seconds_until_rotation == 51230
    assert n.rotated_at.tzinfo is not None
    assert n.next_rotation_at.tzinfo is not None


async def test_nullable_fields_become_none(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The live demo neighbourhood has name: null — this is normal, not exotic."""
    payload = {**PAYLOAD, "name": None, "palette": None}
    payload["color"] = {**PAYLOAD["color"], "name": None}
    aioclient_mock.get(URL, json=payload)

    n = (await make_client(hass).async_get_neighborhood(UUID)).neighborhood
    assert n.name is None
    assert n.palette is None
    assert n.color_name is None


async def test_missing_etag_header_yields_none(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD)
    assert (await make_client(hass).async_get_neighborhood(UUID)).etag is None


async def test_sends_if_none_match_only_when_given(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD)
    client = make_client(hass)

    await client.async_get_neighborhood(UUID)
    assert "If-None-Match" not in aioclient_mock.mock_calls[-1][3]

    await client.async_get_neighborhood(UUID, etag='W/"abc123"')
    assert aioclient_mock.mock_calls[-1][3]["If-None-Match"] == 'W/"abc123"'


async def test_no_cache_header_is_opt_in(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD)
    client = make_client(hass)

    await client.async_get_neighborhood(UUID)
    assert "Cache-Control" not in aioclient_mock.mock_calls[-1][3]

    await client.async_get_neighborhood(UUID, no_cache=True)
    assert aioclient_mock.mock_calls[-1][3]["Cache-Control"] == "no-cache"


async def test_304_returns_not_modified(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, status=304, text="", headers={"ETag": 'W/"abc123"'})
    result = await make_client(hass).async_get_neighborhood(UUID, etag='W/"abc123"')
    assert isinstance(result, NotModified)
    assert result.etag == 'W/"abc123"'


async def test_confirmed_404_raises_not_found(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(
        URL, status=404, json={"error": "neighborhood_not_found", "message": "Unknown"}
    )
    with pytest.raises(NeighborhoodNotFound):
        await make_client(hass).async_get_neighborhood(UUID)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": 404, "text": "<html>404 Not Found</html>"},
        {"status": 404, "text": ""},
        {"status": 404, "json": {"error": "something_else"}},
    ],
    ids=["proxy-html", "empty-body", "other-error-code"],
)
async def test_unconfirmed_404_is_a_transport_failure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, kwargs: dict
) -> None:
    """A CDN/captive-portal 404 must never be mistaken for a deleted neighbourhood."""
    aioclient_mock.get(URL, **kwargs)
    with pytest.raises(NeighborhueConnectionError):
        await make_client(hass).async_get_neighborhood(UUID)


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_5xx_is_a_connection_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    aioclient_mock.get(URL, status=status, text="upstream boom")
    with pytest.raises(NeighborhueConnectionError):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_429_carries_retry_after(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, status=429, text="", headers={"Retry-After": "42"})
    with pytest.raises(NeighborhueRateLimited) as err:
        await make_client(hass).async_get_neighborhood(UUID)
    assert err.value.retry_after == 42.0


@pytest.mark.parametrize("status", [400, 403, 410, 451])
async def test_other_4xx_is_a_connection_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    aioclient_mock.get(URL, status=status, text="nope")
    with pytest.raises(NeighborhueConnectionError):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_transport_error_is_wrapped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, exc=ClientError("boom"))
    with pytest.raises(NeighborhueConnectionError):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_timeout_is_wrapped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, exc=TimeoutError())
    with pytest.raises(NeighborhueConnectionError):
        await make_client(hass).async_get_neighborhood(UUID)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.pop("color"),
        lambda p: p.update(color=None),
        lambda p: p["color"].update(hex="not-a-colour"),
        lambda p: p["color"].update(rgb=[1, 2]),
        lambda p: p["color"].update(rgb=[1, 2, "x"]),
        lambda p: p["color"].update(hsl=None),
        lambda p: p.update(day_index="tomorrow"),
        lambda p: p.update(next_rotation_at="not-a-date"),
        lambda p: p.pop("seconds_until_rotation"),
    ],
    ids=[
        "no-color", "null-color", "bad-hex", "short-rgb", "non-int-rgb",
        "null-hsl", "non-int-day-index", "bad-datetime", "no-seconds",
    ],
)
async def test_malformed_payloads_are_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mutate
) -> None:
    payload = json.loads(json.dumps(PAYLOAD))
    mutate(payload)
    aioclient_mock.get(URL, json=payload)
    with pytest.raises(NeighborhueInvalidResponse):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_html_body_with_200_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A captive portal returning 200 text/html must not blow up as a raw exception."""
    aioclient_mock.get(URL, text="<html>sign in</html>")
    with pytest.raises(NeighborhueInvalidResponse):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_id_mismatch_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A proxy serving a neighbouring cached response must never be accepted."""
    aioclient_mock.get(URL, json={**PAYLOAD, "id": "00000000-0000-4000-8000-000000000000"})
    with pytest.raises(NeighborhueInvalidResponse):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_oversized_body_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, text="x" * (64 * 1024 + 10))
    with pytest.raises(NeighborhueInvalidResponse):
        await make_client(hass).async_get_neighborhood(UUID)


async def test_storage_roundtrip_preserves_types(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """from_dict(as_dict(n)) must be identical — the Store path shares normalisation."""
    from custom_components.neighborhue.api import Neighborhood

    aioclient_mock.get(URL, json=PAYLOAD)
    n = (await make_client(hass).async_get_neighborhood(UUID)).neighborhood
    assert Neighborhood.from_dict(n.as_dict()) == n
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_api.py -v`
Expected: collection error, `ModuleNotFoundError: custom_components.neighborhue.api`.

- [ ] **Step 3: Implement `api.py`**

```python
"""HTTP client and data model for the Neighborhue API.

This module deliberately has no Home Assistant coupling beyond dt_util, so it
can be reasoned about and tested in isolation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import json
import re
from typing import Any, Final

import aiohttp
from yarl import URL

from homeassistant.util import dt as dt_util

HEX_RE: Final = re.compile(r"^#[0-9A-Fa-f]{6}$")
MAX_BODY_BYTES: Final = 64 * 1024
REQUEST_TIMEOUT: Final = aiohttp.ClientTimeout(total=10, connect=5)


class NeighborhueError(Exception):
    """Base error."""


class NeighborhueConnectionError(NeighborhueError):
    """Transport failure, 5xx, non-404 4xx, or an unconfirmed 404.

    Everything in this class is retryable and must take the retain path.
    """


class NeighborhueRateLimited(NeighborhueConnectionError):
    """429 or 503, optionally carrying the server's Retry-After."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class NeighborhueInvalidResponse(NeighborhueError):
    """A 200 whose body is missing, malformed, oversized, or for another id."""


class NeighborhoodNotFound(NeighborhueError):
    """A 404 whose JSON body confirms error == neighborhood_not_found.

    This is the ONLY definitive failure. Everything else retains.
    """


def _require_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise NeighborhueInvalidResponse(f"{field} is not an int: {value!r}")
    return value


def _require_triple(value: Any, field: str) -> list[int]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise NeighborhueInvalidResponse(f"{field} is not a 3-element list: {value!r}")
    return [_require_int(v, field) for v in value]


def _require_datetime(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise NeighborhueInvalidResponse(f"{field} is not a string: {value!r}")
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        raise NeighborhueInvalidResponse(f"{field} is not a datetime: {value!r}")
    return dt_util.as_utc(parsed)


@dataclass(frozen=True)
class Neighborhood:
    """One neighbourhood's state for one colour-day, fully normalised."""

    id: str
    name: str | None
    timezone: str
    rotation_hour: int
    hex: str
    rgb: list[int]
    hsl: list[int]
    color_name: str | None
    palette: str | None
    rotated_at: datetime
    next_rotation_at: datetime
    seconds_until_rotation: int
    day_index: int

    @classmethod
    def from_json(cls, data: Any, expected_id: str) -> Neighborhood:
        """Build from a decoded API response, validating strictly."""
        if not isinstance(data, dict):
            raise NeighborhueInvalidResponse(f"body is not an object: {type(data)}")

        got_id = data.get("id")
        if not isinstance(got_id, str) or got_id.lower() != expected_id.lower():
            raise NeighborhueInvalidResponse(
                f"response id {got_id!r} does not match requested {expected_id!r}"
            )

        color = data.get("color")
        if not isinstance(color, dict):
            raise NeighborhueInvalidResponse(f"color is not an object: {color!r}")

        hex_value = color.get("hex")
        if not isinstance(hex_value, str) or not HEX_RE.match(hex_value):
            raise NeighborhueInvalidResponse(f"color.hex is invalid: {hex_value!r}")

        timezone = data.get("timezone")
        if not isinstance(timezone, str):
            raise NeighborhueInvalidResponse(f"timezone is invalid: {timezone!r}")

        return cls(
            id=got_id.lower(),
            name=_optional_str(data.get("name"), "name"),
            timezone=timezone,
            rotation_hour=_require_int(data.get("rotation_hour"), "rotation_hour"),
            hex=hex_value.upper(),
            rgb=_require_triple(color.get("rgb"), "color.rgb"),
            hsl=_require_triple(color.get("hsl"), "color.hsl"),
            color_name=_optional_str(color.get("name"), "color.name"),
            palette=_optional_str(data.get("palette"), "palette"),
            rotated_at=_require_datetime(data.get("rotated_at"), "rotated_at"),
            next_rotation_at=_require_datetime(
                data.get("next_rotation_at"), "next_rotation_at"
            ),
            seconds_until_rotation=_require_int(
                data.get("seconds_until_rotation"), "seconds_until_rotation"
            ),
            day_index=_require_int(data.get("day_index"), "day_index"),
        )

    def as_dict(self) -> dict[str, Any]:
        """Serialise for the Store. Datetimes become ISO strings."""
        data = asdict(self)
        data["rotated_at"] = self.rotated_at.isoformat()
        data["next_rotation_at"] = self.next_rotation_at.isoformat()
        return data

    @classmethod
    def from_dict(cls, data: Any) -> Neighborhood:
        """Rebuild from a Store document, validating as strictly as from_json."""
        if not isinstance(data, dict):
            raise NeighborhueInvalidResponse("stored payload is not an object")
        hex_value = data.get("hex")
        if not isinstance(hex_value, str) or not HEX_RE.match(hex_value):
            raise NeighborhueInvalidResponse(f"stored hex is invalid: {hex_value!r}")
        neighborhood_id = data.get("id")
        if not isinstance(neighborhood_id, str):
            raise NeighborhueInvalidResponse("stored id is invalid")
        timezone = data.get("timezone")
        if not isinstance(timezone, str):
            raise NeighborhueInvalidResponse("stored timezone is invalid")
        return cls(
            id=neighborhood_id.lower(),
            name=_optional_str(data.get("name"), "name"),
            timezone=timezone,
            rotation_hour=_require_int(data.get("rotation_hour"), "rotation_hour"),
            hex=hex_value.upper(),
            rgb=_require_triple(data.get("rgb"), "rgb"),
            hsl=_require_triple(data.get("hsl"), "hsl"),
            color_name=_optional_str(data.get("color_name"), "color_name"),
            palette=_optional_str(data.get("palette"), "palette"),
            rotated_at=_require_datetime(data.get("rotated_at"), "rotated_at"),
            next_rotation_at=_require_datetime(
                data.get("next_rotation_at"), "next_rotation_at"
            ),
            seconds_until_rotation=_require_int(
                data.get("seconds_until_rotation"), "seconds_until_rotation"
            ),
            day_index=_require_int(data.get("day_index"), "day_index"),
        )


def _optional_str(value: Any, field: str) -> str | None:
    if value is None or isinstance(value, str):
        return value
    raise NeighborhueInvalidResponse(f"{field} is not a string or null: {value!r}")


@dataclass(frozen=True)
class Fetched:
    """A 200 carrying a fresh, validated payload."""

    neighborhood: Neighborhood
    etag: str | None


@dataclass(frozen=True)
class NotModified:
    """A 304. Carries no body; the caller must already hold a payload."""

    etag: str | None


class NeighborhueClient:
    """Thin async client for the one endpoint the integration uses."""

    def __init__(
        self, session: aiohttp.ClientSession, base_url: str, user_agent: str
    ) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._user_agent = user_agent

    async def async_get_neighborhood(
        self,
        neighborhood_id: str,
        *,
        etag: str | None = None,
        no_cache: bool = False,
    ) -> Fetched | NotModified:
        """Fetch one neighbourhood.

        The id must already be lowercased — the upstream path segment is
        case-sensitive and an uppercase UUID returns 404.
        """
        url = f"{self._base_url}/v1/neighborhoods/{neighborhood_id}"
        headers = {"User-Agent": self._user_agent, "Accept": "application/json"}
        if etag:
            headers["If-None-Match"] = etag
        if no_cache:
            headers["Cache-Control"] = "no-cache"

        try:
            response = await self._session.get(
                url, headers=headers, timeout=REQUEST_TIMEOUT, allow_redirects=True
            )
        except TimeoutError as err:
            raise NeighborhueConnectionError(f"timeout fetching {url}") from err
        except aiohttp.ClientError as err:
            raise NeighborhueConnectionError(f"transport error fetching {url}") from err

        expected_host = URL(self._base_url).host
        if response.url.host != expected_host:
            raise NeighborhueConnectionError(
                f"redirected off-host: {response.url.host} != {expected_host}"
            )

        if response.status == 304:
            return NotModified(etag=response.headers.get("ETag", etag))

        if response.status in (429, 503):
            raise NeighborhueRateLimited(
                f"rate limited ({response.status})",
                retry_after=_parse_retry_after(response.headers.get("Retry-After")),
            )

        if response.status == 404:
            if await _is_confirmed_not_found(response):
                raise NeighborhoodNotFound(f"neighborhood {neighborhood_id} not found")
            raise NeighborhueConnectionError("unconfirmed 404 (proxy or CDN)")

        if response.status != 200:
            raise NeighborhueConnectionError(f"unexpected status {response.status}")

        raw = await response.content.read(MAX_BODY_BYTES + 1)
        if len(raw) > MAX_BODY_BYTES:
            raise NeighborhueInvalidResponse("response body exceeds 64 KiB")

        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as err:
            raise NeighborhueInvalidResponse("response body is not JSON") from err

        return Fetched(
            neighborhood=Neighborhood.from_json(data, neighborhood_id),
            etag=response.headers.get("ETag"),
        )


def _parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


async def _is_confirmed_not_found(response: aiohttp.ClientResponse) -> bool:
    """True only when the 404 body is JSON with error == neighborhood_not_found."""
    try:
        raw = await response.content.read(MAX_BODY_BYTES + 1)
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError, aiohttp.ClientError):
        return False
    return isinstance(data, dict) and data.get("error") == "neighborhood_not_found"
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_api.py -v`
Expected: all PASS. Common first failures:
- `test_sends_if_none_match_only_when_given` — `aioclient_mock.mock_calls` entries are `(method, url, data, headers)`; index `[3]` is the headers dict.
- Oversized-body test — `read(n)` returns at most `n` bytes, so read `MAX_BODY_BYTES + 1` and compare with `>`.

- [ ] **Step 5: Commit**

```bash
git add custom_components/neighborhue/api.py tests/test_api.py
git commit -m "feat: add Neighborhue API client and data model"
```

---

### Task 3: Coordinator — fetch, failure taxonomy, retain-on-failure

**Files:**
- Create: `custom_components/neighborhue/coordinator.py`
- Test: `tests/test_coordinator.py`

**Interfaces:**
- Consumes: everything `api.py` produces; `const.NOT_FOUND_THRESHOLD`, `NOT_FOUND_MIN_SPAN`, `LOGGER`, `DOMAIN`.
- Produces: `NeighborhueCoordinator(hass, entry, client, neighborhood_id, safety_interval)` — a `DataUpdateCoordinator[Neighborhood]` with public attributes `neighborhood_id: str`, `last_http_ok: datetime | None`, `consecutive_failures: int`, `first_failure_at: datetime | None`, `last_error: str | None`, `serving_retained: bool`, `retained_source: str | None`, and method `_async_update_data() -> Neighborhood`.

This task uses a fixed `update_interval` (the safety interval). Task 4 replaces that with rotation-anchored scheduling. Read spec §7.2 and §7.3 first — the failure table there is normative.

The single most important rule: **retain on anything that is not a confirmed deletion.** The `except` clauses must be total, including a bare `except Exception`, because the whole point is that no unexpected error can blank the entities.

- [ ] **Step 1: Write the failing tests**

`tests/test_coordinator.py`:
```python
"""Coordinator failure-policy tests."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from custom_components.neighborhue.api import (
    NeighborhueClient,
    NeighborhueConnectionError,
    NeighborhueInvalidResponse,
    NeighborhoodNotFound,
)
from custom_components.neighborhue.const import DOMAIN
from custom_components.neighborhue.coordinator import NeighborhueCoordinator
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.test_api import BASE, PAYLOAD, URL, UUID

SAFETY = timedelta(hours=6)


def build(hass: HomeAssistant) -> NeighborhueCoordinator:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, data={})
    entry.add_to_hass(hass)
    client = NeighborhueClient(async_get_clientsession(hass), BASE, "neighborhue-ha/test")
    return NeighborhueCoordinator(hass, entry, client, UUID, SAFETY)


async def test_first_success_populates_data(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD, headers={"ETag": 'W/"a"'})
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
    aioclient_mock.get(URL, json=PAYLOAD)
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


async def test_last_http_ok_does_not_advance_on_failure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """`last_updated` must reflect http_ok, never the retained-return path."""
    aioclient_mock.get(URL, json=PAYLOAD)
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
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD, headers={"ETag": 'W/"a"'})
    coordinator = build(hass)
    await coordinator.async_refresh()
    first = coordinator.last_http_ok

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=304, text="", headers={"ETag": 'W/"a"'})
    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"
    assert coordinator.serving_retained is False
    assert coordinator.last_http_ok >= first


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
    aioclient_mock.get(URL, json=PAYLOAD, headers={"ETag": 'W/"a"'})
    coordinator = build(hass)

    await coordinator.async_refresh()
    assert "If-None-Match" not in aioclient_mock.mock_calls[0][3]

    await coordinator.async_refresh()
    assert aioclient_mock.mock_calls[-1][3]["If-None-Match"] == 'W/"a"'


async def test_transient_404_retains_and_does_not_blank_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A 45-second upstream route flap must not take the colour away."""
    aioclient_mock.get(URL, json=PAYLOAD)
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
    aioclient_mock.get(URL, json=PAYLOAD)
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})

    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True  # count reached but span has not

    freezer.tick(timedelta(hours=1, minutes=1))
    await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert isinstance(coordinator.last_exception, UpdateFailed)


async def test_success_resets_the_404_counter(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD)
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    await coordinator.async_refresh()
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=PAYLOAD)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    freezer.tick(timedelta(hours=2))
    await coordinator.async_refresh()

    # Counter restarted, so one 404 after a success is not definitive.
    assert coordinator.last_update_success is True


async def test_first_failure_logs_warning_then_debug(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Retention must not look like health in the log."""
    aioclient_mock.get(URL, json=PAYLOAD)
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_coordinator.py -v`
Expected: `ModuleNotFoundError: custom_components.neighborhue.coordinator`.

- [ ] **Step 3: Implement `coordinator.py`**

```python
"""Coordinator for the Neighborhue integration."""

from __future__ import annotations

from datetime import timedelta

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
        self.last_http_ok = None
        self.consecutive_failures = 0
        self.first_failure_at = None
        self.last_error: str | None = None
        self.serving_retained = False
        self.retained_source: str | None = None

        self._not_found_count = 0
        self._not_found_since = None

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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_coordinator.py -v`
Expected: all PASS. Note `aioclient_mock.clear_requests()` also wipes `mock_calls`, so any test asserting on call history must not call it beforehand.

- [ ] **Step 5: Commit**

```bash
git add custom_components/neighborhue/coordinator.py tests/test_coordinator.py
git commit -m "feat: add coordinator with retain-on-failure and 404 threshold"
```

---

### Task 4: Coordinator — rotation-anchored scheduling and backoff

**Files:**
- Modify: `custom_components/neighborhue/coordinator.py`
- Test: `tests/test_scheduling.py`

**Interfaces:**
- Consumes: Task 3's coordinator; `const.MIN_UPDATE_INTERVAL`, `ROTATION_OFFSET_MIN`, `ROTATION_OFFSET_SPAN`, `ROTATION_RETRY_LADDER`, `ROTATION_RETRY_MAX_ATTEMPTS`, `BACKOFF_LADDER`, `BACKOFF_GIVE_UP_AFTER`.
- Produces: on `NeighborhueCoordinator` — `rotation_offset: int` (seconds, deterministic per neighbourhood) and correct `update_interval` reassignment after every refresh.

Read spec §7.1 before writing. The core insight: `_schedule_refresh()` reads `update_interval` at call time from `_async_refresh`'s `finally` block, so reassigning it at the end of `_async_update_data` is picked up by the very next reschedule. **Do not add an `async_track_point_in_utc_time` timer here** — it would bypass `pref_disable_polling` and the subscriber gate, and every test reaching a successful fetch would fail teardown on a lingering timer.

- [ ] **Step 1: Write the failing tests**

`tests/test_scheduling.py`:
```python
"""Rotation-anchored scheduling and backoff."""

from __future__ import annotations

from datetime import timedelta

from custom_components.neighborhue.const import MIN_UPDATE_INTERVAL
from homeassistant.core import HomeAssistant

from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.test_api import PAYLOAD, URL, UUID
from tests.test_coordinator import SAFETY, build


def payload_with(seconds: int, day_index: int = 9692, **extra) -> dict:
    """A payload whose rotation is `seconds` away."""
    return {**PAYLOAD, "seconds_until_rotation": seconds, "day_index": day_index, **extra}


async def test_offset_is_deterministic_and_in_range(hass: HomeAssistant) -> None:
    """A stable per-day offset keeps recorder history aligned across days."""
    first = build(hass).rotation_offset
    second = build(hass).rotation_offset
    assert first == second
    assert 5 <= first <= 25


async def test_far_rotation_clamps_to_the_safety_interval(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=payload_with(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()
    assert coordinator.update_interval == SAFETY


async def test_near_rotation_lands_on_the_rotation_instant(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The final hop before rotation is the rotation itself, plus the offset."""
    aioclient_mock.get(URL, json=payload_with(2 * 3600))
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
        json=payload_with(600, next_rotation_at="2099-01-01T00:00:00.000Z"),
    )
    coordinator = build(hass)
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(
        seconds=600 + coordinator.rotation_offset
    )


async def test_past_rotation_never_produces_a_hot_loop(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=payload_with(-5000))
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
    aioclient_mock.get(URL, json=payload_with(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()
    original = coordinator.data

    # Move past the rotation; the edge still serves the old colour-day.
    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=payload_with(-60, day_index=9692))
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
    aioclient_mock.get(URL, json=payload_with(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.get(URL, json=payload_with(-60, day_index=9692))
    await coordinator.async_refresh()
    await coordinator.async_refresh()

    # The first retry after detecting staleness must force revalidation.
    assert aioclient_mock.mock_calls[-1][3]["Cache-Control"] == "no-cache"


async def test_new_day_clears_the_retry_state(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    aioclient_mock.get(URL, json=payload_with(30, day_index=9692))
    coordinator = build(hass)
    await coordinator.async_refresh()

    freezer.tick(timedelta(seconds=90))
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=payload_with(-60, day_index=9692))
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=payload_with(86400, day_index=9693, **{
        "color": {**PAYLOAD["color"], "hex": "#00FF00"},
    }))
    await coordinator.async_refresh()

    assert coordinator.data.day_index == 9693
    assert coordinator.data.hex == "#00FF00"
    assert coordinator.update_interval == SAFETY


async def test_backoff_ladder_is_jittered_and_capped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=payload_with(20 * 3600))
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


async def test_recovery_restores_rotation_scheduling(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=payload_with(20 * 3600))
    coordinator = build(hass)
    await coordinator.async_refresh()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")
    await coordinator.async_refresh()
    assert coordinator.update_interval < SAFETY

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=payload_with(20 * 3600))
    await coordinator.async_refresh()
    assert coordinator.update_interval == SAFETY
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_scheduling.py -v`
Expected: `AttributeError: 'NeighborhueCoordinator' object has no attribute 'rotation_offset'`.

- [ ] **Step 3: Add scheduling to `coordinator.py`**

Add to the imports:
```python
import random

from .const import (
    BACKOFF_GIVE_UP_AFTER,
    BACKOFF_LADDER,
    MIN_UPDATE_INTERVAL,
    ROTATION_OFFSET_MIN,
    ROTATION_OFFSET_SPAN,
    ROTATION_RETRY_LADDER,
    ROTATION_RETRY_MAX_ATTEMPTS,
)
```

Add to `__init__`, after `self.neighborhood_id = neighborhood_id`:
```python
        # Deterministic per-neighbourhood offset, so the daily state change
        # lands at the same sub-minute mark every day while still spreading
        # the herd across the id space. Never redrawn.
        self.rotation_offset = ROTATION_OFFSET_MIN + (
            int(neighborhood_id.replace("-", ""), 16) % ROTATION_OFFSET_SPAN
        )
        self._rotation_retries = 0
```

Change the fetch call in `_async_update_data` to pass `no_cache`:
```python
            result = await self._client.async_get_neighborhood(
                self.neighborhood_id, etag=etag, no_cache=self._rotation_retries > 0
            )
```

Replace the tail of `_async_update_data` (from `assert isinstance(result, Fetched)`) with:
```python
        assert isinstance(result, Fetched)
        self._etag = result.etag
        self._note_http_ok()
        fresh = result.neighborhood

        if self._is_stale_colour_day(fresh):
            # The edge is still serving the previous colour-day (upstream sets
            # max-age=60 with stale-while-revalidate=60, so a body up to 120 s
            # old is legitimate). Committing this would emit an attribute-only
            # state change, which a bare `platform: state` trigger fires on.
            self._rotation_retries += 1
            self._schedule_rotation_retry()
            assert self._retained is not None
            return self._retained

        self._rotation_retries = 0
        self._retained = fresh
        self.retained_source = "network"
        self._schedule_from(fresh)
        return fresh
```

Also update the `NotModified` branch to reschedule, replacing `return self._retained` with:
```python
            self._schedule_from(self._retained)
            return self._retained
```

Add these methods:
```python
    def _is_stale_colour_day(self, fresh: Neighborhood) -> bool:
        """True when we are past the rotation but got the previous colour-day."""
        if self._retained is None:
            return False
        if fresh.day_index != self._retained.day_index:
            return False
        if self._rotation_retries >= ROTATION_RETRY_MAX_ATTEMPTS:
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
        self.update_interval = timedelta(seconds=base * random.uniform(0.5, 1.5))
```

Finally, call `self._schedule_backoff()` in `_handle_failure`, immediately before the `if self._retained is None:` check.

- [ ] **Step 4: Run the full suite**

Run: `python -m pytest tests/ -v`
Expected: all PASS, including Task 3's tests. If `test_stale_cache_at_rotation_uses_the_retry_ladder` fails on the identity assertion, `_is_stale_colour_day` is returning False — check that `_retained.next_rotation_at` is genuinely in the past under the frozen clock.

- [ ] **Step 5: Commit**

```bash
git add custom_components/neighborhue/coordinator.py tests/test_scheduling.py
git commit -m "feat: anchor coordinator refresh on the rotation with jittered backoff"
```

---

### Task 5: Coordinator — `Store` persistence

**Files:**
- Modify: `custom_components/neighborhue/coordinator.py`
- Test: `tests/test_storage.py`

**Interfaces:**
- Consumes: Task 4's coordinator; `const.STORAGE_VERSION`, `MAX_RESTORE_AGE`.
- Produces: `NeighborhueCoordinator(hass, entry, client, neighborhood_id, safety_interval)` now constructs its own per-entry `Store`; new members `last_event_hex: str | None`, `last_event_day_index: int | None`, `async_remove_store() -> None`, and an overridden `async_shutdown()`.

Read spec §7.4. Two rules dominate:

1. **`_async_setup` must never raise.** Any exception escaping it — including `UpdateFailed` and every `aiohttp` error — is swallowed by core's `__wrap_async_setup`, which then *skips the fetch entirely* and converts the entry straight to `ConfigEntryNotReady`/`SETUP_RETRY`. That is precisely the failure this persistence exists to prevent.
2. **The Store key is per entry.** A single shared key lets two neighbourhoods overwrite each other, and on a cold start both restore the same payload — one neighbourhood's lights come up in the other's colour with no error anywhere.

- [ ] **Step 1: Write the failing tests**

`tests/test_storage.py`:
```python
"""Store persistence: restore, age gating, isolation, and cleanup."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from custom_components.neighborhue.const import DOMAIN, STORAGE_VERSION
from custom_components.neighborhue.coordinator import NeighborhueCoordinator
from custom_components.neighborhue.api import NeighborhueClient
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.test_api import BASE, PAYLOAD, URL, UUID
from tests.test_coordinator import SAFETY

OTHER_UUID = "11111111-2222-4333-8444-555555555555"


def build_with_entry(
    hass: HomeAssistant, entry: MockConfigEntry, uuid: str = UUID
) -> NeighborhueCoordinator:
    client = NeighborhueClient(async_get_clientsession(hass), BASE, "neighborhue-ha/test")
    return NeighborhueCoordinator(hass, entry, client, uuid, SAFETY)


def storage_doc(uuid: str, fetched_at: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": f"{DOMAIN}.{uuid}-entry",
        "data": {
            "neighborhood_id": uuid,
            "fetched_at": fetched_at,
            "last_event_hex": payload["color"]["hex"].upper(),
            "last_event_day_index": payload["day_index"],
            "payload": {
                "id": uuid,
                "name": payload["name"],
                "timezone": payload["timezone"],
                "rotation_hour": payload["rotation_hour"],
                "hex": payload["color"]["hex"].upper(),
                "rgb": payload["color"]["rgb"],
                "hsl": payload["color"]["hsl"],
                "color_name": payload["color"]["name"],
                "palette": payload["palette"],
                "rotated_at": payload["rotated_at"],
                "next_rotation_at": payload["next_rotation_at"],
                "seconds_until_rotation": payload["seconds_until_rotation"],
                "day_index": payload["day_index"],
            },
        },
    }


async def test_successful_fetch_persists(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=PAYLOAD)

    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    await coordinator.async_shutdown()

    stored = hass_storage[f"{DOMAIN}.entry1"]["data"]
    assert stored["neighborhood_id"] == UUID
    assert stored["payload"]["hex"] == "#E4572E"


async def test_cold_start_during_outage_serves_the_stored_payload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """The whole point: entities must come up populated, not SETUP_RETRY."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    doc = storage_doc(UUID, dt_util.utcnow().isoformat(), PAYLOAD)
    doc["key"] = f"{DOMAIN}.entry1"
    hass_storage[f"{DOMAIN}.entry1"] = doc

    aioclient_mock.get(URL, status=500, text="boom")
    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"
    assert coordinator.retained_source == "store"


async def test_payload_older_than_the_age_gate_is_discarded(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """A three-week-old colour must not be served as a confident value."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    old = (dt_util.utcnow() - timedelta(days=21)).isoformat()
    doc = storage_doc(UUID, old, PAYLOAD)
    doc["key"] = f"{DOMAIN}.entry1"
    hass_storage[f"{DOMAIN}.entry1"] = doc

    aioclient_mock.get(URL, status=500, text="boom")
    coordinator = build_with_entry(hass, entry)
    await coordinator.async_refresh()

    assert coordinator.last_update_success is False


async def test_payload_for_a_different_neighborhood_is_discarded(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """Guards a hand-edited or half-migrated .storage file."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    doc = storage_doc(OTHER_UUID, dt_util.utcnow().isoformat(), PAYLOAD)
    doc["key"] = f"{DOMAIN}.entry1"
    hass_storage[f"{DOMAIN}.entry1"] = doc

    aioclient_mock.get(URL, status=500, text="boom")
    coordinator = build_with_entry(hass, entry)
    await coordinator.async_refresh()

    assert coordinator.last_update_success is False


async def test_corrupt_storage_degrades_gracefully(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """_async_setup must never raise — a raise becomes SETUP_RETRY with no entities."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    hass_storage[f"{DOMAIN}.entry1"] = {
        "version": STORAGE_VERSION,
        "key": f"{DOMAIN}.entry1",
        "data": {"neighborhood_id": UUID, "payload": {"hex": "banana"}},
    }

    aioclient_mock.get(URL, json=PAYLOAD)
    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.hex == "#E4572E"


async def test_two_entries_do_not_share_storage(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """A shared key would put one neighbourhood's colour on the other's lights."""
    entry_a = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="a", data={})
    entry_b = MockConfigEntry(domain=DOMAIN, unique_id=OTHER_UUID, entry_id="b", data={})
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)

    other_url = f"{BASE}/v1/neighborhoods/{OTHER_UUID}"
    aioclient_mock.get(URL, json=PAYLOAD)
    aioclient_mock.get(
        other_url,
        json={
            **PAYLOAD,
            "id": OTHER_UUID,
            "color": {**PAYLOAD["color"], "hex": "#00FF00"},
        },
    )

    coord_a = build_with_entry(hass, entry_a, UUID)
    coord_b = build_with_entry(hass, entry_b, OTHER_UUID)
    await coord_a.async_config_entry_first_refresh()
    await coord_b.async_config_entry_first_refresh()
    await coord_a.async_shutdown()
    await coord_b.async_shutdown()

    assert hass_storage[f"{DOMAIN}.a"]["data"]["payload"]["hex"] == "#E4572E"
    assert hass_storage[f"{DOMAIN}.b"]["data"]["payload"]["hex"] == "#00FF00"


async def test_remove_store_deletes_the_file(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """A pending delayed save must not resurrect the file after removal."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=PAYLOAD)

    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    await coordinator.async_remove_store()

    assert f"{DOMAIN}.entry1" not in hass_storage


async def test_unchanged_payload_is_not_rewritten(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """304s and retained no-ops must cost nothing on an SD card."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=UUID, entry_id="entry1", data={})
    entry.add_to_hass(hass)
    aioclient_mock.get(URL, json=PAYLOAD)

    coordinator = build_with_entry(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    await coordinator.async_shutdown()
    first = hass_storage[f"{DOMAIN}.entry1"]["data"]["fetched_at"]

    for _ in range(5):
        await coordinator.async_refresh()
    await coordinator.async_shutdown()

    assert hass_storage[f"{DOMAIN}.entry1"]["data"]["fetched_at"] == first
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_storage.py -v`
Expected: `AttributeError: 'NeighborhueCoordinator' object has no attribute 'async_remove_store'`.

- [ ] **Step 3: Add persistence to `coordinator.py`**

Add imports:
```python
from typing import Any

from homeassistant.helpers.storage import Store

from .const import MAX_RESTORE_AGE, STORAGE_VERSION

SAVE_DELAY = 30
```

Add to `__init__`:
```python
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._persisted_signature: tuple[int, str, str | None] | None = None
        self.last_event_hex: str | None = None
        self.last_event_day_index: int | None = None
```

Add the setup hook and persistence helpers:
```python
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

        neighborhood = Neighborhood.from_dict(stored.get("payload"))

        age = dt_util.utcnow() - neighborhood.rotated_at
        if age > MAX_RESTORE_AGE:
            LOGGER.debug("Stored colour is %s old; discarding", age)
            return

        self._retained = neighborhood
        self.retained_source = "store"
        self.last_http_ok = dt_util.as_utc(fetched_at)
        self.last_event_hex = stored.get("last_event_hex")
        self.last_event_day_index = stored.get("last_event_day_index")
        self._persisted_signature = self._signature(neighborhood)

    @staticmethod
    def _signature(neighborhood: Neighborhood) -> tuple[int, str, str | None]:
        return (neighborhood.day_index, neighborhood.hex, neighborhood.palette)

    def _persist(self) -> None:
        """Queue a delayed save, but only when something actually changed."""
        if self._retained is None:
            return
        signature = self._signature(self._retained)
        if signature == self._persisted_signature:
            return
        self._persisted_signature = signature

        payload = self._retained.as_dict()
        stamp = (self.last_http_ok or dt_util.utcnow()).isoformat()
        self._store.async_delay_save(
            lambda: {
                "neighborhood_id": self.neighborhood_id,
                "fetched_at": stamp,
                "last_event_hex": self.last_event_hex,
                "last_event_day_index": self.last_event_day_index,
                "payload": payload,
            },
            SAVE_DELAY,
        )

    async def async_shutdown(self) -> None:
        """Flush any pending save before teardown."""
        await super().async_shutdown()
        await self._store.async_save_delayed_data()

    async def async_remove_store(self) -> None:
        """Delete the persisted payload.

        The pending delayed save is dropped first; otherwise it would fire after
        async_remove() and recreate the file, and re-adding the same
        neighbourhood later would restore a pre-deletion colour.
        """
        self._store.async_delay_save(lambda: None, 0)
        await self._store.async_remove()
```

Call `self._persist()` at the end of the `Fetched` branch in `_async_update_data`, immediately after `self._schedule_from(fresh)`.

Verify `Store.async_save_delayed_data` exists in your target HA version; if it does not, use `await self._store.async_save(self._store._data)` equivalent or call `_persist` then `await self._store.async_save(...)` directly. Prefer the public API.

- [ ] **Step 4: Run the full suite**

Run: `python -m pytest tests/ -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add custom_components/neighborhue/coordinator.py tests/test_storage.py
git commit -m "feat: persist last-known-good colour per config entry"
```

---

### Task 6: Config flow, options flow, and translations

**Files:**
- Create: `custom_components/neighborhue/config_flow.py`, `custom_components/neighborhue/translations/en.json`
- Modify: `custom_components/neighborhue/manifest.json` (add `"config_flow": true`)
- Test: `tests/test_config_flow.py`

**Interfaces:**
- Consumes: `api.NeighborhueClient` and its exceptions; `const.*`.
- Produces: `NeighborhueConfigFlow` with `async_step_user`, `async_step_reconfigure`, and a static `async_get_options_flow`; module function `extract_uuid(value: str) -> str | None`.

Read spec §8. `config_flow: true` goes into the manifest in **alphabetical position** — after `codeowners`, before `documentation`.

- [ ] **Step 1: Write the failing tests**

`tests/test_config_flow.py`:
```python
"""Config flow, id normalisation, options and reconfigure."""

from __future__ import annotations

import pytest

from custom_components.neighborhue.config_flow import extract_uuid
from custom_components.neighborhue.const import (
    CONF_BASE_URL,
    CONF_NEIGHBORHOOD_ID,
    CONF_SAFETY_INTERVAL,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.test_api import PAYLOAD, URL, UUID


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (UUID, UUID),
        (UUID.upper(), UUID),
        (f"  {UUID}  ", UUID),
        (f"https://neighborhue.app/n/{UUID}", UUID),
        (f"https://api.neighborhue.app/v1/neighborhoods/{UUID}", UUID),
        (f"https://neighborhue.app/n/{UUID}?utm=x#frag", UUID),
        (f"https://neighborhue.app/n/{UUID}/", UUID),
        ("not-a-uuid", None),
        ("", None),
        ("6e2cd395-4d85-4ee5-9eca-f4739b4b68c", None),  # 31 hex chars
        (f"{UUID} and 11111111-2222-4333-8444-555555555555", None),  # ambiguous
    ],
)
def test_extract_uuid(raw: str, expected: str | None) -> None:
    assert extract_uuid(raw) == expected


async def test_user_flow_creates_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Sunset Hill"
    assert result["data"][CONF_NEIGHBORHOOD_ID] == UUID
    assert result["result"].unique_id == UUID


async def test_uppercase_uuid_is_normalised_and_succeeds(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The upstream path segment is case-sensitive; uppercase would 404."""
    aioclient_mock.get(URL, json=PAYLOAD)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID.upper()}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_NEIGHBORHOOD_ID] == UUID


async def test_null_name_falls_back_to_a_readable_title(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The live demo neighbourhood has name: null."""
    aioclient_mock.get(URL, json={**PAYLOAD, "name": None})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["title"] == f"Neighborhue {UUID[:8]}"


async def test_name_override_wins(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json=PAYLOAD)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID, "name": "Home Block"}
    )
    assert result["title"] == "Home Block"


@pytest.mark.parametrize(
    ("mock", "user_input", "error"),
    [
        ({"json": PAYLOAD}, {CONF_NEIGHBORHOOD_ID: "nonsense"}, "invalid_id"),
        (
            {"status": 404, "json": {"error": "neighborhood_not_found"}},
            {CONF_NEIGHBORHOOD_ID: UUID},
            "neighborhood_not_found",
        ),
        ({"exc": TimeoutError()}, {CONF_NEIGHBORHOOD_ID: UUID}, "cannot_connect"),
        ({"status": 500, "text": "boom"}, {CONF_NEIGHBORHOOD_ID: UUID}, "cannot_connect"),
        ({"text": "<html>"}, {CONF_NEIGHBORHOOD_ID: UUID}, "unknown"),
    ],
)
async def test_error_paths_then_recovery(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock: dict,
    user_input: dict,
    error: str,
) -> None:
    aioclient_mock.get(URL, **mock)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    # The form must remain usable after an error.
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=PAYLOAD)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_duplicate_aborts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id=UUID, data={}).add_to_hass(hass)
    aioclient_mock.get(URL, json=PAYLOAD)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NEIGHBORHOOD_ID: UUID}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options_flow_updates_the_interval(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UUID, data={CONF_NEIGHBORHOOD_ID: UUID}
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SAFETY_INTERVAL: 60}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_SAFETY_INTERVAL] == 60


async def test_translation_keys_exist_for_every_error_and_abort() -> None:
    """hassfest does not cross-check emitted keys; a miss shows a raw key in the UI."""
    import json
    from pathlib import Path

    path = (
        Path(__file__).parent.parent
        / "custom_components/neighborhue/translations/en.json"
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    errors = data["config"]["error"]
    for key in ("invalid_id", "cannot_connect", "neighborhood_not_found", "unknown"):
        assert key in errors
    aborts = data["config"]["abort"]
    for key in ("already_configured", "reconfigure_successful", "unique_id_mismatch"):
        assert key in aborts
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_config_flow.py -v`
Expected: `ModuleNotFoundError: custom_components.neighborhue.config_flow`.

- [ ] **Step 3: Implement `config_flow.py`**

```python
"""Config flow for Neighborhue."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    NeighborhoodNotFound,
    NeighborhueClient,
    NeighborhueConnectionError,
)
from .const import (
    CONF_BASE_URL,
    CONF_NEIGHBORHOOD_ID,
    CONF_SAFETY_INTERVAL,
    DEFAULT_BASE_URL,
    DEFAULT_SAFETY_INTERVAL_MINUTES,
    DOMAIN,
    MIN_SAFETY_INTERVAL_MINUTES,
)

UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def extract_uuid(value: str) -> str | None:
    """Pull a canonical UUID out of a bare id or a pasted URL.

    Any UUID version is accepted; upstream may change generators. The result is
    lowercased because the upstream path segment is case-sensitive and an
    uppercase id returns 404.
    """
    matches = {match.group(0).lower() for match in UUID_RE.finditer(value or "")}
    if len(matches) != 1:
        return None
    return matches.pop()


class NeighborhueConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the Neighborhue config flow."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a neighbourhood by id or pasted URL."""
        errors: dict[str, str] = {}

        if user_input is not None:
            neighborhood_id = extract_uuid(user_input.get(CONF_NEIGHBORHOOD_ID, ""))
            if neighborhood_id is None:
                errors["base"] = "invalid_id"
            else:
                base_url = user_input.get(CONF_BASE_URL) or DEFAULT_BASE_URL
                base_url = base_url.strip().rstrip("/")
                override = (user_input.get("name") or "").strip()

                await self.async_set_unique_id(neighborhood_id)
                self._abort_if_unique_id_configured()

                name, error = await self._async_validate(neighborhood_id, base_url)
                if error:
                    errors["base"] = error
                else:
                    return self.async_create_entry(
                        title=override or name or f"Neighborhue {neighborhood_id[:8]}",
                        data={
                            CONF_NEIGHBORHOOD_ID: neighborhood_id,
                            CONF_BASE_URL: base_url,
                            "name": override or None,
                        },
                    )

        schema: dict[Any, Any] = {vol.Required(CONF_NEIGHBORHOOD_ID): str}
        schema[vol.Optional("name")] = str
        if self.show_advanced_options:
            schema[vol.Optional(CONF_BASE_URL, default=DEFAULT_BASE_URL)] = str

        return self.async_show_form(
            step_id="user", data_schema=vol.Schema(schema), errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the friendly name or base URL of an existing entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            neighborhood_id = extract_uuid(user_input.get(CONF_NEIGHBORHOOD_ID, ""))
            if neighborhood_id is None:
                errors["base"] = "invalid_id"
            else:
                await self.async_set_unique_id(neighborhood_id)
                self._abort_if_unique_id_mismatch()

                base_url = (user_input.get(CONF_BASE_URL) or DEFAULT_BASE_URL).rstrip("/")
                _, error = await self._async_validate(neighborhood_id, base_url)
                if error:
                    errors["base"] = error
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates={
                            CONF_NEIGHBORHOOD_ID: neighborhood_id,
                            CONF_BASE_URL: base_url,
                            "name": (user_input.get("name") or "").strip() or None,
                        },
                    )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_NEIGHBORHOOD_ID,
                        default=entry.data.get(CONF_NEIGHBORHOOD_ID, ""),
                    ): str,
                    vol.Optional("name", default=entry.data.get("name") or ""): str,
                    vol.Optional(
                        CONF_BASE_URL,
                        default=entry.data.get(CONF_BASE_URL, DEFAULT_BASE_URL),
                    ): str,
                }
            ),
            errors=errors,
        )

    async def _async_validate(
        self, neighborhood_id: str, base_url: str
    ) -> tuple[str | None, str | None]:
        """Return (upstream name, error key)."""
        client = NeighborhueClient(
            async_get_clientsession(self.hass), base_url, "neighborhue-ha/config-flow"
        )
        try:
            result = await client.async_get_neighborhood(neighborhood_id)
        except NeighborhoodNotFound:
            return None, "neighborhood_not_found"
        except NeighborhueConnectionError:
            return None, "cannot_connect"
        except Exception:  # noqa: BLE001
            return None, "unknown"
        return getattr(result, "neighborhood", None) and result.neighborhood.name, None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> NeighborhueOptionsFlow:
        return NeighborhueOptionsFlow()


class NeighborhueOptionsFlow(OptionsFlowWithReload):
    """Adjust the safety-net poll interval.

    OptionsFlowWithReload reloads the entry automatically. Do NOT also register
    entry.add_update_listener — core raises ValueError if both are used. And do
    NOT assign self.config_entry: it is a read-only property.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        current = self.config_entry.options.get(
            CONF_SAFETY_INTERVAL, DEFAULT_SAFETY_INTERVAL_MINUTES
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_SAFETY_INTERVAL, default=current): vol.All(
                        vol.Coerce(int), vol.Range(min=MIN_SAFETY_INTERVAL_MINUTES)
                    )
                }
            ),
        )
```

- [ ] **Step 4: Create `translations/en.json`**

No URLs, no HTML, no leading/trailing whitespace — hassfest rejects all three. Every `data_description` key must also exist under `data`.

```json
{
  "config": {
    "step": {
      "user": {
        "title": "Add a neighborhood",
        "description": "Paste your neighborhood ID or its link.",
        "data": {
          "neighborhood_id": "Neighborhood ID or link",
          "name": "Name",
          "base_url": "API base URL"
        },
        "data_description": {
          "neighborhood_id": "The UUID you received when the neighborhood was created. A full link works too.",
          "name": "Optional. Overrides the name reported by the service, and names the device.",
          "base_url": "Only change this if you run your own Neighborhue instance."
        }
      },
      "reconfigure": {
        "title": "Reconfigure neighborhood",
        "data": {
          "neighborhood_id": "Neighborhood ID or link",
          "name": "Name",
          "base_url": "API base URL"
        }
      }
    },
    "error": {
      "invalid_id": "That does not look like a neighborhood ID. Paste the UUID or the full link.",
      "cannot_connect": "Could not reach the Neighborhue service. Check your connection and try again.",
      "neighborhood_not_found": "No neighborhood exists with that ID.",
      "unknown": "The service returned something unexpected. Please try again."
    },
    "abort": {
      "already_configured": "That neighborhood is already set up.",
      "reconfigure_successful": "Neighborhood updated.",
      "unique_id_mismatch": "That ID belongs to a different neighborhood. Add it as a new entry instead."
    }
  },
  "options": {
    "step": {
      "init": {
        "title": "Neighborhue options",
        "data": {
          "safety_interval": "Safety check interval (minutes)"
        },
        "data_description": {
          "safety_interval": "How often to check between rotations. The color is always refreshed at the rotation itself, so this only catches missed updates."
        }
      }
    }
  },
  "entity": {
    "sensor": {
      "color": { "name": "Color" },
      "next_rotation": { "name": "Next rotation" },
      "last_updated": { "name": "Last updated" }
    },
    "binary_sensor": {
      "stale": { "name": "Stale" }
    }
  },
  "device_automation": {
    "trigger_type": {
      "color_changed": "{entity_name} color changed"
    }
  },
  "issues": {
    "stale_color": {
      "title": "Neighborhue color is out of date",
      "description": "Home Assistant has not been able to reach the Neighborhue service for more than 48 hours, so the color shown is old."
    }
  }
}
```

- [ ] **Step 5: Add `config_flow` to the manifest**

Insert `"config_flow": true,` after `"codeowners"` and before `"documentation"` — alphabetical order is enforced.

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest tests/ -v`
Expected: all PASS. If the flow tests error with "Integration neighborhue does not support config flow", the manifest edit was missed or `config_flow.py` failed to import.

- [ ] **Step 7: Commit**

```bash
git add custom_components/neighborhue tests/test_config_flow.py
git commit -m "feat: add config, reconfigure and options flows with translations"
```

---

### Task 7: Entry setup, entity base, and the three sensors

**Files:**
- Modify: `custom_components/neighborhue/__init__.py`, `custom_components/neighborhue/coordinator.py`, `tests/conftest.py`
- Create: `custom_components/neighborhue/entity.py`, `custom_components/neighborhue/sensor.py`, `custom_components/neighborhue/icons.json`
- Test: `tests/test_sensor.py`

**Interfaces:**
- Consumes: `NeighborhueCoordinator`, `NeighborhueClient`, `const.*`.
- Produces:
  - `type NeighborhueConfigEntry = ConfigEntry[NeighborhueCoordinator]`
  - `async_setup_entry`, `async_unload_entry`, `async_remove_entry` in `__init__.py`; `PLATFORMS = [Platform.SENSOR]`
  - `NeighborhueEntity(coordinator, key)` base class in `entity.py`
  - `NeighborhueCoordinator.device_name -> str`
  - `tests/conftest.py::setup_integration(hass, aioclient_mock, payload=None) -> MockConfigEntry`

Read spec §6 in full. The colour sensor's attribute key set is normative and closed: exactly `rgb`, `hsl`, `hex`, `color_name`, `palette`, `day_index`, `rotated_at`, `next_rotation_at` — every key always present, `None` when upstream is null. HA compares attributes by key set *and* value, so a key that is sometimes omitted causes a spurious state change.

- [ ] **Step 1: Add the shared setup helper to `tests/conftest.py`**

Append:
```python
from typing import Any

from custom_components.neighborhue.const import CONF_NEIGHBORHOOD_ID, DOMAIN
from homeassistant.core import HomeAssistant

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker


async def setup_integration(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    payload: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Register a mocked response and bring one config entry to LOADED."""
    from tests.test_api import PAYLOAD, URL, UUID

    aioclient_mock.get(URL, json=payload or PAYLOAD)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UUID,
        entry_id="entry1",
        title="Sunset Hill",
        data={CONF_NEIGHBORHOOD_ID: UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
```

- [ ] **Step 2: Write the failing tests**

`tests/test_sensor.py`:
```python
"""Sensor entities and the state-change contract that history depends on."""

from __future__ import annotations

from datetime import timedelta

from custom_components.neighborhue.const import DOMAIN
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from pytest_homeassistant_custom_component.common import async_capture_events
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.conftest import setup_integration
from tests.test_api import PAYLOAD, URL, UUID

COLOR = "sensor.sunset_hill_color"

EXPECTED_ATTRS = {
    "rgb", "hsl", "hex", "color_name", "palette",
    "day_index", "rotated_at", "next_rotation_at",
}


async def test_color_sensor_state_and_attributes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    state = hass.states.get(COLOR)

    assert state.state == "#E4572E"
    assert state.attributes["rgb"] == [228, 87, 46]
    assert isinstance(state.attributes["rgb"], list)
    assert len(state.attributes["rgb"]) == 3
    assert all(isinstance(v, int) for v in state.attributes["rgb"])
    assert state.attributes["hsl"] == [14, 78, 54]
    assert state.attributes["color_name"] == "Sunset Orange"
    assert state.attributes["day_index"] == 9692


async def test_color_sensor_has_no_volatile_attributes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Anything that changes between polls would break history and state triggers."""
    await setup_integration(hass, aioclient_mock)
    attrs = set(hass.states.get(COLOR).attributes)
    # friendly_name and icon are added by HA itself.
    assert attrs - {"friendly_name", "icon"} == EXPECTED_ATTRS


async def test_null_fields_are_present_as_none(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Omitting a key on one path and emitting it on another fires a false change."""
    payload = {**PAYLOAD, "palette": None}
    payload["color"] = {**PAYLOAD["color"], "name": None}
    await setup_integration(hass, aioclient_mock, payload)

    attrs = hass.states.get(COLOR).attributes
    assert attrs["palette"] is None
    assert attrs["color_name"] is None
    assert set(attrs) - {"friendly_name", "icon"} == EXPECTED_ATTRS


async def test_identical_refresh_emits_no_state_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """THE core requirement: one state object per colour change, not per poll."""
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data

    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    for _ in range(5):
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    assert [e for e in events if e.data["entity_id"] == COLOR] == []


async def test_rotation_emits_exactly_one_state_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data

    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        URL,
        json={
            **PAYLOAD,
            "day_index": 9693,
            "color": {**PAYLOAD["color"], "hex": "#00FF00", "rgb": [0, 255, 0]},
        },
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    changes = [e for e in events if e.data["entity_id"] == COLOR]
    assert len(changes) == 1
    assert hass.states.get(COLOR).state == "#00FF00"
    assert hass.states.get(COLOR).attributes["rgb"] == [0, 255, 0]


async def test_outage_keeps_the_colour_available(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    coordinator = entry.runtime_data

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=500, text="boom")
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(COLOR)
    assert state.state == "#E4572E"
    assert state.attributes["rgb"] == [228, 87, 46]


async def test_next_rotation_sensor(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    state = hass.states.get("sensor.sunset_hill_next_rotation")
    assert state.attributes["device_class"] == "timestamp"
    assert state.state == "2026-07-16T12:00:00+00:00"


async def test_last_updated_is_diagnostic_and_survives_a_hard_failure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A diagnostic that vanishes exactly when you need it is worse than none."""
    entry = await setup_integration(hass, aioclient_mock)
    registry = er.async_get(hass)
    assert (
        registry.async_get("sensor.sunset_hill_last_updated").entity_category
        == er.EntityCategory.DIAGNOSTIC
    )

    coordinator = entry.runtime_data
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404, json={"error": "neighborhood_not_found"})
    coordinator._not_found_count = 99
    coordinator._not_found_since = coordinator._not_found_since or None
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get("sensor.sunset_hill_last_updated").state != STATE_UNAVAILABLE


async def test_device_registry_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})

    assert device is not None
    assert device.name == "Sunset Hill"
    assert device.manufacturer == "Neighborhue"
    assert device.entry_type is dr.DeviceEntryType.SERVICE


async def test_unique_ids_are_stable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    registry = er.async_get(hass)
    assert registry.async_get(COLOR).unique_id == f"{UUID}_color"


async def test_unload_leaves_no_lingering_timers(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """phcc's verify_cleanup fails the test if any timer survives teardown."""
    entry = await setup_integration(hass, aioclient_mock)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(COLOR) is None
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `python -m pytest tests/test_sensor.py -v`
Expected: setup fails — `__init__.py` has no `async_setup_entry`.

- [ ] **Step 4: Add `device_name` to `coordinator.py`**

```python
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
```

- [ ] **Step 5: Implement `__init__.py`**

```python
"""The Neighborhue integration."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform, __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_integration

from .api import NeighborhueClient
from .const import (
    CONF_BASE_URL,
    CONF_NEIGHBORHOOD_ID,
    CONF_SAFETY_INTERVAL,
    DEFAULT_BASE_URL,
    DEFAULT_SAFETY_INTERVAL_MINUTES,
    DOMAIN,
    STORAGE_VERSION,
)
from .coordinator import NeighborhueCoordinator

type NeighborhueConfigEntry = ConfigEntry[NeighborhueCoordinator]

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: NeighborhueConfigEntry) -> bool:
    """Set up one neighbourhood."""
    integration = await async_get_integration(hass, DOMAIN)
    user_agent = f"neighborhue-ha/{integration.version} (HomeAssistant/{HA_VERSION})"

    coordinator = NeighborhueCoordinator(
        hass,
        entry,
        NeighborhueClient(
            async_get_clientsession(hass),
            entry.data.get(CONF_BASE_URL) or DEFAULT_BASE_URL,
            user_agent,
        ),
        entry.data[CONF_NEIGHBORHOOD_ID],
        timedelta(
            minutes=entry.options.get(
                CONF_SAFETY_INTERVAL, DEFAULT_SAFETY_INTERVAL_MINUTES
            )
        ),
    )

    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: NeighborhueConfigEntry
) -> bool:
    """Unload one neighbourhood.

    The coordinator's async_shutdown is auto-registered on the entry because we
    passed config_entry=entry, so it flushes the pending Store save for us.
    """
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the persisted payload when the entry is removed.

    Without this, every removed entry leaves an orphan .storage file, and
    re-adding the same neighbourhood restores a pre-deletion colour.
    """
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
```

- [ ] **Step 6: Implement `entity.py`**

```python
"""Shared entity base for Neighborhue."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import NeighborhueCoordinator


class NeighborhueEntity(CoordinatorEntity[NeighborhueCoordinator]):
    """Base class binding every entity to the neighbourhood's device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: NeighborhueCoordinator, key: str) -> None:
        """Initialise. `key` is both the unique_id suffix and translation key."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.neighborhood_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.neighborhood_id)},
            name=coordinator.device_name,
            default_name=f"Neighborhue {coordinator.neighborhood_id[:8]}",
            manufacturer="Neighborhue",
            model="Neighborhood",
            entry_type=DeviceEntryType.SERVICE,
            serial_number=coordinator.neighborhood_id,
        )

    @property
    def available(self) -> bool:
        """Available whenever the coordinator holds a payload.

        Never hard-code True: Entity.__async_calculate_state merges
        extra_state_attributes only `if available`, so on the definitive-404
        path the state becomes unavailable AND the attributes are dropped —
        which is the intended behaviour there.
        """
        return super().available and self.coordinator.data is not None


class NeighborhueDiagnosticEntity(NeighborhueEntity):
    """Diagnostic entities stay readable while the primary ones go unavailable.

    A problem sensor that becomes unavailable exactly when there is a problem
    is worse than no sensor at all, and an alerting automation wired to
    `to: 'on'` would never fire.
    """

    @property
    def available(self) -> bool:
        return self.coordinator.retained is not None
```

- [ ] **Step 7: Implement `sensor.py`**

```python
"""Sensor entities for Neighborhue."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import NeighborhueConfigEntry
from .entity import NeighborhueDiagnosticEntity, NeighborhueEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeighborhueConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Neighborhue sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            NeighborhueColorSensor(coordinator),
            NeighborhueNextRotationSensor(coordinator),
            NeighborhueLastUpdatedSensor(coordinator),
        ]
    )


class NeighborhueColorSensor(NeighborhueEntity, SensorEntity):
    """Today's colour.

    State and attributes are a pure function of the colour-day, so HA emits a
    new state object only when the colour actually changes. Nothing volatile
    may ever be added here.
    """

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "color")

    @property
    def native_value(self) -> str | None:
        if (data := self.coordinator.data) is None:
            return None
        return data.hex

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The closed, normative attribute set.

        Every key is always present — HA compares attributes by key set as well
        as value, so a conditionally-omitted key emits a false state change.
        """
        if (data := self.coordinator.data) is None:
            return None
        return {
            "rgb": list(data.rgb),
            "hsl": list(data.hsl),
            "hex": data.hex,
            "color_name": data.color_name,
            "palette": data.palette,
            "day_index": data.day_index,
            "rotated_at": data.rotated_at.isoformat(),
            "next_rotation_at": data.next_rotation_at.isoformat(),
        }


class NeighborhueNextRotationSensor(NeighborhueEntity, SensorEntity):
    """When the colour next changes."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "next_rotation")

    @property
    def native_value(self) -> datetime | None:
        if (data := self.coordinator.data) is None:
            return None
        return data.next_rotation_at


class NeighborhueLastUpdatedSensor(NeighborhueDiagnosticEntity, SensorEntity):
    """When we last actually reached the service.

    This is the deliberate sink for volatile data, which is what keeps the
    colour sensor clean. It reflects a real HTTP 200 or 304 only, never the
    retained-on-failure path.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "last_updated")

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.last_http_ok
```

- [ ] **Step 8: Create `icons.json`**

```json
{
  "entity": {
    "sensor": {
      "color": { "default": "mdi:palette" },
      "next_rotation": { "default": "mdi:clock-outline" },
      "last_updated": { "default": "mdi:cloud-check-outline" }
    }
  }
}
```

- [ ] **Step 9: Run the full suite**

Run: `python -m pytest tests/ -v`
Expected: all PASS. If entity ids do not match, print `hass.states.async_entity_ids("sensor")` and check the device name resolved to `Sunset Hill` — the ids derive from the device name, not the entry title.

- [ ] **Step 10: Commit**

```bash
git add custom_components/neighborhue tests/
git commit -m "feat: add entry setup, entity base and the three sensors"
```

---

### Task 8: The stale binary sensor

**Files:**
- Create: `custom_components/neighborhue/binary_sensor.py`
- Modify: `custom_components/neighborhue/__init__.py` (add `Platform.BINARY_SENSOR`), `custom_components/neighborhue/icons.json`
- Test: `tests/test_binary_sensor.py`

**Interfaces:**
- Consumes: `NeighborhueDiagnosticEntity`, `const.STALE_GRACE`.
- Produces: `binary_sensor.<device>_stale`.

Two traps, both verified against core:

1. **`BinarySensorEntity` auto-names itself after its device class.** An unnamed `PROBLEM` binary sensor becomes "Problem" (`binary_sensor.<device>_problem`). `_attr_translation_key = "stale"` plus the `translations/en.json` entry from Task 6 is what produces the documented id.
2. **The 30-minute grace is mandatory.** Without it the sensor turns on at the rotation instant and off seconds later *every single day*, rendering as "Problem detected" — a daily false alarm for anyone with a blanket problem-alerting automation.

This entity owns the one timer outside the coordinator (spec §6.4). It is needed because on the definitive-404 path `_async_refresh` returns early without notifying listeners after the first failure, so coordinator updates alone cannot flip it. Register it with `self.async_on_remove` or phcc's `verify_cleanup` will fail every test that reaches setup.

- [ ] **Step 1: Write the failing tests**

`tests/test_binary_sensor.py`:
```python
"""The stale problem sensor."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.conftest import setup_integration
from tests.test_api import PAYLOAD

STALE = "binary_sensor.sunset_hill_stale"


async def test_entity_id_uses_the_translation_key(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Without _attr_translation_key this would be ..._problem."""
    await setup_integration(hass, aioclient_mock)
    assert hass.states.get(STALE) is not None
    assert hass.states.get("binary_sensor.sunset_hill_problem") is None


async def test_is_diagnostic(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    entry = er.async_get(hass).async_get(STALE)
    assert entry.entity_category == er.EntityCategory.DIAGNOSTIC


async def test_fresh_colour_is_not_stale(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    future = (dt_util.utcnow() + timedelta(hours=5)).isoformat()
    await setup_integration(hass, aioclient_mock, {**PAYLOAD, "next_rotation_at": future})
    assert hass.states.get(STALE).state == STATE_OFF


async def test_no_alarm_during_the_grace_period(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """Without the grace this fires every single morning."""
    future = (dt_util.utcnow() + timedelta(minutes=1)).isoformat()
    await setup_integration(hass, aioclient_mock, {**PAYLOAD, "next_rotation_at": future})

    freezer.tick(timedelta(minutes=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(STALE).state == STATE_OFF


async def test_turns_on_once_materially_stale(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    future = (dt_util.utcnow() + timedelta(minutes=1)).isoformat()
    await setup_integration(hass, aioclient_mock, {**PAYLOAD, "next_rotation_at": future})

    freezer.tick(timedelta(minutes=45))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(STALE).state == STATE_ON
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_binary_sensor.py -v`
Expected: `AssertionError` — the entity does not exist.

- [ ] **Step 3: Implement `binary_sensor.py`**

```python
"""Staleness indicator for Neighborhue."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from . import NeighborhueConfigEntry
from .const import STALE_GRACE
from .entity import NeighborhueDiagnosticEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeighborhueConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Neighborhue binary sensors."""
    async_add_entities([NeighborhueStaleSensor(entry.runtime_data)])


class NeighborhueStaleSensor(NeighborhueDiagnosticEntity, BinarySensorEntity):
    """On when the held colour is materially past its rotation.

    The grace period is what stops this alarming every morning: the refresh is
    scheduled a few seconds after the rotation, so a zero-grace rule would turn
    on at the rotation instant and off moments later, every day, forever.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator) -> None:
        # Without an explicit translation key, BinarySensorEntity names itself
        # after its device class and this becomes "..._problem".
        super().__init__(coordinator, "stale")
        self._unsub_timer = None

    @property
    def is_on(self) -> bool | None:
        if (data := self.coordinator.retained) is None:
            return None
        return dt_util.utcnow() > data.next_rotation_at + STALE_GRACE

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._cancel_timer)
        self._schedule_check()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._schedule_check()
        super()._handle_coordinator_update()

    @callback
    def _cancel_timer(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None

    @callback
    def _schedule_check(self) -> None:
        """Arm a one-shot at the moment this entity would flip.

        Needed because on the definitive-404 path the coordinator raises
        repeatedly and stops notifying listeners, so nothing else would ever
        re-evaluate this.
        """
        self._cancel_timer()
        if (data := self.coordinator.retained) is None:
            return
        deadline = data.next_rotation_at + STALE_GRACE
        if deadline <= dt_util.utcnow():
            return
        self._unsub_timer = async_track_point_in_utc_time(
            self.hass, self._on_deadline, deadline
        )

    @callback
    def _on_deadline(self, _now) -> None:
        self._unsub_timer = None
        self.async_write_ha_state()
```

- [ ] **Step 4: Add the platform and icon**

In `__init__.py`: `PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]`

In `icons.json`, add alongside `"sensor"`:
```json
    "binary_sensor": {
      "stale": {
        "default": "mdi:clock-alert-outline",
        "state": {
          "off": "mdi:clock-check-outline",
          "on": "mdi:clock-alert-outline"
        }
      }
    }
```

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest tests/ -v`
Expected: all PASS with no lingering-timer failures. A `Lingering timer` teardown error means `async_on_remove(self._cancel_timer)` is missing or the timer is re-armed after removal.

- [ ] **Step 6: Commit**

```bash
git add custom_components/neighborhue tests/test_binary_sensor.py
git commit -m "feat: add stale binary sensor with a grace period"
```

---

### Task 9: Change event and device trigger

**Files:**
- Modify: `custom_components/neighborhue/coordinator.py`
- Create: `custom_components/neighborhue/device_trigger.py`
- Test: `tests/test_device_trigger.py`

**Interfaces:**
- Consumes: `const.EVENT_NEIGHBORHUE`, `EVENT_TYPE_COLOR_CHANGED`; the coordinator's `last_event_hex` / `last_event_day_index` from Task 5.
- Produces: bus event `neighborhue_event`; `device_trigger.TRIGGER_TYPES = {"color_changed"}`, `async_get_triggers`, `async_attach_trigger`.

Read spec §7.5 and §9. Three decisions that are easy to get wrong:

- **Keyed on `hex`, not `day_index`.** A mid-day palette change alters the colour while `day_index` stays put; keying on `day_index` would stay silent in exactly the case a user most wants to hear about.
- **Compared against the *persisted* value**, which is what makes the rule restart-safe. A rotation that happened while HA was down is announced exactly once on the next successful fetch; a reload without a rotation is silent.
- **Fired from `_async_refresh_finished`**, where `self.data` is committed — not from inside `_async_update_data`. Note `async_set_updated_data` does not call `_async_refresh_finished`, so every path that should emit must go through `async_refresh()` / `async_request_refresh()`.

Do **not** define `async_validate_trigger_config`. Core applies the module-level `TRIGGER_SCHEMA` only when the dynamic validator is absent; defining both means you must invoke the schema yourself. Do **not** add `device_automation` or `homeassistant` to manifest `dependencies` — both are allowed implicit imports, and declaring them makes HA set up an unneeded integration at runtime.

- [ ] **Step 1: Write the failing tests**

`tests/test_device_trigger.py`:
```python
"""Change event and device trigger."""

from __future__ import annotations

from custom_components.neighborhue.const import (
    DOMAIN,
    EVENT_NEIGHBORHUE,
    EVENT_TYPE_COLOR_CHANGED,
)
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_get_device_automations,
    async_mock_service,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_unordered import unordered

from tests.conftest import setup_integration
from tests.test_api import PAYLOAD, URL, UUID

GREEN = {
    **PAYLOAD,
    "day_index": 9693,
    "color": {**PAYLOAD["color"], "hex": "#00FF00", "rgb": [0, 255, 0]},
}


async def test_no_event_on_first_install(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)
    await setup_integration(hass, aioclient_mock)
    assert events == []


async def test_event_fires_once_on_a_colour_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=GREEN)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(events) == 1
    data = events[0].data
    assert data["type"] == EVENT_TYPE_COLOR_CHANGED
    assert data["hex"] == "#00FF00"
    assert data["rgb"] == [0, 255, 0]
    assert data["day_index"] == 9693
    assert data["id"] == UUID
    assert data["device_id"] == dr.async_get(hass).async_get_device(
        identifiers={(DOMAIN, UUID)}
    ).id


async def test_no_event_when_the_colour_is_unchanged(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)

    for _ in range(5):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    assert events == []


async def test_palette_change_without_a_new_day_still_fires(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Keying on day_index would miss exactly this case."""
    entry = await setup_integration(hass, aioclient_mock)
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        URL,
        json={
            **PAYLOAD,
            "palette": "vivid",
            "color": {**PAYLOAD["color"], "hex": "#39FF14", "rgb": [57, 255, 20]},
        },
    )
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["hex"] == "#39FF14"


async def test_rotation_during_downtime_is_announced_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    """HA was down across the rotation; the user must still be told, exactly once."""
    entry = await setup_integration(hass, aioclient_mock)
    await entry.runtime_data.async_shutdown()
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=GREEN)
    events = async_capture_events(hass, EVENT_NEIGHBORHUE)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["hex"] == "#00FF00"


async def test_reload_without_a_rotation_is_silent(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    await entry.runtime_data.async_shutdown()

    events = async_capture_events(hass, EVENT_NEIGHBORHUE)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert events == []


async def test_device_trigger_is_discovered(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await setup_integration(hass, aioclient_mock)
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert triggers == unordered(
        [
            {
                "platform": "device",
                "domain": DOMAIN,
                "device_id": device.id,
                "type": EVENT_TYPE_COLOR_CHANGED,
                "metadata": {},
            }
        ]
    )


async def test_device_trigger_fires_an_automation(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UUID)})
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {
                    "platform": "device",
                    "domain": DOMAIN,
                    "device_id": device.id,
                    "type": EVENT_TYPE_COLOR_CHANGED,
                },
                "action": {
                    "service": "test.automation",
                    "data": {"hex": "{{ trigger.event.data.hex }}"},
                },
            }
        },
    )
    await hass.async_block_till_done()

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=GREEN)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data["hex"] == "#00FF00"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_device_trigger.py -v`
Expected: `test_event_fires_once_on_a_colour_change` fails with `len(events) == 0`.

- [ ] **Step 3: Add event dispatch to `coordinator.py`**

Add imports:
```python
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr

from .const import EVENT_NEIGHBORHUE, EVENT_TYPE_COLOR_CHANGED
```

Add `self._pending_event: dict[str, Any] | None = None` to `__init__`.

In `_async_update_data`, in the `Fetched` branch, replace `self._persist()` with:
```python
        changed = self.last_event_hex != fresh.hex
        # Suppress only the genuine first install: a persisted value means we
        # have announced something before, so a difference is a real change,
        # even if it happened while Home Assistant was down.
        should_fire = self.last_event_hex is not None and changed
        if changed:
            self.last_event_hex = fresh.hex
            self.last_event_day_index = fresh.day_index
        if should_fire:
            self._pending_event = self._build_event(fresh)
        # Persist BEFORE the event is dispatched, so a crash between the two
        # cannot double-fire.
        self._persist()
```

Add:
```python
    def _build_event(self, neighborhood: Neighborhood) -> dict[str, Any]:
        device_id = None
        if self.config_entry is not None:
            device = dr.async_get(self.hass).async_get_device_by_identifier(
                (DOMAIN, self.neighborhood_id), self.config_entry.entry_id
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
        """Dispatch the queued event once self.data is committed."""
        if self._pending_event is None:
            return
        payload, self._pending_event = self._pending_event, None
        self.hass.bus.async_fire(EVENT_NEIGHBORHUE, payload)
```

Verify `async_get_device_by_identifier` exists in your target release; if not, use `dr.async_get(self.hass).async_get_device(identifiers={(DOMAIN, self.neighborhood_id)})`.

- [ ] **Step 4: Implement `device_trigger.py`**

```python
"""Device triggers for Neighborhue."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.components.homeassistant.triggers import event as event_trigger
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_EVENT_DATA,
    CONF_PLATFORM,
    CONF_TYPE,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, EVENT_NEIGHBORHUE, EVENT_TYPE_COLOR_CHANGED

TRIGGER_TYPES = {EVENT_TYPE_COLOR_CHANGED}

# Core applies this automatically because we do not define
# async_validate_trigger_config. Do not invoke it manually.
TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {vol.Required(CONF_TYPE): vol.In(TRIGGER_TYPES)}
)


async def async_get_triggers(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, str]]:
    """List device triggers for a Neighborhue device."""
    return [
        {
            CONF_PLATFORM: "device",
            CONF_DOMAIN: DOMAIN,
            CONF_DEVICE_ID: device_id,
            CONF_TYPE: trigger_type,
        }
        for trigger_type in TRIGGER_TYPES
    ]


async def async_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Attach a trigger, delegating to the event trigger platform."""
    event_config = event_trigger.TRIGGER_SCHEMA(
        {
            event_trigger.CONF_PLATFORM: "event",
            event_trigger.CONF_EVENT_TYPE: EVENT_NEIGHBORHUE,
            CONF_EVENT_DATA: {
                CONF_DEVICE_ID: config[CONF_DEVICE_ID],
                CONF_TYPE: config[CONF_TYPE],
            },
        }
    )
    return await event_trigger.async_attach_trigger(
        hass, event_config, action, trigger_info, platform_type="device"
    )
```

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest tests/ -v`
Expected: all PASS. If `test_no_event_on_first_install` fails, `last_event_hex` is being seeded before the suppression check — it must be `None` on a genuinely fresh install.

- [ ] **Step 6: Commit**

```bash
git add custom_components/neighborhue tests/test_device_trigger.py
git commit -m "feat: fire neighborhue_event on colour change with a device trigger"
```

---

### Task 10: Diagnostics

**Files:**
- Create: `custom_components/neighborhue/diagnostics.py`
- Test: `tests/test_diagnostics.py`, `tests/snapshots/`

**Interfaces:**
- Consumes: coordinator observability state from Tasks 3–5.
- Produces: `async_get_config_entry_diagnostics(hass, entry) -> dict`.

Diagnostics get pasted verbatim into public issues, and this integration's data is location-identifying: the UUID is a durable handle to a real neighbourhood, and `name` plus `timezone` narrow it to a city. Redact `neighborhood_id` and `name`; keep everything operational unredacted, because over-redacting makes the most common report ("stuck colour") unreproducible.

- [ ] **Step 1: Write the failing test**

`tests/test_diagnostics.py`:
```python
"""Diagnostics redaction."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from syrupy.assertion import SnapshotAssertion

from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from tests.conftest import setup_integration
from tests.test_api import UUID


async def test_diagnostics_redacts_identifying_fields(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
) -> None:
    entry = await setup_integration(hass, aioclient_mock)
    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    dumped = str(result)
    assert UUID not in dumped
    assert "Sunset Hill" not in dumped
    # Operational fields must survive, or reports are unactionable.
    assert result["state"]["consecutive_failures"] == 0
    assert result["payload"]["hex"] == "#E4572E"
    assert result == snapshot
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_diagnostics.py -v`
Expected: 500 from the diagnostics endpoint — the platform does not exist.

- [ ] **Step 3: Implement `diagnostics.py`**

```python
"""Diagnostics for Neighborhue."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import NeighborhueConfigEntry
from .const import CONF_NEIGHBORHOOD_ID

# The UUID is a durable handle to a real neighbourhood and the name narrows it
# to a place. Neither belongs in a public issue thread.
TO_REDACT = {CONF_NEIGHBORHOOD_ID, "name", "id", "color_name"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: NeighborhueConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    payload = coordinator.retained.as_dict() if coordinator.retained else None

    clock_skew = None
    if (data := coordinator.retained) is not None and coordinator.last_http_ok:
        expected = data.next_rotation_at.timestamp()
        observed = coordinator.last_http_ok.timestamp() + data.seconds_until_rotation
        clock_skew = expected - observed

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
            "last_etag": coordinator._etag,
            "rotation_offset_seconds": coordinator.rotation_offset,
            "effective_update_interval": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None
            ),
            # The single most useful number for triaging "my colour changed at
            # the wrong time".
            "clock_skew_seconds": clock_skew,
            "last_event_day_index": coordinator.last_event_day_index,
        },
        "payload": async_redact_data(payload, TO_REDACT) if payload else None,
    }
```

- [ ] **Step 4: Generate the snapshot and run**

Run: `python -m pytest tests/test_diagnostics.py --snapshot-update -v` then `python -m pytest tests/ -v`
Expected: all PASS. Inspect the generated `tests/snapshots/test_diagnostics.ambr` by eye and confirm no UUID or neighbourhood name appears.

- [ ] **Step 5: Commit**

```bash
git add custom_components/neighborhue/diagnostics.py tests/test_diagnostics.py tests/snapshots
git commit -m "feat: add redacted config entry diagnostics"
```

---

### Task 11: README, brand asset, CI, and release automation

**Files:**
- Create: `README.md`, `CHANGELOG.md`, `custom_components/neighborhue/brand/icon.png`
- Create: `.github/workflows/validate.yml`, `.github/workflows/test.yml`, `.github/workflows/release.yml`, `.github/dependabot.yml`
- Test: `tests/test_translations.py`

**Interfaces:**
- Consumes: everything.
- Produces: a repository that passes `hacs/action` and `hassfest`.

- [ ] **Step 1: Write the translation coverage test**

Nothing in hassfest cross-checks emitted keys against the file, so the first user-visible symptom of a missing key is a raw string in the UI.

`tests/test_translations.py`:
```python
"""Every key the code can emit must resolve in translations/en.json."""

from __future__ import annotations

import json
from pathlib import Path
import re

INTEGRATION = Path(__file__).parent.parent / "custom_components" / "neighborhue"
TRANSLATIONS = json.loads(
    (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
)


def _source() -> str:
    return "\n".join(
        path.read_text(encoding="utf-8") for path in INTEGRATION.glob("*.py")
    )


def test_every_emitted_error_key_exists() -> None:
    emitted = set(re.findall(r'errors\["base"\]\s*=\s*"([a-z_]+)"', _source()))
    emitted |= set(re.findall(r'return None,\s*"([a-z_]+)"', _source()))
    assert emitted, "no error keys found — check the regex against config_flow.py"
    assert emitted <= set(TRANSLATIONS["config"]["error"])


def test_every_translation_key_has_a_name() -> None:
    keys = set(re.findall(r'_attr_translation_key\s*=\s*"([a-z_]+)"', _source()))
    keys |= set(re.findall(r'super\(\).__init__\(coordinator,\s*"([a-z_]+)"\)', _source()))
    entity_names = {
        name
        for platform in TRANSLATIONS["entity"].values()
        for name in platform
    }
    assert keys <= entity_names, f"missing entity names for {keys - entity_names}"


def test_trigger_types_have_strings() -> None:
    from custom_components.neighborhue.device_trigger import TRIGGER_TYPES

    assert TRIGGER_TYPES <= set(
        TRANSLATIONS["device_automation"]["trigger_type"]
    )


def test_no_urls_in_translation_values() -> None:
    """hassfest rejects URLs in translation strings."""
    blob = json.dumps(TRANSLATIONS)
    assert not re.search(r"https?://|www\.", blob)


def test_data_description_keys_exist_in_data() -> None:
    """hassfest requires every data_description key to exist under data."""
    for section in ("config", "options"):
        for step in TRANSLATIONS[section]["step"].values():
            for key in step.get("data_description", {}):
                assert key in step["data"], f"{key} missing from data"
```

Run: `python -m pytest tests/test_translations.py -v` — expect PASS if Task 6 was done correctly, otherwise fix `translations/en.json`.

- [ ] **Step 2: Create the brand asset**

HACS probes exactly `custom_components/neighborhue/brand/icon.png` — singular `brand/`, **inside** the integration directory. `logo.png` is never checked. Create a 256×256 PNG placeholder. Note in the README that submitting to `home-assistant/brands` is what provides the official icon experience.

- [ ] **Step 3: Create the workflows**

`.github/workflows/validate.yml`:
```yaml
name: Validate

on:
  push:
  pull_request:
  schedule:
    - cron: "0 0 * * *"
  workflow_dispatch:

permissions: {}

jobs:
  hacs:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: HACS validation
        uses: hacs/action@main
        with:
          category: integration

  hassfest:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: home-assistant/actions/hassfest@master
```

`hacs/action` defaults `github_token` to `${{ github.token }}`; no `env` block is needed.

`.github/workflows/test.yml`:
```yaml
name: Test

on: [push, pull_request]

permissions: {}

jobs:
  pytest:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.14"
      - run: pip install -r requirements_test.txt
      - run: python -m pytest tests/ -v
```

`.github/workflows/release.yml`:
```yaml
name: Release

on:
  release:
    types: [published]

permissions:
  contents: write

jobs:
  sync-version:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Check manifest version matches the tag
        run: |
          TAG="${GITHUB_REF_NAME#v}"
          MANIFEST=$(python -c "import json;print(json.load(open('custom_components/neighborhue/manifest.json'))['version'])")
          if [ "$TAG" != "$MANIFEST" ]; then
            echo "::error::tag $TAG != manifest version $MANIFEST"
            exit 1
          fi
```

HACS resolves the installable version from the release tag while HA reports the manifest version; nothing otherwise keeps them in sync.

`.github/dependabot.yml`:
```yaml
version: 2
updates:
  - package-ecosystem: github-actions
    directory: "/"
    schedule:
      interval: monthly
```

- [ ] **Step 4: Write the README**

Lead with the sunset automation, written defensively:

````markdown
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
````

The README must also state:

- **Copy the entity id from the UI rather than trusting the documented one.** Entity ids are not a contract: as of core 2026.6 the area name is a component of generated ids, 2026.8 exposes a user-facing "Entity ID Format" picker, two neighbourhoods with the same upstream name get a `_2` suffix, and ids are generated from the English name while `friendly_name` is localised.
- **Naming.** A neighbourhood with no upstream name yields ids like `sensor.neighborhue_6e2cd395_color`. Set the name in the web app (fixes it for every device pointed at the neighbourhood) or use the config flow's name field.
- **The optional change trigger**, both as a device trigger and as `platform: state` with `not_to: ['unavailable','unknown']`, stated plainly as *not needed* for the sunset use case.
- **Two consecutive days can map to the same colour**, so consumers wanting a per-day signal should trigger on the `day_index` attribute rather than `to:`/`from:` on the state.
- Install instructions (HACS custom repository), the four entities, the options flow, and the `home-assistant/brands` note.

`CHANGELOG.md` starts with an `## 0.1.0` section — HACS renders release notes to users at upgrade time.

- [ ] **Step 5: Run everything**

Run: `python -m pytest tests/ -v`
Expected: the full suite PASSES with no lingering timers and no socket warnings.

- [ ] **Step 6: Commit**

```bash
git add -A
git commit -m "docs: add README, brand asset, CI and release automation"
```

---

## Self-Review

Checked after writing, against the spec:

**Spec coverage.** §2 API contract → Task 2. §2.1 ETag → Task 2 (`If-None-Match` plumbing) and Task 3 (304 with no retained payload). §3.1 state semantics → Task 7 (`test_identical_refresh_emits_no_state_change`). §3.2 retain → Task 3. §3.3 `rgb` → Tasks 2 and 7. §4 layout → Task 1. §5 client → Task 2. §6 entities → Tasks 7–8, including the §6.3 availability split via `NeighborhueDiagnosticEntity` and the §6.2 closed attribute set. §7.1 scheduling → Task 4. §7.2 failure policy → Task 3. §7.3 observability → Task 3 logging, Task 10 diagnostics. §7.4 persistence → Task 5. §7.5 event → Task 9. §8 config flow → Task 6; §8.1 multi-entry → Task 5 isolation test; §8.2 unload → Tasks 7–8. §9 device trigger and diagnostics → Tasks 9–10. §10 README → Task 11. §11 packaging → Tasks 1 and 11. §12 tests → distributed.

**Two gaps found and closed:** the §6.3 state matrix had no test for the *definitive-404* column — added `test_last_updated_is_diagnostic_and_survives_a_hard_failure` to Task 7. The §12 requirement that a reload produces no duplicate device had no home — it is covered by `test_reload_without_a_rotation_is_silent` in Task 9 plus the unload test in Task 7.

**Type consistency.** `neighborhood_id`, `last_http_ok`, `retained`, `retained_source`, `serving_retained`, `consecutive_failures`, `first_failure_at`, `last_error`, `rotation_offset`, `device_name`, `last_event_hex`, `last_event_day_index`, `async_remove_store` are used identically across Tasks 3–10. `Neighborhood` field names (`hex`, `color_name`, not `name` for the colour) are consistent between `api.py`, the attribute set, the Store document and the event payload.

**One known soft spot, flagged rather than hidden:** three API calls could not be verified against the installed HA version at planning time — `Store.async_save_delayed_data` (Task 5), `dr.async_get_device_by_identifier` (Task 9), and `AddConfigEntryEntitiesCallback` (Task 7). Each carries an inline fallback note. Confirm them against the installed version at implementation time rather than assuming.
