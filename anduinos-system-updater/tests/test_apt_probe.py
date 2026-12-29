"""Unit tests for APT update probing and schema-v1 serialization."""

from __future__ import annotations

import json
import sys
import unittest

from anduinos_system_updater import SCHEMA_VERSION
from anduinos_system_updater.apt_probe import (
    _version_origin_info,
    collect_system_update_status,
    probe_upgradable_packages,
)
from anduinos_system_updater.models import (
    EnvironmentStatus,
    SystemUpdateStatus,
    UpgradablePackage,
    format_bytes,
)


class _FakePkgFile:
    def __init__(self, archive: str = "", site: str = "", label: str = "", origin: str = "") -> None:
        self.archive = archive
        self.site = site
        self.label = label
        self.origin = origin


class _FakeVersion:
    def __init__(self, file_list: list[tuple[_FakePkgFile, int]]) -> None:
        self.file_list = file_list


class AptProbeTests(unittest.TestCase):
    def test_origin_security_classification(self) -> None:
        ver_sec = _FakeVersion([(_FakePkgFile(archive="resolute-security", site="mirror.aiursoft.com", label="Ubuntu"), 0)])
        self.assertEqual(_version_origin_info(ver_sec), (True, "Ubuntu"))

        ver_sec_host = _FakeVersion([(_FakePkgFile(archive="stable", site="security.ubuntu.com", origin="Ubuntu"), 0)])
        self.assertEqual(_version_origin_info(ver_sec_host), (True, "Ubuntu"))

        ver_normal = _FakeVersion([(_FakePkgFile(archive="resolute-updates", site="mirror.aiursoft.com", label="Ubuntu"), 0)])
        self.assertEqual(_version_origin_info(ver_normal), (False, "Ubuntu"))

    def test_schema_v1_dict_and_fingerprint_stability(self) -> None:
        pkgs = (
            UpgradablePackage(
                name="openssl",
                current_version="3.0.13-1",
                candidate_version="3.0.13-2",
                download_bytes=1_500_000,
                is_security=True,
                summary="Secure Sockets Layer toolkit",
                origin="Ubuntu",
                section="utils",
            ),
            UpgradablePackage(
                name="curl",
                current_version="8.5.0-1",
                candidate_version="8.5.0-2",
                download_bytes=250_000,
                is_security=False,
                summary="command line tool for transferring data",
                origin="Ubuntu",
                section="web",
            ),
        )
        env = EnvironmentStatus(
            on_metered_network=False,
            low_battery=False,
            battery_percent=None,
            apt_busy=False,
            reboot_required=True,
            reboot_packages=("linux-image-generic",),
            btrfs_snapshots_active=True,
            unattended_enabled=True,
            last_refresh_timestamp=1_760_000_000,
        )
        status = collect_system_update_status(
            env_status=env,
            probe_fn=lambda: (pkgs, ("held-pkg",)),
        )
        payload = status.to_dict()
        # JSON round-trip cleanly
        raw = json.dumps(payload, ensure_ascii=False)
        parsed = json.loads(raw)

        self.assertEqual(parsed["schema_version"], SCHEMA_VERSION)
        self.assertEqual(parsed["update_count"], 2)
        self.assertEqual(parsed["security_count"], 1)
        self.assertEqual(parsed["total_download_bytes"], 1_750_000)
        self.assertEqual(len(parsed["upgradable"]), 2)
        self.assertEqual(parsed["kept_back"], ["held-pkg"])
        self.assertTrue(parsed["reboot_required"])
        self.assertEqual(parsed["reboot_packages"], ["linux-image-generic"])
        self.assertTrue(parsed["btrfs_snapshots_active"])
        self.assertTrue(parsed["unattended_enabled"])
        self.assertFalse(parsed["apt_busy"])
        self.assertEqual(parsed["last_refresh_timestamp"], 1_760_000_000)
        self.assertFalse(parsed["on_metered_network"])
        self.assertFalse(parsed["low_battery"])
        self.assertIsNone(parsed["battery_percent"])

        # Order-independent fingerprint
        reordered = SystemUpdateStatus(
            upgradable=(pkgs[1], pkgs[0]),
            kept_back=("held-pkg",),
            environment=env,
            checked_at=status.checked_at + 100,
        )
        self.assertEqual(status.fingerprint(), reordered.fingerprint())

        # Reboot flag changes fingerprint
        no_reboot = SystemUpdateStatus(
            upgradable=pkgs,
            environment=EnvironmentStatus(reboot_required=False),
            checked_at=status.checked_at,
        )
        self.assertNotEqual(status.fingerprint(), no_reboot.fingerprint())

    def test_format_bytes(self) -> None:
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(-10), "0 B")
        self.assertEqual(format_bytes(512), "512 B")
        self.assertEqual(format_bytes(45_200), "45 KB")
        self.assertEqual(format_bytes(12_400_000), "12.4 MB")
        self.assertEqual(format_bytes(2_350_000_000), "2.35 GB")

    def test_live_readonly_apt_probe_runs_headless_without_gtk(self) -> None:
        upgradable, kept_back = probe_upgradable_packages()
        self.assertIsInstance(upgradable, tuple)
        self.assertIsInstance(kept_back, tuple)
        # Verify security-first sort invariant
        seen_non_sec = False
        for item in upgradable:
            self.assertIsInstance(item, UpgradablePackage)
            self.assertTrue(item.name)
            self.assertNotEqual(item.current_version, item.candidate_version)
            if not item.is_security:
                seen_non_sec = True
            else:
                self.assertFalse(seen_non_sec, "Security updates must sort ahead of normal updates")
        # Zero GTK/Adw imports anywhere in the headless probe path
        self.assertNotIn("gi.repository.Gtk", sys.modules)
        self.assertNotIn("gi.repository.Adw", sys.modules)


if __name__ == "__main__":
    unittest.main()
