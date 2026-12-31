"""Unit tests for custom_components.ha_shutdown.ssh_client."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import stat
import tempfile
import unittest

from _loader import ensure_pure_submodules_importable

ensure_pure_submodules_importable()

from custom_components.ha_shutdown.ssh_client import (  # noqa: E402
    TargetSpec,
    ValidationError,
    async_generate_ssh_keys,
    async_ping,
    async_probe,
    async_shutdown,
    build_ssh_argv,
    format_targets,
    parse_targets,
    sanitize_error_text,
    validate_abs_path,
    validate_ed25519_pubkey,
    validate_host,
    validate_notify_service,
    validate_ssh_dir,
    validate_ssh_user,
    validate_ubnt_systool_path,
)

# Valid 51-byte OpenSSH Ed25519 test public key blob (not a real host key)
_TEST_ED25519_BLOB = "AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"


class TestValidationAndTargets(unittest.TestCase):
    def test_valid_hosts(self) -> None:
        self.assertEqual(validate_host("192.0.2.20"), "192.0.2.20")
        self.assertEqual(validate_host("2001:db8::1"), "2001:db8::1")
        self.assertEqual(validate_host("unas.local"), "unas.local")

    def test_invalid_hosts_blocked(self) -> None:
        for bad in (
            "",
            "REPLACE_WITH_UNAS_IP",
            "-oProxyCommand=id",
            "192.0.2.20;id",
            "host name",
            "$(whoami)",
        ):
            with self.assertRaises(ValidationError):
                validate_host(bad)

    def test_parse_targets_flexible_and_canonical(self) -> None:
        specs = parse_targets("UNAS=192.0.2.20, UNVR=192.0.2.21, 192.0.2.22", required=True)
        self.assertEqual(
            specs,
            (
                TargetSpec("unas", "UNAS", "192.0.2.20"),
                TargetSpec("unvr", "UNVR", "192.0.2.21"),
                TargetSpec("192_0_2_22", "192.0.2.22", "192.0.2.22"),
            ),
        )
        self.assertEqual(format_targets(specs), "UNAS=192.0.2.20, UNVR=192.0.2.21, 192.0.2.22")

        single = parse_targets("unas=192.0.2.20", required=True)
        self.assertEqual(len(single), 1)
        self.assertEqual(parse_targets("", required=False), ())

    def test_parse_targets_rejects_empty_duplicate_or_malformed(self) -> None:
        with self.assertRaises(ValidationError):
            parse_targets("", required=True)
        with self.assertRaises(ValidationError):
            parse_targets("a=192.0.2.20, b=192.0.2.20", required=True)
        with self.assertRaises(ValidationError):
            parse_targets("bad;label=192.0.2.20", required=True)
        with self.assertRaises(ValidationError):
            parse_targets("unas=192.0.2.20;id", required=True)

    def test_user_path_dir_systool_and_notify_validation(self) -> None:
        self.assertEqual(validate_ssh_user("root"), "root")
        with self.assertRaises(ValidationError):
            validate_ssh_user("root;rm")

        self.assertEqual(validate_abs_path("/config/.ssh"), "/config/.ssh")
        with self.assertRaises(ValidationError):
            validate_abs_path("relative/path")
        with self.assertRaises(ValidationError):
            validate_abs_path("/config/../etc/passwd")

        self.assertEqual(
            validate_ssh_dir("/config/.ssh", require_under_config=True), "/config/.ssh"
        )
        self.assertEqual(
            validate_ssh_dir("/config/ups_keys", require_under_config=True), "/config/ups_keys"
        )
        for bad_dir in ("/", "/etc", "/root/.ssh", "/config", "/config/", "/config/../etc"):
            with self.assertRaises(ValidationError):
                validate_ssh_dir(bad_dir, require_under_config=True)

        self.assertEqual(validate_ubnt_systool_path("/sbin/ubnt-systool"), "/sbin/ubnt-systool")
        self.assertEqual(
            validate_ubnt_systool_path("/usr/sbin/ubnt-systool"), "/usr/sbin/ubnt-systool"
        )
        for bad_bin in ("/tmp/ubnt-systool", "/bin/sh", "/sbin/reboot", "/sbin/ubnt-systool;id"):
            with self.assertRaises(ValidationError):
                validate_ubnt_systool_path(bad_bin)

        self.assertEqual(validate_notify_service(""), "")
        self.assertEqual(
            validate_notify_service("notify.mobile_app_phone"), "notify.mobile_app_phone"
        )
        for bad_notify in ("notify.", "notify.a.b", "hassio.host_shutdown", "notify.Phone!"):
            with self.assertRaises(ValidationError):
                validate_notify_service(bad_notify)

    def test_ed25519_pubkey_validation_and_error_sanitization(self) -> None:
        valid = f"ssh-ed25519 {_TEST_ED25519_BLOB} ha-ups-shutdown"
        self.assertEqual(validate_ed25519_pubkey(valid), valid)
        for bad_key in (
            f"{valid}\nssh-ed25519 {_TEST_ED25519_BLOB} injected",
            f"ssh-rsa {_TEST_ED25519_BLOB}",
            "ssh-ed25519 not-base64!!!",
            "ssh-ed25519 AAAA",
        ):
            with self.assertRaises(ValidationError):
                validate_ed25519_pubkey(bad_key)

        self.assertEqual(sanitize_error_text("line1\r\nline2\x00"), "line1 line2")
        self.assertEqual(len(sanitize_error_text("x" * 300, max_len=50)), 50)

    def test_build_ssh_argv_enforces_hardened_options(self) -> None:
        argv = build_ssh_argv(
            host="192.0.2.20",
            user="root",
            key_path="/config/.ssh/id_ups_probe",
            known_hosts_path="/config/.ssh/known_hosts",
        )
        self.assertEqual(argv[0], "ssh")
        self.assertEqual(argv[1:3], ["-F", "/dev/null"])
        self.assertIn("-n", argv)
        self.assertIn("-T", argv)
        for opt in (
            "BatchMode=yes",
            "IdentitiesOnly=yes",
            "PreferredAuthentications=publickey",
            "PasswordAuthentication=no",
            "KbdInteractiveAuthentication=no",
            "NumberOfPasswordPrompts=0",
            "StrictHostKeyChecking=yes",
            "UserKnownHostsFile=/config/.ssh/known_hosts",
            "GlobalKnownHostsFile=/dev/null",
            "ForwardAgent=no",
            "ForwardX11=no",
            "ClearAllForwardings=yes",
            "PermitLocalCommand=no",
            "ControlMaster=no",
        ):
            self.assertIn(opt, argv)
        self.assertEqual(argv[-2:], ["--", "root@192.0.2.20"])


class TestAsyncSshAndPing(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.ssh_dir = self.tmp / "ssh"
        self.ssh_dir.mkdir(mode=0o700)
        (self.ssh_dir / "id_ups_shutdown").touch(mode=0o600)
        (self.ssh_dir / "id_ups_probe").touch(mode=0o600)
        (self.ssh_dir / "known_hosts").touch(mode=0o600)

        self.mock_ssh = self.tmp / "mock_ssh"
        self.mock_ssh.write_text(
            "#!/bin/sh\n"
            'case "$*" in\n'
            "  *id_ups_probe*192.0.2.20*) printf 'ok\\n'; exit 0 ;;\n"
            "  *id_ups_probe*192.0.2.21*) printf 'wrong\\n'; exit 0 ;;\n"
            "  *id_ups_shutdown*192.0.2.20*) exit 0 ;;\n"
            "  *id_ups_shutdown*192.0.2.22*) echo 'Connection to 192.0.2.22 closed by remote host.' >&2; exit 255 ;;\n"
            "  *id_ups_shutdown*192.0.2.23*) echo 'Permission denied (publickey).' >&2; exit 255 ;;\n"
            "  *) echo 'Connection refused' >&2; exit 255 ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        os.chmod(self.mock_ssh, 0o755)

        self.mock_ping = self.tmp / "mock_ping"
        self.mock_ping.write_text(
            '#!/bin/sh\ncase "$*" in\n  *192.0.2.20*) exit 0 ;;\n  *) exit 1 ;;\nesac\n',
            encoding="utf-8",
        )
        os.chmod(self.mock_ping, 0o755)

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    async def test_ping(self) -> None:
        self.assertTrue(await async_ping("192.0.2.20", ping_bin=str(self.mock_ping)))
        self.assertFalse(await async_ping("192.0.2.21", ping_bin=str(self.mock_ping)))

    async def test_probe_ok_and_unexpected(self) -> None:
        ok = await async_probe("192.0.2.20", "root", str(self.ssh_dir), ssh_bin=str(self.mock_ssh))
        self.assertTrue(ok.ok)
        self.assertEqual(ok.stdout, "ok")

        bad = await async_probe("192.0.2.21", "root", str(self.ssh_dir), ssh_bin=str(self.mock_ssh))
        self.assertFalse(bad.ok)
        self.assertEqual(bad.returncode, 14)

    async def test_shutdown_handles_clean_exit_disconnect_and_auth_failure(self) -> None:
        clean = await async_shutdown(
            "192.0.2.20", "root", str(self.ssh_dir), ssh_bin=str(self.mock_ssh)
        )
        self.assertTrue(clean.ok)
        self.assertEqual(clean.note, "sent")

        closed = await async_shutdown(
            "192.0.2.22", "root", str(self.ssh_dir), ssh_bin=str(self.mock_ssh)
        )
        self.assertTrue(closed.ok)
        self.assertEqual(closed.note, "sent_connection_closed")

        denied = await async_shutdown(
            "192.0.2.23", "root", str(self.ssh_dir), ssh_bin=str(self.mock_ssh)
        )
        self.assertFalse(denied.ok)
        self.assertIn("Permission denied", denied.stderr)

    async def test_missing_keys_and_symlinks_rejected(self) -> None:
        empty = self.tmp / "empty"
        empty.mkdir()
        res = await async_probe("192.0.2.20", "root", str(empty))
        self.assertFalse(res.ok)
        self.assertEqual(res.returncode, 12)

        victim = self.tmp / "victim"
        victim.write_text("original", encoding="utf-8")
        sym_dir = self.tmp / "sym_ssh"
        sym_dir.mkdir(mode=0o700)
        os.symlink(victim, sym_dir / "known_hosts")
        with self.assertRaises(ValidationError):
            await async_generate_ssh_keys(str(sym_dir), ["192.0.2.20"])
        self.assertEqual(victim.read_text(encoding="utf-8"), "original")

    async def test_concurrent_generate_keys_validates_known_hosts_and_preserves_on_failure(
        self,
    ) -> None:
        key_dir = self.tmp / "gen_ssh"
        mock_keyscan = self.tmp / "mock_keyscan"
        mock_keyscan.write_text(
            "#!/bin/sh\n"
            'host=""\n'
            'for a in "$@"; do host="$a"; done\n'
            'echo "# comment should be ignored"\n'
            f'echo "@cert-authority * ssh-ed25519 {_TEST_ED25519_BLOB}"\n'
            f'echo "192.0.2.99 ssh-ed25519 {_TEST_ED25519_BLOB}"\n'
            f'echo "$host ssh-ed25519 {_TEST_ED25519_BLOB}"\n',
            encoding="utf-8",
        )
        os.chmod(mock_keyscan, 0o755)

        r1, r2 = await asyncio.gather(
            async_generate_ssh_keys(
                str(key_dir), ["192.0.2.20"], ssh_keyscan_bin=str(mock_keyscan)
            ),
            async_generate_ssh_keys(
                str(key_dir), ["192.0.2.21"], ssh_keyscan_bin=str(mock_keyscan)
            ),
        )
        self.assertEqual(r1.pinned_hosts, ("192.0.2.20",))
        self.assertEqual(r2.pinned_hosts, ("192.0.2.21",))
        self.assertEqual(r1.authorized_keys_lines, r2.authorized_keys_lines)
        self.assertIn("192.0.2.20", r1.host_fingerprints)
        self.assertTrue(r1.host_fingerprints["192.0.2.20"][0].startswith("ssh-ed25519 SHA256:"))
        self.assertTrue(
            r1.authorized_keys_lines[0].startswith(
                'restrict,command="/sbin/ubnt-systool poweroff" ssh-ed25519 '
            )
        )
        self.assertTrue(
            r1.authorized_keys_lines[1].startswith('restrict,command="/bin/echo ok" ssh-ed25519 ')
        )
        kh_text = (key_dir / "known_hosts").read_text(encoding="utf-8")
        self.assertIn("192.0.2.20 ssh-ed25519", kh_text)
        self.assertIn("192.0.2.21 ssh-ed25519", kh_text)
        self.assertNotIn("@cert-authority", kh_text)
        self.assertNotIn("192.0.2.99", kh_text)
        self.assertEqual(stat.S_IMODE(os.stat(key_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(r1.shutdown_key_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(key_dir / "known_hosts").st_mode), 0o600)

        # Failed re-scan must preserve already-pinned host keys instead of deleting them
        failing_scan = self.tmp / "fail_keyscan"
        failing_scan.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        os.chmod(failing_scan, 0o755)
        r3 = await async_generate_ssh_keys(
            str(key_dir), ["192.0.2.20"], ssh_keyscan_bin=str(failing_scan)
        )
        self.assertEqual(r3.failed_hosts, ("192.0.2.20",))
        kh_after = (key_dir / "known_hosts").read_text(encoding="utf-8")
        self.assertIn("192.0.2.20 ssh-ed25519", kh_after)

        # Re-scan returning the same key is idempotent and still counts as pinned
        r4 = await async_generate_ssh_keys(
            str(key_dir), ["192.0.2.20"], ssh_keyscan_bin=str(mock_keyscan)
        )
        self.assertEqual(r4.pinned_hosts, ("192.0.2.20",))
        self.assertEqual(r4.changed_hosts, ())
        self.assertEqual(
            (key_dir / "known_hosts").read_text(encoding="utf-8").count("192.0.2.20 "), 1
        )

        # A different key for an already pinned host must NOT replace the pinned one
        rotated_blob = "AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        rotated_scan = self.tmp / "rotated_keyscan"
        rotated_scan.write_text(
            "#!/bin/sh\n"
            'host=""\n'
            'for a in "$@"; do host="$a"; done\n'
            f'echo "$host ssh-ed25519 {rotated_blob}"\n',
            encoding="utf-8",
        )
        os.chmod(rotated_scan, 0o755)
        r5 = await async_generate_ssh_keys(
            str(key_dir), ["192.0.2.20", "192.0.2.30"], ssh_keyscan_bin=str(rotated_scan)
        )
        self.assertEqual(r5.changed_hosts, ("192.0.2.20",))
        self.assertEqual(r5.pinned_hosts, ("192.0.2.30",))
        self.assertNotIn("192.0.2.20", r5.host_fingerprints)
        self.assertTrue(r5.changed_fingerprints["192.0.2.20"][0].startswith("ssh-ed25519 SHA256:"))
        kh_guarded = (key_dir / "known_hosts").read_text(encoding="utf-8")
        self.assertIn(f"192.0.2.20 ssh-ed25519 {_TEST_ED25519_BLOB}", kh_guarded)
        self.assertNotIn(f"192.0.2.20 ssh-ed25519 {rotated_blob}", kh_guarded)
        self.assertIn(f"192.0.2.30 ssh-ed25519 {rotated_blob}", kh_guarded)

        # Explicit force_repin replaces the pinned key
        r6 = await async_generate_ssh_keys(
            str(key_dir),
            ["192.0.2.20"],
            ssh_keyscan_bin=str(rotated_scan),
            force_repin=True,
        )
        self.assertEqual(r6.pinned_hosts, ("192.0.2.20",))
        self.assertEqual(r6.changed_hosts, ())
        kh_forced = (key_dir / "known_hosts").read_text(encoding="utf-8")
        self.assertIn(f"192.0.2.20 ssh-ed25519 {rotated_blob}", kh_forced)
        self.assertNotIn(f"192.0.2.20 ssh-ed25519 {_TEST_ED25519_BLOB}", kh_forced)
        self.assertEqual(kh_forced.count("192.0.2.20 "), 1)

        # Tampered multi-line .pub file must be rejected
        Path(f"{r1.shutdown_key_path}.pub").write_text(
            f"ssh-ed25519 {_TEST_ED25519_BLOB} ok\nssh-ed25519 {_TEST_ED25519_BLOB} evil\n",
            encoding="utf-8",
        )
        with self.assertRaises(ValidationError):
            await async_generate_ssh_keys(
                str(key_dir), ["192.0.2.20"], ssh_keyscan_bin=str(mock_keyscan)
            )


if __name__ == "__main__":
    unittest.main()
