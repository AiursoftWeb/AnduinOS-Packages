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


class SystemTweaksContractTests(unittest.TestCase):
    def test_aosproj_ships_expected_dropins_and_keeps_system_conf_untouched(self):
        tree = ET.parse(PACKAGE_ROOT / "anduinos-system-tweaks.aosproj")
        includes = {
            elem.attrib["Include"]: elem.attrib["Target"]
            for elem in tree.findall(".//IncludeFile")
        }
        self.assertEqual(
            includes.get("assets/20-anduinos-tweaks.conf"),
            "/etc/sysctl.d/20-anduinos-tweaks.conf",
        )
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
        targets = [elem.attrib["Target"] for elem in tree.findall(".//IncludeFile")]
        for target in targets:
            self.assertNotIn("20-anduinos-shutdown-timeout.conf", target)
            self.assertNotIn("/systemd/system.conf.d/", target)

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
