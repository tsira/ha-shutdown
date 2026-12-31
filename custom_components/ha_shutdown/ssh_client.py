"""Least-privilege asyncio SSH and ping client for UniFi OS consoles."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import hashlib
import ipaddress
import os
from pathlib import Path
import posixpath
import re
import secrets

from .const import (
    DEFAULT_PING_TIMEOUT_SECONDS,
    DEFAULT_SSH_CONNECT_TIMEOUT,
    DEFAULT_UBNT_SYSTOOL_PATH,
    SSH_KNOWN_HOSTS_NAME,
    SSH_PROBE_KEY_NAME,
    SSH_SHUTDOWN_KEY_NAME,
)

_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$"
)
_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}$")
_ABS_PATH_RE = re.compile(r"^/[A-Za-z0-9_./-]+$")
_UBNT_SYSTOOL_RE = re.compile(r"^/(?:usr/)?s?bin/ubnt-systool$")
_NOTIFY_SERVICE_RE = re.compile(r"^notify\.[a-z0-9_]+$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,31}$")
_ED25519_PUBKEY_RE = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/=]{32,128}(?: [A-Za-z0-9_@.-]{1,64})?$")
_ALLOWED_HOST_KEY_TYPES = frozenset({"ssh-ed25519", "ecdsa-sha2-nistp256", "ssh-rsa"})
_BASE64_RE = re.compile(r"^[A-Za-z0-9+/=]{32,2048}$")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")

_SSH_DIR_LOCKS: dict[str, asyncio.Lock] = {}


class ValidationError(ValueError):
    """Raised when a host, target list, user, key, or path fails strict validation."""


@dataclass(frozen=True)
class TargetSpec:
    """A single SSH-managed target console (e.g., UNAS, UNVR, UDM)."""

    slug: str
    label: str
    host: str


@dataclass(frozen=True)
class CommandResult:
    """Result of an SSH or subprocess invocation."""

    ok: bool
    returncode: int
    stdout: str
    stderr: str
    note: str = ""


@dataclass(frozen=True)
class KeySetupResult:
    """Result of generating Ed25519 keys and pinning target host keys."""

    shutdown_key_path: str
    probe_key_path: str
    known_hosts_path: str
    authorized_keys_lines: tuple[str, str]
    pinned_hosts: tuple[str, ...]
    failed_hosts: tuple[str, ...]
    host_fingerprints: dict[str, tuple[str, ...]] = field(default_factory=dict)
    changed_hosts: tuple[str, ...] = ()
    changed_fingerprints: dict[str, tuple[str, ...]] = field(default_factory=dict)


def _get_ssh_dir_lock(ssh_dir: str) -> asyncio.Lock:
    """Serialize keygen and known_hosts mutations per ssh_dir across multi-UPS entries."""
    key = posixpath.normpath(ssh_dir)
    lock = _SSH_DIR_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _SSH_DIR_LOCKS[key] = lock
    return lock


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return slug or "target"


def sanitize_error_text(value: str, max_len: int = 200) -> str:
    """Collapse control characters and bound untrusted subprocess stderr for attributes/alerts."""
    cleaned = _CTRL_CHARS_RE.sub(" ", value or "").strip()
    if len(cleaned) > max_len:
        return f"{cleaned[: max_len - 3]}..."
    return cleaned


def validate_host(value: str) -> str:
    """Validate an IPv4/IPv6 address or RFC hostname (blocks shell/option injection)."""
    host = value.strip()
    if not host or host.startswith("REPLACE_WITH_"):
        raise ValidationError("Host must be a valid IP address or hostname.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not _HOSTNAME_RE.match(host):
            raise ValidationError(f"Invalid host '{host}'.") from None
    return host


def parse_targets(raw: str, *, required: bool = False) -> tuple[TargetSpec, ...]:
    """Parse comma- or newline-separated 'label=host' or 'host' target specifications."""
    text = (raw or "").strip()
    if not text:
        if required:
            raise ValidationError("At least one target host is required.")
        return ()

    entries = [tok.strip() for tok in re.split(r"[,\n]+", text) if tok.strip()]
    if not entries:
        if required:
            raise ValidationError("At least one target host is required.")
        return ()

    specs: list[TargetSpec] = []
    seen_slugs: set[str] = set()
    seen_hosts: set[str] = set()
    for item in entries:
        if "=" in item:
            label_part, host_part = item.split("=", 1)
            label = label_part.strip()
            if not _LABEL_RE.match(label):
                raise ValidationError(f"Invalid target label '{label}'.")
            host = validate_host(host_part)
        else:
            host = validate_host(item)
            label = host

        if host in seen_hosts:
            raise ValidationError(f"Duplicate target host '{host}'.")
        seen_hosts.add(host)

        base_slug = _slugify(label)
        slug = base_slug
        idx = 2
        while slug in seen_slugs:
            slug = f"{base_slug}_{idx}"
            idx += 1
        seen_slugs.add(slug)
        specs.append(TargetSpec(slug=slug, label=label, host=host))

    return tuple(specs)


def format_targets(targets: tuple[TargetSpec, ...]) -> str:
    """Serialize TargetSpec tuples back into canonical 'label=host' form."""
    parts = [f"{t.label}={t.host}" if t.label != t.host else t.host for t in targets]
    return ", ".join(parts)


def validate_ssh_user(value: str) -> str:
    """Validate a POSIX username."""
    user = value.strip()
    if not _USER_RE.match(user):
        raise ValidationError(f"Invalid SSH user '{user}'.")
    return user


def validate_abs_path(value: str) -> str:
    """Validate an absolute POSIX path without whitespace, traversal, or metacharacters."""
    path = value.strip()
    if not _ABS_PATH_RE.match(path) or ".." in path.split("/"):
        raise ValidationError(f"Invalid absolute path '{path}'.")
    return posixpath.normpath(path)


def validate_ssh_dir(value: str, *, require_under_config: bool = False) -> str:
    """Validate the SSH key directory, preventing system-directory chmod/overwrite."""
    path = validate_abs_path(value)
    if path == "/":
        raise ValidationError("SSH directory cannot be '/'.")
    if require_under_config and (not path.startswith("/config/") or path == "/config"):
        raise ValidationError("SSH directory must be a dedicated subdirectory under /config/.")
    return path


def validate_ubnt_systool_path(value: str) -> str:
    """Allowlist UniFi OS ubnt-systool paths so forced commands cannot run arbitrary binaries."""
    path = validate_abs_path(value)
    if not _UBNT_SYSTOOL_RE.match(path):
        raise ValidationError(
            "ubnt-systool path must be /sbin/ubnt-systool or /usr/sbin/ubnt-systool."
        )
    return path


def validate_notify_service(value: str) -> str:
    """Validate an optional Home Assistant notify.<service> identifier."""
    svc = (value or "").strip()
    if not svc:
        return ""
    if not _NOTIFY_SERVICE_RE.match(svc):
        raise ValidationError(f"Invalid notify service '{svc}'.")
    return svc


def validate_ed25519_pubkey(raw_line: str) -> str:
    """Validate a single-line OpenSSH Ed25519 public key before formatting authorized_keys."""
    line = raw_line.strip()
    if "\n" in line or "\r" in line or not _ED25519_PUBKEY_RE.match(line):
        raise ValidationError("Public key file is not a valid single-line ssh-ed25519 key.")
    parts = line.split()
    try:
        raw_key = base64.b64decode(parts[1], validate=True)
    except Exception as err:
        raise ValidationError("Public key contains invalid base64.") from err
    if len(raw_key) < 32:
        raise ValidationError("Public key payload is unexpectedly short.")
    return line


def _reject_symlink(path: Path) -> None:
    if path.is_symlink():
        raise ValidationError(f"Refusing to operate on symlink: {path}")


def _host_key_sha256(b64_blob: str) -> str:
    raw = base64.b64decode(b64_blob, validate=True)
    digest = base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii").rstrip("=")
    return f"SHA256:{digest}"


def _parse_known_hosts_lines(host: str, stdout: str) -> tuple[list[str], list[str]]:
    """Strictly validate ssh-keyscan output lines and compute SHA-256 fingerprints."""
    valid_lines: list[str] = []
    fingerprints: list[str] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        scanned_host, key_type, key_blob = parts[0], parts[1], parts[2]
        if scanned_host != host:
            continue
        if key_type not in _ALLOWED_HOST_KEY_TYPES or not _BASE64_RE.match(key_blob):
            continue
        try:
            fp = _host_key_sha256(key_blob)
        except Exception:
            continue
        valid_lines.append(f"{scanned_host} {key_type} {key_blob}")
        fingerprints.append(f"{key_type} {fp}")
    return valid_lines, fingerprints


def _read_existing_known_hosts(path: Path) -> list[str]:
    _reject_symlink(path)
    if not path.exists():
        return []
    raw_lines = path.read_text(encoding="utf-8").splitlines()
    return [line.rstrip("\r\n") for line in raw_lines if line.strip()]


def _write_known_hosts_atomic(path: Path, lines: list[str]) -> None:
    """Atomically write known_hosts with 0600 permissions and O_NOFOLLOW."""
    _reject_symlink(path)
    tmp_path = path.parent / f".{path.name}.tmp.{secrets.token_hex(8)}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp_path, flags, 0o600)
    try:
        payload = ("\n".join(lines) + "\n") if lines else ""
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _line_matches_host(line: str, host: str) -> bool:
    parts = line.strip().split()
    if not parts:
        return False
    host_tokens = parts[0].split(",")
    return host in host_tokens


def _host_key_identities(lines: list[str]) -> frozenset[tuple[str, str]]:
    """Reduce known_hosts lines to comparable (key_type, key_blob) pairs."""
    identities: set[tuple[str, str]] = set()
    for line in lines:
        parts = line.strip().split()
        if len(parts) >= 3:
            identities.add((parts[1], parts[2]))
    return frozenset(identities)


def build_ssh_argv(
    host: str,
    user: str,
    key_path: str,
    known_hosts_path: str,
    timeout_sec: int = DEFAULT_SSH_CONNECT_TIMEOUT,
    ssh_bin: str = "ssh",
) -> list[str]:
    """Construct strict least-privilege OpenSSH argv (never invokes a shell or user ssh_config)."""
    clean_host = validate_host(host)
    clean_user = validate_ssh_user(user)
    clean_key = validate_abs_path(key_path)
    clean_kh = validate_abs_path(known_hosts_path)
    return [
        ssh_bin,
        "-F",
        "/dev/null",
        "-n",
        "-T",
        "-i",
        clean_key,
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "PreferredAuthentications=publickey",
        "-o",
        "PasswordAuthentication=no",
        "-o",
        "KbdInteractiveAuthentication=no",
        "-o",
        "NumberOfPasswordPrompts=0",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={clean_kh}",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ForwardX11=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "PermitLocalCommand=no",
        "-o",
        "ControlMaster=no",
        "-o",
        f"ConnectTimeout={int(timeout_sec)}",
        "-o",
        "ServerAliveInterval=3",
        "-o",
        "ServerAliveCountMax=2",
        "--",
        f"{clean_user}@{clean_host}",
    ]


async def _run_exec(argv: list[str], timeout_sec: float) -> CommandResult:
    """Execute a subprocess directly with asyncio.create_subprocess_exec."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as err:
        return CommandResult(ok=False, returncode=127, stdout="", stderr=str(err))

    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except TimeoutError:
        proc.kill()
        await proc.communicate()
        return CommandResult(ok=False, returncode=124, stdout="", stderr="Timed out")

    stdout = out_b.decode("utf-8", errors="replace").strip()
    stderr = err_b.decode("utf-8", errors="replace").strip()
    rc = proc.returncode if proc.returncode is not None else 1
    return CommandResult(ok=(rc == 0), returncode=rc, stdout=stdout, stderr=stderr)


