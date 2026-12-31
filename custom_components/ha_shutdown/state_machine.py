"""Pure, deterministic two-stage UPS shutdown state machine."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .const import (
    DEFAULT_MIN_BATTERY_STAGE1_PCT,
    DEFAULT_MIN_BATTERY_STAGE2_PCT,
    DEFAULT_OB_GRACE_SECONDS,
    DEFAULT_OL_RESTORE_SECONDS,
    DEFAULT_READY_BATTERY_PCT,
    DEFAULT_STAGE1_DELAY_SECONDS,
    DEFAULT_STAGE2_DELAY_MINUTES,
)


class UpsState(StrEnum):
    """Persisted state machine phases for UPS power-loss handling."""

    IDLE = "idle"
    ON_BATTERY_GRACE = "on_battery_grace"
    SHUTTING_DOWN_STORAGE = "shutting_down_storage"
    STORAGE_DOWN = "storage_down"
    CRITICAL_SHUTDOWN = "critical_shutdown"
    MANUAL_RECOVERY_NEEDED = "manual_recovery_needed"


class Action(StrEnum):
    """Concrete actions emitted by the state machine."""

    NONE = "none"
    ENTER_GRACE = "enter_grace"
    RUN_STAGE1 = "run_stage1"
    RUN_STAGE2 = "run_stage2"
    RESTORE_IDLE = "restore_idle"
    REQUIRE_MANUAL_RECOVERY = "require_manual_recovery"


@dataclass(frozen=True)
class UpsFlags:
    """Parsed NUT status_data tokens (e.g. 'OL CHRG', 'OB DISCHRG LB')."""

    available: bool
    online: bool
    on_battery: bool
    low_battery: bool


@dataclass(frozen=True)
class PolicyConfig:
    """Timing and battery thresholds for Stage 1 and Stage 2."""

    stage1_delay_seconds: int = DEFAULT_STAGE1_DELAY_SECONDS
    stage2_delay_minutes: int = DEFAULT_STAGE2_DELAY_MINUTES
    min_battery_stage1_pct: float = float(DEFAULT_MIN_BATTERY_STAGE1_PCT)
    min_battery_stage2_pct: float = float(DEFAULT_MIN_BATTERY_STAGE2_PCT)
    ob_grace_seconds: int = DEFAULT_OB_GRACE_SECONDS
    ol_restore_seconds: int = DEFAULT_OL_RESTORE_SECONDS


@dataclass(frozen=True)
class EvaluationInput:
    """Snapshot of inputs evaluated by the state machine."""

    state: UpsState
    flags: UpsFlags
    battery_pct: float | None
    on_battery_seconds: float
    online_seconds: float
    all_stage1_online: bool
    dry_run: bool


@dataclass(frozen=True)
class Decision:
    """Output action and next state."""

    action: Action
    next_state: UpsState
    reason: str = ""


def parse_ups_flags(status_data: str | None) -> UpsFlags:
    """Parse NUT raw ups.status token strings cleanly."""
    if not status_data:
        return UpsFlags(available=False, online=False, on_battery=False, low_battery=False)
    raw = status_data.strip()
    if raw.lower() in {"unknown", "unavailable", "none"}:
        return UpsFlags(available=False, online=False, on_battery=False, low_battery=False)
    tokens = set(raw.split())
    return UpsFlags(
        available=True,
        online="OL" in tokens,
        on_battery="OB" in tokens,
        low_battery="LB" in tokens,
    )


def parse_float(raw: str | float | int | None) -> float | None:
    """Parse numeric HA state strings, returning None when unavailable."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip()
    if not text or text.lower() in {"unknown", "unavailable", "none"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def readiness_issues(
    flags: UpsFlags,
    battery_pct: float | None,
    last_probe_ok: bool,
    dry_run: bool,
    all_stage1_online: bool,
    min_ready_battery_pct: float = DEFAULT_READY_BATTERY_PCT,
) -> tuple[str, ...]:
    """Return explicit list of reasons live outage protection is not ready."""
    issues: list[str] = []
    if not flags.available:
        issues.append("ups_unavailable")
    elif not flags.online:
        issues.append("ups_not_online")
    if battery_pct is None:
        issues.append("battery_unknown")
    elif battery_pct < min_ready_battery_pct:
        issues.append(f"battery_below_{int(min_ready_battery_pct)}pct")
    if not last_probe_ok:
        issues.append("ssh_probe_not_ok")
    if dry_run:
        issues.append("dry_run_enabled")
    if not all_stage1_online:
        issues.append("stage1_target_offline")
    return tuple(issues)


def is_system_ready(
    flags: UpsFlags,
    battery_pct: float | None,
    last_probe_ok: bool,
    dry_run: bool,
    all_stage1_online: bool,
    min_ready_battery_pct: float = DEFAULT_READY_BATTERY_PCT,
) -> bool:
    """Return True iff every readiness condition for live outage protection holds."""
    return (
        len(
            readiness_issues(
                flags=flags,
                battery_pct=battery_pct,
                last_probe_ok=last_probe_ok,
                dry_run=dry_run,
                all_stage1_online=all_stage1_online,
                min_ready_battery_pct=min_ready_battery_pct,
            )
        )
        == 0
    )


def should_escalate_stage2_immediately(
    flags: UpsFlags,
    battery_pct: float | None,
    cfg: PolicyConfig,
) -> bool:
    """True when battery reaches LB or Stage 2 floor (cuts Stage 1 ping wait early)."""
    if not flags.available or not flags.on_battery:
        return False
    if flags.low_battery:
        return True
    return battery_pct is not None and battery_pct <= cfg.min_battery_stage2_pct


def evaluate_transition(inp: EvaluationInput, cfg: PolicyConfig) -> Decision:
    """Evaluate a pure, deterministic state transition from the current snapshot."""
    if not inp.flags.available:
        return Decision(Action.NONE, inp.state, "ups_unavailable")

    if inp.flags.on_battery:
        stage2_sec = cfg.stage2_delay_minutes * 60
        stage2_batt = inp.battery_pct is not None and inp.battery_pct <= cfg.min_battery_stage2_pct
        if inp.state != UpsState.CRITICAL_SHUTDOWN and (
            inp.on_battery_seconds >= stage2_sec or inp.flags.low_battery or stage2_batt
        ):
            reason = (
                "low_battery_flag"
                if inp.flags.low_battery
                else ("stage2_battery_floor" if stage2_batt else "stage2_timer")
            )
            return Decision(Action.RUN_STAGE2, UpsState.CRITICAL_SHUTDOWN, reason)

        stage1_batt = inp.battery_pct is not None and inp.battery_pct <= cfg.min_battery_stage1_pct
        if inp.state in {UpsState.IDLE, UpsState.ON_BATTERY_GRACE} and (
            inp.on_battery_seconds >= cfg.stage1_delay_seconds or stage1_batt
        ):
            reason = "stage1_battery_floor" if stage1_batt else "stage1_timer"
            return Decision(Action.RUN_STAGE1, UpsState.SHUTTING_DOWN_STORAGE, reason)

        if inp.state == UpsState.IDLE and inp.on_battery_seconds >= cfg.ob_grace_seconds:
            return Decision(Action.ENTER_GRACE, UpsState.ON_BATTERY_GRACE, "power_loss")

        return Decision(Action.NONE, inp.state, "waiting_on_battery")

    if inp.flags.online:
        if inp.state == UpsState.MANUAL_RECOVERY_NEEDED:
            if inp.all_stage1_online:
                return Decision(Action.RESTORE_IDLE, UpsState.IDLE, "targets_back_online")
            return Decision(Action.NONE, inp.state, "awaiting_manual_power_on")

        if inp.state == UpsState.IDLE or inp.online_seconds < cfg.ol_restore_seconds:
            return Decision(Action.NONE, inp.state, "online_debounce")

        if inp.state == UpsState.ON_BATTERY_GRACE:
            return Decision(Action.RESTORE_IDLE, UpsState.IDLE, "restored_before_stage1")

        if inp.dry_run:
            return Decision(Action.RESTORE_IDLE, UpsState.IDLE, "dry_run_restored")

        if inp.all_stage1_online:
            return Decision(Action.RESTORE_IDLE, UpsState.IDLE, "restored_all_online")

        return Decision(
            Action.REQUIRE_MANUAL_RECOVERY,
            UpsState.MANUAL_RECOVERY_NEEDED,
            "targets_off_after_restore",
        )

    return Decision(Action.NONE, inp.state, "no_matching_flag")
