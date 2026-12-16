#!/usr/bin/env python3
"""Contract tests for anduinos-system-tweaks packaging and policy assets."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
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
        includes = {
            elem.attrib["Include"]: elem.attrib["Target"]
            for elem in tree.findall(".//IncludeFile")
        }
        self.assertEqual(
            includes.get("assets/60-anduinos-tweaks.conf"),
            "/etc/sysctl.d/60-anduinos-tweaks.conf",
        )
        self.assertNotIn("assets/20-anduinos-tweaks.conf", includes)
        self.assertEqual(
            includes.get("assets/20-anduinos-shutdown-timeout.conf"),
            "/usr/lib/systemd/user.conf.d/20-anduinos-shutdown-timeout.conf",
        )
        self.assertEqual(
            includes.get("assets/20-anduinos-spice-vdagent-shutdown-timeout.conf"),
            "/usr/lib/systemd/system/spice-vdagentd.service.d/20-anduinos-shutdown-timeout.conf",
        )
        self.assertEqual(
            includes.get("assets/20-anduinos-btrfs-nocow.conf"),
            "/usr/lib/tmpfiles.d/20-anduinos-btrfs-nocow.conf",
        )
        self.assertEqual(
            tree.findtext(".//Breaks"),
            "anduinos-swap-config (<< 2.0.2-2)",
        )
        for target in includes.values():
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
        self.assertNotIn("mkdir", body)
        self.assertNotIn("chattr", body)


if __name__ == "__main__":
    unittest.main()
