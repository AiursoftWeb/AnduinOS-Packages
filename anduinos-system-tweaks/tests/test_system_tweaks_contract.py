#!/usr/bin/env python3
"""Contract tests for anduinos-system-tweaks packaging and policy assets."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE_ROOT.parent


def _parse_sysctl_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip()
    return values


class SystemTweaksContractTests(unittest.TestCase):
    def test_aosproj_ships_expected_dropins_and_keeps_system_conf_untouched(self):
        tree = ET.parse(PACKAGE_ROOT / "anduinos-system-tweaks.aosproj")
        targets = {
            elem.attrib["Target"]: elem.attrib["Include"]
            for elem in tree.findall(".//IncludeFile")
        }
        self.assertEqual(
            targets.get("/etc/sysctl.d/60-anduinos-tweaks.conf"),
            "assets/60-anduinos-tweaks.conf",
        )
        self.assertNotIn("assets/20-anduinos-tweaks.conf", targets.values())
        self.assertEqual(
            targets.get("/usr/lib/udev/rules.d/60-anduinos-io-scheduler.rules"),
            "assets/60-anduinos-io-scheduler.rules",
        )
        self.assertNotIn("/usr/lib/udev/rules.d/85-iw-regulatory.rules", targets)
        self.assertEqual(tree.findall(".//IncludeScript"), [])
        self.assertEqual(tree.findall(".//SystemdUnit"), [])
        self.assertEqual(
            targets.get("/usr/lib/modules-load.d/anduinos-ntsync.conf"),
            "assets/anduinos-ntsync.conf",
        )
        ntsync_elem = next(
            elem
            for elem in tree.findall(".//IncludeFile")
            if elem.attrib["Target"] == "/usr/lib/modules-load.d/anduinos-ntsync.conf"
        )
        ntsync_cond = ntsync_elem.attrib.get("Condition", "")
        self.assertIn("resolute-addon", ntsync_cond)
        self.assertIn("stonking-addon", ntsync_cond)
        self.assertNotIn("noble-addon", ntsync_cond)
        self.assertEqual(
            targets.get("/usr/lib/systemd/journald.conf.d/20-anduinos.conf"),
            "assets/20-anduinos-journald.conf",
        )
        self.assertEqual(
            targets.get("/usr/lib/systemd/user.conf.d/20-anduinos-shutdown-timeout.conf"),
            "assets/20-anduinos-shutdown-timeout.conf",
        )
        self.assertEqual(
            targets.get("/usr/lib/systemd/system/spice-vdagentd.service.d/20-anduinos-shutdown-timeout.conf"),
            "assets/20-anduinos-spice-vdagent-shutdown-timeout.conf",
        )
        for unit in ("apt-daily.service", "apt-daily-upgrade.service", "dpkg-db-backup.service"):
            self.assertEqual(
                targets.get(f"/usr/lib/systemd/system/{unit}.d/20-anduinos-low-priority.conf"),
                "assets/20-anduinos-low-priority.conf",
            )
        self.assertEqual(
            targets.get("/usr/lib/systemd/system/man-db.service.d/20-anduinos-low-priority.conf"),
            "assets/20-anduinos-man-db-low-priority.conf",
        )
        self.assertEqual(
            targets.get("/usr/lib/tmpfiles.d/20-anduinos-btrfs-nocow.conf"),
            "assets/20-anduinos-btrfs-nocow.conf",
        )
        self.assertEqual(
            tree.findtext(".//Breaks"),
            "anduinos-swap-config (<< 2.0.2-2)",
        )
        for target in targets:
            self.assertNotIn(
                "/systemd/system.conf.d/",
                target,
                "PID 1 system.conf stop timeout must stay at upstream 90s",
            )

    def test_server_package_excludes_desktop_user_shutdown_timeout(self):
        server_proj = REPO_ROOT / "anduinos-system-tweaks-server/anduinos-system-tweaks-server.aosproj"
        if not server_proj.is_file():
            self.skipTest("Sibling server package not present in standalone tree")
        tree = ET.parse(server_proj)
        includes = {
            elem.attrib["Include"]: elem.attrib["Target"]
            for elem in tree.findall(".//IncludeFile")
        }
        self.assertEqual(
            includes.get("assets/60-anduinos-tweaks-server.conf"),
            "/etc/sysctl.d/60-anduinos-tweaks-server.conf",
        )
        self.assertNotIn("assets/20-anduinos-tweaks-server.conf", includes)
        self.assertEqual(
            tree.findtext(".//Breaks"),
            "anduinos-swap-config (<< 2.0.2-2)",
        )
        for target in includes.values():
            self.assertNotIn("20-anduinos-shutdown-timeout.conf", target)
            self.assertNotIn("/systemd/system.conf.d/", target)

    def test_sysctl_dropin_priority_beats_upstream_and_preserves_swap_layering(self):
        # Upstream Ubuntu/GNOME packages ship 30-localsearch.conf (max_user_watches=65536),
        # 50-default.conf (default_qdisc=fq_codel), and 55-bufferbloat.conf (default_qdisc=fq_codel).
        # systemd-sysctl sorts across /etc/sysctl.d and /usr/lib/sysctl.d by filename.
        desktop_name = "60-anduinos-tweaks.conf"
        server_name = "60-anduinos-tweaks-server.conf"
        swap_name = "70-anduinos-swap.conf"
        gui_swap_name = "90-anduinos-swapcontrol.conf"

        for upstream in ("30-localsearch.conf", "50-default.conf", "55-bufferbloat.conf"):
            self.assertGreater(desktop_name, upstream)
            self.assertGreater(server_name, upstream)

        self.assertGreater(swap_name, desktop_name)
        self.assertGreater(swap_name, server_name)
        self.assertGreater(gui_swap_name, swap_name)

        desktop_values = _parse_sysctl_file(PACKAGE_ROOT / "assets" / desktop_name)
        for key in (
            "fs.inotify.max_user_instances",
            "fs.inotify.max_user_watches",
            "fs.inotify.max_queued_events",
        ):
            self.assertEqual(desktop_values.get(key), "524288")
        self.assertEqual(desktop_values.get("net.core.default_qdisc"), "fq")
        self.assertEqual(desktop_values.get("net.ipv4.tcp_congestion_control"), "bbr")
        self.assertEqual(desktop_values.get("vm.swappiness"), "10")
        self.assertEqual(desktop_values.get("vm.dirty_background_bytes"), "67108864")
        self.assertEqual(desktop_values.get("vm.dirty_bytes"), "268435456")
        self.assertNotIn("vm.dirty_background_ratio", desktop_values)
        self.assertNotIn("vm.dirty_ratio", desktop_values)
        self.assertEqual(desktop_values.get("vm.watermark_boost_factor"), "0")
        self.assertEqual(desktop_values.get("vm.watermark_scale_factor"), "125")
        self.assertEqual(desktop_values.get("vm.max_map_count"), "2147483642")

        server_conf = REPO_ROOT / "anduinos-system-tweaks-server/assets" / server_name
        if server_conf.is_file():
            server_values = _parse_sysctl_file(server_conf)
            for key in (
                "fs.inotify.max_user_instances",
                "fs.inotify.max_user_watches",
                "fs.inotify.max_queued_events",
            ):
                self.assertEqual(server_values.get(key), "524288")
            self.assertEqual(server_values.get("net.core.default_qdisc"), "fq")
            self.assertEqual(server_values.get("net.ipv4.tcp_congestion_control"), "bbr")

        swap_proj = REPO_ROOT / "anduinos-swap-config/anduinos-swap-config.aosproj"
        if swap_proj.is_file():
            swap_tree = ET.parse(swap_proj)
            swap_includes = {
                elem.attrib["Include"]: elem.attrib["Target"]
                for elem in swap_tree.findall(".//IncludeFile")
            }
            self.assertEqual(
                swap_includes.get(f"data/{swap_name}"),
                f"/etc/sysctl.d/{swap_name}",
            )
            self.assertNotIn("data/30-anduinos-swap.conf", swap_includes)
            swap_values = _parse_sysctl_file(REPO_ROOT / "anduinos-swap-config/data" / swap_name)
            self.assertEqual(swap_values.get("vm.swappiness"), "100")
            self.assertEqual(swap_values.get("vm.page-cluster"), "0")

    def test_user_shutdown_timeout_dropin_sets_10s(self):
        dropin = PACKAGE_ROOT / "assets/20-anduinos-shutdown-timeout.conf"
        lines = [
            line.strip()
            for line in dropin.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(lines, ["[Manager]", "DefaultTimeoutStopSec=10s"])

    def test_spice_vdagent_shutdown_timeout_dropin_sets_15s(self):
        dropin = PACKAGE_ROOT / "assets/20-anduinos-spice-vdagent-shutdown-timeout.conf"
        lines = [
            line.strip()
            for line in dropin.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(lines, ["[Service]", "TimeoutStopSec=15s"])

    def test_btrfs_nocow_tmpfiles_uses_non_creating_h_rules_only(self):
        conf = PACKAGE_ROOT / "assets/20-anduinos-btrfs-nocow.conf"
        active_lines = [
            line.strip()
            for line in conf.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        expected_paths = [
            "/var/lib/libvirt/images",
            "/var/tmp",
            "/var/lib/postgresql",
            "/var/lib/mariadb",
            "/var/lib/mysql",
        ]
        self.assertEqual(len(active_lines), len(expected_paths))
        observed_paths: list[str] = []
        for line in active_lines:
            match = re.fullmatch(
                r"h\s+(/\S+)\s+-\s+-\s+-\s+-\s+\+C",
                line,
            )
            self.assertIsNotNone(
                match,
                f"tmpfiles rule must be non-creating 'h <path> - - - - +C': {line!r}",
            )
            assert match is not None
            observed_paths.append(match.group(1))
        self.assertEqual(observed_paths, expected_paths)
        for excluded in ("/var/lib/containers", "/var/lib/docker", "/home"):
            self.assertFalse(
                any(path == excluded or path.startswith(f"{excluded}/") for path in observed_paths),
                f"Excluded path must not be marked NoCOW: {excluded}",
            )

    def test_postinst_syntax_and_safe_tmpfiles_invocation(self):
        postinst = PACKAGE_ROOT / "scripts/postinst.sh"
        result = subprocess.run(
            ["sh", "-n", str(postinst)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        body = postinst.read_text(encoding="utf-8")
        self.assertIn(
            "systemd-tmpfiles --create /usr/lib/tmpfiles.d/20-anduinos-btrfs-nocow.conf",
            body,
        )
        self.assertIn("command -v systemd-tmpfiles", body)
        self.assertIn("[ -d /run/systemd/system ]", body)
        self.assertIn("command -v systemctl", body)
        self.assertIn("systemctl daemon-reload", body)
        self.assertIn("systemctl try-restart systemd-journald.service", body)
        self.assertIn("/usr/lib/modules-load.d/anduinos-ntsync.conf", body)
        self.assertIn("modprobe ntsync", body)
        self.assertIn("[ -S /run/udev/control ]", body)
        self.assertIn("udevadm control --reload-rules", body)
        self.assertNotIn("mkdir", body)
        self.assertNotIn("chattr", body)

    def test_ntsync_modules_load_conf_loads_only_ntsync(self):
        conf = PACKAGE_ROOT / "assets/anduinos-ntsync.conf"
        active_lines = [
            line.strip()
            for line in conf.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(active_lines, ["ntsync"])

    def test_journald_dropin_caps_persistent_disk_usage(self):
        conf = PACKAGE_ROOT / "assets/20-anduinos-journald.conf"
        active_lines = [
            line.strip()
            for line in conf.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(active_lines, ["[Journal]", "SystemMaxUse=1000M"])

    def test_io_scheduler_udev_rules_cover_nvme_ssd_hdd_and_pass_udevadm_verify(self):
        rules_path = PACKAGE_ROOT / "assets/60-anduinos-io-scheduler.rules"
        active_lines = [
            line.strip()
            for line in rules_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(len(active_lines), 3)
        for line in active_lines:
            self.assertIn('SUBSYSTEM=="block"', line)
            self.assertIn('ENV{DEVTYPE}=="disk"', line)
            self.assertIn('TEST=="queue/scheduler"', line)
        self.assertTrue(
            any('KERNEL=="nvme[0-9]*n[0-9]*"' in l and 'ATTR{queue/scheduler}="none"' in l for l in active_lines)
        )
        self.assertTrue(
            any('ATTR{queue/rotational}=="0"' in l and 'ATTR{queue/scheduler}="mq-deadline"' in l for l in active_lines)
        )
        self.assertTrue(
            any('ATTR{queue/rotational}=="1"' in l and 'ATTR{queue/scheduler}="bfq"' in l for l in active_lines)
        )
        if shutil.which("udevadm"):
            result = subprocess.run(
                ["udevadm", "verify", str(rules_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_background_maintenance_low_priority_dropins_and_systemd_verify(self):
        generic = PACKAGE_ROOT / "assets/20-anduinos-low-priority.conf"
        generic_lines = [
            line.strip()
            for line in generic.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            generic_lines,
            ["[Service]", "CPUWeight=20", "IOWeight=20", "Nice=10"],
        )

        mandb = PACKAGE_ROOT / "assets/20-anduinos-man-db-low-priority.conf"
        mandb_lines = [
            line.strip()
            for line in mandb.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            mandb_lines,
            ["[Service]", "CPUWeight=20", "IOWeight=20"],
        )

        if shutil.which("systemd-analyze"):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                unit_dir = root / "usr/lib/systemd/system"
                unit_dir.mkdir(parents=True)
                bin_dir = root / "bin"
                bin_dir.mkdir()
                stub_exec = bin_dir / "true"
                stub_exec.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                stub_exec.chmod(0o755)
                for unit, dropin in (
                    ("apt-daily.service", generic),
                    ("apt-daily-upgrade.service", generic),
                    ("dpkg-db-backup.service", generic),
                    ("man-db.service", mandb),
                ):
                    (unit_dir / unit).write_text(
                        "[Unit]\n"
                        "Description=Test unit\n"
                        "DefaultDependencies=no\n"
                        "[Service]\n"
                        "Type=oneshot\n"
                        "ExecStart=/bin/true\n",
                        encoding="utf-8",
                    )
                    dropin_dir = unit_dir / f"{unit}.d"
                    dropin_dir.mkdir()
                    (dropin_dir / "20-anduinos-low-priority.conf").write_text(
                        dropin.read_text(encoding="utf-8"),
                        encoding="utf-8",
                    )
                result = subprocess.run(
                    [
                        "systemd-analyze",
                        "verify",
                        f"--root={root}",
                        "apt-daily.service",
                        "apt-daily-upgrade.service",
                        "dpkg-db-backup.service",
                        "man-db.service",
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
