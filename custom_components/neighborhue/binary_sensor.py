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
from .coordinator import NeighborhueCoordinator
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

    This entity owns the one timer permitted outside the coordinator's
    update_interval (spec §6.4). It is needed because on the definitive-404
    path the coordinator raises repeatedly and `_async_refresh` stops
    notifying listeners after the first failure, so nothing else would ever
    re-evaluate this entity once it enters that state.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: NeighborhueCoordinator) -> None:
        # Without an explicit translation key, BinarySensorEntity names itself
        # after its device class and this becomes "..._problem" instead of
        # the documented "..._stale".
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

        Cancels and re-arms on every call so at most one timer is ever
        outstanding -- re-arming without cancelling first is exactly the
        lingering-timer leak phcc's verify_cleanup fails the suite on.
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
