"""Unit tests for Wi-Fi regulatory domain inspection and privileged helper."""

from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from anduinos_control_panel import wireless_region as wr  # noqa: E402


def _load_helper():
    helper_path = ROOT / "scripts/wireless-region-helper"
    loader = importlib.machinery.SourceFileLoader("wireless_region_helper", str(helper_path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class WirelessRegionModelTests(unittest.TestCase):
    def test_validate_country_code_accepts_alpha2_and_world_only(self):
        self.assertEqual(wr.validate_country_code("cn"), "CN")
        self.assertEqual(wr.validate_country_code("  US "), "US")
        self.assertEqual(wr.validate_country_code("00"), "00")
        for bad in ("", "0", "000", "USA", "C1", "CN;id", "$(id)"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                wr.validate_country_code(bad)

    def test_read_override_country_parses_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "iw-regdomain"
            self.assertIsNone(wr.read_override_country(path))

            path.write_text("# comment\nCOUNTRY=jp # Japan\r\n", encoding="utf-8")
            self.assertEqual(wr.read_override_country(path), "JP")

            path.write_text('COUNTRY="US"\n', encoding="utf-8")
            self.assertEqual(wr.read_override_country(path), "US")

            path.write_text("COUNTRY=00\n", encoding="utf-8")
            self.assertEqual(wr.read_override_country(path), "00")

            path.write_text("COUNTRY=\n", encoding="utf-8")
            self.assertIsNone(wr.read_override_country(path))

            path.write_text("COUNTRY=$(touch /tmp/nope)\n", encoding="utf-8")
            self.assertIsNone(wr.read_override_country(path))

    def test_detect_timezone_country_preserves_cross_country_symlinks_and_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            lt = Path(tmp) / "localtime"
            lt.symlink_to("/usr/share/zoneinfo/Asia/Shanghai")
            self.assertEqual(wr.detect_timezone_country(lt), ("Asia/Shanghai", "CN"))

            lt.unlink()
            lt.symlink_to("/usr/share/zoneinfo/Etc/UTC")
            self.assertEqual(wr.detect_timezone_country(lt), ("Etc/UTC", None))

            if Path("/usr/share/zoneinfo/Europe/Bratislava").exists():
                lt.unlink()
                lt.symlink_to("/usr/share/zoneinfo/Europe/Bratislava")
                self.assertEqual(
                    wr.detect_timezone_country(lt), ("Europe/Bratislava", "SK")
                )

            if Path("/usr/share/zoneinfo/Asia/Chongqing").exists():
                lt.unlink()
                lt.symlink_to("/usr/share/zoneinfo/Asia/Chongqing")
                self.assertEqual(
                    wr.detect_timezone_country(lt), ("Asia/Shanghai", "CN")
                )

    def test_parse_iw_reg_get_reads_global_section(self):
        sample = (
            "global\n"
            "country CN: DFS-FCC\n"
            "\t(2400 - 2483 @ 40), (N/A, 20), (N/A)\n\n"
            "phy#0 (self-managed)\n"
            "country US: DFS-FCC\n"
        )
        self.assertEqual(wr.parse_iw_reg_get(sample), "CN")
        self.assertEqual(wr.parse_iw_reg_get("global\ncountry 00: DFS-UNSET\n"), "00")
        self.assertIsNone(wr.parse_iw_reg_get("no global section"))

    def test_parse_self_managed_phys_extracts_firmware_managed_adapters(self):
        sample = (
            "global\n"
            "country CN: DFS-FCC\n"
            "\t(2400 - 2483 @ 40), (N/A, 20), (N/A)\n\n"
            "phy#0 (self-managed)\n"
            "country US: DFS-UNSET\n"
            "\t(2402 - 2472 @ 40), (6, 22), (N/A)\n\n"
            "phy#1\n"
            "country CN: DFS-FCC\n\n"
            "phy#2 (self-managed)\n"
            "country JP: DFS-JP\n"
        )
        self.assertEqual(
            wr.parse_self_managed_phys(sample),
            (("phy#0", "US"), ("phy#2", "JP")),
        )
        self.assertEqual(
            wr.parse_self_managed_phys("global\ncountry CN: DFS-FCC\n"),
            (),
        )
        self.assertEqual(
            wr.parse_self_managed_phys("phy#0 (self-managed)\n"),
            (("phy#0", None),),
        )

    def test_country_catalog_contains_world_and_major_countries(self):
        catalog = dict(wr.load_country_catalog())
        self.assertIn("00", catalog)
        for cc in ("CN", "US", "DE", "GB", "JP"):
            self.assertIn(cc, catalog)


class WirelessRegionHelperTests(unittest.TestCase):
    def setUp(self):
        self.helper = _load_helper()

    def test_main_requires_root(self):
        with patch.object(self.helper.os, "geteuid", return_value=1000):
            self.assertEqual(self.helper.main(["auto"]), 77)

    def test_main_rejects_unknown_action(self):
        with patch.object(self.helper.os, "geteuid", return_value=0):
            self.assertEqual(self.helper.main(["bogus"]), 64)

    def test_set_override_and_auto_write_atomically_and_refuse_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            override = Path(tmp) / "iw-regdomain"
            with patch.object(self.helper, "_apply_now") as apply_now:
                code = self.helper.set_override("jp", override_path=override)
                self.assertEqual(code, "JP")
                self.assertEqual(
                    override.read_text(encoding="utf-8"),
                    "# Managed by AnduinOS Control Panel\nCOUNTRY=JP\n",
                )
                self.assertEqual(stat.S_IMODE(override.lstat().st_mode), 0o644)
                apply_now.assert_called_once_with(explicit_country="JP")

                apply_now.reset_mock()
                self.helper.set_automatic(override_path=override)
                self.assertFalse(override.exists())
                apply_now.assert_called_once_with(explicit_country=None)

            # Symlink target must be rejected
            target = Path(tmp) / "target"
            target.write_text("keep", encoding="utf-8")
            override.symlink_to(target)
            with self.assertRaises(RuntimeError):
                self.helper.set_override("US", override_path=override)
            with self.assertRaises(RuntimeError):
                self.helper.set_automatic(override_path=override)
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
