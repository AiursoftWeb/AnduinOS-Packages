"""Unit tests for privileged removal helper, core protection guards, lock queueing, and runner."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from anduinos_apt_apps_manager.privileged import (
    PROTECTED_CORE_PACKAGES,
    _guard_safe_removal,
    parse_apt_status_line,
    probe_locked_path,
    validate_package_name,
    wait_for_package_locks,
)
from anduinos_apt_apps_manager.runner import (
    AptRemovalRunner,
    RemovalEvent,
    build_remove_command,
)


class PrivilegedRemovalUnitTests(unittest.TestCase):
    def test_validate_package_name_rejects_injection_and_bad_names(self) -> None:
        self.assertEqual(validate_package_name("firefox-anduinos"), "firefox-anduinos")
        self.assertEqual(validate_package_name("g++"), "g++")
        for bad in ("", "-dash", "--flag", "bad name", "../etc/passwd", "pkg;rm -rf /", "UPPER"):
            with self.assertRaises(ValueError):
                validate_package_name(bad)

    def test_protected_core_removal_guard_blocks_all_core_packages(self) -> None:
        for core in (
            "bash",
            "dpkg",
            "apt",
            "nautilus",
            "gnome-shell",
            "gnome-control-center",
            "anduinos-desktop",
            "anduinos-desktop-core",
            "anduinos-driver-center",
            "anduinos-btrfs-snapshots-manager",
            "anduinos-apt-apps-manager",
            "anduinos-app-center",
            "anduinos-deb-installer",
        ):
            self.assertIn(core, PROTECTED_CORE_PACKAGES)
            with self.assertRaises(ValueError):
                _guard_safe_removal(core)

        for removable in ("anduinos-control-panel", "anduinos-oobe", "anduinos-rescue-center"):
            self.assertNotIn(removable, PROTECTED_CORE_PACKAGES)

    def test_apt_status_fd_parser_normalizes_sentinels_and_phases(self) -> None:
        rem = parse_apt_status_line("pmstatus:celluloid:50.0000:Removing celluloid")
        assert rem is not None
        self.assertEqual(rem["phase"], "removing")
        self.assertEqual(rem["package"], "celluloid")
        self.assertAlmostEqual(rem["percent"], 55.0)
        self.assertFalse(rem["cancellable"])

        trig = parse_apt_status_line("pmstatus:desktop-file-utils:95.0000:Processing triggers")
        assert trig is not None
        self.assertEqual(trig["phase"], "configuring")
        self.assertFalse(trig["cancellable"])

        sentinel = parse_apt_status_line("pmstatus:dpkg-exec:0.0000:Running dpkg")
        assert sentinel is not None
        self.assertEqual(sentinel["package"], "")

        err = parse_apt_status_line("pmerror:celluloid:10.0000:subprocess failed")
        assert err is not None
        self.assertEqual(err["type"], "pmerror")
        self.assertIsNone(parse_apt_status_line("malformed"))

    def test_posix_lock_queueing_waits_and_recovers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lock_file = pathlib.Path(td) / "lock-frontend"
            lock_file.write_bytes(b"")

            holder = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    (
                        "import fcntl, sys, time; "
                        "f = open(sys.argv[1], 'r+b'); "
                        "fcntl.lockf(f, fcntl.LOCK_EX); "
                        "print('LOCKED', flush=True); "
                        "time.sleep(0.7); "
                        "fcntl.lockf(f, fcntl.LOCK_UN); "
                        "f.close()"
                    ),
                    str(lock_file),
                ],
                stdout=subprocess.PIPE,
                text=True,
            )
            try:
                assert holder.stdout is not None
                self.assertEqual(holder.stdout.readline().strip(), "LOCKED")
                locked_path, _who = probe_locked_path((str(lock_file),))
                self.assertEqual(locked_path, str(lock_file))

                emitted: list[dict[str, object]] = []
                acquired = wait_for_package_locks(
                    timeout_seconds=10,
                    poll_interval=0.1,
                    lock_paths=(str(lock_file),),
                    emit_fn=emitted.append,
                )
                self.assertTrue(acquired)
                self.assertTrue(any(ev.get("type") == "lock_wait" for ev in emitted))
            finally:
                if holder.stdout is not None:
                    holder.stdout.close()
                holder.wait(timeout=5)

    def test_runner_command_builder_streaming_polkit_dismissal_and_cancel(self) -> None:
        cmd = build_remove_command("celluloid", helper_path="/usr/libexec/helper", use_pkexec=False)
        self.assertEqual(cmd, ["/usr/libexec/helper", "remove", "--", "celluloid"])

        script = (
            "import json; "
            "evts = ["
            "{'type':'phase','phase':'verifying','percent':4,'cancellable':True},"
            "{'type':'lock_wait','holder':'apt-get (PID 42)','elapsed':1,'cancellable':True},"
            "{'type':'snapshot','transaction_id':'snap-9999','percent':15,'cancellable':False},"
            "{'type':'progress','phase':'removing','package':'celluloid','percent':70,'cancellable':False},"
            "{'type':'log','line':'Removing celluloid (0.27-1) ...'},"
            "{'type':'done','ok':True,'returncode':0,'package':'celluloid','snapshot_id':'snap-9999','error':''}"
            "]; "
            "[print(json.dumps(e), flush=True) for e in evts]"
        )
        runner = AptRemovalRunner(command_override=lambda _p: [sys.executable, "-c", script])
        seen: list[RemovalEvent] = []
        res = runner.execute("celluloid", app_name="Celluloid", on_event=seen.append)
        self.assertTrue(res.ok)
        self.assertEqual(res.app_name, "Celluloid")
        self.assertEqual(res.snapshot_id, "snap-9999")
        self.assertIn("Removing celluloid (0.27-1) ...", res.log_lines)
        self.assertTrue(any(e.kind == "lock_wait" for e in seen))
        self.assertTrue(any(e.kind == "snapshot" for e in seen))

        # Polkit dismissal (rc=126) -> cancelled=True
        runner_126 = AptRemovalRunner(command_override=lambda _p: [sys.executable, "-c", "import sys; sys.exit(126)"])
        res_126 = runner_126.execute("celluloid", app_name="Celluloid")
        self.assertFalse(res_126.ok)
        self.assertTrue(res_126.cancelled)

        # Cancel while waiting on lock terminates cleanly
        runner_cancel = AptRemovalRunner(
            command_override=lambda _p: [
                sys.executable,
                "-c",
                "import json, time; print(json.dumps({'type':'lock_wait','elapsed':0,'cancellable':True}), flush=True); time.sleep(10)",
            ]
        )

        def _trigger_cancel(ev: RemovalEvent) -> None:
            if ev.kind == "lock_wait":
                threading.Thread(target=runner_cancel.cancel, daemon=True).start()

        t0 = time.monotonic()
        res_cancel = runner_cancel.execute("celluloid", app_name="Celluloid", on_event=_trigger_cancel)
        self.assertTrue(res_cancel.cancelled)
        self.assertLess(time.monotonic() - t0, 4.0)

    def test_is_btrfs_snapshots_active_checks_hook_conf_policy_and_last_root_mount(self) -> None:
        import os
        import stat
        import tempfile
        from anduinos_apt_apps_manager.privileged import is_btrfs_snapshots_active

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            hook = root / "apt-hook"
            hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            os.chmod(hook, stat.S_IRWXU)

            conf = root / "90-btrfs"
            conf.write_text(
                'DPkg::Pre-Invoke { "/usr/libexec/anduinos-btrfs-snapshots-manager-apt-hook pre"; };\n',
                encoding="utf-8",
            )
            policy = root / "apt-snapshots.toml"
            mounts = root / "mounts"
            mounts.write_text("rootfs / rootfs rw 0 0\n/dev/nvme0n1p2 / btrfs rw 0 0\n", encoding="utf-8")

            # Missing policy file defaults to enabled
            self.assertTrue(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=conf, policy_path=policy, proc_mounts_path=mounts
                )
            )
            # Explicit snapshot_before = false disables
            policy.write_text("[apt]\nsnapshot_before = false\n", encoding="utf-8")
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=conf, policy_path=policy, proc_mounts_path=mounts
                )
            )
            # Corrupted policy disables
            policy.write_text("[apt\nbroken", encoding="utf-8")
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=conf, policy_path=policy, proc_mounts_path=mounts
                )
            )
            # Valid policy + ext4 last root mount disables
            policy.write_text("[apt]\nsnapshot_before = true\n", encoding="utf-8")
            mounts.write_text("/dev/sda1 / btrfs rw 0 0\n/dev/sda2 / ext4 rw 0 0\n", encoding="utf-8")
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=conf, policy_path=policy, proc_mounts_path=mounts
                )
            )
            # Commented-out APT hook disables
            mounts.write_text("/dev/nvme0n1p2 / btrfs rw 0 0\n", encoding="utf-8")
            conf.write_text('// DPkg::Pre-Invoke { "anduinos-btrfs-snapshots-manager-apt-hook pre"; };\n', encoding="utf-8")
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=conf, policy_path=policy, proc_mounts_path=mounts
                )
            )


if __name__ == "__main__":
    unittest.main()