async def async_ping(
    host: str,
    timeout_sec: int = DEFAULT_PING_TIMEOUT_SECONDS,
    ping_bin: str = "ping",
) -> bool:
    """Return True if host responds to a single ICMP echo request."""
    clean_host = validate_host(host)
    result = await _run_exec(
        [ping_bin, "-c", "1", "-W", str(int(timeout_sec)), "--", clean_host],
        timeout_sec=float(timeout_sec) + 2.0,
    )
    return result.ok


async def async_probe(
    host: str,
    user: str,
    ssh_dir: str,
    timeout_sec: int = DEFAULT_SSH_CONNECT_TIMEOUT,
    ssh_bin: str = "ssh",
) -> CommandResult:
    """Verify SSH connectivity using the forced-command read-only probe key."""
    base = Path(validate_ssh_dir(ssh_dir))
    _reject_symlink(base)
    key_path = base / SSH_PROBE_KEY_NAME
    known_hosts = base / SSH_KNOWN_HOSTS_NAME
    _reject_symlink(key_path)
    _reject_symlink(known_hosts)
    if not key_path.is_file():
        return CommandResult(False, 12, "", f"Missing probe key: {key_path}")
    if not known_hosts.is_file():
        return CommandResult(False, 13, "", f"Missing known_hosts: {known_hosts}")

    argv = build_ssh_argv(
        host=host,
        user=user,
        key_path=str(key_path),
        known_hosts_path=str(known_hosts),
        timeout_sec=timeout_sec,
        ssh_bin=ssh_bin,
    )
    res = await _run_exec(argv, timeout_sec=float(timeout_sec) + 5.0)
    if res.ok and res.stdout == "ok":
        return res
    if res.ok:
        return CommandResult(
            ok=False,
            returncode=14,
            stdout=res.stdout,
            stderr=f"Unexpected probe output: {sanitize_error_text(res.stdout, 80)!r}",
        )
    return res


