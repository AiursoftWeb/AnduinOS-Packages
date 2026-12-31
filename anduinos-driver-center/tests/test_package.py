from pathlib import Path
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]

class PackageTests(unittest.TestCase):
    def test_all_python_sources_compile_without_creating_cache_files(self):
        sources = [
            *ROOT.glob("scripts/*"),
            *ROOT.glob("src/anduinos_driver_center/*.py"),
        ]
        for source in sources:
            if not source.is_file():
                continue
            if source.suffix == ".sh":
                subprocess.run(["sh", "-n", str(source)], check=True)
                continue
            compile(source.read_text(), str(source), "exec")

    def test_driver_illustrations_are_parseable_local_svg_files(self):
        resources = list((ROOT / "resources").glob("*.svg"))
        self.assertTrue(resources, "No SVG resources were found for validation")
        for path in resources:
            root = ET.parse(path).getroot()
            self.assertTrue(root.tag.endswith("svg"))

    def test_polkit_only_authorizes_the_fixed_helper(self):
        tree = ET.parse(ROOT / "data/com.anduinos.DriverCenter.policy")
        paths = {
            node.text.strip() for node in tree.findall(".//annotate")
            if node.attrib.get("key") == "org.freedesktop.policykit.exec.path"
        }
        self.assertEqual(paths, {
            "/usr/libexec/anduinos-driver-center/driver-helper",
            "/usr/libexec/anduinos-driver-center/encryption-helper",
            "/usr/libexec/anduinos-driver-center/memory-helper",
            "/usr/libexec/anduinos-driver-center/recovery-helper",
            "/usr/libexec/anduinos-driver-center/recovery-probe",
        })
        self.assertFalse(tree.findall(".//annotate[@key='org.freedesktop.policykit.exec.allow_gui']"))
        for sensitive_action in (
            "com.anduinos.DriverCenter.manage-encryption",
            "com.anduinos.DriverCenter.manage-recovery",
        ):
            action_node = tree.find(f".//action[@id='{sensitive_action}']")
            self.assertIsNotNone(action_node, f"Missing Polkit action {sensitive_action}")
            allow_active = action_node.find("./defaults/allow_active")
            self.assertIsNotNone(allow_active)
            self.assertEqual(allow_active.text.strip(), "auth_admin")

    def test_every_supported_locale_is_complete_and_matches_the_ui(self):
        expected_locales = {
            "ar", "da", "de", "el", "en_GB", "en_US", "es", "fi", "fr",
            "hi", "hr", "id", "it", "ja", "ko", "nl", "pl", "pt", "pt_BR",
            "ro", "ru", "sv", "th", "tr", "uk", "vi", "zh_CN", "zh_HK",
            "zh_TW",
        }
        po_files = sorted((ROOT / "po").glob("*.po"))
        self.assertEqual({path.stem for path in po_files}, expected_locales)

        toolkit_ui = ROOT.parent / "anduinos-secureboot-toolkit" / "src" / "anduinos_secureboot" / "ui.py"
        with tempfile.TemporaryDirectory() as temporary_directory:
            extracted = Path(temporary_directory) / "messages.pot"
            subprocess.run(
                [
                    "xgettext", "--language=Python", "--keyword=_",
                    "--keyword=N_",
                    "--keyword=ngettext:1,2", "--from-code=UTF-8",
                    f"--output={extracted}",
                    str(ROOT / "src" / "anduinos_driver_center" / "app.py"),
                    str(ROOT / "src" / "anduinos_driver_center" / "core.py"),
                    str(ROOT / "src" / "anduinos_driver_center" / "computer_ui.py"),
                    str(ROOT / "src" / "anduinos_driver_center" / "intel_graphics_ui.py"),
                    str(ROOT / "src" / "anduinos_driver_center" / "operation_ui.py"),
                    str(ROOT / "src" / "anduinos_driver_center" / "encryption_ui.py"),
                    str(ROOT / "src" / "anduinos_driver_center" / "fingerprint_ui.py"),
                    str(ROOT / "src" / "anduinos_driver_center" / "displays_ui.py"),
                    str(ROOT / "src" / "anduinos_driver_center" / "firmware_notify.py"),
                    str(toolkit_ui),
                ],
                check=True,
            )
            # The catalog also contains desktop and polkit messages. Every UI
            # message must be present, but those non-Python entries are valid.
            subprocess.run(
                ["msgcmp", "--use-untranslated", "--no-fuzzy-matching",
                 str(ROOT / "po" / "anduinos-driver-center.pot"), str(extracted)],
                check=True,
                capture_output=True,
                text=True,
            )

        for po_file in po_files:
            subprocess.run(
                ["msgfmt", "--check", "--check-format", "--output-file=/dev/null", str(po_file)],
                check=True,
            )
            if po_file.stem != "en_US":
                subprocess.run(
                    ["msgcmp", "--use-untranslated", "--no-fuzzy-matching",
                     str(po_file), str(ROOT / "po" / "anduinos-driver-center.pot")],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            for selector in ("--untranslated", "--only-fuzzy"):
                result = subprocess.run(
                    ["msgattrib", selector, "--no-obsolete", str(po_file)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                if po_file.stem != "en_US":
                    message_count = sum(
                        line.startswith("msgid ")
                        for line in result.stdout.splitlines()
                    )
                    self.assertLessEqual(
                        message_count,
                        1,
                        f"{po_file.name} contains {selector.removeprefix('--')} messages",
                    )

    def test_every_python_module_is_packaged_in_aosproj(self):
        aosproj = (ROOT / "anduinos-driver-center.aosproj").read_text(encoding="utf-8")
        for py_file in sorted((ROOT / "src" / "anduinos_driver_center").glob("*.py")):
            rel = f"src/anduinos_driver_center/{py_file.name}"
            self.assertIn(
                f'Include="{rel}"',
                aosproj,
                f"{rel} is missing from anduinos-driver-center.aosproj",
            )

    def test_dbus_activatable_service_matches_desktop_entry_and_aosproj(self):
        desktop = (ROOT / "data/com.anduinos.DriverCenter.desktop").read_text(encoding="utf-8")
        self.assertIn("DBusActivatable=true\n", desktop)
        service = (ROOT / "data/com.anduinos.DriverCenter.service").read_text(encoding="utf-8")
        self.assertIn("Name=com.anduinos.DriverCenter\n", service)
        self.assertIn("Exec=/usr/bin/anduinos-driver-center --gapplication-service\n", service)
        aosproj = (ROOT / "anduinos-driver-center.aosproj").read_text(encoding="utf-8")
        self.assertIn('Include="data/com.anduinos.DriverCenter.service"', aosproj)
        self.assertIn('Target="/usr/share/dbus-1/services/com.anduinos.DriverCenter.service"', aosproj)

    def test_firmware_notify_user_timer_and_maintainer_scripts_contract(self):
        svc = (ROOT / "data/anduinos-driver-center-firmware-notify.service").read_text(encoding="utf-8")
        self.assertIn("Type=oneshot", svc)
        self.assertIn("ConditionPathExists=!/usr/bin/gnome-software", svc)
        self.assertIn("ConditionEnvironment=|DISPLAY", svc)
        self.assertIn("ConditionEnvironment=|WAYLAND_DISPLAY", svc)
        self.assertIn("ExecStart=/usr/libexec/anduinos-driver-center/firmware-notify", svc)

        tmr = (ROOT / "data/anduinos-driver-center-firmware-notify.timer").read_text(encoding="utf-8")
        self.assertIn("OnStartupSec=5min", tmr)
        self.assertIn("OnUnitActiveSec=12h", tmr)
        self.assertIn("WantedBy=timers.target", tmr)

        aosproj = (ROOT / "anduinos-driver-center.aosproj").read_text(encoding="utf-8")
        self.assertIn('Include="scripts/firmware-notify"', aosproj)
        self.assertIn('Target="/usr/libexec/anduinos-driver-center/firmware-notify"', aosproj)
        self.assertIn('Include="data/anduinos-driver-center-firmware-notify.service"', aosproj)
        self.assertIn('Include="data/anduinos-driver-center-firmware-notify.timer"', aosproj)

        for script_name in ("postinst.sh", "prerm.sh", "postrm.sh"):
            text = (ROOT / "scripts" / script_name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?m)^\s*exit\s+0\s*$")

    def test_desktop_and_po_do_not_mistranslate_hardware_driver_as_vehicle_driver(self):
        forbidden = {
            "ar": ("مركز السائق", "حالة السائق", "بدون سائق", "توقيع السائق"),
            "es": ("Centro del conductor", "Estado del conductor", "confianza del conductor", "los conductores actuales"),
            "id": ("Pusat Pengemudi", "Status pengemudi", "kepercayaan pengemudi", "Kepercayaan pengemudi"),
            "ro": ("Centru de șoferi", "Starea șoferului", "Încrederea șoferului", "încredere în șofer", "șoferii actuali", "Semnătura șoferului"),
            "vi": ("Trung tâm tài xế", "Trung tâm Lái xe"),
        }
        desktop = (ROOT / "data/com.anduinos.DriverCenter.desktop").read_text(encoding="utf-8")
        for locale, bad_terms in forbidden.items():
            po_lines = [
                line for line in (ROOT / "po" / f"{locale}.po").read_text(encoding="utf-8").splitlines()
                if not line.startswith("#~")
            ]
            po_active = "\n".join(po_lines)
            for term in bad_terms:
                self.assertNotIn(term, desktop, f"Vehicle-driver mistranslation {term!r} in .desktop")
                self.assertNotIn(term, po_active, f"Vehicle-driver mistranslation {term!r} in po/{locale}.po")


if __name__ == "__main__":
    unittest.main()
