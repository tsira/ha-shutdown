"""Switch platform for UPS Graceful Shutdown (UniFi)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import HaShutdownConfigEntry
from .auth import async_require_admin
from .coordinator import HaShutdownCoordinator


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: HaShutdownConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up persisted dry-run and Stage 2 switches per UPS entry."""
    coordinator = entry.runtime_data
    entities: list[SwitchEntity] = [
        UpsDryRunSwitch(coordinator),
        UpsHaHostStage2Switch(coordinator),
    ]
    if coordinator.stage2_targets:
        entities.append(UpsStage2TargetsSwitch(coordinator))
    async_add_entities(entities)


class UpsDryRunSwitch(CoordinatorEntity[HaShutdownCoordinator], SwitchEntity):
    """Toggles dry-run mode (persisted in Store across HA restarts)."""

    _attr_has_entity_name = True
    _attr_translation_key = "dry_run"
    _attr_icon = "mdi:test-tube"

    def __init__(self, coordinator: HaShutdownCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_dry_run"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.dry_run

    async def async_turn_on(self, **_kwargs: Any) -> None:
        await async_require_admin(self.hass, self._context)
        await self.coordinator.async_set_dry_run(True)

    async def async_turn_off(self, **_kwargs: Any) -> None:
        await async_require_admin(self.hass, self._context)
        await self.coordinator.async_set_dry_run(False)


class UpsHaHostStage2Switch(CoordinatorEntity[HaShutdownCoordinator], SwitchEntity):
    """Controls whether Stage 2 halts the Home Assistant host (enable only on HA's own UPS)."""

    _attr_has_entity_name = True
    _attr_translation_key = "shutdown_ha_host_stage2"
    _attr_icon = "mdi:home-assistant"

    def __init__(self, coordinator: HaShutdownCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_shutdown_ha_host_stage2"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.shutdown_ha_host_stage2

    async def async_turn_on(self, **_kwargs: Any) -> None:
        await async_require_admin(self.hass, self._context)
        await self.coordinator.async_set_shutdown_ha_host_stage2(True)

    async def async_turn_off(self, **_kwargs: Any) -> None:
        await async_require_admin(self.hass, self._context)
        await self.coordinator.async_set_shutdown_ha_host_stage2(False)


class UpsStage2TargetsSwitch(CoordinatorEntity[HaShutdownCoordinator], SwitchEntity):
    """Controls whether Stage 2 also gracefully shuts down configured Stage 2 consoles."""

    _attr_has_entity_name = True
    _attr_translation_key = "shutdown_stage2_targets"
    _attr_icon = "mdi:router-network"

    def __init__(self, coordinator: HaShutdownCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_shutdown_stage2_targets"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.shutdown_stage2_targets

    async def async_turn_on(self, **_kwargs: Any) -> None:
        await async_require_admin(self.hass, self._context)
        await self.coordinator.async_set_shutdown_stage2_targets(True)

    async def async_turn_off(self, **_kwargs: Any) -> None:
        await async_require_admin(self.hass, self._context)
        await self.coordinator.async_set_shutdown_stage2_targets(False)
