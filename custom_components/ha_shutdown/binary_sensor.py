"""Binary sensor platform for UPS Graceful Shutdown (UniFi)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import HaShutdownConfigEntry
from .coordinator import CoordinatorSnapshot, HaShutdownCoordinator
from .ssh_client import TargetSpec


@dataclass(frozen=True, kw_only=True)
class HaShutdownBinarySensorDescription(BinarySensorEntityDescription):
    """Describes a binary sensor derived from CoordinatorSnapshot."""

    value_fn: Callable[[CoordinatorSnapshot], bool]
    attrs_fn: Callable[[CoordinatorSnapshot], dict[str, object]] | None = None


BASE_SENSORS: tuple[HaShutdownBinarySensorDescription, ...] = (
    HaShutdownBinarySensorDescription(
        key="readiness_problem",
        translation_key="readiness_problem",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda d: not d.system_ready,
        attrs_fn=lambda d: {
            "ready": d.system_ready,
            "issues": list(d.readiness_issues),
            "dry_run": d.dry_run,
            "last_probe_ok": d.last_probe_ok,
            "ups_online": d.ups_flags.online,
            "battery_pct": d.battery_pct,
        },
    ),
    HaShutdownBinarySensorDescription(
        key="ssh_probe_ok",
        translation_key="ssh_probe_ok",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda d: d.last_probe_ok,
        attrs_fn=lambda d: dict(d.probe_details),
    ),
)


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: HaShutdownConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up readiness, SSH probe, and dynamic per-target ping binary sensors."""
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        HaShutdownBinarySensor(coordinator, desc) for desc in BASE_SENSORS
    ]
    entities.extend(
        TargetOnlineBinarySensor(coordinator, target) for target in coordinator.all_targets
    )
    async_add_entities(entities)


class HaShutdownBinarySensor(CoordinatorEntity[HaShutdownCoordinator], BinarySensorEntity):
    """Binary sensor backed by HaShutdownCoordinator."""

    _attr_has_entity_name = True
    entity_description: HaShutdownBinarySensorDescription

    def __init__(
        self,
        coordinator: HaShutdownCoordinator,
        description: HaShutdownBinarySensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{description.key}"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, object] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)


class TargetOnlineBinarySensor(CoordinatorEntity[HaShutdownCoordinator], BinarySensorEntity):
    """Dynamic ICMP reachability sensor for any configured Stage 1 or Stage 2 target."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: HaShutdownCoordinator, target: TargetSpec) -> None:
        super().__init__(coordinator)
        self._target = target
        self._attr_name = f"{target.label} online"
        self._attr_unique_id = f"{coordinator.entry.entry_id}_target_{target.slug}_online"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.target_online.get(self._target.slug, False)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        return {"host": self._target.host}
