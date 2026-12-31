# APC BR1500G + BR24BPG Graceful Shutdown Runbook

Target stack:
- **UPS:** One or more APC Back-UPS Pro BR1500G (+ BR24BPG external battery pack) or any NUT-supported UPS
- **Controller:** Home Assistant Yellow (HAOS 18.x, HA Core 2026.9+) with **UPS Graceful Shutdown (UniFi)** via HACS
- **Targets:** Any combination of Ubiquiti UNAS, UNVR, and (optional Stage 2) UDM Pro SE
- **Default policy:** Stage 1 targets (UNAS, UNVR) shut down cleanly at **90s** on battery; Stage 2 (UDM + optional HA Yellow + UPS `shutdown.return`) fires at **7 min** (tunable per UPS in Options).

---

## 1. Physical & Network Setup

1. **Cable:** Connect the BR1500G **Data Port** (10-pin RJ-50) to a rear USB-A port on Home Assistant Yellow using the genuine **APC AP9827** (`940-0127B/C/E`) cable. Do not force an 8-pin RJ-45 plug into the 10-pin port. Keep any USB Thread/Zigbee radio dongle on a short USB extension cable to avoid RF/power interference.
2. **Battery outlets (not surge-only):** Plug every target controlled by that UPS, plus the network path (**rack switch** and **UDM Pro SE** if inter-VLAN routing is in the path) and **HA Yellow** (or its PoE switch), into battery-backed outlets. Confirm total load on the BR1500G LCD stays well under 865 W (ideal < 50%).
3. **Static IPs:** Create DHCP reservations on the UDM Pro SE for `<HA_IP>` and every target console.
4. **UniFi Firewall (Zone-Based, UniFi Network 10.x):** Allow **only** `<HA_IP>` (and your dedicated management workstation, if desired) -> target console IPs on `TCP 22` and `ICMP`. Explicitly deny `TCP 22` to UniFi consoles from IoT, Guest, and untrusted VLANs.
5. **External battery pack note (BR24BPG):** Timers are wall-clock based (90s / 7m) with battery-% backstops (40% / 15%) so uncalibrated BR24BPG runtime estimates will not cause false triggers.

---

## 2. Install & Configure NUT on Home Assistant Yellow

1. Verify USB detection in HA Terminal (`Settings -> Apps -> Terminal & SSH`):
   ```sh
   lsusb | grep -i 051d
   ```
2. Install **Network UPS Tools (NUT)** (`Settings -> Apps -> App Store`).
3. Configure NUT with least-privilege `instcmds` (only `shutdown.return`; add `load.off.delay` only if your UPS uses that command instead), `offdelay = 120` (gives UDM Pro SE + HA Yellow a full 2 minutes to halt before the UPS cuts AC outlets), and `shutdown_host: false` (so our integration controls two-stage sequencing). **Do not expose TCP port `3493` to your LAN** in the NUT Network tab — keep NUT reachable only on the internal HA Supervisor network (`a0d7b954-nut`):
   ```yaml
   users:
     - username: upsmon
       password: "<strong-password>"
       instcmds:
         - shutdown.return
       actions: []
   devices:
     - name: apc_rack
       driver: usbhid-ups
       port: auto
       config:
         - offdelay = 120
         - ondelay = 130
   mode: netserver
   shutdown_host: false
   ```
4. **Multiple APC UPSes on one HA Yellow:** If you attach two identical APC units over USB, pin each device by USB serial number (`upsc` or `lsusb -v | grep iSerial`) so USB re-enumeration never swaps UPS #1 and UPS #2:
   ```yaml
   devices:
     - name: apc_network
       driver: usbhid-ups
       port: auto
       config:
         - serial = <NETWORK_UPS_SERIAL>
         - offdelay = 120
         - ondelay = 130
     - name: apc_storage
       driver: usbhid-ups
       port: auto
       config:
         - serial = <STORAGE_UPS_SERIAL>
         - offdelay = 120
         - ondelay = 130
   ```
5. Start NUT and verify `ups.status` reports `OL`, `upscmd -l <name>` lists `shutdown.return` (or `load.off.delay`), and `ups.delay.shutdown` reports `120`.
6. Add the built-in **Network UPS Tools (NUT)** integration (`Settings -> Devices & Services -> Add Integration -> NUT`), host `a0d7b954-nut`, port `3493`. Repeat per NUT device if running multiple UPSes.
7. On each NUT device page in HA, enable `status_data`, `battery_charge`, `battery_runtime`, and the `Turn off load and return` button entity.

---

## 3. Install Integration & Pair SSH Keys

1. Install **UPS Graceful Shutdown (UniFi)** via HACS (`https://github.com/tsira/ha-shutdown`) and restart HA.
2. Add one entry per UPS (`Settings -> Devices & Services -> Add Integration -> UPS Graceful Shutdown (UniFi)`):
   - **Name:** e.g. `Rack UPS` (or `Storage UPS` / `Network UPS`)
   - **Stage 1 targets:** e.g. `UNAS=192.0.2.20, UNVR=192.0.2.21`
   - **Stage 2 targets (optional):** e.g. `UDM=192.0.2.1`
   - **This UPS powers Home Assistant:** check **ON** only for the UPS physically powering HA Yellow!
   - Pick the matching NUT `status_data`, `battery_charge`, `battery_runtime`, and `turn_off_load_and_return` entities.
