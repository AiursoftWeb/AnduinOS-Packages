"""End-to-end tests for anduinos-theme-sync (Fluent accent sync + Flatpak GTK3 bridge)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent
SRC_C = ROOT / "src" / "theme-sync.c"
SERVICE_PATH = ROOT / "src" / "theme-sync.service"
POSTINST_PATH = ROOT / "scripts" / "postinst.sh"
PROJECT_PATH = ROOT / "anduinos-theme-sync.aosproj"

sys.path.insert(0, str(REPO_ROOT / "anduinos-appearance" / "src"))
from anduinos_appearance.reconcile import (  # noqa: E402
    ACCENT_SUFFIXES,
    fluent_gtk_theme_for,
    fluent_icon_theme_for,
)


FULL_SCHEMA_XML = """<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <enum id="org.gnome.desktop.interface.color-scheme">
    <value nick="default" value="0"/>
    <value nick="prefer-dark" value="1"/>
    <value nick="prefer-light" value="2"/>
  </enum>
  <enum id="org.gnome.desktop.interface.accent-color">
    <value nick="blue" value="0"/>
    <value nick="teal" value="1"/>
    <value nick="green" value="2"/>
    <value nick="yellow" value="3"/>
    <value nick="orange" value="4"/>
    <value nick="red" value="5"/>
    <value nick="pink" value="6"/>
    <value nick="purple" value="7"/>
    <value nick="slate" value="8"/>
  </enum>
  <schema id="org.gnome.desktop.interface" path="/org/gnome/desktop/interface/">
    <key name="color-scheme" enum="org.gnome.desktop.interface.color-scheme">
      <default>'prefer-dark'</default>
    </key>
    <key name="accent-color" enum="org.gnome.desktop.interface.accent-color">
      <default>'blue'</default>
    </key>
    <key name="gtk-theme" type="s">
      <default>'Fluent-round-Dark'</default>
    </key>
    <key name="icon-theme" type="s">
      <default>'Fluent-dark'</default>
    </key>
  </schema>
  <schema id="org.gnome.shell.extensions.user-theme" path="/org/gnome/shell/extensions/user-theme/">
    <key name="name" type="s">
      <default>'Fluent-round-Dark'</default>
    </key>
  </schema>
</schemalist>
"""

NOBLE_SCHEMA_XML = """<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <enum id="org.gnome.desktop.interface.color-scheme">
    <value nick="default" value="0"/>
    <value nick="prefer-dark" value="1"/>
    <value nick="prefer-light" value="2"/>
  </enum>
  <schema id="org.gnome.desktop.interface" path="/org/gnome/desktop/interface/">
    <key name="color-scheme" enum="org.gnome.desktop.interface.color-scheme">
      <default>'prefer-dark'</default>
    </key>
    <key name="gtk-theme" type="s">
      <default>'Fluent-round-Dark'</default>
    </key>
    <key name="icon-theme" type="s">
      <default>'Fluent-dark'</default>
    </key>
  </schema>
</schemalist>
"""

STRING_ACCENT_SCHEMA_XML = """<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <schema id="org.gnome.desktop.interface" path="/org/gnome/desktop/interface/">
    <key name="color-scheme" type="s">
      <default>'prefer-dark'</default>
    </key>
    <key name="accent-color" type="s">
      <default>'amber'</default>
    </key>
    <key name="gtk-theme" type="s">
      <default>'Fluent-round-teal-Light'</default>
    </key>
    <key name="icon-theme" type="s">
      <default>'Fluent-teal-light'</default>
    </key>
  </schema>
