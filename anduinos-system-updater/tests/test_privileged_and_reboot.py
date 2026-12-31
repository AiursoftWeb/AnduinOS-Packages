"""Unit tests for Step 15 privileged helper, runner, unattended override, and login1 reboot."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from anduinos_system_updater import cli, privileged, reboot, runner
from anduinos_system_updater.environment import get_unattended_upgrades_enabled


class PrivilegedHelperTests(unittest.TestCase):
    def test_parse_apt_status_line_dlstatus_pmstatus_and_pmerror(self) -> None:
        dl = privileged.parse_apt_status_line("dlstatus:AlStat:50.0000:Downloading file 2 of 4")
        self.assertIsNotNone(dl)
        assert dl is not None
        self.assertEqual(dl["type"], "progress")
        self.assertEqual(dl["phase"], "downloading")
        self.assertTrue(dl["cancellable"])
        self.assertAlmostEqual(dl["percent"], 22.5, places=1)

        pm = privileged.parse_apt_status_line("pmstatus:openssl:50.0000:Unpacking openssl (3.0.13-2)")
        self.assertIsNotNone(pm)
        assert pm is not None
        self.assertEqual(pm["phase"], "upgrading")
        self.assertEqual(pm["package"], "openssl")
        self.assertFalse(pm["cancellable"])
        self.assertAlmostEqual(pm["percent"], 66.5, places=1)

        cfg = privileged.parse_apt_status_line("pmstatus:dpkg-exec:100.0000:Processing triggers for libc-bin")
        self.assertIsNotNone(cfg)
        assert cfg is not None
        self.assertEqual(cfg["phase"], "configuring")
        self.assertEqual(cfg["package"], "")
        self.assertFalse(cfg["cancellable"])

        err = privileged.parse_apt_status_line("pmerror:openssl:50.0:subprocess installed post-installation error")
        self.assertEqual(err, {"type": "pmerror", "package": "openssl", "detail": "subprocess installed post-installation error"})

        self.assertIsNone(privileged.parse_apt_status_line("malformed-line"))

    def test_write_unattended_override_atomic_0644_no_conffile_touch_and_symlink_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conf_dir = pathlib.Path(tmp)
            auto_file = conf_dir / "20auto-upgrades"
            anduin_file = conf_dir / "52anduinos-unattended-upgrades"
            auto_orig = 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n'
            anduin_orig = 'Unattended-Upgrade::Origins-Pattern { "o=Ubuntu"; };\n'
            auto_file.write_text(auto_orig, encoding="utf-8")
            anduin_file.write_text(anduin_orig, encoding="utf-8")

            override = conf_dir / "99anduinos-system-updater-unattended"
            self.assertTrue(get_unattended_upgrades_enabled(apt_conf_dir=conf_dir))

            privileged.write_unattended_override(False, override_path=override)
            self.assertEqual(stat.S_IMODE(os.stat(override).st_mode), 0o644)
            self.assertFalse(get_unattended_upgrades_enabled(apt_conf_dir=conf_dir))
            # Existing packaged conffiles MUST remain byte-for-byte untouched
            self.assertEqual(auto_file.read_text(encoding="utf-8"), auto_orig)
            self.assertEqual(anduin_file.read_text(encoding="utf-8"), anduin_orig)

            privileged.write_unattended_override(True, override_path=override)
            self.assertTrue(get_unattended_upgrades_enabled(apt_conf_dir=conf_dir))

            # Symlink attack must be rejected cleanly
            evil_target = conf_dir / "evil-target"
            evil_target.write_text("do-not-touch", encoding="utf-8")
            sym = conf_dir / "99-symlink"
            sym.symlink_to(evil_target)
            with self.assertRaises(ValueError):
                privileged.write_unattended_override(False, override_path=sym)
            self.assertEqual(evil_target.read_text(encoding="utf-8"), "do-not-touch")

    def test_wait_for_package_locks_queues_cross_process_and_recovers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_file = pathlib.Path(tmp) / "lock-frontend"
            lock_file.write_text("", encoding="utf-8")

            # Hold an exclusive flock in a child process for 0.6s
            holder = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    (
                        "import fcntl, sys, time; "
                        "f = open(sys.argv[1], 'r+b'); "
                        "fcntl.lockf(f.fileno(), fcntl.LOCK_EX); "
                        "print('LOCKED', flush=True); "
                        "time.sleep(0.6); "
                        "fcntl.lockf(f.fileno(), fcntl.LOCK_UN); "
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
                events: list[dict[str, object]] = []
                ok = privileged.wait_for_package_locks(
                    timeout_seconds=10,
                    poll_interval=0.1,
                    lock_paths=(str(lock_file),),
                    emit_fn=events.append,
                )
                self.assertTrue(ok)
                self.assertGreaterEqual(len(events), 1)
                self.assertEqual(events[0]["type"], "lock_wait")
                self.assertTrue(events[0]["cancellable"])
            finally:
                if holder.stdout is not None:
                    holder.stdout.close()
                holder.wait(timeout=5)

    def test_helper_main_rejects_non_root_and_executes_upgrade_and_set_unattended(self) -> None:
        buf = io.StringIO()
        with mock.patch("os.geteuid", return_value=1000):
            with contextlib.redirect_stdout(buf):
                rc = privileged.main(["upgrade"])
        self.assertEqual(rc, 1)
        payload = json.loads(buf.getvalue().strip())
        self.assertFalse(payload["ok"])
        self.assertIn("Administrator", payload["error"])

        # Mock root `set-unattended off`
        with tempfile.TemporaryDirectory() as tmp:
            override = pathlib.Path(tmp) / "99anduinos-system-updater-unattended"
            buf = io.StringIO()
            with (
                mock.patch("os.geteuid", return_value=0),
                mock.patch.object(privileged, "sanitize_environment"),
                mock.patch.object(
                    privileged,
                    "write_unattended_override",
                    side_effect=lambda en: (
                        override.write_text(
                            f'APT::Periodic::Unattended-Upgrade "{"1" if en else "0"}";\n',
                            encoding="utf-8",
                        ),
                        override,
                    )[1],
                ),
                mock.patch.object(privileged, "get_unattended_upgrades_enabled", return_value=False),
            ):
                with contextlib.redirect_stdout(buf):
                    rc = privileged.main(["set-unattended", "off"])
            self.assertEqual(rc, 0)
            done = json.loads(buf.getvalue().strip())
            self.assertTrue(done["ok"])
            self.assertFalse(done["unattended_enabled"])

        # Mock root `upgrade --refresh`
        buf = io.StringIO()
        with (
            mock.patch("os.geteuid", return_value=0),
            mock.patch.object(privileged, "sanitize_environment"),
            mock.patch.object(privileged, "wait_for_package_locks", return_value=True),
            mock.patch.object(privileged, "_run_apt_update_streamed", return_value=(0, "")),
            mock.patch.object(privileged, "_run_apt_upgrade_streamed", return_value=(0, "snap-1234", "")),
            mock.patch.object(privileged, "_refresh_cached_status", return_value=(0, 0)),
            mock.patch.object(privileged, "get_reboot_status", return_value=(True, ("linux-image-generic",))),
        ):
            with contextlib.redirect_stdout(buf):
                rc = privileged.main(["upgrade", "--refresh"])
        self.assertEqual(rc, 0)
        lines = [json.loads(ln) for ln in buf.getvalue().splitlines() if ln.strip()]
        done = lines[-1]
        self.assertEqual(done["type"], "done")
        self.assertTrue(done["ok"])
        self.assertEqual(done["snapshot_id"], "snap-1234")
        self.assertTrue(done["reboot_required"])
        self.assertEqual(done["reboot_packages"], ["linux-image-generic"])
        self.assertEqual(done["remaining_updates"], 0)

    def test_main_refresh_rejects_any_args_sanitizes_env_and_rejects_non_root(self) -> None:
        orig_env = dict(os.environ)
        try:
            os.environ["APT_CONFIG"] = "/tmp/attacker-apt.conf"
            os.environ["LD_PRELOAD"] = "/tmp/attacker.so"
            os.environ["HTTP_PROXY"] = "http://127.0.0.1:9999"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = privileged.main_refresh(["-o", "Dir::Etc::SourceList=/tmp/evil.list"])
            self.assertEqual(rc, 2)
            payload = json.loads(buf.getvalue().strip())
            self.assertFalse(payload["ok"])
            self.assertIn("no arguments", payload["error"])
            # Environment MUST be sanitized immediately on entry even when args are rejected
            self.assertNotIn("APT_CONFIG", os.environ)
            self.assertNotIn("LD_PRELOAD", os.environ)
            self.assertNotIn("HTTP_PROXY", os.environ)
            self.assertEqual(os.environ.get("DEBIAN_FRONTEND"), "noninteractive")
        finally:
            os.environ.clear()
            os.environ.update(orig_env)

        # Any flag/subcommand (even --help or upgrade) must be rejected with rc=2
        for bad_argv in (["--help"], ["upgrade"], ["--lock-timeout", "5"]):
            buf = io.StringIO()
            with mock.patch.object(privileged, "sanitize_environment"):
                with contextlib.redirect_stdout(buf):
                    rc = privileged.main_refresh(bad_argv)
            self.assertEqual(rc, 2)
            self.assertFalse(json.loads(buf.getvalue().strip())["ok"])

        # Non-root caller rejected with rc=1
        buf = io.StringIO()
        with (
            mock.patch.object(privileged, "sanitize_environment"),
            mock.patch("os.geteuid", return_value=1000),
        ):
            with contextlib.redirect_stdout(buf):
                rc = privileged.main_refresh([])
        self.assertEqual(rc, 1)
        payload = json.loads(buf.getvalue().strip())
        self.assertFalse(payload["ok"])
        self.assertIn("Administrator", payload["error"])

    def test_main_refresh_30s_cooldown_empty_lists_and_symlink_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stamp_path = pathlib.Path(tmp) / "run-dir" / "last-refresh.stamp"
            lock_path = pathlib.Path(tmp) / "run-dir" / "refresh.lock"
            lists_dir = pathlib.Path(tmp) / "apt-lists"
            lists_dir.mkdir()
            (lists_dir / "lock").write_text("", encoding="utf-8")
            index_file = lists_dir / "mirror.aiursoft.com_ubuntu_dists_resolute_InRelease"
            index_file.write_text("Origin: Ubuntu\n", encoding="utf-8")

            now_val = [1_000.0]

            # 1. Cold run: acquires lock (60s), runs apt-get update (180s), writes 0600 stamp in 0700 dir
            buf = io.StringIO()
            with (
                mock.patch.object(privileged, "sanitize_environment"),
                mock.patch("os.geteuid", return_value=0),
                mock.patch.object(privileged, "wait_for_package_locks", return_value=True) as mock_wait,
                mock.patch.object(privileged, "_run_apt_update_streamed", return_value=(0, "")) as mock_upd,
                mock.patch.object(privileged, "_refresh_cached_status", return_value=(4, 1)),
                mock.patch.object(privileged, "get_reboot_status", return_value=(False, ())),
            ):
                with contextlib.redirect_stdout(buf):
                    rc = privileged.main_refresh(
                        [],
                        stamp_path=stamp_path,
                        refresh_lock_path=lock_path,
                        lists_dir=lists_dir,
                        now_fn=lambda: now_val[0],
                    )
            self.assertEqual(rc, 0)
            mock_wait.assert_called_once_with(timeout_seconds=60)
            mock_upd.assert_called_once_with(timeout_seconds=180, lock_timeout_seconds=60)
            done1 = json.loads(buf.getvalue().splitlines()[-1])
            self.assertTrue(done1["ok"])
            self.assertEqual(done1["update_count"], 4)
            self.assertEqual(done1["security_count"], 1)
            self.assertFalse(done1.get("throttled", False))
            self.assertTrue(stamp_path.is_file())
            self.assertEqual(stat.S_IMODE(os.stat(stamp_path).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(stamp_path.parent).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(lock_path).st_mode), 0o600)

            # 2. 10s later (< 30s) with non-empty apt lists: skips network apt-get update, recomputes status.json
            now_val[0] = 1_010.0
            buf = io.StringIO()
            with (
                mock.patch.object(privileged, "sanitize_environment"),
                mock.patch("os.geteuid", return_value=0),
                mock.patch.object(privileged, "wait_for_package_locks", return_value=True) as mock_wait,
                mock.patch.object(privileged, "_run_apt_update_streamed", return_value=(0, "")) as mock_upd,
                mock.patch.object(privileged, "_refresh_cached_status", return_value=(4, 1)) as mock_stat,
                mock.patch.object(privileged, "get_reboot_status", return_value=(False, ())),
            ):
                with contextlib.redirect_stdout(buf):
                    rc = privileged.main_refresh(
                        [],
                        stamp_path=stamp_path,
                        refresh_lock_path=lock_path,
                        lists_dir=lists_dir,
                        now_fn=lambda: now_val[0],
                    )
            self.assertEqual(rc, 0)
            mock_wait.assert_not_called()
            mock_upd.assert_not_called()
            mock_stat.assert_called_once()
            done2 = json.loads(buf.getvalue().splitlines()[-1])
            self.assertTrue(done2["ok"])
            self.assertTrue(done2["throttled"])

            # 3. 15s later (< 30s) BUT apt lists empty (only lock file): MUST run real apt-get update
            index_file.unlink()
            now_val[0] = 1_015.0
            buf = io.StringIO()
            with (
                mock.patch.object(privileged, "sanitize_environment"),
                mock.patch("os.geteuid", return_value=0),
                mock.patch.object(privileged, "wait_for_package_locks", return_value=True),
                mock.patch.object(privileged, "_run_apt_update_streamed", return_value=(0, "")) as mock_upd,
                mock.patch.object(privileged, "_refresh_cached_status", return_value=(2, 0)),
                mock.patch.object(privileged, "get_reboot_status", return_value=(False, ())),
            ):
                with contextlib.redirect_stdout(buf):
                    rc = privileged.main_refresh(
                        [],
                        stamp_path=stamp_path,
                        refresh_lock_path=lock_path,
                        lists_dir=lists_dir,
                        now_fn=lambda: now_val[0],
                    )
            self.assertEqual(rc, 0)
            mock_upd.assert_called_once()

            # 4. Failed apt-get update must NOT overwrite stamp (so user can retry immediately)
            index_file.write_text("Origin: Ubuntu\n", encoding="utf-8")
            now_val[0] = 1_050.0
            prev_stamp_text = stamp_path.read_text(encoding="utf-8")
            buf = io.StringIO()
            with (
                mock.patch.object(privileged, "sanitize_environment"),
                mock.patch("os.geteuid", return_value=0),
                mock.patch.object(privileged, "wait_for_package_locks", return_value=True),
                mock.patch.object(privileged, "_run_apt_update_streamed", return_value=(100, "Failed to fetch")),
            ):
                with contextlib.redirect_stdout(buf):
                    rc = privileged.main_refresh(
                        [],
                        stamp_path=stamp_path,
                        refresh_lock_path=lock_path,
                        lists_dir=lists_dir,
                        now_fn=lambda: now_val[0],
                    )
            self.assertEqual(rc, 1)
            self.assertEqual(stamp_path.read_text(encoding="utf-8"), prev_stamp_text)

            # 5. Symlink stamp & mutex lock attacks must both be rejected
            evil = pathlib.Path(tmp) / "evil"
            evil.write_text("untouched", encoding="utf-8")
            sym = pathlib.Path(tmp) / "sym.stamp"
            sym.symlink_to(evil)
            with self.assertRaises(ValueError):
                privileged._write_refresh_stamp(sym)
            with self.assertRaises(ValueError):
                with privileged._acquire_refresh_mutex(sym):
                    pass
            self.assertEqual(evil.read_text(encoding="utf-8"), "untouched")

    def test_main_refresh_concurrent_flock_prevents_toctou_double_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = pathlib.Path(tmp) / "run-dir"
            run_dir.mkdir(mode=0o700)
            lock_path = run_dir / "refresh.lock"
            stamp_path = run_dir / "last-refresh.stamp"
            lists_dir = pathlib.Path(tmp) / "apt-lists"
            lists_dir.mkdir()
            (lists_dir / "mirror_InRelease").write_text("Origin: Ubuntu\n", encoding="utf-8")

            # Child process simulates concurrent caller #1 holding refresh.lock, then writing monotonic stamp
            holder = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    (
                        "import fcntl, pathlib, sys, time; "
                        "f = open(sys.argv[1], 'a+b'); "
                        "fcntl.flock(f.fileno(), fcntl.LOCK_EX); "
                        "print('LOCKED', flush=True); "
                        "time.sleep(0.5); "
                        "pathlib.Path(sys.argv[2]).write_text(f'{time.monotonic():.3f}\\n', encoding='utf-8'); "
                        "fcntl.flock(f.fileno(), fcntl.LOCK_UN); "
                        "f.close()"
                    ),
                    str(lock_path),
                    str(stamp_path),
                ],
                stdout=subprocess.PIPE,
                text=True,
            )
            try:
                assert holder.stdout is not None
                self.assertEqual(holder.stdout.readline().strip(), "LOCKED")
                buf = io.StringIO()
                with (
                    mock.patch.object(privileged, "sanitize_environment"),
                    mock.patch("os.geteuid", return_value=0),
                    mock.patch.object(privileged, "wait_for_package_locks", return_value=True) as mock_wait,
                    mock.patch.object(privileged, "_run_apt_update_streamed", return_value=(0, "")) as mock_upd,
                    mock.patch.object(privileged, "_refresh_cached_status", return_value=(3, 1)) as mock_stat,
                    mock.patch.object(privileged, "get_reboot_status", return_value=(False, ())),
                ):
                    with contextlib.redirect_stdout(buf):
                        rc = privileged.main_refresh(
                            [],
                            stamp_path=stamp_path,
                            refresh_lock_path=lock_path,
                            lists_dir=lists_dir,
                        )
                self.assertEqual(rc, 0)
                # Caller #2 waited on refresh.lock and immediately hit throttled=True (0 redundant apt-get update!)
                mock_wait.assert_not_called()
                mock_upd.assert_not_called()
                mock_stat.assert_called_once()
                done = json.loads(buf.getvalue().splitlines()[-1])
                self.assertTrue(done["ok"])
                self.assertTrue(done["throttled"])
            finally:
                if holder.stdout is not None:
                    holder.stdout.close()
                holder.wait(timeout=5)

    def test_apt_update_streamed_enforces_timeout_killpg_and_sigterm_cancel(self) -> None:
        real_popen = subprocess.Popen

        # Child spawns a grandchild inheriting stdout pipe (simulating apt http/gpgv method) and sleeps
        grandchild_script = (
            "import subprocess, sys, time; "
            "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
            "print(f'GRANDCHILD_PID={gc.pid}', flush=True); "
            "time.sleep(30)"
        )

        def fake_pg_popen(cmd, **kwargs):
            return real_popen([sys.executable, "-c", grandchild_script], **kwargs)

        logs: list[str] = []
        privileged._CANCELLED = False
        with mock.patch("subprocess.Popen", side_effect=fake_pg_popen):
            rc, err = privileged._run_apt_update_streamed(
                emit_fn=lambda e: logs.append(str(e.get("line", ""))),
                timeout_seconds=1,
            )
        self.assertEqual(rc, 124)
        self.assertIn("timed out", err)
        pid_lines = [ln for ln in logs if ln.startswith("GRANDCHILD_PID=")]
        self.assertEqual(len(pid_lines), 1)
        gc_pid = int(pid_lines[0].split("=", 1)[1])
        # Process group killpg MUST have terminated the grandchild (either reaped or zombie awaiting PID 1)
        gc_dead = False
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                os.kill(gc_pid, 0)
            except ProcessLookupError:
                gc_dead = True
                break
            try:
                stat_text = pathlib.Path(f"/proc/{gc_pid}/stat").read_text(encoding="utf-8")
                rparen = stat_text.rfind(")")
                if rparen != -1 and stat_text[rparen + 2 : rparen + 3] == "Z":
                    gc_dead = True
                    break
            except OSError:
                gc_dead = True
                break
            time.sleep(0.05)
        self.assertTrue(gc_dead, f"Grandchild PID {gc_pid} survived killpg cleanup")

        def fake_hanging_popen(cmd, **kwargs):
            return real_popen([sys.executable, "-c", "import time; time.sleep(15)"], **kwargs)

        # SIGTERM cancellation sets _CANCELLED and terminates process group promptly
        privileged._CANCELLED = True
        try:
            with mock.patch("subprocess.Popen", side_effect=fake_hanging_popen):
                rc_c, _err_c = privileged._run_apt_update_streamed(emit_fn=lambda _e: None, timeout_seconds=30)
            self.assertNotEqual(rc_c, 0)
        finally:
            privileged._CANCELLED = False

        # Cancelled during lock wait -> rc 130, cancelled=True
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with (
                mock.patch.object(privileged, "sanitize_environment"),
                mock.patch("os.geteuid", return_value=0),
                mock.patch.object(privileged, "wait_for_package_locks", return_value=False),
            ):
                with contextlib.redirect_stdout(buf):
                    rc_lock = privileged.main_refresh(
                        [],
                        stamp_path=pathlib.Path(tmp) / "stamp",
                        refresh_lock_path=pathlib.Path(tmp) / "refresh.lock",
                        lists_dir=pathlib.Path(tmp) / "lists",
                    )
            self.assertEqual(rc_lock, 130)
            done = json.loads(buf.getvalue().strip())
            self.assertTrue(done["cancelled"])
            self.assertFalse(done["ok"])


class RunnerAndRebootTests(unittest.TestCase):
    def test_build_helper_command_allowlist_and_pkexec(self) -> None:
        cmd_user = runner.build_helper_command("upgrade", ["--refresh"], use_pkexec=True)
        self.assertTrue(cmd_user[0].endswith("pkexec"))
        self.assertEqual(cmd_user[1:], [runner.HELPER_PATH, "upgrade", "--refresh"])

        cmd_root = runner.build_helper_command("set-unattended", ["on"], use_pkexec=False)
        self.assertEqual(cmd_root, [runner.HELPER_PATH, "set-unattended", "on"])

        # `refresh` routes exclusively to the zero-argument passwordless refresh helper
        cmd_ref_user = runner.build_helper_command("refresh", use_pkexec=True)
        self.assertTrue(cmd_ref_user[0].endswith("pkexec"))
        self.assertEqual(cmd_ref_user[1:], [runner.REFRESH_HELPER_PATH])

        cmd_ref_root = runner.build_helper_command("refresh", use_pkexec=False)
        self.assertEqual(cmd_ref_root, [runner.REFRESH_HELPER_PATH])

        with self.assertRaises(ValueError):
            runner.build_helper_command("refresh", ["--lock-timeout", "10"], use_pkexec=False)

        with self.assertRaises(ValueError):
            runner.build_helper_command("arbitrary-shell-cmd", use_pkexec=False)

    def test_runner_streams_events_handles_snapshot_reboot_polkit_dismissal_and_cancel(self) -> None:
        script_ok = (
            "import json; "
            "evts = ["
            "{'type':'phase','phase':'downloading','percent':10.0,'cancellable':True},"
            "{'type':'progress','phase':'downloading','percent':25.0,'detail':'Fetching openssl','cancellable':True},"
            "{'type':'snapshot','transaction_id':'tx-btrfs-001','percent':34.0,'cancellable':False},"
            "{'type':'progress','phase':'upgrading','package':'openssl','percent':70.0,'cancellable':False},"
            "{'type':'log','line':'Setting up openssl (3.0.13-2) ...'},"
            "{'type':'done','ok':True,'returncode':0,'snapshot_id':'tx-btrfs-001','reboot_required':True,'reboot_packages':['linux-image-6.17'],'remaining_updates':0,'error':''}"
            "]; "
            "[print(json.dumps(e), flush=True) for e in evts]"
        )
        seen_events: list[runner.UpdaterEvent] = []
        r = runner.SystemUpdaterRunner(command_override=lambda _a, _e: [sys.executable, "-c", script_ok])
        res = r.upgrade(on_event=seen_events.append)
        self.assertTrue(res.ok)
        self.assertEqual(res.snapshot_id, "tx-btrfs-001")
        self.assertTrue(res.reboot_required)
        self.assertEqual(res.reboot_packages, ("linux-image-6.17",))
        self.assertEqual(res.remaining_updates, 0)
        self.assertEqual([e.kind for e in seen_events], ["phase", "progress", "snapshot", "progress", "log"])

        # Polkit dialog dismissed (rc=126) -> cancelled=True
        r_dismiss = runner.SystemUpdaterRunner(command_override=lambda _a, _e: [sys.executable, "-c", "import sys; sys.exit(126)"])
        res_d = r_dismiss.upgrade()
        self.assertFalse(res_d.ok)
        self.assertTrue(res_d.cancelled)

        # Polkit auth failure (rc=127) -> auth_failed=True
        r_auth = runner.SystemUpdaterRunner(command_override=lambda _a, _e: [sys.executable, "-c", "import sys; sys.exit(127)"])
        res_a = r_auth.set_unattended(True)
        self.assertFalse(res_a.ok)
        self.assertTrue(res_a.auth_failed)

    def test_reboot_module_capabilities_and_cli_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            flag = pathlib.Path(tmp) / "reboot-required"
            pkgs = pathlib.Path(tmp) / "reboot-required.pkgs"
            flag.write_text("*** Restart ***\n", encoding="utf-8")
            pkgs.write_text("linux-image-generic\n", encoding="utf-8")

            info = reboot.get_reboot_info(flag_path=flag, pkgs_path=pkgs, can_reboot_probe=lambda: "yes")
            self.assertEqual(info, {"reboot_required": True, "reboot_packages": ["linux-image-generic"], "can_reboot": "yes"})

        # Denied reboot returns cleanly without invoking Reboot()
        called: list[bool] = []
        denied = reboot.request_reboot(
            can_reboot_probe=lambda: "no",
            reboot_call=lambda inter: called.append(inter) or (True, ""),
        )
        self.assertFalse(denied["ok"])
        self.assertEqual(called, [])

        # Permitted reboot calls login1.Reboot(interactive)
        ok_res = reboot.request_reboot(
            interactive=True,
            can_reboot_probe=lambda: "yes",
            reboot_call=lambda inter: called.append(inter) or (True, ""),
        )
        self.assertTrue(ok_res["ok"])
        self.assertEqual(called, [True])

        # CLI `--reboot-status-json` & `--set-unattended off --json`
        buf = io.StringIO()
        with mock.patch.object(cli, "get_reboot_info", return_value={"reboot_required": False, "reboot_packages": [], "can_reboot": "yes"}):
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["--reboot-status-json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["can_reboot"], "yes")

        buf = io.StringIO()
        fake_res = runner.UpdaterResult(
            ok=True,
            action="set-unattended",
            returncode=0,
            unattended_enabled=False,
            config_path="/etc/apt/apt.conf.d/99anduinos-system-updater-unattended",
        )
        with mock.patch.object(runner.SystemUpdaterRunner, "set_unattended", return_value=fake_res):
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["--set-unattended", "off", "--json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertTrue(parsed["ok"])
        self.assertFalse(parsed["unattended_enabled"])


if __name__ == "__main__":
    unittest.main()
