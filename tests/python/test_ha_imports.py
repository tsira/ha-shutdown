"""Integration import, config-flow, and service targeting tests (runs inside HA Core)."""

from __future__ import annotations

import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock

HAS_HOMEASSISTANT = importlib.util.find_spec("homeassistant") is not None


@unittest.skipUnless(HAS_HOMEASSISTANT, "homeassistant package not installed in local env")
class TestHomeAssistantIntegration(unittest.TestCase):
    def test_all_platforms_import_cleanly(self) -> None:
        import custom_components.ha_shutdown as comp
        from custom_components.ha_shutdown import (
            binary_sensor,
            button,
            config_flow,
            coordinator,
            sensor,
            switch,
        )

        self.assertEqual(len(comp.PLATFORMS), 4)
        self.assertIsNotNone(binary_sensor.async_setup_entry)
        self.assertIsNotNone(button.async_setup_entry)
        self.assertIsNotNone(sensor.async_setup_entry)
        self.assertIsNotNone(switch.async_setup_entry)
        self.assertIsNotNone(coordinator.HaShutdownCoordinator)
        self.assertEqual(config_flow.HaShutdownConfigFlow.VERSION, 1)

    def test_config_flow_input_validation_single_and_multi_targets(self) -> None:
        from custom_components.ha_shutdown.config_flow import _validate_inputs
        from custom_components.ha_shutdown.const import (
            CONF_NAME,
            CONF_NOTIFY_SERVICE,
            CONF_SSH_DIR,
            CONF_STAGE1_TARGETS,
            CONF_STAGE2_TARGETS,
            CONF_UBNT_SYSTOOL_PATH,
        )

        cleaned, errors = _validate_inputs(
            {
                CONF_NAME: "Storage UPS",
                CONF_STAGE1_TARGETS: "UNAS=192.0.2.20",
                CONF_STAGE2_TARGETS: "",
                CONF_NOTIFY_SERVICE: "notify.mobile_app_test",
                CONF_SSH_DIR: "/config/.ssh",
                CONF_UBNT_SYSTOOL_PATH: "/sbin/ubnt-systool",
            }
        )
        self.assertEqual(errors, {})
        self.assertEqual(cleaned[CONF_NAME], "Storage UPS")
        self.assertEqual(cleaned[CONF_STAGE1_TARGETS], "UNAS=192.0.2.20")
        self.assertEqual(cleaned[CONF_STAGE2_TARGETS], "")

        _, bad_errors = _validate_inputs(
            {
                CONF_NAME: "   ",
                CONF_STAGE1_TARGETS: "UNAS=192.0.2.20;id",
                CONF_STAGE2_TARGETS: "a=192.0.2.1, b=192.0.2.1",
                CONF_NOTIFY_SERVICE: "notify.",
                CONF_SSH_DIR: "/etc",
                CONF_UBNT_SYSTOOL_PATH: "/bin/sh",
            }
        )
        self.assertEqual(bad_errors[CONF_NAME], "invalid_name")
        self.assertEqual(bad_errors[CONF_STAGE1_TARGETS], "invalid_targets")
        self.assertEqual(bad_errors[CONF_STAGE2_TARGETS], "invalid_targets")
        self.assertEqual(bad_errors[CONF_NOTIFY_SERVICE], "invalid_notify_service")
        self.assertEqual(bad_errors[CONF_SSH_DIR], "invalid_path")
        self.assertEqual(bad_errors[CONF_UBNT_SYSTOOL_PATH], "invalid_path")

    def test_service_matching_coordinators_targets_specific_ups(self) -> None:
        from custom_components.ha_shutdown import _matching_coordinators

        c1, c2 = object(), object()
        hass = MagicMock()
        hass.config_entries.async_entries.return_value = [
            SimpleNamespace(entry_id="ups_a", runtime_data=c1),
            SimpleNamespace(entry_id="ups_b", runtime_data=c2),
        ]
        self.assertEqual(_matching_coordinators(hass, None), [c1, c2])
        self.assertEqual(_matching_coordinators(hass, "ups_b"), [c2])
        self.assertEqual(_matching_coordinators(hass, "missing"), [])


