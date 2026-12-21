import gettext
import json
import os
from pathlib import Path
import stat
import tempfile
import subprocess
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
UUID = "ding@rastersoft.com"


class DingGtk4PackageTests(unittest.TestCase):
    def test_suites_downloaded_with_expected_versions_and_permissions(self):
        project = ET.parse(ROOT / "gnome-shell-extension-desktop-icons-ng-anduinos.aosproj")
        suites = project.findtext(".//TargetSuites").split()
        expected = {"noble": 85, "resolute": 105, "stonking": 105}
        for suite_name in suites:
            suite = suite_name.removesuffix("-addon")
            ext_dir = ROOT / "deploy" / suite / UUID
            self.assertTrue(ext_dir.is_dir(), f"{suite}: missing {ext_dir}")
            meta = json.loads((ext_dir / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["uuid"], UUID)
            self.assertEqual(meta["version"], expected[suite])
            self.assertTrue((ext_dir / "schemas/gschemas.compiled").is_file())
            ding_mode = stat.S_IMODE((ext_dir / "app/ding.js").stat().st_mode)
            self.assertEqual(ding_mode, 0o755)
            meta_mode = stat.S_IMODE((ext_dir / "metadata.json").stat().st_mode)
            self.assertEqual(meta_mode, 0o644)

    def test_gtk4_javascript_module_syntax(self):
        for suite in ("resolute", "stonking"):
            ext_dir = ROOT / "deploy" / suite / UUID
            js_files = sorted(ext_dir.rglob("*.js"))
            self.assertTrue(js_files)
            for js_file in js_files:
                with self.subTest(suite=suite, file=str(js_file.relative_to(ext_dir))):
                    res = subprocess.run(
                        ["node", "--input-type=module", "--check"],
                        input=js_file.read_text(encoding="utf-8"),
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)

    def test_gtk4_root_cause_invariants(self):
        for suite in ("resolute", "stonking"):
            ext_dir = ROOT / "deploy" / suite / UUID
            ext_js = (ext_dir / "extension.js").read_text(encoding="utf-8")
            dbus_js = (ext_dir / "app/dbusUtils.js").read_text(encoding="utf-8")
            dm_js = (ext_dir / "app/desktopManager.js").read_text(encoding="utf-8")
            dg_js = (ext_dir / "app/desktopGrid.js").read_text(encoding="utf-8")
            menu_js = (ext_dir / "app/desktopMenu.js").read_text(encoding="utf-8")
            em_js = (ext_dir / "emulateX11WindowType.js").read_text(encoding="utf-8")

            self.assertNotIn("force_exit()", ext_js)
            self.assertIn("is_stage_views_scaled", ext_js)
            self.assertNotIn("getIntrospectionData(\n        'org.gnome.Nautilus'", dbus_js)
            self.assertIn("DO_NOT_AUTO_START_AT_CONSTRUCTION", dbus_js)
            self.assertNotIn("discreteGpuAvailable = SwitcherooControl.isAvailable;", dbus_js)
            self.assertIn("hasDiscreteGpuData(SwitcherooControl.proxyNoCheck)", dbus_js)
            self.assertIn("SwitcherooControl.connectToProxy('g-properties-changed'", dbus_js)
            self.assertNotIn("['nautilus', '--version']", dm_js)
            self.assertIn("find_program_in_path('nautilus')", dm_js)
            self.assertIn("resizeWindow(", dm_js)
            self.assertIn("resizeWindow(desktopDescription)", dg_js)
            self.assertIn("_launchSettingsPanel('background', 'gnome-background-panel.desktop')", menu_js)
            self.assertIn("_launchSettingsPanel('display', 'gnome-display-panel.desktop')", menu_js)
            self.assertIn("org.gnome.Settings.desktop", menu_js)
            self.assertIn("launch-panel", menu_js)
            self.assertIn("Clutter.Clone", em_js)
            self.assertIn("_updateTargetCoordinates", em_js)

    def test_gtk4_window_manager_behavioral_harness(self):
        for suite in ("resolute", "stonking"):
            ext_dir = ROOT / "deploy" / suite / UUID
            with self.subTest(suite=suite), tempfile.TemporaryDirectory() as tmp_dir:
                res = subprocess.run(
                    ["gjs", "-m", str(ROOT / "tests/ding-gtk4-behavior.js"), str(ext_dir), tmp_dir],
                    env={**os.environ, "GSETTINGS_BACKEND": "memory"},
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn("6 GTK4 DING behavioral cases passed", res.stdout)


    def test_switcheroo_dual_gpu_behavioral_harness(self):
        for suite in ("resolute", "stonking"):
            ext_dir = ROOT / "deploy" / suite / UUID
            with self.subTest(suite=suite), tempfile.TemporaryDirectory() as tmp_dir:
                res = subprocess.run(
                    ["gjs", "-m", str(ROOT / "tests/ding-switcheroo-behavior.js"), str(ext_dir), tmp_dir],
                    env={**os.environ, "GSETTINGS_BACKEND": "memory"},
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn("6 GTK4 DING switcheroo-control behavioral cases passed", res.stdout)

        noble_dir = ROOT / "deploy" / "noble" / UUID
        res = subprocess.run(
            ["gjs", str(ROOT / "tests/ding-v85-switcheroo-behavior.js"), str(noble_dir)],
            env={**os.environ, "GSETTINGS_BACKEND": "memory"},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("6 v85 DING switcheroo-control behavioral cases passed", res.stdout)

    def test_stonking_only_appearance_settings_menu_and_translations(self):
        stonking_dir = ROOT / "deploy" / "stonking" / UUID
        resolute_dir = ROOT / "deploy" / "resolute" / UUID

        stonking_menu = (stonking_dir / "app/desktopMenu.js").read_text(encoding="utf-8")
        resolute_menu = (resolute_dir / "app/desktopMenu.js").read_text(encoding="utf-8")
        self.assertIn("'appearance-settings'", stonking_menu)
        self.assertIn("anduinos-appearance.desktop", stonking_menu)
        self.assertIn("_('Appearance Settings')", stonking_menu)
        self.assertNotIn("'appearance-settings'", resolute_menu)
        self.assertNotIn("anduinos-appearance.desktop", resolute_menu)

        # Verify all 28 official non-source languages have Appearance Settings
        # compiled into Stonking's ding.mo without colliding with Display Settings,
        # while Resolute's ding.mo stays untouched.
        policy = json.loads(
            (ROOT.parent / "anduinos-installer-beta/data/languages.json").read_text(encoding="utf-8")
        )
        official_codes = [
            lang["code"]
            for lang in policy["languages"]
            if lang["code"] != policy["default_language"]
        ]
        self.assertEqual(len(official_codes), 28)

        for code in official_codes:
            mo_file = stonking_dir / "locale" / code / "LC_MESSAGES" / "ding.mo"
            with self.subTest(locale=code):
                self.assertTrue(mo_file.is_file(), f"missing Stonking ding.mo for {code}")
                self.assertEqual(stat.S_IMODE(mo_file.stat().st_mode), 0o644)
                decompiled = subprocess.run(
                    ["msgunfmt", "--no-wrap", str(mo_file)],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=30,
                ).stdout
                entries = {}
                current_msgid = None
                for line in decompiled.splitlines():
                    if line.startswith('msgid "') and line.endswith('"'):
                        current_msgid = line[7:-1]
                    elif line.startswith('msgstr "') and line.endswith('"') and current_msgid is not None:
                        entries[current_msgid] = line[8:-1]
                        current_msgid = None
                translated = entries.get("Appearance Settings", "")
                self.assertTrue(translated, f"empty Appearance Settings translation for {code}")
                if entries.get("Display Settings"):
                    self.assertNotEqual(
                        translated,
                        entries["Display Settings"],
                        f"{code}: Appearance Settings collides with Display Settings",
                    )

        resolute_zh = subprocess.run(
            ["msgunfmt", "--no-wrap", str(resolute_dir / "locale/zh_CN/LC_MESSAGES/ding.mo")],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout
        self.assertNotIn('msgid "Appearance Settings"', resolute_zh)

        # Verify compiled binary .mo catalogs via stdlib gettext (works cleanly
        # in minimal containers regardless of installed glibc locales),
        # including existing strings in zh_CN and zh_HK -> zh_TW fallback.
        locale_root = str(stonking_dir / "locale")
        zh_cn_tr = gettext.translation("ding", localedir=locale_root, languages=["zh_CN"])
        self.assertEqual(zh_cn_tr.gettext("Appearance Settings"), "外观设置")
        self.assertEqual(zh_cn_tr.gettext("Display Settings"), "显示设置")

        zh_hk_tr = gettext.translation("ding", localedir=locale_root, languages=["zh_HK", "zh_TW"])
        self.assertEqual(zh_hk_tr.gettext("Appearance Settings"), "外觀設定")
        self.assertEqual(zh_hk_tr.gettext("Display Settings"), "顯示設定")

        for code in official_codes:
            with self.subTest(runtime_mo=code):
                tr = gettext.translation("ding", localedir=locale_root, languages=[code])
                self.assertTrue(tr.gettext("Appearance Settings"))
                if code != "en_GB":
                    self.assertNotEqual(tr.gettext("Appearance Settings"), "Appearance Settings")

        # Behavioral GJS test for desktopMenu.js + real NoDisplay=true .desktop lookup.
        # GLib's GDesktopAppInfo.new() validates that Exec= exists in PATH, so
        # provide a stub executable in a temporary bin/ alongside XDG_DATA_DIRS.
        with tempfile.TemporaryDirectory() as tmp_dir:
            apps_dir = Path(tmp_dir) / "xdg/applications"
            apps_dir.mkdir(parents=True)
            bin_dir = Path(tmp_dir) / "bin"
            bin_dir.mkdir(parents=True)
            stub_bin = bin_dir / "anduinos-appearance"
            stub_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub_bin.chmod(0o755)
            real_desktop = (ROOT.parent / "anduinos-appearance/data/anduinos-appearance.desktop").read_text(
                encoding="utf-8"
            )
            (apps_dir / "anduinos-appearance.desktop").write_text(real_desktop, encoding="utf-8")
            res = subprocess.run(
                ["gjs", "-m", str(ROOT / "tests/ding-desktop-menu-behavior.js"), str(stonking_dir), tmp_dir],
                env={
                    **os.environ,
                    "GSETTINGS_BACKEND": "memory",
                    "XDG_DATA_DIRS": str(Path(tmp_dir) / "xdg"),
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                },
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("8 GTK4 DING desktop menu behavioral cases passed", res.stdout)


if __name__ == "__main__":
    unittest.main()
