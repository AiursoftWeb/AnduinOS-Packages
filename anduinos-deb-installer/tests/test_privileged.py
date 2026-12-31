"""Unit tests for Step 11 privileged helper, TOCTOU staging, lock queueing, status parsing, and runner."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from anduinos_deb_installer.models import DebReport
from anduinos_deb_installer.privileged import (
    PROTECTED_CORE_PACKAGES,
    _guard_safe_removal,
    parse_apt_status_line,
    probe_locked_path,
    stage_verified_deb,
    validate_package_name,
    validate_sha256,
    wait_for_package_locks,
)
from anduinos_deb_installer.runner import (
    DebTransactionRunner,
    TransactionEvent,
    build_install_command,
    build_remove_command,
)


class PrivilegedHelperUnitTests(unittest.TestCase):
    def test_validate_inputs_and_toctou_staging(self) -> None:
        self.assertEqual(validate_package_name("anduinos-hello-demo"), "anduinos-hello-demo")
        self.assertEqual(validate_package_name("g++"), "g++")
        for bad_pkg in ("", "-dash", "bad name", "../etc/passwd", "pkg;rm -rf /", "UPPER"):
            with self.assertRaises(ValueError):
                validate_package_name(bad_pkg)

        with self.assertRaises(ValueError):
            validate_sha256("not-a-hex-digest")

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            sample = root / "sample.deb"
            payload = b"!<arch>\nsample-deb-payload-content"
            sample.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()

            # Valid SHA-256 succeeds and creates 0755 dir + 0644 file
            stage_dir, staged_file = stage_verified_deb(sample, digest)
            try:
                self.assertEqual(staged_file.read_bytes(), payload)
                self.assertEqual(os.stat(stage_dir).st_mode & 0o777, 0o755)
                self.assertEqual(os.stat(staged_file).st_mode & 0o777, 0o644)
            finally:
                import shutil

                shutil.rmtree(stage_dir, ignore_errors=True)

            # TOCTOU mismatch MUST be rejected and leave zero staged temp files
            with self.assertRaises(ValueError):
                stage_verified_deb(sample, "0" * 64)

            # FIFO / non-regular file MUST be rejected immediately without blocking (O_NONBLOCK)
            fifo = root / "fifo.deb"
            os.mkfifo(fifo)
            t_fifo = time.monotonic()
            with self.assertRaises(ValueError):
                stage_verified_deb(fifo, digest)
            self.assertLess(time.monotonic() - t_fifo, 1.0, "stage_verified_deb hung on FIFO!")

            sub = root / "dir.deb"
            sub.mkdir()
            with self.assertRaises(ValueError):
                stage_verified_deb(sub, digest)

    def test_apt_status_fd_parser_maps_download_unpack_configure_remove_and_error(self) -> None:
        dl = parse_apt_status_line("dlstatus:alacarte:50.0000:Downloading file 1 of 2")
        assert dl is not None
        self.assertEqual(dl["phase"], "downloading")
        self.assertAlmostEqual(dl["percent"], 20.0)
        self.assertTrue(dl["cancellable"])

        inst = parse_apt_status_line("pmstatus:cowsay:50.0000:Unpacking cowsay (amd64)")
        assert inst is not None
        self.assertEqual(inst["phase"], "installing")
        self.assertEqual(inst["package"], "cowsay")
        self.assertAlmostEqual(inst["percent"], 66.5)
        self.assertFalse(inst["cancellable"])

        cfg = parse_apt_status_line("pmstatus:cowsay:90.0000:Setting up cowsay")
        assert cfg is not None
        self.assertEqual(cfg["phase"], "configuring")
        self.assertFalse(cfg["cancellable"])

        rem = parse_apt_status_line("pmstatus:cowsay:40.0000:Removing cowsay")
        assert rem is not None
        self.assertEqual(rem["phase"], "removing")
        self.assertFalse(rem["cancellable"])

        # Internal APT sentinel `dpkg-exec` MUST normalize to empty package name
        sentinel = parse_apt_status_line("pmstatus:dpkg-exec:0.0000:Running dpkg")
        assert sentinel is not None
        self.assertEqual(sentinel["package"], "")
        self.assertFalse(sentinel["cancellable"])

        err = parse_apt_status_line("pmerror:cowsay:12.0000:dependency problems - leaving unconfigured")
        assert err is not None
        self.assertEqual(err["type"], "pmerror")
        self.assertIn("dependency problems", err["detail"])

        self.assertIsNone(parse_apt_status_line("malformed-line"))

    def test_posix_lock_queueing_waits_and_recovers_on_release(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lock_file = pathlib.Path(td) / "lock-frontend"
            lock_file.write_bytes(b"")

            # Hold POSIX lock in a real child process (POSIX fcntl locks are per-process!)
            holder = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    (
                        "import fcntl, sys, time; "
                        "f = open(sys.argv[1], 'r+b'); "
                        "fcntl.lockf(f, fcntl.LOCK_EX); "
                        "print('LOCKED', flush=True); "
                        "time.sleep(0.8); "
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

    def test_protected_core_removal_guard_blocks_essential_packages(self) -> None:
        for core in (
            "bash",
            "dpkg",
            "apt",
            "anduinos-desktop",
            "anduinos-btrfs-snapshots-manager",
            "anduinos-deb-installer",
            "anduinos-app-center",
            "anduinos-appstore",
        ):
            self.assertIn(core, PROTECTED_CORE_PACKAGES)
            with self.assertRaises(ValueError):
                _guard_safe_removal(core)

        for removable in ("anduinos-control-panel", "anduinos-oobe", "anduinos-rescue-center"):
            self.assertNotIn(removable, PROTECTED_CORE_PACKAGES)

    def test_runner_command_builders_and_stream_handling(self) -> None:
        rep_down = DebReport(
            file_path="/tmp/demo.deb",
            file_name="demo.deb",
            file_size_bytes=100,
            status="downgrade",
            package_name="demo",
            sha256="a" * 64,
        )
        cmd_down = build_install_command(rep_down, helper_path="/usr/libexec/helper", use_pkexec=False)
        self.assertEqual(
            cmd_down,
            ["/usr/libexec/helper", "install", "--expected-sha256", "a" * 64, "--allow-downgrade", "--", "/tmp/demo.deb"],
        )

        # Leading-dash path MUST be safely placed after `--` so argparse never misparses it as an option
        rep_dash = DebReport(
            file_path="-evil.deb",
            file_name="-evil.deb",
            file_size_bytes=100,
            status="install",
            package_name="demo",
            sha256="c" * 64,
        )
        cmd_dash = build_install_command(rep_dash, helper_path="/usr/libexec/helper", use_pkexec=False)
        self.assertEqual(cmd_dash[-2:], ["--", "-evil.deb"])

        rep_reinst = DebReport(
            file_path="/tmp/demo.deb",
            file_name="demo.deb",
            file_size_bytes=100,
            status="reinstall",
            package_name="demo",
            sha256="b" * 64,
        )
        cmd_reinst = build_install_command(rep_reinst, helper_path="/usr/libexec/helper", use_pkexec=False)
        self.assertIn("--reinstall", cmd_reinst)
        self.assertNotIn("--allow-downgrade", cmd_reinst)

        cmd_rem = build_remove_command("demo", helper_path="/usr/libexec/helper", use_pkexec=False)
        self.assertEqual(cmd_rem, ["/usr/libexec/helper", "remove", "demo"])

        # Simulate a full streaming helper execution (lock_wait -> snapshot -> progress -> done)
        script = (
            "import json, sys; "
            "evts = ["
            "{'type':'phase','phase':'verifying','percent':2,'cancellable':True},"
            "{'type':'lock_wait','holder':'apt-get (PID 99)','elapsed':1,'cancellable':True},"
            "{'type':'snapshot','transaction_id':'snap-1234','percent':34,'cancellable':False},"
            "{'type':'progress','phase':'installing','package':'demo','percent':80,'cancellable':False},"
            "{'type':'log','line':'Setting up demo (1.0-1) ...'},"
            "{'type':'done','ok':True,'returncode':0,'package':'demo','snapshot_id':'snap-1234','launch_desktop':'demo.desktop','error':''}"
            "]; "
            "[print(json.dumps(e), flush=True) for e in evts]"
        )
        runner = DebTransactionRunner(command_override=lambda _a, _r: [sys.executable, "-c", script])
        seen: list[TransactionEvent] = []
        res = runner.execute("install", rep_reinst, on_event=seen.append)
        self.assertTrue(res.ok)
        self.assertEqual(res.snapshot_id, "snap-1234")
        self.assertEqual(res.launch_desktop, "demo.desktop")
        self.assertIn("Setting up demo (1.0-1) ...", res.log_lines)
        self.assertTrue(any(e.kind == "lock_wait" for e in seen))
        self.assertTrue(any(e.kind == "snapshot" for e in seen))

        # Polkit dismissal (rc=126) MUST map to cancelled=True (not a failure!)
        runner_126 = DebTransactionRunner(command_override=lambda _a, _r: [sys.executable, "-c", "import sys; sys.exit(126)"])
        res_126 = runner_126.execute("install", rep_reinst)
        self.assertFalse(res_126.ok)
        self.assertTrue(res_126.cancelled)

        # Cancel while waiting on lock MUST terminate cleanly
        runner_cancel = DebTransactionRunner(
            command_override=lambda _a, _r: [
                sys.executable,
                "-c",
                "import json, time; print(json.dumps({'type':'lock_wait','elapsed':0,'cancellable':True}), flush=True); time.sleep(10)",
            ]
        )

        def _trigger_cancel(ev: TransactionEvent) -> None:
            if ev.kind == "lock_wait":
                threading.Thread(target=runner_cancel.cancel, daemon=True).start()

        t0 = time.monotonic()
        res_cancel = runner_cancel.execute("install", rep_reinst, on_event=_trigger_cancel)
        self.assertTrue(res_cancel.cancelled)
        self.assertLess(time.monotonic() - t0, 4.0)


if __name__ == "__main__":
    unittest.main()
