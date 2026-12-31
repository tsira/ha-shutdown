"""Coordinator driving UPS monitoring, event-driven timers, SSH probes, and two-stage shutdown."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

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
    DEFAULT_ACTIVE_POLL_INTERVAL_SECONDS,
    DEFAULT_DRY_RUN_REMINDER_SECONDS,
    DEFAULT_IDLE_POLL_INTERVAL_SECONDS,
    DEFAULT_MIN_BATTERY_STAGE1_PCT,
    DEFAULT_MIN_BATTERY_STAGE2_PCT,
    DEFAULT_NAME,
    DEFAULT_SSH_DIR,
    DEFAULT_SSH_USER,
    DEFAULT_STAGE1_DELAY_SECONDS,
    DEFAULT_STAGE2_DELAY_MINUTES,
    DEFAULT_UBNT_SYSTOOL_PATH,
    DOMAIN,
    STORAGE_KEY_PREFIX,
    STORAGE_VERSION,
)
from .ssh_client import (
    CommandResult,
    KeySetupResult,
    TargetSpec,
    ValidationError,
    async_generate_ssh_keys,
    async_ping,
    async_probe,
    async_shutdown,
    parse_targets,
    sanitize_error_text,
    validate_notify_service,
)
from .state_machine import (
    Action,
    EvaluationInput,
    PolicyConfig,
    UpsFlags,
    UpsState,
    evaluate_transition,
    parse_float,
    parse_ups_flags,
    readiness_issues,
    should_escalate_stage2_immediately,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class CoordinatorSnapshot:
    """Latest polled and derived state exposed to Home Assistant entities."""

    state: UpsState = UpsState.IDLE
    dry_run: bool = True
    shutdown_stage2_targets: bool = True
    shutdown_ha_host_stage2: bool = True
    last_probe_ok: bool = False
    probe_details: dict[str, str] = field(default_factory=dict)
    target_online: dict[str, bool] = field(default_factory=dict)
    ups_flags: UpsFlags = field(default_factory=lambda: UpsFlags(False, False, False, False))
    battery_pct: float | None = None
    runtime_sec: float | None = None
    readiness_issues: tuple[str, ...] = ()
    system_ready: bool = False


class HaShutdownCoordinator(DataUpdateCoordinator[CoordinatorSnapshot]):
    """Manages exact outage timers, adaptive ping polling, SSH probes, and two-stage shutdown."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(seconds=DEFAULT_IDLE_POLL_INTERVAL_SECONDS),
        )
        self.entry = entry
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry.entry_id}"
        )
        self._state = UpsState.IDLE
        self._dry_run = True
        self._shutdown_stage2_targets = True
        self._shutdown_ha_host_stage2 = bool(self._cfg(CONF_SHUTDOWN_HA_HOST_DEFAULT, True))
        self._last_probe_ok = False
        self._probe_details: dict[str, str] = {}
        self._target_online: dict[str, bool] = {}
        self._ob_since: float | None = None
        self._ol_since: float | None = None
        self._action_lock = asyncio.Lock()
        self._unsubs: list[Callable[[], None]] = []
        self._phase_timers: list[Callable[[], None]] = []
        self._dry_run_timer_cancel: Callable[[], None] | None = None

    @property
    def ups_name(self) -> str:
        return str(self._cfg(CONF_NAME, self.entry.title or DEFAULT_NAME))

    @property
    def device_info(self) -> DeviceInfo:
        """Return per-UPS DeviceInfo so multiple UPS entries stay cleanly separated."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.entry.entry_id)},
            name=self.ups_name,
            manufacturer="tsira",
            model="NUT + Forced-Command SSH Orchestrator",
            entry_type=DeviceEntryType.SERVICE,
        )

    def _cfg(self, key: str, default: Any = None) -> Any:
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key, default)

    @property
    def stage1_targets(self) -> tuple[TargetSpec, ...]:
        return parse_targets(str(self._cfg(CONF_STAGE1_TARGETS, "")), required=False)

    @property
    def stage2_targets(self) -> tuple[TargetSpec, ...]:
        return parse_targets(str(self._cfg(CONF_STAGE2_TARGETS, "") or ""), required=False)

    @property
    def all_targets(self) -> tuple[TargetSpec, ...]:
        seen: set[str] = set()
        merged: list[TargetSpec] = []
        for target in (*self.stage1_targets, *self.stage2_targets):
            if target.slug not in seen:
                seen.add(target.slug)
                merged.append(target)
        return tuple(merged)

    @property
    def ssh_user(self) -> str:
        return str(self._cfg(CONF_SSH_USER, DEFAULT_SSH_USER))

    @property
    def ssh_dir(self) -> str:
        return str(self._cfg(CONF_SSH_DIR, DEFAULT_SSH_DIR))

    @property
    def ubnt_systool_path(self) -> str:
        return str(self._cfg(CONF_UBNT_SYSTOOL_PATH, DEFAULT_UBNT_SYSTOOL_PATH))

    @property
    def policy(self) -> PolicyConfig:
        return PolicyConfig(
            stage1_delay_seconds=int(
                self._cfg(CONF_STAGE1_DELAY_SECONDS, DEFAULT_STAGE1_DELAY_SECONDS)
            ),
            stage2_delay_minutes=int(
                self._cfg(CONF_STAGE2_DELAY_MINUTES, DEFAULT_STAGE2_DELAY_MINUTES)
            ),
            min_battery_stage1_pct=float(
                self._cfg(CONF_MIN_BATTERY_STAGE1_PCT, DEFAULT_MIN_BATTERY_STAGE1_PCT)
            ),
            min_battery_stage2_pct=float(
                self._cfg(CONF_MIN_BATTERY_STAGE2_PCT, DEFAULT_MIN_BATTERY_STAGE2_PCT)
            ),
        )

    def _all_stage1_online(self) -> bool:
        targets = self.stage1_targets
        return bool(targets) and all(self._target_online.get(t.slug, False) for t in targets)

    def _all_stage1_offline(self) -> bool:
        targets = self.stage1_targets
        return bool(targets) and all(not self._target_online.get(t.slug, False) for t in targets)

    async def async_initialize(self) -> None:
        """Load persisted state, attach NUT listeners, and schedule daily probe."""
        saved = await self._store.async_load()
        if isinstance(saved, dict):
            raw_state = saved.get("state", UpsState.IDLE.value)
            try:
                self._state = UpsState(raw_state)
            except ValueError:
                self._state = UpsState.IDLE
            self._dry_run = bool(saved.get("dry_run", True))
            self._shutdown_stage2_targets = bool(saved.get("shutdown_stage2_targets", True))
            self._shutdown_ha_host_stage2 = bool(
                saved.get(
                    "shutdown_ha_host_stage2",
                    self._cfg(CONF_SHUTDOWN_HA_HOST_DEFAULT, True),
                )
            )
            self._last_probe_ok = bool(saved.get("last_probe_ok", False))
            raw_details = saved.get("probe_details")
            if isinstance(raw_details, dict):
                self._probe_details = {str(k): str(v) for k, v in raw_details.items()}

        watched = [
            e
            for e in (
                self._cfg(CONF_UPS_STATUS_ENTITY),
                self._cfg(CONF_UPS_BATTERY_ENTITY),
                self._cfg(CONF_UPS_RUNTIME_ENTITY),
            )
            if e
        ]
        if watched:
            self._unsubs.append(
                async_track_state_change_event(self.hass, watched, self._handle_ups_state_event)
            )

        self._unsubs.append(
            async_track_time_change(self.hass, self._handle_daily_check, hour=9, minute=0, second=0)
        )

        if self._dry_run:
            self._schedule_dry_run_reminder()

        if self._state in {UpsState.CRITICAL_SHUTDOWN, UpsState.MANUAL_RECOVERY_NEEDED}:
            if self.hass.is_running:
                self.hass.async_create_task(self._async_startup_reconcile())
            else:
                self._unsubs.append(
                    self.hass.bus.async_listen_once(
                        EVENT_HOMEASSISTANT_STARTED,
                        lambda _ev: self.hass.async_create_task(self._async_startup_reconcile()),
                    )
                )

    async def async_shutdown_listeners(self) -> None:
        """Detach all event listeners and timers on entry unload."""
        while self._unsubs:
            self._unsubs.pop()()
        self._cancel_phase_timers()
        self._cancel_dry_run_reminder()

    async def _async_save_state(self) -> None:
        await self._store.async_save(
            {
                "state": self._state.value,
                "dry_run": self._dry_run,
                "shutdown_stage2_targets": self._shutdown_stage2_targets,
                "shutdown_ha_host_stage2": self._shutdown_ha_host_stage2,
                "last_probe_ok": self._last_probe_ok,
                "probe_details": self._probe_details,
            }
        )

    def _sync_poll_interval(self, flags: UpsFlags) -> None:
        """Poll fast (15s) during active outage/recovery, gently (60s) when idle & online."""
        active = flags.on_battery or self._state != UpsState.IDLE
        target_sec = (
            DEFAULT_ACTIVE_POLL_INTERVAL_SECONDS if active else DEFAULT_IDLE_POLL_INTERVAL_SECONDS
        )
        desired = timedelta(seconds=target_sec)
        if self.update_interval != desired:
            self.update_interval = desired

    def _cancel_phase_timers(self) -> None:
        while self._phase_timers:
            self._phase_timers.pop()()

    def _schedule_timer(self, delay_sec: float) -> None:
        """Schedule an exact evaluation wake-up without relying on ping polling."""
        safe_delay = max(0.05, delay_sec)

        @callback
        def _on_fire(_now: datetime) -> None:
            self.hass.async_create_task(self._async_evaluate_and_push())

        self._phase_timers.append(async_call_later(self.hass, safe_delay, _on_fire))

    def _read_ups_telemetry(self) -> tuple[UpsFlags, float | None, float | None]:
        status_ent = self._cfg(CONF_UPS_STATUS_ENTITY)
        batt_ent = self._cfg(CONF_UPS_BATTERY_ENTITY)
        rt_ent = self._cfg(CONF_UPS_RUNTIME_ENTITY)

        status_st = self.hass.states.get(status_ent) if status_ent else None
        batt_st = self.hass.states.get(batt_ent) if batt_ent else None
        rt_st = self.hass.states.get(rt_ent) if rt_ent else None

        flags = parse_ups_flags(status_st.state if status_st else None)
        battery_pct = parse_float(batt_st.state if batt_st else None)
        runtime_sec = parse_float(rt_st.state if rt_st else None)
        return flags, battery_pct, runtime_sec

    def _build_snapshot(self) -> CoordinatorSnapshot:
        flags, battery_pct, runtime_sec = self._read_ups_telemetry()
        issues = readiness_issues(
            flags=flags,
            battery_pct=battery_pct,
            last_probe_ok=self._last_probe_ok,
            dry_run=self._dry_run,
            all_stage1_online=self._all_stage1_online(),
        )
        return CoordinatorSnapshot(
            state=self._state,
            dry_run=self._dry_run,
            shutdown_stage2_targets=self._shutdown_stage2_targets,
            shutdown_ha_host_stage2=self._shutdown_ha_host_stage2,
            last_probe_ok=self._last_probe_ok,
            probe_details=dict(self._probe_details),
            target_online=dict(self._target_online),
            ups_flags=flags,
            battery_pct=battery_pct,
            runtime_sec=runtime_sec,
            readiness_issues=issues,
            system_ready=(len(issues) == 0),
        )

    def _update_clocks_and_timers(self, flags: UpsFlags, now: float) -> tuple[float, float]:
        if flags.on_battery:
            if self._ob_since is None:
                self._ob_since = now
                self._ol_since = None
                self._cancel_phase_timers()
                cfg = self.policy
                self._schedule_timer(float(cfg.ob_grace_seconds) + 0.1)
                self._schedule_timer(float(cfg.stage1_delay_seconds) + 0.1)
                self._schedule_timer(float(cfg.stage2_delay_minutes * 60) + 0.1)
            return now - self._ob_since, 0.0

        if flags.online:
            if self._ol_since is None:
                self._ol_since = now
                self._ob_since = None
                self._cancel_phase_timers()
                if self._state != UpsState.IDLE:
                    self._schedule_timer(float(self.policy.ol_restore_seconds) + 0.1)
            return 0.0, now - self._ol_since

        self._ob_since = None
        self._ol_since = None
        self._cancel_phase_timers()
        return 0.0, 0.0

    async def _async_ping_targets(self, targets: tuple[TargetSpec, ...]) -> None:
        if not targets:
            return
        results = await asyncio.gather(
            *(async_ping(t.host) for t in targets),
            return_exceptions=True,
        )
        for target, res in zip(targets, results, strict=True):
            self._target_online[target.slug] = res is True

    async def _async_update_data(self) -> CoordinatorSnapshot:
        """Poll ICMP ping status and evaluate UPS state transitions."""
        await self._async_ping_targets(self.all_targets)
        await self._async_evaluate()
        return self._build_snapshot()

    @callback
    def _handle_ups_state_event(self, _event: Event) -> None:
        self.hass.async_create_task(self._async_evaluate_and_push())

    async def _async_evaluate_and_push(self) -> None:
        await self._async_evaluate()
        self.async_set_updated_data(self._build_snapshot())

    async def _async_evaluate(self) -> None:
        async with self._action_lock:
            flags, battery_pct, runtime_sec = self._read_ups_telemetry()
            self._sync_poll_interval(flags)
            ob_sec, ol_sec = self._update_clocks_and_timers(flags, time.monotonic())
            decision = evaluate_transition(
                EvaluationInput(
                    state=self._state,
                    flags=flags,
                    battery_pct=battery_pct,
                    on_battery_seconds=ob_sec,
                    online_seconds=ol_sec,
                    all_stage1_online=self._all_stage1_online(),
                    dry_run=self._dry_run,
                ),
                self.policy,
            )
            if decision.action == Action.NONE:
                return

            if decision.action == Action.ENTER_GRACE:
                self._state = decision.next_state
                await self._async_save_state()
                rt_str = f"{runtime_sec / 60:.1f} min" if runtime_sec is not None else "unknown"
                dry_tag = " [DRY RUN]" if self._dry_run else ""
                names = ", ".join(t.label for t in self.stage1_targets)
                await self.async_notify(
                    f"{self.ups_name}: on battery{dry_tag}",
                    f"Utility power lost. Battery: {battery_pct}%, est. runtime: {rt_str}. "
                    f"Stage 1 ({names}) scheduled in {self.policy.stage1_delay_seconds}s.",
                )
            elif decision.action == Action.RUN_STAGE1:
                escalate = await self._async_execute_stage1(reason=decision.reason)
                if escalate:
                    await self._async_execute_stage2(reason="stage1_early_lb_escalation")
            elif decision.action == Action.RUN_STAGE2:
                await self._async_execute_stage2(reason=decision.reason)
            elif decision.action == Action.RESTORE_IDLE:
                prev = self._state
                self._state = UpsState.IDLE
                self._sync_poll_interval(flags)
                await self._async_save_state()
                tag = "[DRY RUN] " if self._dry_run else ""
                msg = (
                    "UPS is back online before Stage 1; all targets stayed up."
                    if prev == UpsState.ON_BATTERY_GRACE
                    else "UPS is back online and all Stage 1 targets are reachable."
                )
                await self.async_notify(f"{tag}{self.ups_name}: power restored", msg)
            elif decision.action == Action.REQUIRE_MANUAL_RECOVERY:
                self._state = UpsState.MANUAL_RECOVERY_NEEDED
                await self._async_save_state()
                offline = ", ".join(
                    t.label
                    for t in self.stage1_targets
                    if not self._target_online.get(t.slug, False)
                )
                await self.async_notify(
                    f"{self.ups_name}: power restored (targets need power-on)",
                    f"Utility power returned before Stage 2 cut UPS outlets. "
                    f"Still offline: {offline}. Power them back on manually.",
                )

    async def async_trigger_stage1_manual(self) -> None:
        """Manually invoke Stage 1 (respects dry_run switch)."""
        async with self._action_lock:
            await self._async_execute_stage1(reason="manual_trigger")
            self.async_set_updated_data(self._build_snapshot())

    async def _async_execute_stage1(self, reason: str) -> bool:
        """Execute Stage 1 shutdown; returns True if LB demands immediate Stage 2 escalation."""
        targets = self.stage1_targets
        self._state = UpsState.SHUTTING_DOWN_STORAGE
        await self._async_save_state()
        self.async_set_updated_data(self._build_snapshot())

        if self._dry_run:
            results = await asyncio.gather(
                *(async_probe(t.host, self.ssh_user, self.ssh_dir) for t in targets),
                return_exceptions=True,
            )
            summary = ", ".join(
                f"{t.label}={'OK' if isinstance(r, CommandResult) and r.ok else 'FAIL'}"
                for t, r in zip(targets, results, strict=True)
            )
            self._state = UpsState.STORAGE_DOWN
            await self._async_save_state()
            await self.async_notify(
                f"[DRY RUN] {self.ups_name}: Stage 1 triggered",
                f"Reason={reason}. Would shut down Stage 1 targets. SSH probe: {summary}.",
            )
            return False

        ssh_results = await asyncio.gather(
            *(async_shutdown(t.host, self.ssh_user, self.ssh_dir) for t in targets),
            return_exceptions=True,
        )
        ssh_summary = ", ".join(
            f"{t.label}="
            + (
                r.note or "sent"
                if isinstance(r, CommandResult) and r.ok
                else f"ERR({sanitize_error_text(r.stderr, 120)})"
                if isinstance(r, CommandResult)
                else f"ERR({sanitize_error_text(str(r), 120)})"
            )
            for t, r in zip(targets, ssh_results, strict=True)
        )

        # Wait up to 180s for Stage 1 targets to drop off ping, but break early on LB / Stage 2 floor
        escalate_now = False
        for step in range(36):
            await self._async_ping_targets(targets)
            if self._all_stage1_offline():
                break
            flags, battery_pct, _ = self._read_ups_telemetry()
            if step >= 3 and should_escalate_stage2_immediately(flags, battery_pct, self.policy):
                escalate_now = True
                break
            await asyncio.sleep(5)

        self._state = UpsState.STORAGE_DOWN
        await self._async_save_state()
        _, battery_pct, _ = self._read_ups_telemetry()
        ping_summary = ", ".join(
            f"{t.label}={'offline' if not self._target_online.get(t.slug, False) else 'ONLINE'}"
            for t in targets
        )
        await self.async_notify(
            f"{self.ups_name}: Stage 1 complete",
            f"Reason={reason}. SSH: {ssh_summary}. Ping: {ping_summary}. "
            f"Battery: {battery_pct}%. "
            f"{'Escalating immediately to Stage 2 (low battery).' if escalate_now else f'Stage 2 at {self.policy.stage2_delay_minutes} min.'}",
        )
        return escalate_now

    async def _async_execute_stage2(self, reason: str) -> None:
        stage2_console_targets = self.stage2_targets if self._shutdown_stage2_targets else ()

        if self._dry_run:
            probe_str = "none"
            if stage2_console_targets:
                results = await asyncio.gather(
                    *(
                        async_probe(t.host, self.ssh_user, self.ssh_dir)
                        for t in stage2_console_targets
                    ),
                    return_exceptions=True,
                )
                probe_str = ", ".join(
                    f"{t.label}={'OK' if isinstance(r, CommandResult) and r.ok else 'FAIL'}"
                    for t, r in zip(stage2_console_targets, results, strict=True)
                )
            self._state = UpsState.CRITICAL_SHUTDOWN
            await self._async_save_state()
            await self.async_notify(
                f"[DRY RUN] {self.ups_name}: Stage 2 triggered",
                f"Reason={reason}. Would arm UPS shutdown.return, shut down Stage 2 consoles "
                f"({probe_str}), and HA host shutdown={self._shutdown_ha_host_stage2}.",
            )
            return

        if self._state in {UpsState.IDLE, UpsState.ON_BATTERY_GRACE}:
            await asyncio.gather(
                *(async_shutdown(t.host, self.ssh_user, self.ssh_dir) for t in self.stage1_targets),
                return_exceptions=True,
            )
            for _ in range(12):
                await self._async_ping_targets(self.stage1_targets)
                if self._all_stage1_offline():
                    break
                await asyncio.sleep(5)

        self._state = UpsState.CRITICAL_SHUTDOWN
        await self._async_save_state()
        _, battery_pct, _ = self._read_ups_telemetry()
        await self.async_notify(
            f"{self.ups_name}: Stage 2 shutdown",
            f"Reason={reason}, Battery={battery_pct}%. Arming UPS delayed outlet cutoff, "
            f"Stage 2 consoles={len(stage2_console_targets)}, "
            f"HA host shutdown={self._shutdown_ha_host_stage2}.",
        )
        await asyncio.sleep(3)

        btn_ent = self._cfg(CONF_UPS_SHUTDOWN_BUTTON_ENTITY)
        if btn_ent:
            try:
                await self.hass.services.async_call(
                    "button", "press", {"entity_id": btn_ent}, blocking=True
                )
            except Exception:
                _LOGGER.exception("Failed to press UPS shutdown.return button %s", btn_ent)

        if stage2_console_targets:
            await asyncio.sleep(2)
            await asyncio.gather(
                *(
                    async_shutdown(t.host, self.ssh_user, self.ssh_dir)
                    for t in stage2_console_targets
                ),
                return_exceptions=True,
            )

        if self._shutdown_ha_host_stage2:
            await asyncio.sleep(5)
            try:
                await self.hass.services.async_call("hassio", "host_shutdown", {}, blocking=False)
            except Exception:
                _LOGGER.exception("Failed to call hassio.host_shutdown")

    async def _async_startup_reconcile(self) -> None:
        """Reconcile state after HA boots following a Stage 2 power outage."""
        for _ in range(60):
            flags, _, _ = self._read_ups_telemetry()
            await self._async_ping_targets(self.all_targets)
            if flags.online and self._all_stage1_online():
                self._state = UpsState.IDLE
                self._sync_poll_interval(flags)
                await self._async_save_state()
                await self.async_run_readiness_probe()
                await self.async_notify(
                    f"{self.ups_name}: post-outage recovery complete",
                    "UPS is online and all Stage 1 targets are back online and healthy.",
                )
                self.async_set_updated_data(self._build_snapshot())
                return
            await asyncio.sleep(5)

        self._state = UpsState.MANUAL_RECOVERY_NEEDED
        await self._async_save_state()
        flags, _, _ = self._read_ups_telemetry()
        offline = ", ".join(
            t.label for t in self.stage1_targets if not self._target_online.get(t.slug, False)
        )
        await self.async_notify(
            f"{self.ups_name}: post-outage recovery incomplete",
            f"Home Assistant booted, but not all targets returned within 5 min. "
            f"UPS online={flags.online}, still offline: {offline or 'none'}.",
        )
        self.async_set_updated_data(self._build_snapshot())

    @callback
    def _handle_daily_check(self, _now: datetime) -> None:
        self.hass.async_create_task(self._async_daily_readiness_check())

    async def _async_daily_readiness_check(self) -> None:
        await self.async_run_readiness_probe()
        flags, battery_pct, _ = self._read_ups_telemetry()
        if not flags.online or battery_pct is None or battery_pct < 90.0:
            await self.async_notify(
                f"{self.ups_name}: daily health warning",
                f"Daily UPS check failed. Online={flags.online}, Battery={battery_pct}%.",
            )

    async def async_run_readiness_probe(self) -> bool:
        """Run least-privilege SSH probe against all active targets."""
        targets = list(self.stage1_targets)
        if self._shutdown_stage2_targets:
            targets.extend(self.stage2_targets)

        results = await asyncio.gather(
            *(async_probe(t.host, self.ssh_user, self.ssh_dir) for t in targets),
            return_exceptions=True,
        )

        details: dict[str, str] = {}
        all_ok = bool(targets)
        for target, res in zip(targets, results, strict=True):
            if isinstance(res, CommandResult) and res.ok:
                details[target.label] = "ok"
            else:
                all_ok = False
                err = sanitize_error_text(
                    res.stderr if isinstance(res, CommandResult) else str(res), 160
                )
                details[target.label] = f"fail: {err}"

        self._last_probe_ok = all_ok
        self._probe_details = details
        await self._async_save_state()
        self.async_set_updated_data(self._build_snapshot())

        if not all_ok:
            summary = ", ".join(f"{k}={v}" for k, v in details.items())
            await self.async_notify(
                f"{self.ups_name}: SSH readiness FAILED",
                f"SSH readiness probe failed ({summary}). "
                "Check Console SSH, /root/.ssh/authorized_keys, and firewall rules.",
            )
        return all_ok

    async def async_generate_keys(self, force_repin: bool = False) -> KeySetupResult:
        """Generate Ed25519 keys on-device, pin host keys, and notify setup lines + fingerprints."""
        hosts = [t.host for t in self.all_targets]
        result = await async_generate_ssh_keys(
            ssh_dir=self.ssh_dir,
            hosts=hosts,
            ubnt_systool_path=self.ubnt_systool_path,
            force_repin=force_repin,
        )
        lines = "\n".join(result.authorized_keys_lines)
        fp_lines = "\n".join(
            f"- `{host}`: {', '.join(fps)}" for host, fps in result.host_fingerprints.items()
        )
        fp_section = (
            f"\n\n**Verify these pinned SHA-256 host key fingerprints** against "
            f"`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on each console:\n{fp_lines}"
            if fp_lines
            else ""
        )
        changed_lines = "\n".join(
            f"- `{host}`: now presenting {', '.join(fps)}"
            for host, fps in result.changed_fingerprints.items()
        )
        changed_section = (
            f"\n\n**WARNING: host key CHANGED, NOT re-pinned** for: "
            f"{', '.join(result.changed_hosts)}.\n{changed_lines}\n"
            "The previously pinned key was kept. If you reinstalled or replaced that console, "
            "confirm the new fingerprint on the console itself, then call "
            f"`{DOMAIN}.generate_ssh_keys` with `force_repin: true`. "
            "Otherwise treat this as a possible man-in-the-middle on your LAN."
            if result.changed_hosts
            else ""
        )
        await self.hass.services.async_call(
            "persistent_notification",
            "create",
            {
                "title": f"{self.ups_name}: SSH Keys Ready",
                "message": (
                    f"Keys created in `{self.ssh_dir}`.\n"
                    f"Pinned host keys: {', '.join(result.pinned_hosts) or 'none'}\n"
                    f"Failed host scans: {', '.join(result.failed_hosts) or 'none'}"
                    f"{fp_section}{changed_section}\n\n"
                    "Append these two lines to `/root/.ssh/authorized_keys` on each UniFi console "
                    '(recommended: add `from="<HA_IP>"` after `restrict,` to pin source IP):\n\n'
                    f"```\n{lines}\n```"
                ),
            },
            blocking=False,
        )
        return result

    async def async_set_dry_run(self, enabled: bool) -> None:
        self._dry_run = enabled
        if enabled:
            self._schedule_dry_run_reminder()
        else:
            self._cancel_dry_run_reminder()
        await self._async_save_state()
        self.async_set_updated_data(self._build_snapshot())

    async def async_set_shutdown_stage2_targets(self, enabled: bool) -> None:
        self._shutdown_stage2_targets = enabled
        await self._async_save_state()
        self.async_set_updated_data(self._build_snapshot())

    async def async_set_shutdown_ha_host_stage2(self, enabled: bool) -> None:
        self._shutdown_ha_host_stage2 = enabled
        await self._async_save_state()
        self.async_set_updated_data(self._build_snapshot())

    def _schedule_dry_run_reminder(self) -> None:
        self._cancel_dry_run_reminder()
        self._dry_run_timer_cancel = async_call_later(
            self.hass,
            DEFAULT_DRY_RUN_REMINDER_SECONDS,
            self._handle_dry_run_reminder,
        )

    def _cancel_dry_run_reminder(self) -> None:
        if self._dry_run_timer_cancel is not None:
            self._dry_run_timer_cancel()
            self._dry_run_timer_cancel = None

    @callback
    def _handle_dry_run_reminder(self, _now: datetime) -> None:
        self._dry_run_timer_cancel = None
        if self._dry_run:
            self.hass.async_create_task(
                self.async_notify(
                    f"Reminder: {self.ups_name} is still in DRY-RUN mode",
                    "Turn off the Dry-run mode switch once testing finishes "
                    "so real outages gracefully shut down your targets.",
                )
            )

    async def async_notify(self, title: str, message: str) -> None:
        """Create a persistent notification and optional mobile push notification."""
        await self.hass.services.async_call(
            "persistent_notification",
            "create",
            {"title": title, "message": message},
            blocking=False,
        )
        raw_notify = str(self._cfg(CONF_NOTIFY_SERVICE, "") or "")
        try:
            notify_svc = validate_notify_service(raw_notify)
        except ValidationError:
            _LOGGER.warning("Ignoring invalid notify service configuration")
            return
        if notify_svc:
            domain, service = notify_svc.split(".", 1)
            try:
                await self.hass.services.async_call(
                    domain,
                    service,
                    {
                        "title": title,
                        "message": message,
                        "data": {"push": {"interruption-level": "time-sensitive"}},
                    },
                    blocking=False,
                )
            except Exception:
                _LOGGER.exception("Failed calling notify service %s", notify_svc)