def _is_poweroff_disconnect(res: CommandResult) -> bool:
    """Detect SSH rc=255 caused by remote sshd terminating during poweroff."""
    if res.returncode != 255:
        return False
    lower = res.stderr.lower()
    if any(
        err in lower
        for err in (
            "permission denied",
            "host key verification failed",
            "connection refused",
            "no route to host",
            "operation timed out",
            "connection timed out",
            "could not resolve",
        )
    ):
        return False
    return "closed by remote host" in lower or "broken pipe" in lower


async def async_shutdown(
    host: str,
    user: str,
    ssh_dir: str,
    timeout_sec: int = DEFAULT_SSH_CONNECT_TIMEOUT,
    ssh_bin: str = "ssh",
) -> CommandResult:
    """Trigger graceful poweroff via the forced-command shutdown SSH key."""
    base = Path(validate_ssh_dir(ssh_dir))
    _reject_symlink(base)
    key_path = base / SSH_SHUTDOWN_KEY_NAME
    known_hosts = base / SSH_KNOWN_HOSTS_NAME
    _reject_symlink(key_path)
    _reject_symlink(known_hosts)
    if not key_path.is_file():
        return CommandResult(False, 12, "", f"Missing shutdown key: {key_path}")
    if not known_hosts.is_file():
        return CommandResult(False, 13, "", f"Missing known_hosts: {known_hosts}")

    argv = build_ssh_argv(
        host=host,
        user=user,
        key_path=str(key_path),
        known_hosts_path=str(known_hosts),
        timeout_sec=timeout_sec,
        ssh_bin=ssh_bin,
    )
    res = await _run_exec(argv, timeout_sec=float(timeout_sec) + 10.0)
    if res.ok:
        return CommandResult(True, 0, res.stdout, res.stderr, note="sent")
    if _is_poweroff_disconnect(res):
        return CommandResult(
            True,
            res.returncode,
            res.stdout,
            res.stderr,
            note="sent_connection_closed",
        )
    return res


