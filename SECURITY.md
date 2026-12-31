# Security Policy

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities (especially anything involving SSH argument handling, host validation, key permissions, privilege checks, or command execution).

Instead, report vulnerabilities privately via **GitHub Private Vulnerability Reporting**:

- Go to **Security -> Advisories -> Report a vulnerability** on `https://github.com/tsira/ha-shutdown/security/advisories/new`.

## Security Model

- **Zero shell execution:** All `ssh`, `ssh-keygen`, `ssh-keyscan`, and `ping` invocations execute via `asyncio.create_subprocess_exec` with strict argument arrays and `--` option terminators.
- **Hardened OpenSSH client:** Every SSH connection forces `-F /dev/null`, `-n`, `-T`, `BatchMode=yes`, `IdentitiesOnly=yes`, `PreferredAuthentications=publickey`, `PasswordAuthentication=no`, `KbdInteractiveAuthentication=no`, `StrictHostKeyChecking=yes`, `UserKnownHostsFile=<pinned>`, `GlobalKnownHostsFile=/dev/null`, `ForwardAgent=no`, `ForwardX11=no`, `ClearAllForwardings=yes`, `PermitLocalCommand=no`, and `ControlMaster=no`.
- **Strict input & path confinement:**
  - Target hosts are validated against IPv4/IPv6 or RFC hostnames; usernames against POSIX rules; `notify_service` against `^notify\.[a-z0-9_]+$`.
  - `ssh_dir` is confined in ConfigFlow/OptionsFlow to a dedicated subdirectory under `/config/` (never `/` or `/config` itself), and `ubnt_systool_path` is allowlisted to `/sbin/ubnt-systool` or `/usr/sbin/ubnt-systool`.
  - Symlinks are rejected on `ssh_dir`, private/public keys, and `known_hosts`.
- **Safe key & `known_hosts` management:**
  - Dedicated Ed25519 keys are generated locally on the Home Assistant host (`0700` dir, `0600` private keys) and validated as single-line `ssh-ed25519` keys before formatting `authorized_keys`.
  - `ssh-keyscan` prefers `ed25519`, strictly validates every scanned line against the expected host and key type, preserves existing pinned keys if a scan fails, writes `known_hosts` atomically (`O_CREAT | O_EXCL | O_NOFOLLOW`, `0600`), and prints `SHA256:` host key fingerprints for out-of-band verification.
  - **Pinned keys are never silently replaced.** If a re-run scans a different key for an already pinned host, the old key is kept, the host is reported as `CHANGED, NOT re-pinned` with the new fingerprint, and only an explicit `ha_shutdown.generate_ssh_keys` call with `force_repin: true` (after verifying the fingerprint on the console) replaces it. A LAN attacker cannot re-pin a target through a routine key regeneration.
- **Access control & operational hardening:**
  - `ha_shutdown.generate_ssh_keys`, `ha_shutdown.run_probe`, and **every control entity** (`Trigger Stage 1 shutdown`, `Generate SSH keys`, `Run SSH readiness probe`, `Dry-run mode`, `Stage 2 HA host shutdown`, `Stage 2 console shutdown`) enforce Home Assistant admin privileges for interactive user calls. Home Assistant's default "Users" group may control any entity, so hiding a button from a dashboard is not access control; the entities check `is_admin` themselves. Automations and scripts (no user context) still work.
  - Private keys live under `/config`, which any add-on with `config` access (file editors, Samba, SSH/Terminal) can read. The `restrict,from="<HA_IP>",command="..."` lines are what bound a stolen key to "power off this console from the HA host", so never install the public keys without them.
  - On UniFi consoles, lock keys with `restrict,from="<HA_IP>",command="..."`, restrict TCP 22 in UniFi firewall to `<HA_IP>`, keep NUT `instcmds` limited to `shutdown.return` without exposing port `3493` to the LAN, and enable Home Assistant Backup Encryption.
- Never commit private LAN IPs, `.env` files, or SSH keys to issues or pull requests.
