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
        # NO default_name here. device_registry classifies DeviceInfo by matching
        # its key set against DEVICE_INFO_TYPES; default_name only exists in the
        # "secondary" set, so mixing it with identifiers/name/manufacturer/...
        # matches no type at all and raises DeviceInfoError, which
        # entity_platform swallows by aborting the entity add — NOT ONE entity
        # gets created. coordinator.device_name already falls back to
        # f"Neighborhue {id[:8]}".
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.neighborhood_id)},
            name=coordinator.device_name,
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