async def async_generate_ssh_keys(
    ssh_dir: str,
    hosts: list[str],
    ubnt_systool_path: str = DEFAULT_UBNT_SYSTOOL_PATH,
    ssh_keygen_bin: str = "ssh-keygen",
    ssh_keyscan_bin: str = "ssh-keyscan",
    force_repin: bool = False,
) -> KeySetupResult:
    """Generate Ed25519 keys on-device and atomically pin validated target host keys.

    A host that already has a pinned key keeps it unless the freshly scanned key matches
    or ``force_repin`` is set; a silent change is reported in ``changed_hosts`` instead of
    being trusted, so a LAN attacker cannot re-pin a target through a routine re-run.
    """
    base = Path(validate_ssh_dir(ssh_dir))
    systool = validate_ubnt_systool_path(ubnt_systool_path)
    clean_hosts = [validate_host(h) for h in hosts if h and h.strip()]

    async with _get_ssh_dir_lock(str(base)):
        _reject_symlink(base)
        base.mkdir(parents=True, exist_ok=True)
        _reject_symlink(base)
        os.chmod(base, 0o700)

        shutdown_key = base / SSH_SHUTDOWN_KEY_NAME
        probe_key = base / SSH_PROBE_KEY_NAME
        known_hosts = base / SSH_KNOWN_HOSTS_NAME

        for key_file, comment in (
            (shutdown_key, "ha-ups-shutdown"),
            (probe_key, "ha-ups-probe"),
        ):
            pub_file = Path(f"{key_file}.pub")
            _reject_symlink(key_file)
            _reject_symlink(pub_file)
            if not key_file.is_file():
                res = await _run_exec(
                    [
                        ssh_keygen_bin,
                        "-t",
                        "ed25519",
                        "-N",
                        "",
                        "-C",
                        comment,
                        "-f",
                        str(key_file),
                    ],
                    timeout_sec=15.0,
                )
                if not res.ok:
                    raise RuntimeError(
                        f"ssh-keygen failed for {key_file}: {sanitize_error_text(res.stderr)}"
                    )
            os.chmod(key_file, 0o600)
            if pub_file.is_file():
                os.chmod(pub_file, 0o644)

        existing_lines = _read_existing_known_hosts(known_hosts)
        pinned: list[str] = []
        failed: list[str] = []
        changed: list[str] = []
        fingerprints: dict[str, tuple[str, ...]] = {}
        changed_fps: dict[str, tuple[str, ...]] = {}

        for host in clean_hosts:
            valid_lines: list[str] = []
            host_fps: list[str] = []
            for key_type in ("ed25519", "rsa"):
                scan = await _run_exec(
                    [ssh_keyscan_bin, "-T", "5", "-t", key_type, "--", host],
                    timeout_sec=10.0,
                )
                if scan.ok and scan.stdout:
                    valid_lines, host_fps = _parse_known_hosts_lines(host, scan.stdout)
                    if valid_lines:
                        break
            if not valid_lines:
                failed.append(host)
                continue

            previous_lines = [line for line in existing_lines if _line_matches_host(line, host)]
            if (
                previous_lines
                and not force_repin
                and _host_key_identities(previous_lines) != _host_key_identities(valid_lines)
            ):
                changed.append(host)
                changed_fps[host] = tuple(host_fps)
                continue

            existing_lines = [line for line in existing_lines if not _line_matches_host(line, host)]
            existing_lines.extend(valid_lines)
            pinned.append(host)
            fingerprints[host] = tuple(host_fps)

        _write_known_hosts_atomic(known_hosts, existing_lines)

        shutdown_pub = validate_ed25519_pubkey(
            Path(f"{shutdown_key}.pub").read_text(encoding="utf-8")
        )
        probe_pub = validate_ed25519_pubkey(Path(f"{probe_key}.pub").read_text(encoding="utf-8"))

    auth_lines = (
        f'restrict,command="{systool} poweroff" {shutdown_pub}',
        f'restrict,command="/bin/echo ok" {probe_pub}',
    )
    return KeySetupResult(
        shutdown_key_path=str(shutdown_key),
        probe_key_path=str(probe_key),
        known_hosts_path=str(known_hosts),
        authorized_keys_lines=auth_lines,
        pinned_hosts=tuple(pinned),
        failed_hosts=tuple(failed),
        host_fingerprints=fingerprints,
        changed_hosts=tuple(changed),
        changed_fingerprints=changed_fps,
    )
