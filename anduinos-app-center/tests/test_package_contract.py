"""Packaging and metadata contract tests for anduinos-app-center."""

from __future__ import annotations

import pathlib
import subprocess
import unittest
import xml.etree.ElementTree as ET


PKG_ROOT = pathlib.Path(__file__).resolve().parents[1]


class PackageContractTests(unittest.TestCase):
    def test_aosproj_dependencies_and_architecture(self):
        tree = ET.parse(PKG_ROOT / "anduinos-app-center.aosproj")
        self.assertEqual(tree.findtext(".//PackageName"), "anduinos-app-center")
        self.assertEqual(tree.findtext(".//TargetArchitectures"), "all")
        self.assertIn("gnome-software", tree.findtext(".//Conflicts") or "")
        self.assertIn("gnome-software", tree.findtext(".//Replaces") or "")
        self.assertIsNone(tree.findtext(".//Provides"))

        deps = {elem.attrib.get("Include", "") for elem in tree.findall(".//Dependency")}
        for required in (
            "python3",
            "python3-gi",
            "python3-gi-cairo",
            "gir1.2-gdkpixbuf-2.0",
            "gir1.2-gtk-4.0",
            "gir1.2-adw-1",
            "flatpak",
            "pkexec",
        ):
            self.assertIn(required, deps, f"Missing required dependency: {required}")

        # Must never depend on optional companions (runtime soft-probe only)
        for optional in (
            "anduinos-exe-runner",
            "anduinos-system-updater",
            "anduinos-apt-apps-manager",
            "anduinos-deb-installer",
        ):
            self.assertNotIn(optional, deps, f"Optional companion must not be a hard Dependency: {optional}")

        recs = {elem.attrib.get("Include", "") for elem in tree.findall(".//Recommend")}
        self.assertIn("anduinos-deb-installer", recs)
        self.assertIn("anduinos-apt-apps-manager", recs)
        self.assertIn("anduinos-system-updater", recs)

    def test_desktop_entry_brand_and_keywords(self):
        desktop = (PKG_ROOT / "data" / "com.anduinos.AppCenter.desktop").read_text(encoding="utf-8")
        self.assertIn("Name=App Center\n", desktop)
        self.assertIn("Icon=com.anduinos.AppCenter\n", desktop)
        self.assertIn("Type=Application\n", desktop)
        self.assertIn("DBusActivatable=true\n", desktop)
        self.assertNotIn("NoDisplay=true", desktop)
        self.assertIn("x-scheme-handler/appstream;", desktop)
        self.assertIn("x-scheme-handler/flatpak+https;", desktop)
        self.assertIn("application/vnd.flatpak.ref;", desktop)
        for kw in ("App Store", "Store", "Software", "Market"):
            self.assertIn(kw, desktop)

    def test_store_dbus_activation_service_for_persistent_notifications(self):
        service = (PKG_ROOT / "data" / "com.anduinos.AppCenter.service").read_text(encoding="utf-8")
        self.assertIn("Name=com.anduinos.AppCenter\n", service)
        self.assertIn("Exec=/usr/bin/anduinos-app-center --gapplication-service\n", service)
        self.assertNotIn("SystemdService=", service)

        tree = ET.parse(PKG_ROOT / "anduinos-app-center.aosproj")
        inc = tree.find(".//IncludeFile[@Include='data/com.anduinos.AppCenter.service']")
        self.assertIsNotNone(inc)
        assert inc is not None
        self.assertEqual(inc.attrib.get("Target"), "/usr/share/dbus-1/services/com.anduinos.AppCenter.service")
        self.assertEqual(inc.attrib.get("Mode"), "644")

    def test_zero_apt_imports_or_type_ignore_in_source(self):
        pkg_src = PKG_ROOT / "src" / "anduinos_app_center"
        for py_file in sorted(pkg_src.glob("*.py")):
            text = py_file.read_text(encoding="utf-8")
            self.assertNotIn("import apt", text, f"Forbidden APT import in {py_file.name}")
            self.assertNotIn("from apt", text, f"Forbidden APT import in {py_file.name}")
            self.assertNotIn("# type: ignore", text, f"Forbidden type: ignore in {py_file.name}")

    def test_org_gnome_software_bridge_desktop_and_dbus_service(self):
        bridge_desktop = (PKG_ROOT / "data" / "org.gnome.Software.desktop").read_text(encoding="utf-8")
        self.assertIn("NoDisplay=true\n", bridge_desktop)
        self.assertIn("DBusActivatable=true\n", bridge_desktop)
        self.assertIn("Exec=/usr/bin/anduinos-app-center %U\n", bridge_desktop)

        service = (PKG_ROOT / "data" / "org.gnome.Software.service").read_text(encoding="utf-8")
        self.assertIn("Name=org.gnome.Software\n", service)
        self.assertIn("Exec=/usr/bin/anduinos-app-center --dbus-bridge\n", service)
        self.assertNotIn("SystemdService=", service)

    def test_all_python_modules_are_packaged_with_mode_644(self):
        tree = ET.parse(PKG_ROOT / "anduinos-app-center.aosproj")
        packaged = {
            elem.attrib.get("Include", ""): elem.attrib.get("Mode", "")
            for elem in tree.findall(".//IncludeFile")
        }
        pkg_src = PKG_ROOT / "src" / "anduinos_app_center"
        for py_file in sorted(pkg_src.glob("*.py")):
            rel = f"src/anduinos_app_center/{py_file.name}"
            self.assertIn(rel, packaged, f"Python module missing from aosproj: {rel}")
            self.assertEqual(packaged[rel], "644", f"Python module must declare Mode='644': {rel}")

    def test_icon_svg_is_valid_xml(self):
        svg = ET.parse(PKG_ROOT / "data" / "com.anduinos.AppCenter.svg").getroot()
        self.assertTrue(svg.tag.endswith("svg"))
        sym = ET.parse(PKG_ROOT / "data" / "com.anduinos.AppCenter-symbolic.svg").getroot()
        self.assertTrue(sym.tag.endswith("svg"))
        tree = ET.parse(PKG_ROOT / "anduinos-app-center.aosproj")
        inc = tree.find(".//IncludeFile[@Include='data/com.anduinos.AppCenter-symbolic.svg']")
        self.assertIsNotNone(inc)
        assert inc is not None
        self.assertEqual(
            inc.attrib.get("Target"),
            "/usr/share/icons/hicolor/symbolic/apps/com.anduinos.AppCenter-symbolic.svg",
        )
        self.assertEqual(inc.attrib.get("Mode"), "644")

    def test_postinst_shell_syntax_and_dbus_broker_guard(self):
        postinst = PKG_ROOT / "scripts" / "postinst.sh"
        res = subprocess.run(["sh", "-n", str(postinst)], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        body = postinst.read_text(encoding="utf-8")
        self.assertIn("/var/lib/flatpak/exports/share/dbus-1/services", body)
        self.assertIn("remote-add --if-not-exists", body)
        self.assertIn("checked-hash", body)
        self.assertIn("gtk-update-icon-cache", body)

    def test_flathub_source_helper_and_polkit_policy_are_packaged(self):
        tree = ET.parse(PKG_ROOT / "anduinos-app-center.aosproj")
        helper_inc = tree.find(".//IncludeScript[@Include='scripts/flathub-source-helper']")
        self.assertIsNotNone(helper_inc)
        assert helper_inc is not None
        self.assertEqual(
            helper_inc.attrib.get("Target"),
            "/usr/libexec/anduinos-app-center/flathub-source-helper",
        )

        policy_inc = tree.find(".//IncludeFile[@Include='data/com.anduinos.AppCenter.policy']")
        self.assertIsNotNone(policy_inc)
        assert policy_inc is not None
        self.assertEqual(
            policy_inc.attrib.get("Target"),
            "/usr/share/polkit-1/actions/com.anduinos.AppCenter.policy",
        )
        self.assertEqual(policy_inc.attrib.get("Mode"), "644")


if __name__ == "__main__":
    unittest.main()
