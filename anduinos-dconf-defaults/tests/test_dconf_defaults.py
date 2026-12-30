"""Regression tests for AnduinOS system-wide gschema defaults."""

import configparser
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
OVERRIDE_PATH = ROOT / "assets" / "99-anduinos-defaults.gschema.override"
PROJECT_PATH = ROOT / "anduinos-dconf-defaults.aosproj"
SYSTEM_SCHEMAS_DIR = Path("/usr/share/glib-2.0/schemas")
TOUCHPAD_SCHEMA_XML = SYSTEM_SCHEMAS_DIR / "org.gnome.desktop.peripherals.gschema.xml"
ENUMS_XML = SYSTEM_SCHEMAS_DIR / "org.gnome.desktop.enums.xml"


class DconfDefaultsTests(unittest.TestCase):
    def test_override_is_packaged_to_system_schemas_dir(self):
        tree = ET.parse(PROJECT_PATH)
        entry = tree.find(".//IncludeFile[@Include='assets/99-anduinos-defaults.gschema.override']")
        self.assertIsNotNone(entry)
        self.assertEqual(
            entry.get("Target"),
            "/usr/share/glib-2.0/schemas/99-anduinos-defaults.gschema.override",
        )

    def test_touchpad_defaults_enable_corner_secondary_click_and_two_finger_scroll(self):
        parser = configparser.ConfigParser(interpolation=None)
        read_files = parser.read(OVERRIDE_PATH, encoding="utf-8")
        self.assertEqual(read_files, [str(OVERRIDE_PATH)])
        self.assertIn("org.gnome.desktop.peripherals.touchpad", parser)

        touchpad = parser["org.gnome.desktop.peripherals.touchpad"]
        self.assertEqual(touchpad.get("click-method"), "'areas'")
        self.assertEqual(touchpad.get("two-finger-scrolling-enabled"), "true")

    def test_retired_brgvos_accent_extensions_are_not_enabled_and_breaks_old_theme_sync(self):
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(OVERRIDE_PATH, encoding="utf-8")
        enabled = parser["org.gnome.shell"]["enabled-extensions"]
        for retired_uuid in (
            "accent-gtk-theme@brgvos",
            "accent-icons-theme@brgvos",
            "accent-user-theme@brgvos",
        ):
            self.assertNotIn(retired_uuid, enabled)

        tree = ET.parse(PROJECT_PATH)
        breaks = tree.findtext(".//Breaks") or ""
        self.assertIn("anduinos-theme-sync (<< 2.1.1-1)", breaks)

    def test_compiled_gschema_evaluates_touchpad_click_method_to_areas(self):
        if not (
            shutil.which("glib-compile-schemas")
            and shutil.which("gsettings")
            and TOUCHPAD_SCHEMA_XML.is_file()
            and ENUMS_XML.is_file()
        ):
            self.skipTest("gsettings-desktop-schemas / glib-compile-schemas not installed in this environment")

        with tempfile.TemporaryDirectory(prefix="anduinos-gschema-test-") as tmpdir:
            tmp = Path(tmpdir)
            shutil.copy2(ENUMS_XML, tmp / ENUMS_XML.name)
            shutil.copy2(TOUCHPAD_SCHEMA_XML, tmp / TOUCHPAD_SCHEMA_XML.name)

            # Extract only the touchpad section so compiling against the isolated
            # peripherals schema validates the exact enum value strictly.
            parser = configparser.ConfigParser(interpolation=None)
            parser.read(OVERRIDE_PATH, encoding="utf-8")
            isolated = configparser.ConfigParser(interpolation=None)
            isolated["org.gnome.desktop.peripherals.touchpad"] = dict(
                parser["org.gnome.desktop.peripherals.touchpad"]
            )
            with (tmp / "99-anduinos-defaults.gschema.override").open("w", encoding="utf-8") as handle:
                isolated.write(handle, space_around_delimiters=False)

            subprocess.run(
                ["glib-compile-schemas", "--strict", str(tmp)],
                check=True,
                capture_output=True,
                text=True,
            )

            # Use a fresh memory backend so any host user's dconf DB cannot mask the schema default.
            env = dict(os.environ, GSETTINGS_SCHEMA_DIR=str(tmp), GSETTINGS_BACKEND="memory")
            click_method = subprocess.run(
                ["gsettings", "get", "org.gnome.desktop.peripherals.touchpad", "click-method"],
                check=True,
                capture_output=True,
                text=True,
                env=env,
            ).stdout.strip()
            two_finger = subprocess.run(
                ["gsettings", "get", "org.gnome.desktop.peripherals.touchpad", "two-finger-scrolling-enabled"],
                check=True,
                capture_output=True,
                text=True,
                env=env,
            ).stdout.strip()

            self.assertEqual(click_method, "'areas'")
            self.assertEqual(two_finger, "true")

    def test_custom_keybindings_names_and_system_monitor_fallback(self):
        kb_path = ROOT / "assets" / "01-custom-keybindings.conf"
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(kb_path, encoding="utf-8")

        custom2 = parser["org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom2"]
        self.assertIn("resources", custom2["command"])
        self.assertIn("gnome-system-monitor", custom2["command"])

        custom3 = parser["org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom3"]
        self.assertEqual(custom3["name"], "'Toggle Network Speed Display'")

        if shutil.which("dconf"):
            with tempfile.TemporaryDirectory(prefix="anduinos-dconf-compile-") as tmpdir:
                db_src = Path(tmpdir) / "db.d"
                db_src.mkdir()
                shutil.copy2(kb_path, db_src / kb_path.name)
                db_out = Path(tmpdir) / "anduinos"
                subprocess.run(
                    ["dconf", "compile", str(db_out), str(db_src)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertTrue(db_out.is_file())


if __name__ == "__main__":
    unittest.main()
