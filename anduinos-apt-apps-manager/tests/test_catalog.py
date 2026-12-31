"""Unit tests for `anduinos-apt-apps-manager` catalog scanning, AppStream enrichment, removal guard, and CLI."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

import apt

from anduinos_apt_apps_manager.catalog import (
    format_bytes,
    format_maintainer_name,
    inspect_system_app,
    scan_system_apps,
    simulate_removal,
)
from anduinos_apt_apps_manager.privileged import PROTECTED_CORE_PACKAGES


class CatalogAndGuardUnitTests(unittest.TestCase):
    def _find_installed_leaf_package(self) -> str:
        """Return an installed non-essential leaf package safe to simulate removing on this host."""
        cache = apt.Cache()
        try:
            preferred = ("jq", "zip", "unzip", "bc", "nano", "tree", "less", "file", "htop")
            for name in preferred:
                if name in cache and cache[name].installed is not None:
                    impact = simulate_removal(name, cache=cache)
                    if not impact.is_protected and not impact.error_message:
                        return name
            for pkg in cache:
                if pkg.installed is None or pkg.essential or pkg.name in PROTECTED_CORE_PACKAGES:
                    continue
                impact = simulate_removal(pkg.name, cache=cache)
                if not impact.is_protected and not impact.error_message:
                    return pkg.name
        finally:
            cache.close()
        raise RuntimeError("No removable installed leaf package found in apt.Cache()")

    def test_formatters(self) -> None:
        self.assertEqual(format_bytes(512), "512 B")
        self.assertEqual(format_bytes(2048), "2.0 KB")
        self.assertEqual(format_bytes(180 * 1024), "180 KB")
        self.assertEqual(format_bytes(42 * 1024 * 1024), "42.0 MB")
        self.assertEqual(format_bytes(2 * 1024 * 1024 * 1024), "2.00 GB")

        self.assertEqual(format_maintainer_name("AnduinOS Team <anduin@aiursoft.com>"), "AnduinOS Team")
        self.assertEqual(format_maintainer_name('"Ubuntu Developers" <dev@ubuntu.com>'), "Ubuntu Developers")
        self.assertEqual(format_maintainer_name("Plain Maintainer"), "Plain Maintainer")

    def test_simulate_removal_protects_core_essential_and_transitive_deps_and_allows_leaf(self) -> None:
        leaf = self._find_installed_leaf_package()
        cache = apt.Cache()
        try:
            # 1. Leaf package is allowed (not protected)
            imp_leaf = simulate_removal(leaf, cache=cache)
            self.assertFalse(imp_leaf.is_protected)
            self.assertEqual(imp_leaf.protection_reason, "")
            self.assertGreater(imp_leaf.freed_bytes, 0)

            # 2. Direct core packages are ALWAYS protected (even if not installed on build container)
            for core in (
                "bash",
                "dpkg",
                "apt",
                "anduinos-driver-center",
                "anduinos-desktop-core",
                "anduinos-apt-apps-manager",
                "nautilus",
            ):
                imp = simulate_removal(core, cache=cache)
                self.assertTrue(imp.is_protected, f"Core package {core!r} MUST be protected")
                self.assertTrue(imp.protection_reason)

            # Optional AnduinOS apps must remain removable when not pulled by a protected dependency
            for opt in ("anduinos-control-panel", "anduinos-oobe", "anduinos-rescue-center"):
                self.assertNotIn(opt, PROTECTED_CORE_PACKAGES)

            # 3. Non-essential transitive hard dependency of `bash`/`dpkg`/`apt` MUST be protected!
            trans_dep = ""
            for core in ("bash", "dpkg", "apt"):
                if core not in cache or cache[core].installed is None:
                    continue
                for grp in cache[core].installed.dependencies:
                    if len(grp) != 1:
                        continue
                    cand = grp[0].name
                    if (
                        cand in cache
                        and cache[cand].installed is not None
                        and not cache[cand].essential
                        and not getattr(cache[cand], "is_important", False)
                        and cand not in PROTECTED_CORE_PACKAGES
                    ):
                        trans_dep = cand
                        break
                if trans_dep:
                    break
            self.assertTrue(trans_dep, "Expected at least one transitive dependency of bash/dpkg/apt")
            imp_trans = simulate_removal(trans_dep, cache=cache)
            self.assertTrue(imp_trans.is_protected, f"Transitive core dep {trans_dep!r} MUST be protected")
            self.assertTrue(imp_trans.protection_reason)
        finally:
            cache.close()

    def test_scan_and_inspect_desktop_appstream_dedup_localization_and_hidden_focus(self) -> None:
        leaf = self._find_installed_leaf_package()
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            apps_dir = root / "applications"
            meta_dir = root / "metainfo"
            apps_dir.mkdir()
            meta_dir.mkdir()

            # 1. Removable app with localized .desktop + AppStream metainfo + duplicate console desktop
            d_main = apps_dir / f"{leaf}.desktop"
            d_main.write_text(
                f"[Desktop Entry]\n"
                f"Type=Application\n"
                f"Name=Sample Tool\n"
                f"Name[zh_CN]=示例工具\n"
                f"Comment=Fast command utility\n"
                f"Comment[zh_CN]=高效命令行工具\n"
                f"Icon=utilities-terminal\n"
                f"Exec={leaf}\n"
                f"Categories=Utility;\n",
                encoding="utf-8",
            )
            d_console = apps_dir / f"{leaf}-console.desktop"
            d_console.write_text(
                f"[Desktop Entry]\nType=Application\nName=Sample Tool (Console)\nExec={leaf}\n",
                encoding="utf-8",
            )
            (meta_dir / f"{leaf}.metainfo.xml").write_text(
                f"""<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>{leaf}</id>
  <launchable type="desktop-id">{leaf}.desktop</launchable>
  <name>Sample Tool</name>
  <summary>AppStream summary</summary>
  <description>
    <p>Detailed AppStream paragraph for testing.</p>
    <p xml:lang="zh_CN">用于测试的中文 AppStream 详细描述。</p>
  </description>
  <developer><name>AnduinOS Team</name></developer>
  <url type="homepage">https://www.anduinos.com</url>