</schemalist>
"""


def _pkg_config_flags(*args: str) -> list[str]:
    result = subprocess.run(
        ["pkg-config", *args, "glib-2.0", "gio-2.0"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.split()


def _compile_binary(output_path: Path, extra_cflags: list[str] | None = None) -> None:
    cmd = [
        "gcc",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        *_pkg_config_flags("--cflags"),
        *(extra_cflags or []),
        str(SRC_C),
        "-o",
        str(output_path),
        *_pkg_config_flags("--libs"),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def _compile_schemas(schema_dir: Path, xml_content: str) -> None:
    schema_dir.mkdir(parents=True, exist_ok=True)
    (schema_dir / "test.gschema.xml").write_text(xml_content, encoding="utf-8")
    subprocess.run(
        ["glib-compile-schemas", "--strict", str(schema_dir)],
        check=True,
        capture_output=True,
        text=True,
    )


def _gsettings_get(env: dict[str, str], schema: str, key: str) -> str:
    value = subprocess.run(
        ["gsettings", "get", schema, key],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()
    if len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        return value[1:-1]
    return value


def _gsettings_set(env: dict[str, str], schema: str, key: str, value: str) -> None:
    subprocess.run(
        ["gsettings", "set", schema, key, value],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _wait_for_values(
    env: dict[str, str],
    expected: dict[tuple[str, str], str],
    timeout: float = 5.0,
) -> dict[tuple[str, str], str]:
    deadline = time.monotonic() + timeout
    last: dict[tuple[str, str], str] = {}
    while True:
        last = {
            (schema, key): _gsettings_get(env, schema, key)
            for schema, key in expected
        }
        if last == expected:
            return last
        if time.monotonic() >= deadline:
            return last
        time.sleep(0.03)


class ThemeSyncContractTests(unittest.TestCase):
    def test_packaging_uses_zero_conflict_transitional_packages_and_drops_boot_sleep(self):
        tree = ET.parse(PROJECT_PATH)
        # Keep anduinos-theme-sync free of Conflicts against the retired brgvos
        # packages so plain `apt upgrade` and `unattended-upgrades` never keep
        # theme-sync or dconf-defaults held back on existing installations.
        self.assertEqual((tree.findtext(".//Conflicts") or "").strip(), "")

        meta_tree = ET.parse(REPO_ROOT / "anduinos-gnome-extensions" / "anduinos-gnome-extensions.aosproj")
        meta_recs = {el.get("Include", "") for el in meta_tree.findall(".//Recommend")}

        for pkg in (
            "gnome-shell-extension-accent-gtk-theme",
            "gnome-shell-extension-accent-icons-theme",
            "gnome-shell-extension-accent-user-theme",
        ):
            self.assertNotIn(pkg, meta_recs)
            pkg_dir = REPO_ROOT / pkg
            pkg_tree = ET.parse(pkg_dir / f"{pkg}.aosproj")
            self.assertEqual((pkg_tree.findtext(".//Section") or "").strip(), "oldlibs")
            deps = [el.get("Include", "") for el in pkg_tree.findall(".//Dependency")]
            self.assertIn("anduinos-theme-sync (>= 2.1.1-1)", deps)
            self.assertEqual(pkg_tree.findall(".//IncludeFolder"), [])
            self.assertEqual(pkg_tree.findall(".//IncludeFile"), [])
            self.assertEqual(pkg_tree.findall(".//PrebuildCommand"), [])

        service = SERVICE_PATH.read_text(encoding="utf-8")
        self.assertNotIn("sleep", service)
        self.assertIn("ConditionUser=!@system", service)
        self.assertIn("ConditionGroup=!gdm", service)
        self.assertIn("ExecStart=/usr/bin/anduinos-theme-sync", service)

        deskmon_service = (REPO_ROOT / "anduinos-deskmon" / "src" / "deskmon.service").read_text(encoding="utf-8")
        self.assertIn("ConditionUser=!@system", deskmon_service)
        self.assertIn("ConditionGroup=!gdm", deskmon_service)

        subprocess.run(["sh", "-n", str(POSTINST_PATH)], check=True)


class ThemeSyncRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        required = ("gcc", "pkg-config", "glib-compile-schemas", "gsettings", "dbus-run-session")
        missing = [tool for tool in required if not shutil.which(tool)]
        if missing:
            raise unittest.SkipTest(f"Missing required build/test tools: {', '.join(missing)}")

        cls._tmpdir = tempfile.TemporaryDirectory(prefix="anduinos-theme-sync-test-")
        cls.tmp = Path(cls._tmpdir.name)
        cls.prod_bin = cls.tmp / "anduinos-theme-sync"
        _compile_binary(cls.prod_bin)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def _run_in_dbus(self, script: str, extra_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, **extra_env)
        env.pop("DBUS_SESSION_BUS_ADDRESS", None)
        env.pop("GSETTINGS_BACKEND", None)
        return subprocess.run(
            ["dbus-run-session", "--", sys.executable, "-c", script],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )

    def test_live_daemon_syncs_all_18_accent_and_scheme_combinations_and_preserves_custom_themes(self):
        with tempfile.TemporaryDirectory(prefix="theme-sync-live-") as work:
            work_path = Path(work)
            schema_dir = work_path / "schemas"
            _compile_schemas(schema_dir, FULL_SCHEMA_XML)

            driver = f"""
