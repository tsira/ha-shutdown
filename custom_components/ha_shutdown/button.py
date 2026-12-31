"""Button platform for UPS Graceful Shutdown (UniFi)."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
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
    """Set up one-click probe, keygen, and Stage 1 test buttons."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            RunReadinessProbeButton(coordinator),
            GenerateSshKeysButton(coordinator),
            TriggerStage1Button(coordinator),
        ]
    )


class RunReadinessProbeButton(CoordinatorEntity[HaShutdownCoordinator], ButtonEntity):
    """Runs least-privilege SSH probe against all configured UniFi consoles."""

    _attr_has_entity_name = True
    _attr_translation_key = "run_readiness_probe"
    _attr_icon = "mdi:shield-check"

    def __init__(self, coordinator: HaShutdownCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_run_readiness_probe"
        self._attr_device_info = coordinator.device_info

    async def async_press(self) -> None:
        await async_require_admin(self.hass, self._context)
        await self.coordinator.async_run_readiness_probe()


class GenerateSshKeysButton(CoordinatorEntity[HaShutdownCoordinator], ButtonEntity):
    """Generates Ed25519 keys on-device and posts authorized_keys lines as a notification."""

    _attr_has_entity_name = True
    _attr_translation_key = "generate_ssh_keys"
    _attr_icon = "mdi:key-plus"

    def __init__(self, coordinator: HaShutdownCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_generate_ssh_keys"
        self._attr_device_info = coordinator.device_info

    async def async_press(self) -> None:
        await async_require_admin(self.hass, self._context)
        await self.coordinator.async_generate_keys()


class TriggerStage1Button(CoordinatorEntity[HaShutdownCoordinator], ButtonEntity):
    """Triggers Stage 1 (UNAS + UNVR); respects Dry-Run Mode switch."""

    _attr_has_entity_name = True
    _attr_translation_key = "trigger_stage1"
    _attr_icon = "mdi:power-standby"

    def __init__(self, coordinator: HaShutdownCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_trigger_stage1"
        self._attr_device_info = coordinator.device_info

    async def async_press(self) -> None:
        await async_require_admin(self.hass, self._context)
        await self.coordinator.async_trigger_stage1_manual()
