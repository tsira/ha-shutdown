"""Unit tests for custom_components.ha_shutdown.state_machine."""

from __future__ import annotations

import unittest

from _loader import ensure_pure_submodules_importable

ensure_pure_submodules_importable()

from custom_components.ha_shutdown.state_machine import (  # noqa: E402
    Action,
    EvaluationInput,
    PolicyConfig,
    UpsFlags,
    UpsState,
    evaluate_transition,
    is_system_ready,
    parse_float,
    parse_ups_flags,
    readiness_issues,
    should_escalate_stage2_immediately,
)


class TestParseHelpers(unittest.TestCase):
    def test_parse_ups_flags_br1500g_tokens(self) -> None:
        self.assertEqual(
            parse_ups_flags("OB DISCHRG"),
            UpsFlags(available=True, online=False, on_battery=True, low_battery=False),
        )
        self.assertEqual(
            parse_ups_flags("OB DISCHRG LB"),
            UpsFlags(available=True, online=False, on_battery=True, low_battery=True),
        )
        self.assertEqual(
            parse_ups_flags("OL CHRG"),
            UpsFlags(available=True, online=True, on_battery=False, low_battery=False),
        )

    def test_parse_ups_flags_unavailable(self) -> None:
        for val in (None, "", "unknown", "unavailable", "None"):
            flags = parse_ups_flags(val)
            self.assertFalse(flags.available)
            self.assertFalse(flags.on_battery)
            self.assertFalse(flags.online)

    def test_parse_float(self) -> None:
        self.assertEqual(parse_float("98.5"), 98.5)
        self.assertEqual(parse_float(100), 100.0)
        self.assertIsNone(parse_float("unavailable"))
        self.assertIsNone(parse_float(None))
        self.assertIsNone(parse_float("not-a-number"))