import os, signal, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, {str(ROOT / 'tests')!r})
sys.path.insert(0, {str(REPO_ROOT / 'anduinos-appearance' / 'src')!r})
from test_theme_sync import _gsettings_get, _gsettings_set, _wait_for_values
from anduinos_appearance.reconcile import ACCENT_SUFFIXES, fluent_gtk_theme_for, fluent_icon_theme_for

env = dict(os.environ)
log_path = Path({str(work_path / 'daemon.log')!r})
log_file = log_path.open("w", encoding="utf-8")
proc = subprocess.Popen([{str(self.prod_bin)!r}], env=env, stdout=log_file, stderr=subprocess.STDOUT, text=True)
try:
    # 1. All 9 accents x 2 color schemes (prefer-dark / prefer-light) match reconcile.py exactly.
    for scheme, dark in (("prefer-light", False), ("prefer-dark", True)):
        _gsettings_set(env, "org.gnome.desktop.interface", "color-scheme", scheme)
        for accent in ACCENT_SUFFIXES:
            _gsettings_set(env, "org.gnome.desktop.interface", "accent-color", accent)
            expected_gtk = fluent_gtk_theme_for(accent, dark)
            expected_icon = fluent_icon_theme_for(accent, dark)
            expected = {{
                ("org.gnome.desktop.interface", "gtk-theme"): expected_gtk,
                ("org.gnome.desktop.interface", "icon-theme"): expected_icon,
                ("org.gnome.shell.extensions.user-theme", "name"): expected_gtk,
            }}
            actual = _wait_for_values(env, expected)
            assert actual == expected, f"Mismatch for ({{scheme}}, {{accent}}): {{actual}} != {{expected}}"

    # 2. 'default' color-scheme maps to Light (matching GNOME Settings and brgvos).
    _gsettings_set(env, "org.gnome.desktop.interface", "accent-color", "teal")
    _gsettings_set(env, "org.gnome.desktop.interface", "color-scheme", "default")
    expected = {{
        ("org.gnome.desktop.interface", "gtk-theme"): "Fluent-round-teal-Light",
        ("org.gnome.desktop.interface", "icon-theme"): "Fluent-teal-light",
        ("org.gnome.shell.extensions.user-theme", "name"): "Fluent-round-teal-Light",
    }}
    actual = _wait_for_values(env, expected)
    assert actual == expected, f"Mismatch for default scheme: {{actual}}"

    # 3. Switching icon-theme to Adwaita is preserved across accent/scheme changes,
    #    and switching back to 'Fluent-dark' immediately re-aligns to current accent & polarity!
    _gsettings_set(env, "org.gnome.desktop.interface", "icon-theme", "Adwaita")
    _gsettings_set(env, "org.gnome.desktop.interface", "accent-color", "purple")
    _gsettings_set(env, "org.gnome.desktop.interface", "color-scheme", "prefer-light")
    expected_after_custom_icon = {{
        ("org.gnome.desktop.interface", "gtk-theme"): "Fluent-round-purple-Light",
        ("org.gnome.desktop.interface", "icon-theme"): "Adwaita",
        ("org.gnome.shell.extensions.user-theme", "name"): "Fluent-round-purple-Light",
    }}
    actual = _wait_for_values(env, expected_after_custom_icon)
    assert actual == expected_after_custom_icon, f"Custom icon overwritten: {{actual}}"

    _gsettings_set(env, "org.gnome.desktop.interface", "icon-theme", "Fluent-dark")
    actual = _wait_for_values(env, {{("org.gnome.desktop.interface", "icon-theme"): "Fluent-purple-light"}})
    assert actual == {{("org.gnome.desktop.interface", "icon-theme"): "Fluent-purple-light"}}, actual

    # 4. Non-Fluent custom GTK theme, Papirus icons, and empty user-theme are NEVER overwritten.
    _gsettings_set(env, "org.gnome.desktop.interface", "gtk-theme", "Adwaita")
    _gsettings_set(env, "org.gnome.desktop.interface", "icon-theme", "Papirus-Dark")
    _gsettings_set(env, "org.gnome.shell.extensions.user-theme", "name", "")
    _gsettings_set(env, "org.gnome.desktop.interface", "accent-color", "red")
    _gsettings_set(env, "org.gnome.desktop.interface", "color-scheme", "prefer-dark")
    time.sleep(0.25)
    assert _gsettings_get(env, "org.gnome.desktop.interface", "gtk-theme") == "Adwaita"
    assert _gsettings_get(env, "org.gnome.desktop.interface", "icon-theme") == "Papirus-Dark"
    assert _gsettings_get(env, "org.gnome.shell.extensions.user-theme", "name") == ""
