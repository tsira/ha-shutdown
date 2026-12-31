"""Sensor platform for UPS Graceful Shutdown (UniFi)."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import HaShutdownConfigEntry
from .coordinator import HaShutdownCoordinator
from .state_machine import UpsState


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: HaShutdownConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up UPS shutdown sensors."""
    async_add_entities([UpsShutdownStateSensor(entry.runtime_data)])


class UpsShutdownStateSensor(CoordinatorEntity[HaShutdownCoordinator], SensorEntity):
    """Exposes the current persisted two-stage UPS shutdown state."""

    _attr_has_entity_name = True
    _attr_translation_key = "shutdown_state"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_icon = "mdi:battery-alert"

    def __init__(self, coordinator: HaShutdownCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_options = [s.value for s in UpsState]
        self._attr_unique_id = f"{coordinator.entry.entry_id}_shutdown_state"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> str:
        return self.coordinator.data.state.value

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        snap = self.coordinator.data
        return {
            "dry_run": snap.dry_run,
            "ups_online": snap.ups_flags.online,
            "ups_on_battery": snap.ups_flags.on_battery,
            "ups_low_battery": snap.ups_flags.low_battery,
            "battery_pct": snap.battery_pct,
            "runtime_sec": snap.runtime_sec,
            "stage1_delay_seconds": self.coordinator.policy.stage1_delay_seconds,
            "stage2_delay_minutes": self.coordinator.policy.stage2_delay_minutes,
        }