class TestStateMachine(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = PolicyConfig(
            stage1_delay_seconds=90,
            stage2_delay_minutes=7,
            min_battery_stage1_pct=40.0,
            min_battery_stage2_pct=15.0,
        )
        self.ob = UpsFlags(True, False, True, False)
        self.ob_lb = UpsFlags(True, False, True, True)
        self.ol = UpsFlags(True, True, False, False)

    def test_brief_flicker_under_5s_does_nothing(self) -> None:
        d = evaluate_transition(
            EvaluationInput(UpsState.IDLE, self.ob, 99.0, 3.0, 0.0, True, False),
            self.cfg,
        )
        self.assertEqual(d.action, Action.NONE)
        self.assertEqual(d.next_state, UpsState.IDLE)

    def test_grace_after_5s_then_restore_before_stage1(self) -> None:
        d1 = evaluate_transition(
            EvaluationInput(UpsState.IDLE, self.ob, 98.0, 6.0, 0.0, True, False),
            self.cfg,
        )
        self.assertEqual(d1.action, Action.ENTER_GRACE)
        self.assertEqual(d1.next_state, UpsState.ON_BATTERY_GRACE)

        d2 = evaluate_transition(
            EvaluationInput(UpsState.ON_BATTERY_GRACE, self.ol, 97.0, 0.0, 12.0, True, False),
            self.cfg,
        )
        self.assertEqual(d2.action, Action.RESTORE_IDLE)
        self.assertEqual(d2.next_state, UpsState.IDLE)

    def test_stage1_fires_at_90s(self) -> None:
        d = evaluate_transition(
            EvaluationInput(UpsState.ON_BATTERY_GRACE, self.ob, 95.0, 90.0, 0.0, True, False),
            self.cfg,
        )
        self.assertEqual(d.action, Action.RUN_STAGE1)
        self.assertEqual(d.next_state, UpsState.SHUTTING_DOWN_STORAGE)
        self.assertEqual(d.reason, "stage1_timer")

    def test_stage1_fires_immediately_on_battery_floor(self) -> None:
        d = evaluate_transition(
            EvaluationInput(UpsState.IDLE, self.ob, 38.0, 1.0, 0.0, True, False),
            self.cfg,
        )
        self.assertEqual(d.action, Action.RUN_STAGE1)
        self.assertEqual(d.reason, "stage1_battery_floor")

    def test_stage2_fires_at_7_minutes(self) -> None:
        d = evaluate_transition(
            EvaluationInput(UpsState.STORAGE_DOWN, self.ob, 85.0, 420.0, 0.0, False, False),
            self.cfg,
        )
        self.assertEqual(d.action, Action.RUN_STAGE2)
        self.assertEqual(d.next_state, UpsState.CRITICAL_SHUTDOWN)
        self.assertEqual(d.reason, "stage2_timer")

    def test_stage2_fires_on_low_battery_or_15_pct(self) -> None:
        d_lb = evaluate_transition(
            EvaluationInput(UpsState.IDLE, self.ob_lb, 50.0, 1.0, 0.0, True, False),
            self.cfg,
        )
        self.assertEqual(d_lb.action, Action.RUN_STAGE2)
        self.assertEqual(d_lb.reason, "low_battery_flag")

        d_floor = evaluate_transition(
            EvaluationInput(UpsState.STORAGE_DOWN, self.ob, 15.0, 120.0, 0.0, False, False),
            self.cfg,
        )
        self.assertEqual(d_floor.action, Action.RUN_STAGE2)
        self.assertEqual(d_floor.reason, "stage2_battery_floor")

    def test_stage2_is_idempotent(self) -> None:
        d = evaluate_transition(
            EvaluationInput(UpsState.CRITICAL_SHUTDOWN, self.ob_lb, 10.0, 600.0, 0.0, False, False),
            self.cfg,
        )
        self.assertEqual(d.action, Action.NONE)

    def test_short_outage_restore_triggers_manual_recovery_and_clears(self) -> None:
        d1 = evaluate_transition(
            EvaluationInput(UpsState.STORAGE_DOWN, self.ol, 88.0, 0.0, 15.0, False, False),
            self.cfg,
        )
        self.assertEqual(d1.action, Action.REQUIRE_MANUAL_RECOVERY)
        self.assertEqual(d1.next_state, UpsState.MANUAL_RECOVERY_NEEDED)

        d2 = evaluate_transition(
            EvaluationInput(UpsState.MANUAL_RECOVERY_NEEDED, self.ol, 95.0, 0.0, 60.0, True, False),
            self.cfg,
        )
        self.assertEqual(d2.action, Action.RESTORE_IDLE)
        self.assertEqual(d2.next_state, UpsState.IDLE)

    def test_dry_run_restores_cleanly_to_idle(self) -> None:
        d = evaluate_transition(
            EvaluationInput(UpsState.STORAGE_DOWN, self.ol, 95.0, 0.0, 12.0, True, True),
            self.cfg,
        )
        self.assertEqual(d.action, Action.RESTORE_IDLE)
        self.assertEqual(d.reason, "dry_run_restored")

    def test_unavailable_ups_never_triggers(self) -> None:
        unavail = UpsFlags(False, False, False, False)
        d = evaluate_transition(
            EvaluationInput(UpsState.IDLE, unavail, None, 999.0, 0.0, True, False),
            self.cfg,
        )
        self.assertEqual(d.action, Action.NONE)

    def test_readiness_issues_and_system_ready(self) -> None:
        self.assertTrue(is_system_ready(self.ol, 95.0, True, False, True))
        self.assertEqual(readiness_issues(self.ol, 95.0, True, False, True), ())
        issues = readiness_issues(self.ob, 80.0, False, True, False)
        self.assertEqual(
            issues,
            (
                "ups_not_online",
                "battery_below_90pct",
                "ssh_probe_not_ok",
                "dry_run_enabled",
                "stage1_target_offline",
            ),
        )

    def test_should_escalate_stage2_immediately(self) -> None:
        self.assertTrue(should_escalate_stage2_immediately(self.ob_lb, 50.0, self.cfg))
        self.assertTrue(should_escalate_stage2_immediately(self.ob, 15.0, self.cfg))
        self.assertFalse(should_escalate_stage2_immediately(self.ob, 45.0, self.cfg))
        self.assertFalse(should_escalate_stage2_immediately(self.ol, 10.0, self.cfg))


if __name__ == "__main__":
    unittest.main()