finally:
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=5)
    log_file.close()
    daemon_log = log_path.read_text(encoding="utf-8")
    assert proc.returncode == 0, f"Unexpected exit {{proc.returncode}}: {{daemon_log}}"
"""
            res = self._run_in_dbus(
                driver,
                {
                    "HOME": str(work_path / "home"),
                    "XDG_CONFIG_HOME": str(work_path / "config"),
                    "XDG_DATA_HOME": str(work_path / "data"),
                    "GSETTINGS_SCHEMA_DIR": str(schema_dir),
                },
            )
            self.assertEqual(res.returncode, 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}")

    def test_noble_schema_without_accent_color_or_user_theme_still_syncs_light_and_dark(self):
        with tempfile.TemporaryDirectory(prefix="theme-sync-noble-") as work:
            work_path = Path(work)
            schema_dir = work_path / "schemas"
            _compile_schemas(schema_dir, NOBLE_SCHEMA_XML)

            driver = f"""
import os, subprocess, sys
sys.path.insert(0, {str(ROOT / 'tests')!r})
from test_theme_sync import _gsettings_get, _gsettings_set

env = dict(os.environ)
_gsettings_set(env, "org.gnome.desktop.interface", "color-scheme", "prefer-light")
res = subprocess.run([{str(self.prod_bin)!r}, "--once"], env=env, capture_output=True, text=True)
assert res.returncode == 0, res.stderr
assert _gsettings_get(env, "org.gnome.desktop.interface", "gtk-theme") == "Fluent-round-Light"
assert _gsettings_get(env, "org.gnome.desktop.interface", "icon-theme") == "Fluent-light"
"""
            res = self._run_in_dbus(
                driver,
                {
                    "HOME": str(work_path / "home"),
                    "XDG_CONFIG_HOME": str(work_path / "config"),
                    "XDG_DATA_HOME": str(work_path / "data"),
                    "GSETTINGS_SCHEMA_DIR": str(schema_dir),
                },
            )
            self.assertEqual(res.returncode, 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}")

    def test_unknown_accent_falls_back_cleanly_to_blue(self):
        with tempfile.TemporaryDirectory(prefix="theme-sync-unknown-") as work:
            work_path = Path(work)
            schema_dir = work_path / "schemas"
            _compile_schemas(schema_dir, STRING_ACCENT_SCHEMA_XML)

            driver = f"""
import os, subprocess, sys
sys.path.insert(0, {str(ROOT / 'tests')!r})
from test_theme_sync import _gsettings_get

