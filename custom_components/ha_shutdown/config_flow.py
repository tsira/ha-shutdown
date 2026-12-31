"""Config flow and options flow for UPS Graceful Shutdown (UniFi)."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
)
import voluptuous as vol

from .const import (
    CONF_MIN_BATTERY_STAGE1_PCT,
    CONF_MIN_BATTERY_STAGE2_PCT,
    CONF_NAME,
    CONF_NOTIFY_SERVICE,
    CONF_SHUTDOWN_HA_HOST_DEFAULT,
    CONF_SSH_DIR,
    CONF_SSH_USER,
    CONF_STAGE1_DELAY_SECONDS,
    CONF_STAGE1_TARGETS,
    CONF_STAGE2_DELAY_MINUTES,
    CONF_STAGE2_TARGETS,
    CONF_UBNT_SYSTOOL_PATH,
    CONF_UPS_BATTERY_ENTITY,
    CONF_UPS_RUNTIME_ENTITY,
    CONF_UPS_SHUTDOWN_BUTTON_ENTITY,
    CONF_UPS_STATUS_ENTITY,
    DEFAULT_MIN_BATTERY_STAGE1_PCT,
    DEFAULT_MIN_BATTERY_STAGE2_PCT,
    DEFAULT_NAME,
    DEFAULT_SSH_DIR,
    DEFAULT_SSH_USER,
    DEFAULT_STAGE1_DELAY_SECONDS,
    DEFAULT_STAGE2_DELAY_MINUTES,
    DEFAULT_UBNT_SYSTOOL_PATH,
    DOMAIN,
)
from .ssh_client import (
    ValidationError,
    format_targets,
    parse_targets,
    validate_notify_service,
    validate_ssh_dir,
    validate_ssh_user,
    validate_ubnt_systool_path,
)


def _validate_inputs(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate UPS name, flexible target lists, SSH settings, and notify service."""
    errors: dict[str, str] = {}
    cleaned = dict(data)

    if CONF_NAME in data:
        name = str(data.get(CONF_NAME, "")).strip()
        if not name:
            errors[CONF_NAME] = "invalid_name"
        else:
            cleaned[CONF_NAME] = name

    try:
        s1 = parse_targets(str(data.get(CONF_STAGE1_TARGETS, "")), required=True)
        cleaned[CONF_STAGE1_TARGETS] = format_targets(s1)
    except ValidationError:
        errors[CONF_STAGE1_TARGETS] = "invalid_targets"

    try:
        s2 = parse_targets(str(data.get(CONF_STAGE2_TARGETS, "") or ""), required=False)
        cleaned[CONF_STAGE2_TARGETS] = format_targets(s2)
    except ValidationError:
        errors[CONF_STAGE2_TARGETS] = "invalid_targets"

    try:
        cleaned[CONF_NOTIFY_SERVICE] = validate_notify_service(
            str(data.get(CONF_NOTIFY_SERVICE, "") or "")
        )
    except ValidationError:
        errors[CONF_NOTIFY_SERVICE] = "invalid_notify_service"

    if CONF_SSH_USER in data:
        try:
            cleaned[CONF_SSH_USER] = validate_ssh_user(str(data[CONF_SSH_USER]))
        except ValidationError:
            errors[CONF_SSH_USER] = "invalid_ssh_user"

    if CONF_SSH_DIR in data:
        try:
            cleaned[CONF_SSH_DIR] = validate_ssh_dir(
                str(data[CONF_SSH_DIR]), require_under_config=True
            )
        except ValidationError:
            errors[CONF_SSH_DIR] = "invalid_path"

    if CONF_UBNT_SYSTOOL_PATH in data:
        try:
            cleaned[CONF_UBNT_SYSTOOL_PATH] = validate_ubnt_systool_path(
                str(data[CONF_UBNT_SYSTOOL_PATH])
            )
        except ValidationError:
            errors[CONF_UBNT_SYSTOOL_PATH] = "invalid_path"

    return cleaned, errors


class HaShutdownConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle GUI configuration for one or more UPS Graceful Shutdown instances."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        defaults = user_input or {}

        if user_input is not None:
            cleaned, errors = _validate_inputs(user_input)
            if not errors:
                unique_id = str(cleaned[CONF_UPS_STATUS_ENTITY])
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=str(cleaned[CONF_NAME]),
                    data=cleaned,
                )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_NAME, default=defaults.get(CONF_NAME, DEFAULT_NAME)
                ): TextSelector(),
                vol.Required(
                    CONF_STAGE1_TARGETS,
                    default=defaults.get(CONF_STAGE1_TARGETS, ""),
                ): TextSelector(),
                vol.Optional(
                    CONF_STAGE2_TARGETS,
                    default=defaults.get(CONF_STAGE2_TARGETS, ""),
                ): TextSelector(),
                vol.Required(
                    CONF_SHUTDOWN_HA_HOST_DEFAULT,
                    default=bool(defaults.get(CONF_SHUTDOWN_HA_HOST_DEFAULT, True)),
                ): BooleanSelector(),
                vol.Required(
                    CONF_UPS_STATUS_ENTITY,
                    default=defaults.get(CONF_UPS_STATUS_ENTITY, vol.UNDEFINED),
                ): EntitySelector(EntitySelectorConfig(domain="sensor")),
                vol.Required(
                    CONF_UPS_BATTERY_ENTITY,
                    default=defaults.get(CONF_UPS_BATTERY_ENTITY, vol.UNDEFINED),
                ): EntitySelector(EntitySelectorConfig(domain="sensor")),
                vol.Optional(
                    CONF_UPS_RUNTIME_ENTITY,
                    default=defaults.get(CONF_UPS_RUNTIME_ENTITY, vol.UNDEFINED),
                ): EntitySelector(EntitySelectorConfig(domain="sensor")),
                vol.Optional(
                    CONF_UPS_SHUTDOWN_BUTTON_ENTITY,
                    default=defaults.get(CONF_UPS_SHUTDOWN_BUTTON_ENTITY, vol.UNDEFINED),
                ): EntitySelector(EntitySelectorConfig(domain="button")),
                vol.Optional(
                    CONF_NOTIFY_SERVICE,
                    default=defaults.get(CONF_NOTIFY_SERVICE, ""),
                ): TextSelector(),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(_config_entry: ConfigEntry) -> OptionsFlow:
        return HaShutdownOptionsFlow()


class HaShutdownOptionsFlow(OptionsFlow):
    """Handle tuning targets, delays, battery floors, and SSH paths."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = {**self.config_entry.data, **self.config_entry.options}
        defaults = user_input or current

        if user_input is not None:
            cleaned, errors = _validate_inputs(user_input)
            if not errors:
                return self.async_create_entry(title="", data=cleaned)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_NAME, default=defaults.get(CONF_NAME, self.config_entry.title)
                ): TextSelector(),
                vol.Required(
                    CONF_STAGE1_TARGETS, default=defaults.get(CONF_STAGE1_TARGETS, "")
                ): TextSelector(),
                vol.Optional(
                    CONF_STAGE2_TARGETS, default=defaults.get(CONF_STAGE2_TARGETS, "")
                ): TextSelector(),
                vol.Optional(
                    CONF_NOTIFY_SERVICE, default=defaults.get(CONF_NOTIFY_SERVICE, "")
                ): TextSelector(),
                vol.Required(
                    CONF_STAGE1_DELAY_SECONDS,
                    default=int(
                        defaults.get(CONF_STAGE1_DELAY_SECONDS, DEFAULT_STAGE1_DELAY_SECONDS)
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=30,
                        max=600,
                        step=15,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_STAGE2_DELAY_MINUTES,
                    default=int(
                        defaults.get(CONF_STAGE2_DELAY_MINUTES, DEFAULT_STAGE2_DELAY_MINUTES)
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=3,
                        max=30,
                        step=1,
                        unit_of_measurement="min",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_MIN_BATTERY_STAGE1_PCT,
                    default=int(
                        defaults.get(CONF_MIN_BATTERY_STAGE1_PCT, DEFAULT_MIN_BATTERY_STAGE1_PCT)
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=20,
                        max=80,
                        step=5,
                        unit_of_measurement="%",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_MIN_BATTERY_STAGE2_PCT,
                    default=int(
                        defaults.get(CONF_MIN_BATTERY_STAGE2_PCT, DEFAULT_MIN_BATTERY_STAGE2_PCT)
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=10,
                        max=40,
                        step=5,
                        unit_of_measurement="%",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_SSH_USER, default=defaults.get(CONF_SSH_USER, DEFAULT_SSH_USER)
                ): TextSelector(),
                vol.Required(
                    CONF_SSH_DIR, default=defaults.get(CONF_SSH_DIR, DEFAULT_SSH_DIR)
                ): TextSelector(),
                vol.Required(
                    CONF_UBNT_SYSTOOL_PATH,
                    default=defaults.get(CONF_UBNT_SYSTOOL_PATH, DEFAULT_UBNT_SYSTOOL_PATH),
                ): TextSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
