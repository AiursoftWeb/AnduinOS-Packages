"""Unit tests for Control Panel Gaming inspection, UI wiring, and helper."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import call, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from anduinos_control_panel import gaming  # noqa: E402


def _load_helper():
    helper_path = ROOT / "scripts/gaming-helper"
    loader = importlib.machinery.SourceFileLoader("gaming_helper", str(helper_path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class GamingModelTests(unittest.TestCase):
    def test_detect_architecture_normalizes_amd64_and_arm64(self):
        self.assertEqual(gaming.detect_architecture("x86_64"), "amd64")
        self.assertEqual(gaming.detect_architecture("aarch64"), "arm64")
        self.assertEqual(gaming.detect_architecture("arm64"), "arm64")

    def test_parse_switcherooctl_gpus_handles_single_and_dual(self):
        sample = (
            "Device: 0\n"
            "  Name:        Intel UHD Graphics\n"
            "  Default:     yes\n"
            "  Discrete:    no\n"
            "\n"
            "Device: 1\n"
            "  Name:        NVIDIA GeForce RTX 4060\n"
            "  Default:     no\n"
            "  Discrete:    yes\n"
        )
        gpus = gaming.parse_switcherooctl_gpus(sample)
        self.assertEqual(len(gpus), 2)
        self.assertEqual(gpus[0], gaming.GpuInfo("Intel UHD Graphics", True, False))
        self.assertEqual(gpus[1], gaming.GpuInfo("NVIDIA GeForce RTX 4060", False, True))

    def test_detect_nvidia_on_nouveau_reads_sysfs_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            pci = Path(tmp)
            dev = pci / "0000:01:00.0"
            dev.mkdir()
            (dev / "vendor").write_text("0x10de\n", encoding="utf-8")
            (dev / "class").write_text("0x030000\n", encoding="utf-8")
            (dev / "driver").symlink_to("/sys/bus/pci/drivers/nouveau")
            self.assertTrue(gaming.detect_nvidia_on_nouveau(pci))

            (dev / "driver").unlink()
            (dev / "driver").symlink_to("/sys/bus/pci/drivers/nvidia")
            self.assertFalse(gaming.detect_nvidia_on_nouveau(pci))

    def test_read_split_lock_override_parses_without_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "80-anduinos-gaming.conf"
            self.assertIsNone(gaming.read_split_lock_override(conf))
            conf.write_text(
                "# Managed by AnduinOS Control Panel (Gaming)\n"
                "kernel.split_lock_mitigate = 0\n",
                encoding="utf-8",
            )
            self.assertEqual(gaming.read_split_lock_override(conf), 0)
            conf.write_text("kernel.split_lock_mitigate = $(id)\n", encoding="utf-8")
            self.assertIsNone(gaming.read_split_lock_override(conf))

    def test_inspect_gamemode_group_tracks_file_and_session_gids(self):
        with tempfile.TemporaryDirectory() as tmp:
            group_file = Path(tmp) / "group"
            group_file.write_text(
                "root:x:0:\ngamemode:x:988:alice,bob\n", encoding="utf-8"
            )
            self.assertEqual(
                gaming.inspect_gamemode_group(
                    "alice", group_path=group_file, active_gids={1000, 988}
                ),
                (True, True),
            )
            self.assertEqual(
                gaming.inspect_gamemode_group(
                    "alice", group_path=group_file, active_gids={1000}
                ),
                (True, False),
            )
            self.assertEqual(
                gaming.inspect_gamemode_group(
                    "carol", group_path=group_file, active_gids={1000}
                ),
                (False, False),
            )

    def test_readiness_issue_ignores_optional_tools_and_flags_real_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            max_map = root / "max_map_count"
            max_map.write_text("2147483642\n", encoding="utf-8")
            split_proc = root / "split_lock_mitigate"
            split_proc.write_text("1\n", encoding="utf-8")

            # Healthy system with NO optional tools installed -> readiness_issue is None!
            state = gaming.inspect_gaming(
                package_installed_fn=lambda p: p in {"steam-devices", "anduinos-uresourced"},
                flatpak_installed_fn=lambda _a: False,
                arch="x86_64",
                ntsync_path=root / "missing-ntsync",
                max_map_path=max_map,
                split_lock_proc_path=split_proc,
                split_lock_dropin_path=root / "80-anduinos-gaming.conf",
                pci_dir=root / "pci-empty",
                switcherooctl_output="Device: 0\n  Name: AMD Radeon\n  Default: yes\n  Discrete: no\n",
            )
            self.assertIsNone(state.readiness_issue)
            self.assertTrue(state.is_x86_64)
            self.assertTrue(state.split_lock_supported)
            self.assertFalse(state.split_lock_mitigation_disabled)

            # Missing steam-devices -> controller-rules attention
            state_missing_ctrl = gaming.inspect_gaming(
                package_installed_fn=lambda _p: False,
                flatpak_installed_fn=lambda _a: False,
                arch="aarch64",
                ntsync_path=root / "missing-ntsync",
                max_map_path=max_map,
                split_lock_proc_path=root / "no-split-lock",
                split_lock_dropin_path=root / "80-anduinos-gaming.conf",
                pci_dir=root / "pci-empty",
                switcherooctl_output="",
            )
            self.assertEqual(state_missing_ctrl.readiness_issue, "controller-rules")
            self.assertFalse(state_missing_ctrl.is_x86_64)
            self.assertFalse(state_missing_ctrl.split_lock_supported)


class GamingHelperTests(unittest.TestCase):
    def setUp(self):
        self.helper = _load_helper()

    def test_main_requires_root_and_rejects_unknown_actions(self):
        with patch.object(self.helper.os, "geteuid", return_value=1000):
            self.assertEqual(self.helper.main(["set-split-lock", "off"]), 77)
        with patch.object(self.helper.os, "geteuid", return_value=0):
            self.assertEqual(self.helper.main(["bogus"]), 64)
            self.assertEqual(self.helper.main(["set-split-lock", "2"]), 64)

    def test_set_split_lock_writes_removes_atomically_and_refuses_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dropin = root / "80-anduinos-gaming.conf"
            proc_node = root / "split_lock_mitigate"
            proc_node.write_text("1\n", encoding="utf-8")

            ok_proc = subprocess.CompletedProcess([], 0, "", "")
            with (
                patch.object(self.helper, "_resolve_sysctl_binary", return_value="/usr/sbin/sysctl"),
                patch.object(self.helper.subprocess, "run", return_value=ok_proc) as run_mock,
            ):
                val = self.helper.set_split_lock("off", dropin_path=dropin, proc_path=proc_node)
                self.assertEqual(val, 0)
                self.assertEqual(
                    dropin.read_text(encoding="utf-8"),
                    "# Managed by AnduinOS Control Panel (Gaming)\n"
                    "kernel.split_lock_mitigate = 0\n",
                )
                self.assertEqual(stat.S_IMODE(dropin.lstat().st_mode), 0o644)
                run_mock.assert_called_once()
                self.assertIn("kernel.split_lock_mitigate=0", run_mock.call_args.args[0])

                run_mock.reset_mock()
                val2 = self.helper.set_split_lock("on", dropin_path=dropin, proc_path=proc_node)
                self.assertEqual(val2, 1)
                self.assertFalse(dropin.exists())
                run_mock.assert_called_once()
                self.assertIn("kernel.split_lock_mitigate=1", run_mock.call_args.args[0])

            # Symlink target must be rejected
            target = root / "outside"
            target.write_text("keep", encoding="utf-8")
            dropin.symlink_to(target)
            with self.assertRaises(RuntimeError):
                self.helper.set_split_lock("off", dropin_path=dropin, proc_path=proc_node)
            with self.assertRaises(RuntimeError):
                self.helper.set_split_lock("on", dropin_path=dropin, proc_path=proc_node)
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")

            # Missing kernel sysctl node (e.g. ARM64) raises clean error
            with self.assertRaises(RuntimeError):
                self.helper.set_split_lock("off", dropin_path=root / "x.conf", proc_path=root / "absent")

    def test_install_gamemode_uses_no_install_recommends_for_zero_i386(self):
        with (
            patch.object(self.helper, "_run_checked") as run_checked,
            patch.object(self.helper, "grant_gamemode_group") as grant,
        ):
            self.helper.install_gamemode()
        args = run_checked.call_args.args[0]
        self.assertIn("--no-install-recommends", args)
        self.assertIn("gamemode", args)
        grant.assert_called_once_with()

    def test_resolve_caller_username_rejects_root_and_invalid_uid(self):
        self.assertIsNone(self.helper._resolve_caller_username({"PKEXEC_UID": "0"}))
        self.assertIsNone(self.helper._resolve_caller_username({"PKEXEC_UID": "abc"}))
        self.assertIsNone(self.helper._resolve_caller_username({}))

    def test_grant_gamemode_group_materializes_sysusers_group_when_missing(self):
        class FakeGroup:
            gr_mem = []

        with tempfile.TemporaryDirectory() as tmp:
            sysusers_conf = Path(tmp) / "gamemode.conf"
            sysusers_conf.write_text("g gamemode - -\n", encoding="utf-8")
            with (
                patch.object(self.helper, "GAMEMODE_SYSUSERS_CONF", sysusers_conf),
                patch.object(
                    self.helper.grp,
                    "getgrnam",
                    side_effect=[KeyError("gamemode"), FakeGroup()],
                ),
                patch.object(self.helper.shutil, "which", return_value="/usr/bin/systemd-sysusers"),
                patch.object(self.helper.os.path, "isfile", return_value=True),
                patch.object(self.helper.os, "access", return_value=True),
                patch.object(self.helper.subprocess, "run") as sysusers_run,
                patch.object(self.helper, "_run_checked") as run_checked,
            ):
                ok = self.helper.grant_gamemode_group("anduin")

        self.assertTrue(ok)
        sysusers_run.assert_called_once_with(
            ["/usr/bin/systemd-sysusers", str(sysusers_conf)],
            check=False,
            timeout=15,
        )
        run_checked.assert_called_once_with(
            ["/usr/sbin/usermod", "-aG", "gamemode", "anduin"], timeout=30
        )

    def test_inspect_gaming_checks_uresourced_service_active_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_inactive = gaming.inspect_gaming(
                package_installed_fn=lambda p: p == "anduinos-uresourced",
                flatpak_installed_fn=lambda _: False,
                arch="x86_64",
                ntsync_path=Path(tmp) / "missing-ntsync",
                max_map_path=Path(tmp) / "missing-max-map",
                split_lock_proc_path=Path(tmp) / "missing-sl",
                split_lock_dropin_path=Path(tmp) / "missing-dropin",
                pci_dir=Path(tmp),
                switcherooctl_output="",
                uresourced_active_probe=lambda: False,
            )
            self.assertTrue(state_inactive.uresourced_installed)
            self.assertFalse(state_inactive.uresourced_active)

            state_active = gaming.inspect_gaming(
                package_installed_fn=lambda p: p == "anduinos-uresourced",
                flatpak_installed_fn=lambda _: False,
                arch="x86_64",
                ntsync_path=Path(tmp) / "missing-ntsync",
                max_map_path=Path(tmp) / "missing-max-map",
                split_lock_proc_path=Path(tmp) / "missing-sl",
                split_lock_dropin_path=Path(tmp) / "missing-dropin",
                pci_dir=Path(tmp),
                switcherooctl_output="",
                uresourced_active_probe=lambda: True,
            )
            self.assertTrue(state_active.uresourced_installed)
            self.assertTrue(state_active.uresourced_active)

    def test_gaming_helper_start_uresourced_uses_uresourced_helper_when_available(self):
        with (
            patch.object(self.helper.os, "geteuid", return_value=0),
            patch.object(self.helper.shutil, "which", return_value="/usr/bin/systemctl"),
            patch.object(self.helper.os.path, "isfile", return_value=True),
            patch.object(self.helper.os, "access", return_value=True),
            patch.object(self.helper, "_run_checked") as run_checked,
        ):
            self.assertEqual(self.helper.main(["start-uresourced"]), 0)
        self.assertEqual(
            run_checked.call_args_list,
            [
                call(["/usr/bin/systemctl", "unmask", "uresourced.service"], timeout=30),
                call(["/usr/bin/systemctl", "enable", "uresourced.service"], timeout=30),
                call(
                    ["/usr/lib/anduinos-uresourced/helper", "set", '{"enabled": true}'],
                    timeout=60,
                ),
            ],
        )

    def test_gaming_helper_start_uresourced_falls_back_to_systemctl_start(self):
        with (
            patch.object(self.helper.os, "geteuid", return_value=0),
            patch.object(self.helper.shutil, "which", return_value="/usr/bin/systemctl"),
            patch.object(self.helper.os.path, "isfile", return_value=False),
            patch.object(self.helper, "_run_checked") as run_checked,
        ):
            self.assertEqual(self.helper.main(["start-uresourced"]), 0)
        self.assertEqual(
            run_checked.call_args_list,
            [
                call(["/usr/bin/systemctl", "unmask", "uresourced.service"], timeout=30),
                call(["/usr/bin/systemctl", "enable", "uresourced.service"], timeout=30),
                call(["/usr/bin/systemctl", "start", "uresourced.service"], timeout=30),
            ],
        )


if __name__ == "__main__":
    unittest.main()
