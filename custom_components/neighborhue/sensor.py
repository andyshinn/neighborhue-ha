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
