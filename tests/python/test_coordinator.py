"""End-to-end coordinator lifecycle & multi-UPS tests (runs inside Home Assistant Core)."""

from __future__ import annotations

import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

HAS_HOMEASSISTANT = importlib.util.find_spec("homeassistant") is not None


def _make_fake_hass(states_map: dict[str, str]) -> MagicMock:
    hass = MagicMock()
    hass.is_running = True
    hass.states = MagicMock()
    hass.states.get.side_effect = lambda eid: (
        SimpleNamespace(state=states_map[eid]) if eid in states_map else None
    )
    hass.services = MagicMock()
    hass.services.async_call = AsyncMock()
    hass.bus = MagicMock()
    hass.async_create_task = MagicMock(side_effect=lambda coro: coro.close())
    return hass


def _make_entry(
    entry_id: str,
    name: str,
    *,
    stage1: str = "UNAS=192.0.2.20, UNVR=192.0.2.21",
    stage2: str = "UDM=192.0.2.1",
    shutdown_ha: bool = True,
) -> SimpleNamespace:
    return SimpleNamespace(
        entry_id=entry_id,
        title=name,
        data={
            "name": name,
            "stage1_targets": stage1,
            "stage2_targets": stage2,
            "shutdown_ha_host_default": shutdown_ha,
            "ups_status_entity": f"sensor.{entry_id}_status_data",
            "ups_battery_entity": f"sensor.{entry_id}_battery_charge",
            "ups_runtime_entity": f"sensor.{entry_id}_battery_runtime",
            "ups_shutdown_button_entity": f"button.{entry_id}_shutdown_return",
            "notify_service": "notify.mobile_app_test",
        },
        options={},
        async_on_unload=MagicMock(),
    )