env = dict(os.environ)
res = subprocess.run([{str(self.prod_bin)!r}, "--once"], env=env, capture_output=True, text=True)
assert res.returncode == 0, res.stderr
assert _gsettings_get(env, "org.gnome.desktop.interface", "gtk-theme") == "Fluent-round-Dark"
assert _gsettings_get(env, "org.gnome.desktop.interface", "icon-theme") == "Fluent-dark"
"""
            res = self._run_in_dbus(
                driver,
                {
                    "HOME": str(work_path / "home"),
                    "XDG_CONFIG_HOME": str(work_path / "config"),
                    "XDG_DATA_HOME": str(work_path / "data"),
                    "GSETTINGS_SCHEMA_DIR": str(schema_dir),
                },
            )
            self.assertEqual(res.returncode, 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}")

    def test_accent_change_propagates_to_flatpak_gtk3_theme_extension(self):
        with tempfile.TemporaryDirectory(prefix="theme-sync-flatpak-") as work:
            work_path = Path(work)
            schema_dir = work_path / "schemas"
            _compile_schemas(schema_dir, FULL_SCHEMA_XML)

            fake_flatpak = work_path / "fake-flatpak"
            fake_flatpak.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"--default-arch\" ]; then echo x86_64; exit 0; fi\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_flatpak.chmod(0o755)

            test_bin = work_path / "anduinos-theme-sync-flatpak-test"
            _compile_binary(test_bin, [f'-DFLATPAK_BIN="{fake_flatpak}"'])

            data_home = work_path / "data"
            theme_src = data_home / "themes" / "Fluent-round-purple-Dark" / "gtk-3.0"
            theme_src.mkdir(parents=True)
            (theme_src / "gtk.css").write_text("/* purple dark */\n", encoding="utf-8")

            driver = f"""
import os, signal, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, {str(ROOT / 'tests')!r})
from test_theme_sync import _gsettings_set, _wait_for_values

env = dict(os.environ)
log_path = Path({str(work_path / 'flatpak-daemon.log')!r})
log_file = log_path.open("w", encoding="utf-8")
proc = subprocess.Popen([{str(test_bin)!r}], env=env, stdout=log_file, stderr=subprocess.STDOUT, text=True)
try:
    _gsettings_set(env, "org.gnome.desktop.interface", "accent-color", "purple")
    expected = {{
        ("org.gnome.desktop.interface", "gtk-theme"): "Fluent-round-purple-Dark",
        ("org.gnome.desktop.interface", "icon-theme"): "Fluent-purple-dark",
        ("org.gnome.shell.extensions.user-theme", "name"): "Fluent-round-purple-Dark",
    }}
    actual = _wait_for_values(env, expected)
    assert actual == expected, actual

    target_css = Path(env["XDG_DATA_HOME"]) / "flatpak" / "extension" / "org.gtk.Gtk3theme.Fluent-round-purple-Dark" / "x86_64" / "3.22" / "gtk.css"
    marker = target_css.parent / ".anduinos-theme-sync"
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not (target_css.is_file() and marker.is_file()):
        time.sleep(0.03)
    assert target_css.is_file(), f"Flatpak GTK3 theme not published: {{target_css}}"
    assert marker.is_file(), f"Marker missing: {{marker}}"
    assert "/* purple dark */" in target_css.read_text(encoding="utf-8")
    assert "Theme=Fluent-round-purple-Dark" in marker.read_text(encoding="utf-8")
finally:
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=5)
    log_file.close()
    daemon_log = log_path.read_text(encoding="utf-8")
    assert proc.returncode == 0, f"Unexpected exit {{proc.returncode}}: {{daemon_log}}"
"""
            res = self._run_in_dbus(
                driver,
                {
                    "HOME": str(work_path / "home"),
                    "XDG_CONFIG_HOME": str(work_path / "config"),
                    "XDG_DATA_HOME": str(data_home),
                    "GSETTINGS_SCHEMA_DIR": str(schema_dir),
                },
            )
            self.assertEqual(res.returncode, 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
