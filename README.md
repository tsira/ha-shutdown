# UPS Graceful Shutdown (UniFi) — Home Assistant HACS Integration

> **Status:** Pre-release (`v0.1.0`). Validated against `hassfest` and Home Assistant Core `2026.12.4` in CI; live hardware validation (T1-T7 in [RUNBOOK.md](RUNBOOK.md)) is next before submitting to `hacs/default`.

Minimal, multi-UPS, least-privilege two-stage graceful shutdown orchestration from **one or more APC / NUT UPS units** connected to **Home Assistant** to **Ubiquiti UNAS, UNVR, and UDM Pro SE** consoles.

```text
[APC UPS #1..N (RJ-50 -> USB)] --> [Home Assistant Yellow (HAOS + NUT)]
                                             |
                       (Forced-command Ed25519 SSH, TCP 22, static IPs)
                                   /                   \
                                  v                     v
                 [Stage 1 targets: 90s]          [Stage 2 targets: 7m]
                 (UNAS, UNVR, etc.)              (UDM Pro SE + optional HA host + UPS off)
```

## Why this design

- **One canonical path (zero YAML editing, zero PyPI deps):** Configured completely through Home Assistant's GUI ConfigFlow & OptionsFlow (`requirements: []`). Uses HAOS's built-in OpenSSH via `asyncio.create_subprocess_exec` (never a shell) with strict IP/hostname validation.
- **Multi-UPS ready:** Add one config entry per UPS (`"Storage UPS"`, `"Network UPS"`, etc.). Each entry has its own device, flexible Stage 1 & Stage 2 target lists (`label=ip`, single or multiple), and an explicit **Stage 2 HA host shutdown** switch so a secondary UPS never halts Home Assistant.
- **Least-privilege SSH:** Press **Generate SSH keys** in HA (admin-only service) to create dedicated Ed25519 keys directly under `/config/.ssh` (keys never leave your LAN), atomically pin validated host keys into `known_hosts` with SHA-256 fingerprints for out-of-band verification, and receive the two OpenSSH `restrict,command=...` lines (`ubnt-systool poweroff` for shutdown; `/bin/echo ok` for daily readiness probes). OpenSSH runs with `-F /dev/null`, `GlobalKnownHostsFile=/dev/null`, `StrictHostKeyChecking=yes`, `IdentitiesOnly=yes`, `PasswordAuthentication=no`, and forwarding disabled. Handles remote `sshd` teardown (`closed by remote host`) cleanly while surfacing real auth/host-key errors.
- **Exact event-driven two-stage state machine (persisted across reboots):**
  - **Stage 1 (default 90s on battery, or battery <= 40%):** Shuts down all Stage 1 targets in parallel with fault isolation, verifies ping drop, and escalates early to Stage 2 if `LB` or Stage 2 battery floor triggers mid-wait.
  - **Stage 2 (default 7 min on battery, or battery <= 15% / `LB`):** Sends WAN push notification first, presses the NUT `shutdown.return` button (`offdelay = 120`), shuts down optional Stage 2 consoles, and (if enabled on that UPS) calls `hassio.host_shutdown` so everything auto-boots when grid power returns.
  - **Adaptive polling & continuous verification:** Polls pings gently (60s) while idle/online and fast (15s) during outages; runs a daily 09:00 SSH + UPS readiness check; exposes a `Readiness problem` (`problem` device class) sensor listing exact blocking `issues` (`dry_run_enabled`, `ssh_probe_not_ok`, etc.).

## Install via HACS

1. In Home Assistant, open **HACS -> Integrations -> Custom repositories** and add `https://github.com/tsira/ha-shutdown` as category **Integration**.
2. Install **UPS Graceful Shutdown (UniFi)** and restart Home Assistant.
3. Go to **Settings -> Devices & Services -> Add Integration -> UPS Graceful Shutdown (UniFi)**.
   - Enter a display name (e.g. `Rack UPS`).
   - Enter Stage 1 targets (`unas=192.0.2.20, unvr=192.0.2.21` or a single host `unas=192.0.2.20`).
   - Optionally enter Stage 2 targets (`udm=192.0.2.1`) and check **This UPS powers Home Assistant** only on the UPS feeding your HA host.
   - Pick your NUT `status_data`, `battery_charge`, optional `battery_runtime`, and optional `turn_off_load_and_return` entities.
4. Enable **Console SSH** in UniFi OS on each target console with a strong random password, and restrict `TCP 22` in your UniFi Zone-Based Firewall so only `<HA_IP>` (and your dedicated management workstation, if needed) can reach the consoles.
5. On the new device page in HA:
   - Press **Generate SSH keys**, verify the printed `SHA256:...` host key fingerprints against `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on each console, and append the two `restrict,command=...` lines (optionally adding `from="<HA_IP>"` right after `restrict,`) to `/root/.ssh/authorized_keys` on each UniFi console.
   - Enable **Home Assistant Backup Encryption** (since `/config/.ssh` is included in HA backups). All control buttons and switches refuse non-admin users on their own, so a shared dashboard cannot trigger a shutdown or disable dry-run.
   - If you later reinstall or replace a console, **Generate SSH keys** will report its key as `CHANGED, NOT re-pinned`. Verify the new fingerprint on the console, then call `ha_shutdown.generate_ssh_keys` with `force_repin: true`.
   - Press **Run SSH readiness probe** and confirm `SSH readiness probe` reports **Connected**.
   - Walk T1-T7 in [RUNBOOK.md](RUNBOOK.md) with **Dry-run mode** ON, then turn **Dry-run mode** OFF.

## Local development & CI

```sh
./scripts/install-hooks.sh   # pre-commit (or repo-local .githooks)
./tests/test_all.sh          # Python tests, shellcheck, yamllint --strict, actionlint, gitleaks, PII guard
```

See [RUNBOOK.md](RUNBOOK.md) for physical wiring, single & multi-APC NUT setup (`serial =` pinning + `offdelay = 120`), and T1-T7 acceptance tests, and [PUBLISHING.md](PUBLISHING.md) for the `hacs/default` submission checklist.