@unittest.skipUnless(HAS_HOMEASSISTANT, "homeassistant package not installed in local env")
class TestCoordinatorLifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_multi_ups_stage2_respects_shutdown_ha_host_flag(self) -> None:
        from custom_components.ha_shutdown.coordinator import HaShutdownCoordinator
        from custom_components.ha_shutdown.ssh_client import CommandResult
        from custom_components.ha_shutdown.state_machine import UpsState

        states = {
            "sensor.storage_ups_status_data": "OB DISCHRG",
            "sensor.storage_ups_battery_charge": "80",
            "sensor.network_ups_status_data": "OB DISCHRG",
            "sensor.network_ups_battery_charge": "80",
        }

        with (
            patch(
                "custom_components.ha_shutdown.coordinator.async_shutdown",
                new=AsyncMock(return_value=CommandResult(True, 0, "", "", "sent")),
            ) as mock_shutdown,
            patch(
                "custom_components.ha_shutdown.coordinator.async_ping",
                new=AsyncMock(return_value=False),
            ),
            patch("custom_components.ha_shutdown.coordinator.asyncio.sleep", new=AsyncMock()),
            patch(
                "custom_components.ha_shutdown.coordinator.Store.async_save",
                new=AsyncMock(),
            ),
        ):
            # Storage UPS: does NOT power HA Yellow -> must NOT call hassio.host_shutdown
            hass_storage = _make_fake_hass(states)
            coord_storage = HaShutdownCoordinator(
                hass_storage,
                _make_entry("storage_ups", "Storage UPS", stage2="", shutdown_ha=False),
            )
            coord_storage._dry_run = False
            coord_storage._state = UpsState.STORAGE_DOWN
            await coord_storage._async_execute_stage2("stage2_timer")

            storage_calls = [
                (c.args[0], c.args[1]) for c in hass_storage.services.async_call.call_args_list
            ]
            self.assertIn(("button", "press"), storage_calls)
            self.assertNotIn(("hassio", "host_shutdown"), storage_calls)

            # Network UPS: powers HA Yellow -> MUST call button.press, UDM shutdown, then hassio.host_shutdown
            hass_net = _make_fake_hass(states)
            coord_net = HaShutdownCoordinator(
                hass_net,
                _make_entry(
                    "network_ups",
                    "Network UPS",
                    stage2="UDM=192.0.2.1",
                    shutdown_ha=True,
                ),
            )
            coord_net._dry_run = False
            coord_net._state = UpsState.STORAGE_DOWN
            await coord_net._async_execute_stage2("stage2_timer")

            net_calls = [
                (c.args[0], c.args[1]) for c in hass_net.services.async_call.call_args_list
            ]
            self.assertIn(("button", "press"), net_calls)
            self.assertIn(("hassio", "host_shutdown"), net_calls)
            self.assertLess(
                net_calls.index(("button", "press")),
                net_calls.index(("hassio", "host_shutdown")),
            )
            mock_shutdown.assert_awaited_with("192.0.2.1", "root", "/config/.ssh")

    async def test_stage1_parallel_fault_isolation_and_early_lb_escalation(self) -> None:
        from custom_components.ha_shutdown.coordinator import HaShutdownCoordinator
        from custom_components.ha_shutdown.ssh_client import CommandResult
        from custom_components.ha_shutdown.state_machine import UpsState

        states = {
            "sensor.rack_status_data": "OB DISCHRG LB",
            "sensor.rack_battery_charge": "12",
        }
        hass = _make_fake_hass(states)
        coord = HaShutdownCoordinator(hass, _make_entry("rack", "Rack UPS"))
        coord._dry_run = False
        coord._state = UpsState.ON_BATTERY_GRACE

        shutdown_hosts: list[str] = []

        async def _fake_shutdown(host: str, *_args: object) -> CommandResult:
            shutdown_hosts.append(host)
            if host == "192.0.2.20":
                raise RuntimeError("simulated network timeout")
            return CommandResult(True, 255, "", "closed by remote host", "sent_connection_closed")

        with (
            patch(
                "custom_components.ha_shutdown.coordinator.async_shutdown",
                side_effect=_fake_shutdown,
            ),
            patch(
                "custom_components.ha_shutdown.coordinator.async_ping",
                new=AsyncMock(return_value=True),
            ),
            patch("custom_components.ha_shutdown.coordinator.asyncio.sleep", new=AsyncMock()),
            patch(
                "custom_components.ha_shutdown.coordinator.Store.async_save",
                new=AsyncMock(),
            ),
        ):
            escalate = await coord._async_execute_stage1("stage1_timer")

        self.assertEqual(sorted(shutdown_hosts), ["192.0.2.20", "192.0.2.21"])
        self.assertTrue(escalate)
        self.assertEqual(coord._state, UpsState.STORAGE_DOWN)

    async def test_dry_run_never_calls_shutdown_button_or_host_shutdown(self) -> None:
        from custom_components.ha_shutdown.coordinator import HaShutdownCoordinator
        from custom_components.ha_shutdown.ssh_client import CommandResult

        states = {
            "sensor.rack_status_data": "OB DISCHRG",
            "sensor.rack_battery_charge": "90",
        }
        hass = _make_fake_hass(states)
        coord = HaShutdownCoordinator(hass, _make_entry("rack", "Rack UPS"))
        coord._dry_run = True

        with (
            patch(
                "custom_components.ha_shutdown.coordinator.async_probe",
                new=AsyncMock(return_value=CommandResult(True, 0, "ok", "")),
            ) as mock_probe,
            patch(
                "custom_components.ha_shutdown.coordinator.async_shutdown",
                new=AsyncMock(),
            ) as mock_shutdown,
            patch(
                "custom_components.ha_shutdown.coordinator.Store.async_save",
                new=AsyncMock(),
            ),
        ):
            await coord._async_execute_stage1("stage1_timer")
            await coord._async_execute_stage2("stage2_timer")

        self.assertEqual(mock_probe.await_count, 3)
        mock_shutdown.assert_not_called()
        called_services = [(c.args[0], c.args[1]) for c in hass.services.async_call.call_args_list]
        self.assertNotIn(("button", "press"), called_services)
        self.assertNotIn(("hassio", "host_shutdown"), called_services)

    async def test_adaptive_polling_and_readiness_probe(self) -> None:
        from custom_components.ha_shutdown.const import (
            DEFAULT_ACTIVE_POLL_INTERVAL_SECONDS,
            DEFAULT_IDLE_POLL_INTERVAL_SECONDS,
        )
        from custom_components.ha_shutdown.coordinator import HaShutdownCoordinator
        from custom_components.ha_shutdown.ssh_client import CommandResult
        from custom_components.ha_shutdown.state_machine import UpsFlags

        states = {
            "sensor.rack_status_data": "OL",
            "sensor.rack_battery_charge": "100",
        }
        hass = _make_fake_hass(states)
        coord = HaShutdownCoordinator(hass, _make_entry("rack", "Rack UPS"))

        coord._sync_poll_interval(UpsFlags(True, True, False, False))
        self.assertEqual(coord.update_interval.total_seconds(), DEFAULT_IDLE_POLL_INTERVAL_SECONDS)

        coord._sync_poll_interval(UpsFlags(True, False, True, False))
        self.assertEqual(
            coord.update_interval.total_seconds(), DEFAULT_ACTIVE_POLL_INTERVAL_SECONDS
        )

        with (
            patch(
                "custom_components.ha_shutdown.coordinator.async_probe",
                new=AsyncMock(return_value=CommandResult(False, 255, "", "Permission denied")),
            ),
            patch(
                "custom_components.ha_shutdown.coordinator.Store.async_save",
                new=AsyncMock(),
            ),
        ):
            ok = await coord.async_run_readiness_probe()

        self.assertFalse(ok)
        self.assertFalse(coord._last_probe_ok)
        snap = coord._build_snapshot()
        self.assertIn("ssh_probe_not_ok", snap.readiness_issues)
        self.assertIn("dry_run_enabled", snap.readiness_issues)


if __name__ == "__main__":
    unittest.main()
