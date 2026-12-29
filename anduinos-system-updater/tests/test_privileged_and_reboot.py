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


class RunnerAndRebootTests(unittest.TestCase):
    def test_build_helper_command_allowlist_and_pkexec(self) -> None:
        cmd_user = runner.build_helper_command("upgrade", ["--refresh"], use_pkexec=True)
        self.assertTrue(cmd_user[0].endswith("pkexec"))
        self.assertEqual(cmd_user[1:], [runner.HELPER_PATH, "upgrade", "--refresh"])

        cmd_root = runner.build_helper_command("set-unattended", ["on"], use_pkexec=False)
        self.assertEqual(cmd_root, [runner.HELPER_PATH, "set-unattended", "on"])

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
