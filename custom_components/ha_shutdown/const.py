"""Constants for the UPS Graceful Shutdown (UniFi) integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "ha_shutdown"

CONF_NAME: Final = "name"
CONF_STAGE1_TARGETS: Final = "stage1_targets"
CONF_STAGE2_TARGETS: Final = "stage2_targets"
CONF_UPS_STATUS_ENTITY: Final = "ups_status_entity"
CONF_UPS_BATTERY_ENTITY: Final = "ups_battery_entity"
CONF_UPS_RUNTIME_ENTITY: Final = "ups_runtime_entity"
CONF_UPS_SHUTDOWN_BUTTON_ENTITY: Final = "ups_shutdown_button_entity"
CONF_NOTIFY_SERVICE: Final = "notify_service"

CONF_STAGE1_DELAY_SECONDS: Final = "stage1_delay_seconds"
CONF_STAGE2_DELAY_MINUTES: Final = "stage2_delay_minutes"
CONF_MIN_BATTERY_STAGE1_PCT: Final = "min_battery_stage1_pct"
CONF_MIN_BATTERY_STAGE2_PCT: Final = "min_battery_stage2_pct"
CONF_SSH_USER: Final = "ssh_user"
CONF_SSH_DIR: Final = "ssh_dir"
CONF_UBNT_SYSTOOL_PATH: Final = "ubnt_systool_path"
CONF_SHUTDOWN_HA_HOST_DEFAULT: Final = "shutdown_ha_host_default"

DEFAULT_NAME: Final = "Rack UPS"
DEFAULT_STAGE1_DELAY_SECONDS: Final = 90
DEFAULT_STAGE2_DELAY_MINUTES: Final = 7
DEFAULT_MIN_BATTERY_STAGE1_PCT: Final = 40
DEFAULT_MIN_BATTERY_STAGE2_PCT: Final = 15
DEFAULT_SSH_USER: Final = "root"
DEFAULT_SSH_DIR: Final = "/config/.ssh"
DEFAULT_UBNT_SYSTOOL_PATH: Final = "/sbin/ubnt-systool"
DEFAULT_SSH_CONNECT_TIMEOUT: Final = 5
DEFAULT_PING_TIMEOUT_SECONDS: Final = 2
DEFAULT_IDLE_POLL_INTERVAL_SECONDS: Final = 60
DEFAULT_ACTIVE_POLL_INTERVAL_SECONDS: Final = 15
DEFAULT_OB_GRACE_SECONDS: Final = 5
DEFAULT_OL_RESTORE_SECONDS: Final = 10
DEFAULT_DRY_RUN_REMINDER_SECONDS: Final = 3600
DEFAULT_READY_BATTERY_PCT: Final = 90.0

SSH_SHUTDOWN_KEY_NAME: Final = "id_ups_shutdown"
SSH_PROBE_KEY_NAME: Final = "id_ups_probe"
SSH_KNOWN_HOSTS_NAME: Final = "known_hosts"

SERVICE_RUN_PROBE: Final = "run_probe"
SERVICE_GENERATE_SSH_KEYS: Final = "generate_ssh_keys"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_FORCE_REPIN: Final = "force_repin"

STORAGE_VERSION: Final = 2
STORAGE_KEY_PREFIX: Final = f"{DOMAIN}_state"
