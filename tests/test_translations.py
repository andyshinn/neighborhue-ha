"""Every key the code can emit must resolve in translations/en.json.

hassfest validates the SHAPE of translations/en.json (and cross-checks it
against strings.json, which this integration deliberately does not ship —
see test_packaging.py::test_no_strings_json). It never cross-checks the file
against what the Python source can actually emit at runtime. Concretely:
nothing stops `errors["base"] = "some_new_key"` from landing in
config_flow.py without a matching `config.error.some_new_key` in
translations/en.json — hassfest is green, the entry point loads, and the
first symptom a user sees is a raw, untranslated string key in the config
flow UI. These tests close that gap by scanning the actual source for every
place a translation key can be emitted and asserting it resolves.

Each test asserts its scraped set is non-empty before comparing it against
the translations file. Without that guard a regex that has drifted from the
source (e.g. after a rename) silently returns `set()`, and `set() <= names`
is tautologically True — the test would keep passing while protecting
nothing.
"""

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
    """Every `errors["base"] = "..."` and validation-error return must translate."""
    emitted = set(re.findall(r'errors\["base"\]\s*=\s*"([a-z_]+)"', _source()))
    emitted |= set(re.findall(r'return None,\s*"([a-z_]+)"', _source()))
    assert emitted, "no error keys found — check the regex against config_flow.py"
    assert emitted <= set(TRANSLATIONS["config"]["error"])


def test_every_translation_key_has_a_name() -> None:
    """Every entity's translation_key must have a matching `entity.<platform>.<key>.name`."""
    keys = set(re.findall(r'_attr_translation_key\s*=\s*"([a-z_]+)"', _source()))
    keys |= set(re.findall(r'super\(\).__init__\(coordinator,\s*"([a-z_]+)"\)', _source()))
    # Without this guard a drifted regex yields set(), and `set() <= names` is
    # tautologically true — the test silently stops protecting anything.
    assert keys, "no translation keys found — check the regex against sensor.py/binary_sensor.py"
    entity_names = {
        name
        for platform in TRANSLATIONS["entity"].values()
        for name in platform
    }
    assert keys <= entity_names, f"missing entity names for {keys - entity_names}"


def test_trigger_types_have_strings() -> None:
    """Every device_trigger.py TRIGGER_TYPES entry must have a UI label."""
    from custom_components.neighborhue.device_trigger import TRIGGER_TYPES

    assert TRIGGER_TYPES <= set(
        TRANSLATIONS["device_automation"]["trigger_type"]
    )


def test_reachable_abort_reasons_exist() -> None:
    """Abort reasons reachable from config_flow.py must resolve in translations.

    None of this integration's abort reasons are literal
    `self.async_abort(reason="...")` calls in config_flow.py — they all come
    from core `ConfigFlow` helper defaults, confirmed against the installed
    HA version:

      * `self._abort_if_unique_id_configured()` defaults `error=` to
        "already_configured" and raises `AbortFlow(error, ...)`.
      * `self._abort_if_unique_id_mismatch()` defaults `reason=` to
        "unique_id_mismatch".
      * `self.async_update_reload_and_abort(entry, ...)`, called with no
        `reason=` kwarg from `async_step_reconfigure` (where
        `self.source == SOURCE_RECONFIGURE`), defaults to
        "reconfigure_successful".
      * `self.async_set_unique_id(...)`, called with `raise_on_progress` left
        at its default of True, raises `AbortFlow("already_in_progress")`
        whenever a second flow for the same unique_id is already in
        progress — routinely reachable by starting the config flow twice
        before the first finishes.

    A regex over the literal text "async_abort(reason=" would match none of
    these call sites and silently protect nothing. This scans for the actual
    call sites instead: if a call site is removed, the corresponding
    requirement drops with it; if a call site remains but its translation is
    deleted, this fails.
    """
    source = _source()
    reachable: set[str] = set()
    if "_abort_if_unique_id_configured(" in source:
        reachable.add("already_configured")
    if "_abort_if_unique_id_mismatch(" in source:
        reachable.add("unique_id_mismatch")
    if "async_update_reload_and_abort(" in source:
        reachable.add("reconfigure_successful")
    if "async_set_unique_id(" in source:
        reachable.add("already_in_progress")
    assert reachable, "no abort call sites found — check config_flow.py"
    assert reachable <= set(TRANSLATIONS["config"]["abort"])


def test_no_urls_in_translation_values() -> None:
    """hassfest rejects URLs in translation strings."""
    blob = json.dumps(TRANSLATIONS)
    assert not re.search(r"https?://|www\.", blob)


def test_data_description_keys_exist_in_data() -> None:
    """hassfest requires every data_description key to exist under data.

    This must also descend into `sections` (a collapsed sub-group within a
    step, e.g. config.step.user.sections.advanced) -- hassfest applies the
    same data/data_description pairing requirement one level down there, and
    this integration's only section (`advanced`, holding `base_url`) is
    exactly the case a shallow, step-only check would miss. Proven: deleting
    `sections.advanced.data.base_url` while its `data_description` entry
    stays is a real hassfest-rejectable state and, before this fix, passed
    silently.
    """
    for section in ("config", "options"):
        for step in TRANSLATIONS[section]["step"].values():
            for key in step.get("data_description", {}):
                assert key in step["data"], f"{key} missing from data"
            for sec in step.get("sections", {}).values():
                for key in sec.get("data_description", {}):
                    assert key in sec.get("data", {}), f"{key} missing from section data"


def test_every_entity_translation_key_has_an_icon() -> None:
    """Every entity must resolve an icon in icons.json, not just a name.

    icons.json is validated by NOTHING in this repo today. hassfest checks its
    shape, but hassfest runs only in CI — and until that CI exists on a real
    remote, the file has never been checked at all. Its failure mode is also
    quiet: a missing entry does not error, it just falls back to the
    platform's generic icon, so `sensor.<name>_color` silently renders with
    the default sensor glyph instead of mdi:palette and nothing anywhere says
    why.

    Deliberately mirrors test_every_translation_key_has_a_name: same scrape of
    the real source, same non-empty guard (without it, a regex that has
    drifted returns set() and `set() <= entries` is tautologically true).
    """
    keys = set(re.findall(r'_attr_translation_key\s*=\s*"([a-z_]+)"', _source()))
    keys |= set(re.findall(r'super\(\).__init__\(coordinator,\s*"([a-z_]+)"\)', _source()))
    assert keys, "no translation keys found — check the regex against sensor.py/binary_sensor.py"

    icons = json.loads((INTEGRATION / "icons.json").read_text(encoding="utf-8"))
    entries = {
        key
        for platform in icons["entity"].values()
        for key in platform
    }
    assert keys <= entries, f"missing icons.json entries for {keys - entries}"


def test_icons_json_declares_no_unknown_entities() -> None:
    """The reverse direction: an icons.json entry for an entity that no longer
    exists is dead config that quietly outlives a rename.

    Paired with the test above, the two pin the sets equal, so neither a new
    entity without an icon nor a deleted entity with a stale one survives.
    """
    keys = set(re.findall(r'_attr_translation_key\s*=\s*"([a-z_]+)"', _source()))
    keys |= set(re.findall(r'super\(\).__init__\(coordinator,\s*"([a-z_]+)"\)', _source()))
    assert keys

    icons = json.loads((INTEGRATION / "icons.json").read_text(encoding="utf-8"))
    entries = {
        key
        for platform in icons["entity"].values()
        for key in platform
    }
    assert entries <= keys, f"icons.json has entries for unknown entities: {entries - keys}"
