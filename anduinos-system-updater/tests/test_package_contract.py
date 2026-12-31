"""Packaging, systemd unit, zero-GUI, and clean-code contract tests."""

from __future__ import annotations

import os
import pathlib
import re
import stat
import unittest
import xml.etree.ElementTree as ET

PKG_ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC_DIR = PKG_ROOT / "src"
DATA_DIR = PKG_ROOT / "data"
AOSPROJ = PKG_ROOT / "anduinos-system-updater.aosproj"


class PackageContractTests(unittest.TestCase):
    def test_aosproj_conflicts_permissions_and_systemd_units(self) -> None:
        tree = ET.parse(AOSPROJ)
        root = tree.getroot()

        conflicts = root.findtext("./PropertyGroup/Conflicts") or ""
        self.assertIn("gnome-software", conflicts)

        # Every packaged .py, policy, and user systemd unit has explicit Mode="644"
        for elem in root.findall(".//IncludeFile"):
            inc = elem.attrib.get("Include", "")
            if inc.endswith((".py", ".service", ".timer", ".policy")):
                self.assertEqual(
                    elem.attrib.get("Mode"),
                    "644",
                    f"IncludeFile {inc} must specify explicit Mode='644'",
                )

        deps = {el.attrib.get("Include") for el in root.findall(".//Dependency")}
        self.assertIn("pkexec", deps)

        # System refresh timer is AutoEnable=true while its oneshot service is AutoEnable=false
        units = {
            pathlib.Path(el.attrib["Include"]).name: el.attrib.get("AutoEnable")
            for el in root.findall(".//SystemdUnit")
        }
        self.assertEqual(units.get("anduinos-system-updater-refresh.service"), "false")
        self.assertEqual(units.get("anduinos-system-updater-refresh.timer"), "true")

    def test_polkit_policy_and_isolated_helper_contract(self) -> None:
        helper_path = PKG_ROOT / "scripts" / "anduinos-system-updater-helper"
        first_line = helper_path.read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(first_line.strip(), "#!/usr/bin/python3 -I")
        self.assertTrue(bool(os.stat(helper_path).st_mode & stat.S_IXUSR))

        refresh_helper_path = PKG_ROOT / "scripts" / "anduinos-system-updater-refresh-helper"
        refresh_lines = refresh_helper_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(refresh_lines[0].strip(), "#!/usr/bin/python3 -I")
        self.assertLessEqual(len(refresh_lines), 10)
        self.assertIn("main_refresh", "\n".join(refresh_lines))
        self.assertTrue(bool(os.stat(refresh_helper_path).st_mode & stat.S_IXUSR))

        # Both helpers must be packaged via IncludeScript into /usr/libexec/
        aos_root = ET.parse(AOSPROJ).getroot()
        scripts = {
            el.attrib.get("Include"): el.attrib.get("Target")
            for el in aos_root.findall(".//IncludeScript")
        }
        self.assertEqual(
            scripts.get("scripts/anduinos-system-updater-helper"),
            "/usr/libexec/anduinos-system-updater-helper",
        )
        self.assertEqual(
            scripts.get("scripts/anduinos-system-updater-refresh-helper"),
            "/usr/libexec/anduinos-system-updater-refresh-helper",
        )

        policy_path = DATA_DIR / "com.anduinos.SystemUpdater.policy"
        tree = ET.parse(policy_path)
        root = tree.getroot()
        actions = {a.attrib.get("id"): a for a in root.findall("./action")}
        self.assertEqual(
            set(actions.keys()),
            {"com.anduinos.SystemUpdater.manage", "com.anduinos.SystemUpdater.refresh"},
        )

        manage = actions["com.anduinos.SystemUpdater.manage"]
        self.assertEqual(manage.findtext("./defaults/allow_any"), "no")
        self.assertEqual(manage.findtext("./defaults/allow_inactive"), "no")
        self.assertEqual(manage.findtext("./defaults/allow_active"), "auth_admin_keep")
        ann_m = manage.find("./annotate[@key='org.freedesktop.policykit.exec.path']")
        self.assertIsNotNone(ann_m)
        assert ann_m is not None
        self.assertEqual((ann_m.text or "").strip(), "/usr/libexec/anduinos-system-updater-helper")
        self.assertIsNone(manage.find("./annotate[@key='org.freedesktop.policykit.exec.allow_gui']"))

        refresh = actions["com.anduinos.SystemUpdater.refresh"]
        self.assertEqual(refresh.findtext("./defaults/allow_any"), "no")
        self.assertEqual(refresh.findtext("./defaults/allow_inactive"), "no")
        self.assertEqual(refresh.findtext("./defaults/allow_active"), "yes")
        ann_r = refresh.find("./annotate[@key='org.freedesktop.policykit.exec.path']")
        self.assertIsNotNone(ann_r)
        assert ann_r is not None
        self.assertEqual((ann_r.text or "").strip(), "/usr/libexec/anduinos-system-updater-refresh-helper")
        self.assertIsNone(refresh.find("./annotate[@key='org.freedesktop.policykit.exec.allow_gui']"))

    def test_systemd_units_are_oneshot_zero_daemon_and_valid_condition_syntax(self) -> None:
        refresh_svc = (DATA_DIR / "anduinos-system-updater-refresh.service").read_text(encoding="utf-8")
        self.assertIn("Type=oneshot", refresh_svc)
        self.assertIn("ExecStart=/usr/bin/anduinos-system-updater --refresh-cache", refresh_svc)

        notify_svc = (DATA_DIR / "anduinos-system-updater-notify.service").read_text(encoding="utf-8")
        self.assertIn("Type=oneshot", notify_svc)
        self.assertIn("ConditionEnvironment=|DISPLAY", notify_svc)
        self.assertIn("ConditionEnvironment=|WAYLAND_DISPLAY", notify_svc)
        self.assertNotIn("DISPLAY|WAYLAND_DISPLAY", notify_svc)
        self.assertIn("ExecStart=/usr/bin/anduinos-system-updater --check-and-notify", notify_svc)

        refresh_timer = (DATA_DIR / "anduinos-system-updater-refresh.timer").read_text(encoding="utf-8")
        self.assertIn("Persistent=true", refresh_timer)
        self.assertIn("WantedBy=timers.target", refresh_timer)

        notify_timer = (DATA_DIR / "anduinos-system-updater-notify.timer").read_text(encoding="utf-8")
        self.assertIn("WantedBy=timers.target", notify_timer)

    def test_zero_gtk_adw_imports_and_zero_type_ignore_in_src(self) -> None:
        for py_file in sorted(SRC_DIR.rglob("*.py")):
            text = py_file.read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"\b(Gtk|Adw|Gdk)\b", text),
                f"Headless package must not import or reference GUI toolkits in {py_file.name}",
            )
            self.assertNotIn(
                "# type: ignore",
                text,
                f"Avoid `# type: ignore` in {py_file.name}",
            )

    def test_maintainer_scripts_do_not_short_circuit_apkg_systemd_hooks(self) -> None:
        for script_name in ("postinst.sh", "prerm.sh", "postrm.sh"):
            text = (PKG_ROOT / "scripts" / script_name).read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"(?m)^\s*exit\s+0\s*$", text),
                f"scripts/{script_name} must not call `exit 0` before apkg-appended SystemdUnit hooks",
            )


if __name__ == "__main__":
    unittest.main()
