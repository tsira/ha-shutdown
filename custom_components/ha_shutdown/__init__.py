"""UPS Graceful Shutdown (UniFi) custom integration for Home Assistant."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
import voluptuous as vol

from .auth import async_require_admin
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_FORCE_REPIN,
    DOMAIN,
    SERVICE_GENERATE_SSH_KEYS,
    SERVICE_RUN_PROBE,
)
from .coordinator import HaShutdownCoordinator

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.BUTTON,
]

type HaShutdownConfigEntry = ConfigEntry[HaShutdownCoordinator]

SERVICE_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): str})
GENERATE_KEYS_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): str,
        vol.Optional(ATTR_FORCE_REPIN, default=False): bool,
    }
)


async def async_setup_entry(hass: HomeAssistant, entry: HaShutdownConfigEntry) -> bool:
    """Set up UPS Graceful Shutdown from a config entry."""
    coordinator = HaShutdownCoordinator(hass, entry)
    await coordinator.async_initialize()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

    _register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HaShutdownConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_shutdown_listeners()
        loaded = [
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if e.entry_id != entry.entry_id and hasattr(e, "runtime_data") and e.runtime_data
        ]
        if not loaded:
            hass.services.async_remove(DOMAIN, SERVICE_RUN_PROBE)
            hass.services.async_remove(DOMAIN, SERVICE_GENERATE_SSH_KEYS)
    return unload_ok


async def _async_reload_entry(hass: HomeAssistant, entry: HaShutdownConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _matching_coordinators(
    hass: HomeAssistant, entry_id: str | None
) -> list[HaShutdownCoordinator]:
    coordinators: list[HaShutdownCoordinator] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry_id and entry.entry_id != entry_id:
            continue
        coord = getattr(entry, "runtime_data", None)
        if coord is not None:
            coordinators.append(coord)
    return coordinators


def _register_services(hass: HomeAssistant) -> None:
    if not hass.services.has_service(DOMAIN, SERVICE_RUN_PROBE):

        async def _handle_run_probe(call: ServiceCall) -> None:
            await async_require_admin(hass, call.context)
            target_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
            for coord in _matching_coordinators(hass, target_id):
                await coord.async_run_readiness_probe()

        hass.services.async_register(
            DOMAIN, SERVICE_RUN_PROBE, _handle_run_probe, schema=SERVICE_SCHEMA
        )

    if not hass.services.has_service(DOMAIN, SERVICE_GENERATE_SSH_KEYS):

        async def _handle_generate_keys(call: ServiceCall) -> None:
            await async_require_admin(hass, call.context)
            target_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
            force_repin = bool(call.data.get(ATTR_FORCE_REPIN, False))
            for coord in _matching_coordinators(hass, target_id):
                await coord.async_generate_keys(force_repin=force_repin)

        hass.services.async_register(
            DOMAIN,
            SERVICE_GENERATE_SSH_KEYS,
            _handle_generate_keys,
            schema=GENERATE_KEYS_SCHEMA,
        )