</component>
""",
                encoding="utf-8",
            )

            # 2. Protected system app (`bash` as installed protected core)
            d_core = apps_dir / "system-shell.desktop"
            d_core.write_text(
                "[Desktop Entry]\nType=Application\nName=Core Shell\nName[zh_CN]=核心终端\nExec=/bin/bash\n",
                encoding="utf-8",
            )

            # 3. NoDisplay=true app (hidden from browse list, MUST still resolve in Focus Mode!)
            d_hidden = apps_dir / "hidden-tool.desktop"
            d_hidden.write_text(
                "[Desktop Entry]\nType=Application\nNoDisplay=true\nName=Hidden Tool\nExec=/bin/bash\n",
                encoding="utf-8",
            )

            # 4. Flatpak app MUST be skipped (belongs to anduinos-app-center, never APT!)
            d_flatpak = apps_dir / "org.videolan.VLC.desktop"
            d_flatpak.write_text(
                "[Desktop Entry]\nType=Application\nName=VLC\nExec=flatpak run org.videolan.VLC\nX-Flatpak=org.videolan.VLC\n",
                encoding="utf-8",
            )

            dpkg_map = {
                str(d_main): leaf,
                str(d_console): leaf,
                str(d_core): "bash",
                str(d_hidden): "bash",
                str(d_flatpak): "bash",
            }

            entries = scan_system_apps(
                desktop_dirs=[apps_dir],
                metainfo_dirs=[meta_dir],
                locale_tag="zh_CN",
                dpkg_map=dpkg_map,
            )
            # Deduplicated leaf + core = 2 visible apps (Flatpak & NoDisplay excluded!)
            self.assertEqual([e.package_name for e in entries], [leaf, "bash"])

            e_leaf, e_core = entries
            self.assertEqual(e_leaf.desktop_id, f"{leaf}.desktop")
            self.assertEqual(e_leaf.name, "示例工具")
            self.assertEqual(e_leaf.summary, "高效命令行工具")
            self.assertIn("中文 AppStream", e_leaf.description)
            self.assertTrue(e_leaf.has_appstream)
            self.assertEqual(e_leaf.homepage, "https://www.anduinos.com")
            self.assertFalse(e_leaf.is_protected)
            self.assertTrue(e_leaf.can_remove)
            self.assertEqual(len(e_leaf.all_desktop_ids), 2)

            self.assertEqual(e_core.name, "核心终端")
            self.assertTrue(e_core.is_protected)
            self.assertFalse(e_core.can_remove)

            # Focus mode resolves NoDisplay=true desktop IDs cleanly AND marks impact_verified=True
            focused_hidden = inspect_system_app(
                desktop_id="hidden-tool.desktop",
                desktop_dirs=[apps_dir],
                metainfo_dirs=[meta_dir],
                locale_tag="en_US",
                dpkg_map=dpkg_map,
            )
            self.assertIsNotNone(focused_hidden)
            assert focused_hidden is not None
            self.assertEqual(focused_hidden.package_name, "bash")
            self.assertTrue(focused_hidden.is_protected)
            self.assertTrue(focused_hidden.impact_verified)

            # Focus mode also accepts desktop ID without `.desktop` suffix
            focused_leaf = inspect_system_app(
                desktop_id=leaf,
                desktop_dirs=[apps_dir],
                metainfo_dirs=[meta_dir],
                locale_tag="en_US",
                dpkg_map=dpkg_map,
            )
            self.assertIsNotNone(focused_leaf)
            assert focused_leaf is not None
            self.assertEqual(focused_leaf.name, "Sample Tool")
            self.assertFalse(focused_leaf.is_protected)
            self.assertTrue(focused_leaf.impact_verified)

            # Focus mode by `--package` even for packages without a `.desktop` file
            focused_pkg = inspect_system_app(
                package_name="bash",
                desktop_dirs=[],
                metainfo_dirs=[],
                locale_tag="en_US",
            )
            self.assertIsNotNone(focused_pkg)
            assert focused_pkg is not None
            self.assertEqual(focused_pkg.package_name, "bash")
            self.assertTrue(focused_pkg.is_protected)

    def test_cli_json_and_headless_fast_fail_are_zero_gtk(self) -> None:
        pkg_src = pathlib.Path(__file__).resolve().parents[1] / "src"
        cli = pkg_src / "anduinos-apt-apps-manager"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(pkg_src)
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)

        ver = subprocess.run([sys.executable, str(cli), "--version"], env=env, capture_output=True, text=True, check=False)
        self.assertEqual(ver.returncode, 0)
        self.assertIn("com.anduinos.AptAppsManager", ver.stdout)

        lst = subprocess.run([sys.executable, str(cli), "--list-json"], env=env, capture_output=True, text=True, check=False)
        self.assertEqual(lst.returncode, 0, lst.stderr)
        data = json.loads(lst.stdout)
        self.assertEqual(data["schema_version"], 1)
        self.assertIsInstance(data["apps"], list)

        insp = subprocess.run(
            [sys.executable, str(cli), "--inspect-json", "--package", "bash"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(insp.returncode, 0, insp.stderr)
        insp_data = json.loads(insp.stdout)
        self.assertTrue(insp_data["found"])
        self.assertTrue(insp_data["app"]["is_protected"])
        self.assertFalse(insp_data["app"]["can_remove"])

        # Missing target for --inspect-json exits 2
        missing_arg = subprocess.run(
            [sys.executable, str(cli), "--inspect-json"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(missing_arg.returncode, 2)

        # Graphical invocation without DISPLAY/WAYLAND_DISPLAY MUST fail fast cleanly (exit 1, 0 Gtk-CRITICAL)
        no_disp = subprocess.run(
            [sys.executable, str(cli)],
            env=env,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        self.assertEqual(no_disp.returncode, 1)
        self.assertIn("--list-json", no_disp.stderr)
        self.assertNotIn("Gtk-CRITICAL", no_disp.stderr)
        self.assertNotIn("Traceback", no_disp.stderr)


if __name__ == "__main__":
    unittest.main()
