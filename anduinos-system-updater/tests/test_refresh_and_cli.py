"""Unit tests for `--refresh-cache` guards, atomic cache writes, and CLI dispatch."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from anduinos_system_updater.cli import main
from anduinos_system_updater.models import EnvironmentStatus, SystemUpdateStatus, UpgradablePackage
from anduinos_system_updater.refresh import run_refresh_cache
from anduinos_system_updater.runner import UpdaterResult


class RefreshAndCliTests(unittest.TestCase):
    def test_refresh_rejects_non_root(self) -> None:
        res = run_refresh_cache(euid=1000)
        self.assertEqual((res["action"], res["reason"], res["returncode"]), ("error", "root_required", 1))

    def test_refresh_respects_metered_battery_freshness_and_busy_guards(self) -> None:
        metered = EnvironmentStatus(on_metered_network=True)
        self.assertEqual(
            run_refresh_cache(euid=0, env_probe=lambda: metered)["reason"],
            "metered_network",
        )

        low_batt = EnvironmentStatus(low_battery=True, battery_percent=10)
        self.assertEqual(
            run_refresh_cache(euid=0, env_probe=lambda: low_batt)["reason"],
            "low_battery",
        )

        fresh = EnvironmentStatus(last_refresh_timestamp=10_000)
        r_fresh = run_refresh_cache(euid=0, env_probe=lambda: fresh, now_fn=lambda: 10_500)
        self.assertEqual((r_fresh["action"], r_fresh["reason"], r_fresh["age_seconds"]), ("skipped", "fresh_cache", 500))

        busy = EnvironmentStatus(apt_busy=True)
        # Even --force never races an active dpkg/APT lock
        r_busy = run_refresh_cache(euid=0, force=True, env_probe=lambda: busy)
        self.assertEqual((r_busy["action"], r_busy["reason"]), ("skipped", "apt_busy"))

    def test_refresh_success_writes_atomic_0644_cache_and_handles_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = pathlib.Path(tmp) / "status.json"
            called_cmds: list[list[str]] = []

            def fake_ok(cmd: list[str], env: dict[str, str], timeout: float) -> subprocess.CompletedProcess[str]:
                called_cmds.append(cmd)
                self.assertEqual(env.get("DEBIAN_FRONTEND"), "noninteractive")
                return subprocess.CompletedProcess(cmd, 0, "Hit:1 https://mirror.aiursoft.com/ubuntu\n", "")

            env_state = EnvironmentStatus(last_refresh_timestamp=1_000)
            pkg = UpgradablePackage("openssl", "1.0", "1.1", 4096, is_security=True)

            res = run_refresh_cache(
                euid=0,
                env_probe=lambda: env_state,
                status_collector=lambda e: SystemUpdateStatus(upgradable=(pkg,), environment=e, checked_at=99999),
                runner=fake_ok,
                cache_path=cache_path,
                now_fn=lambda: 50_000,
            )
            self.assertEqual(res["action"], "refreshed")
            self.assertEqual(res["update_count"], 1)
            self.assertEqual(res["security_count"], 1)
            self.assertEqual(res["returncode"], 0)
            self.assertEqual(called_cmds[0][:2], ["/usr/bin/apt-get", "update"])
            self.assertTrue(cache_path.is_file())
            mode = stat.S_IMODE(os.stat(cache_path).st_mode)
            self.assertEqual(mode, 0o644)
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(cached["schema_version"], 1)
            self.assertEqual(cached["update_count"], 1)

            # Force bypasses metered network & freshness
            metered_fresh = EnvironmentStatus(on_metered_network=True, last_refresh_timestamp=49_900)
            res_force = run_refresh_cache(
                euid=0,
                force=True,
                env_probe=lambda: metered_fresh,
                status_collector=lambda e: SystemUpdateStatus(upgradable=(), environment=e, checked_at=99999),
                runner=fake_ok,
                cache_path=cache_path,
                now_fn=lambda: 50_000,
            )
            self.assertEqual(res_force["action"], "refreshed")

            # Failing apt-get update returns non-zero cleanly
            def fake_fail(cmd: list[str], env: dict[str, str], timeout: float) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(cmd, 100, "", "E: Failed to fetch mirror\n")

            res_err = run_refresh_cache(
                euid=0,
                force=True,
                env_probe=lambda: env_state,
                runner=fake_fail,
                cache_path=cache_path,
            )
            self.assertEqual(res_err["action"], "error")
            self.assertEqual(res_err["returncode"], 100)
            self.assertIn("Failed to fetch", res_err["reason"])

    def test_cli_modes_json_and_version(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["--version"])
        self.assertEqual(rc, 0)
        self.assertIn("anduinos-system-updater", buf.getvalue())

        fake_status = SystemUpdateStatus(
            upgradable=(UpgradablePackage("curl", "1.0", "1.1", 1024),),
            environment=EnvironmentStatus(btrfs_snapshots_active=True, unattended_enabled=True),
            checked_at=123456,
        )
        buf = io.StringIO()
        with mock.patch("anduinos_system_updater.cli.collect_system_update_status", return_value=fake_status):
            with contextlib.redirect_stdout(buf):
                rc = main(["--status-json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["update_count"], 1)

        buf = io.StringIO()
        with (
            mock.patch("anduinos_system_updater.cli.collect_system_update_status", return_value=fake_status),
            mock.patch(
                "anduinos_system_updater.cli.dispatch_update_notification",
                return_value={"action": "skip", "reason": "cooldown_active", "delivered": False},
            ),
        ):
            with contextlib.redirect_stdout(buf):
                rc = main(["--check-and-notify", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["action"], "skip")

        buf = io.StringIO()
        with mock.patch(
            "anduinos_system_updater.cli.run_refresh_cache",
            return_value={"action": "skipped", "reason": "fresh_cache", "returncode": 0},
        ):
            with contextlib.redirect_stdout(buf):
                rc = main(["--refresh-cache", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["reason"], "fresh_cache")

    def test_cli_upgrade_resets_notify_state_only_on_success(self) -> None:
        ok_res = UpdaterResult(ok=True, action="upgrade", reboot_required=False, remaining_updates=0)
        buf = io.StringIO()
        with (
            mock.patch("anduinos_system_updater.cli.SystemUpdaterRunner.upgrade", return_value=ok_res),
            mock.patch("anduinos_system_updater.cli.reset_notify_state") as mock_reset,
        ):
            with contextlib.redirect_stdout(buf):
                rc = main(["--upgrade", "--json"])
        self.assertEqual(rc, 0)
        mock_reset.assert_called_once_with(reboot_required=False)

        ok_reboot_res = UpdaterResult(ok=True, action="upgrade", reboot_required=True, remaining_updates=0)
        buf = io.StringIO()
        with (
            mock.patch("anduinos_system_updater.cli.SystemUpdaterRunner.upgrade", return_value=ok_reboot_res),
            mock.patch("anduinos_system_updater.cli.reset_notify_state") as mock_reset,
        ):
            with contextlib.redirect_stdout(buf):
                rc = main(["--upgrade"])
        self.assertEqual(rc, 0)
        mock_reset.assert_called_once_with(reboot_required=True)

        fail_res = UpdaterResult(ok=False, action="upgrade", returncode=1, error_message="dpkg failed")
        buf = io.StringIO()
        with (
            mock.patch("anduinos_system_updater.cli.SystemUpdaterRunner.upgrade", return_value=fail_res),
            mock.patch("anduinos_system_updater.cli.reset_notify_state") as mock_reset,
        ):
            with contextlib.redirect_stdout(buf):
                rc = main(["--upgrade"])
        self.assertEqual(rc, 1)
        mock_reset.assert_not_called()


if __name__ == "__main__":
    unittest.main()
