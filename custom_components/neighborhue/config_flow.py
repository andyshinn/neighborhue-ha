"""Config flow for Neighborhue."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import async_user_agent
from .api import (
    Fetched,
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

# Schema key for the collapsed "advanced" section on the user step.
#
# self.show_advanced_options CANNOT be used to gate this field in this HA
# version: it is decorated @deprecated_function(breaks_in_ha_version="2027.6")
# and its body is literally `return True` ("During the deprecation period
# return True to not break existing flows"). Gating on it shows base_url to
# every user, logs a deprecation warning on every flow, and breaks outright in
# 2027.6. A collapsed data_entry_flow.section is the mechanism the deprecation
# message itself names as the replacement.
SECTION_ADVANCED = "advanced"


def extract_uuid(value: str) -> str | None:
    """Pull a canonical UUID out of a bare id or a pasted URL.

    Any UUID version is accepted; upstream may change generators. The result is
    lowercased because the upstream path segment is case-sensitive and an
    uppercase id returns 404. Returns None when the input contains zero or more
    than one UUID-shaped substring (ambiguous input is rejected, not guessed at).
    """
    matches = {match.group(0).lower() for match in UUID_RE.finditer(value or "")}
    if len(matches) != 1:
        return None
    return matches.pop()


def _normalize_base_url(value: str | None) -> str | None:
    """Strip whitespace and a trailing slash; require https.

    Returns None when the result is empty or not https, so callers can map
    that to the invalid_base_url error instead of silently sending a plaintext
    (or scheme-less) request.
    """
    candidate = (value or "").strip().rstrip("/")
    if not candidate.lower().startswith("https://"):
        return None
    return candidate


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
            advanced = user_input.get(SECTION_ADVANCED) or {}
            base_url = _normalize_base_url(
                advanced.get(CONF_BASE_URL) or DEFAULT_BASE_URL
            )
            if neighborhood_id is None:
                errors["base"] = "invalid_id"
            elif base_url is None:
                errors["base"] = "invalid_base_url"
            else:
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

        schema: dict[Any, Any] = {
            vol.Required(CONF_NEIGHBORHOOD_ID): str,
            vol.Optional("name"): str,
            vol.Optional(SECTION_ADVANCED, default={}): section(
                vol.Schema(
                    {vol.Optional(CONF_BASE_URL, default=DEFAULT_BASE_URL): str}
                ),
                {"collapsed": True},
            ),
        }

        return self.async_show_form(
            step_id="user", data_schema=vol.Schema(schema), errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the id, friendly name, or base URL of an existing entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            neighborhood_id = extract_uuid(user_input.get(CONF_NEIGHBORHOOD_ID, ""))
            # Same normalisation as async_step_user, applied before touching
            # the unique_id, or a pasted trailing space / http:// reaches the
            # client.
            base_url = _normalize_base_url(
                user_input.get(CONF_BASE_URL) or DEFAULT_BASE_URL
            )
            if neighborhood_id is None:
                errors["base"] = "invalid_id"
            elif base_url is None:
                errors["base"] = "invalid_base_url"
            else:
                await self.async_set_unique_id(neighborhood_id)
                self._abort_if_unique_id_mismatch()

                override = (user_input.get("name") or "").strip()
                name, error = await self._async_validate(neighborhood_id, base_url)
                if error:
                    errors["base"] = error
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        # Without title= the entry card keeps the old name while
                        # the device gets renamed — an inconsistent UI.
                        title=override or name or f"Neighborhue {neighborhood_id[:8]}",
                        data_updates={
                            CONF_NEIGHBORHOOD_ID: neighborhood_id,
                            CONF_BASE_URL: base_url,
                            "name": override or None,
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
        """Return (upstream name, error key).

        A None name on a successful fetch is the NORMAL case (the live demo
        neighbourhood has name: null) and must come back as (None, None), not
        as an error — the caller falls back to an id-derived title for that.
        """
        client = NeighborhueClient(
            async_get_clientsession(self.hass),
            base_url,
            await async_user_agent(self.hass),
        )
        try:
            result = await client.async_get_neighborhood(neighborhood_id)
        except NeighborhoodNotFound:
            return None, "neighborhood_not_found"
        except NeighborhueConnectionError:
            return None, "cannot_connect"
        except Exception:  # noqa: BLE001
            return None, "unknown"
        if not isinstance(result, Fetched):
            # No etag was sent, so a 304 here would be a protocol violation by
            # the server, not something the user can fix by retrying as-is.
            return None, "unknown"
        return result.neighborhood.name, None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> NeighborhueOptionsFlow:
        """Get the options flow for this handler."""
        return NeighborhueOptionsFlow()


class NeighborhueOptionsFlow(OptionsFlowWithReload):
    """Adjust the safety-net poll interval.

    OptionsFlowWithReload reloads the entry automatically. Do NOT also register
    entry.add_update_listener — core raises ValueError if both are used. And do
    NOT assign self.config_entry: it is a read-only property in this HA version.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the safety interval option."""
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