3. Enable **Console SSH** in UniFi OS on each target console using a strong random password, and verify `which ubnt-systool` (allowlisted to `/sbin/ubnt-systool` or `/usr/sbin/ubnt-systool`; update in integration Options if different).
4. On the integration's device page in HA (as an HA admin), press **Generate SSH keys** and open the resulting persistent notification:
   - **Verify host key fingerprints (defeats initial-setup MITM):** On each UniFi console, run `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` and confirm the `SHA256:...` fingerprint matches the fingerprint printed in the HA notification before proceeding.
   - **Install least-privilege keys with source-IP pinning:** Add `from="<HA_IP>"` right after `restrict,` on both lines (e.g. `restrict,from="192.0.2.55",command="/sbin/ubnt-systool poweroff" ssh-ed25519 ...`) so stolen keys cannot be used from any other host, and append them with `umask 077` so `authorized_keys` is never created world-readable:
     ```sh
     (umask 077 && mkdir -p /root/.ssh && cat <<'EOF' >> /root/.ssh/authorized_keys
     <paste the two lines with from="<HA_IP>" here>
     EOF
     )
     chmod 700 /root/.ssh && chmod 600 /root/.ssh/authorized_keys
     ```
5. **Backup & access hardening:** Enable **Home Assistant Backup Encryption** (`Settings -> System -> Backups`) because `/config/.ssh` is included in HA backups. Any add-on with `config` access (File editor, Samba, SSH/Terminal) can read the private keys, which is why step 4's `from=` and `command=` are mandatory: with them a stolen key can only power off that console from the HA host. The integration's buttons and switches already refuse non-admin HA users, so no dashboard restrictions are needed.
6. **Console reinstalled or replaced later?** **Generate SSH keys** keeps the old pinned host key and reports the host as `CHANGED, NOT re-pinned`. Verify the new fingerprint on the console (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`), then call `ha_shutdown.generate_ssh_keys` from Developer Tools with `force_repin: true`. If you did not change anything on that console, treat the report as a possible man-in-the-middle and investigate before re-pinning.

---

## 4. Verification & Acceptance Checklist (Run in Order)

**Dry-run mode** starts **ON** by default and persists across HA restarts. Keep it ON until T1-T6 pass.

- [ ] **T1 — USB HID & NUT Telemetry:** NUT `status_data` shows `OL`, battery ~100%, input voltage ~120V, load % realistic, and `ups.delay.shutdown` is `120`.
- [ ] **T2 — SSH Auth & Least Privilege:** Press **Run SSH readiness probe** on the device page -> `SSH readiness probe` turns **Connected** and `probe_details` shows `ok` for every target. Verify `Readiness problem` attributes list only `["dry_run_enabled"]`.
- [ ] **T3 — Individual Graceful Shutdown (wall power ON):**
  - Test `ubnt-systool poweroff` via the shutdown key on UNVR alone (or temporarily configure only UNVR in Stage 1, flip Dry-run OFF, press **Trigger Stage 1 shutdown**, then flip Dry-run back ON). Time until `<Target> online` turns **Disconnected** (record: ____s). Power back on and confirm zero dirty-unmount / RAID resync warnings in UniFi OS logs.
  - Repeat for UNAS (record: ____s). Confirm zero RAID resync warnings.
  - Confirm `3 x max(shutdown_seconds) < 330s` (7 min Stage 2 minus 90s Stage 1).
- [ ] **T4 — Flicker / Debounce Test:** Unplug BR1500G from wall for 30-45s, then plug back in. Confirm `Shutdown state` moves `idle -> on_battery_grace -> idle`, notifications fire, and **no** shutdown runs.
- [ ] **T5 — Full Dry-Run Unplug Test (`Dry-run mode = ON`):** Unplug BR1500G past 90s (and past Stage 2 delay, temporarily lowered to 3 min if desired). Confirm Stage 1 and Stage 2 dry-run notifications fire, all probes report `OK`, and plugging back in resets state to `idle`. Restore Stage 2 delay to `7` min.
- [ ] **T6 — Fault-Isolation Negative Test (`Dry-run mode = ON`):** Temporarily point one target to an unused RFC 5737 IP (`192.0.2.254`) in Options and press **Run SSH readiness probe** -> confirms the bad host fails in ~5s while the healthy host still returns `ok` and a failure notification fires. Restore the real IP and re-probe -> **Connected**.
- [ ] **T7 — Live End-to-End Acceptance Test (`Dry-run mode = OFF`):**
  - Turn **Dry-run mode** OFF. Confirm `Readiness problem` turns **OK** (`issues: []`).
  - Unplug BR1500G from wall.
  - At **90s**: confirm UNAS and UNVR shut down cleanly and their `online` sensors turn **Disconnected**.
  - **Either** restore wall power at ~3 min (verify `manual_recovery_needed` alert fires and auto-clears once you power them back on) **or** let it reach **7 min** (verify Stage 2 notification fires, UDM + HA Yellow halt cleanly, BR1500G cuts outlets ~120s later, then restore wall power and confirm everything auto-boots and sends "post-outage recovery complete").