@unittest.skipUnless(HAS_HOMEASSISTANT, "homeassistant package not installed in local env")
class TestServiceAdminAuthorization(unittest.IsolatedAsyncioTestCase):
    async def test_require_admin_blocks_non_admin_and_allows_admin_and_system(self) -> None:
        from homeassistant.exceptions import Unauthorized

        from custom_components.ha_shutdown.auth import async_require_admin

        hass = MagicMock()
        hass.auth = MagicMock()

        # System / automation call (no user_id or no context) -> allowed
        await async_require_admin(hass, SimpleNamespace(user_id=None))
        await async_require_admin(hass, None)

        # Admin user -> allowed
        hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(is_admin=True))
        await async_require_admin(hass, SimpleNamespace(user_id="admin1"))

        # Non-admin user -> Unauthorized
        hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(is_admin=False))
        with self.assertRaises(Unauthorized):
            await async_require_admin(hass, SimpleNamespace(user_id="guest1"))

        # Unknown user -> Unauthorized
        hass.auth.async_get_user = AsyncMock(return_value=None)
        with self.assertRaises(Unauthorized):
            await async_require_admin(hass, SimpleNamespace(user_id="deleted"))

    async def test_control_entities_block_non_admin_users(self) -> None:
        """Every button and switch must enforce admin, since default HA users control all entities."""
        from homeassistant.exceptions import Unauthorized

        from custom_components.ha_shutdown import button, switch

        coordinator = MagicMock()
        coordinator.entry.entry_id = "ups_a"
        coordinator.device_info = {}
        for name in (
            "async_run_readiness_probe",
            "async_generate_keys",
            "async_trigger_stage1_manual",
            "async_set_dry_run",
            "async_set_shutdown_ha_host_stage2",
            "async_set_shutdown_stage2_targets",
        ):
            setattr(coordinator, name, AsyncMock())

        hass = MagicMock()
        hass.auth = MagicMock()

        entities = [
            button.RunReadinessProbeButton(coordinator),
            button.GenerateSshKeysButton(coordinator),
            button.TriggerStage1Button(coordinator),
            switch.UpsDryRunSwitch(coordinator),
            switch.UpsHaHostStage2Switch(coordinator),
            switch.UpsStage2TargetsSwitch(coordinator),
        ]
        actions = []
        for ent in entities:
            ent.hass = hass
            if hasattr(ent, "async_press"):
                actions.append((ent, ent.async_press))
            else:
                actions.append((ent, ent.async_turn_on))
                actions.append((ent, ent.async_turn_off))

        # Non-admin user: every control is refused and nothing reaches the coordinator
        hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(is_admin=False))
        for ent, action in actions:
            ent.async_set_context(SimpleNamespace(user_id="guest1"))
            with self.assertRaises(Unauthorized, msg=type(ent).__name__):
                await action()
        for name in (
            "async_run_readiness_probe",
            "async_generate_keys",
            "async_trigger_stage1_manual",
            "async_set_dry_run",
            "async_set_shutdown_ha_host_stage2",
            "async_set_shutdown_stage2_targets",
        ):
            getattr(coordinator, name).assert_not_awaited()

        # Admin user: every control passes through
        hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(is_admin=True))
        for ent, action in actions:
            ent.async_set_context(SimpleNamespace(user_id="admin1"))
            await action()
        coordinator.async_trigger_stage1_manual.assert_awaited_once()
        coordinator.async_generate_keys.assert_awaited_once()
        coordinator.async_set_dry_run.assert_any_await(False)

        # Automation (no user) also passes through
        coordinator.async_set_dry_run.reset_mock()
        dry_run = entities[3]
        dry_run.async_set_context(SimpleNamespace(user_id=None))
        await dry_run.async_turn_off()
        coordinator.async_set_dry_run.assert_awaited_once_with(False)


if __name__ == "__main__":
    unittest.main()
