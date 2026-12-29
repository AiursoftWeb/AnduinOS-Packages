import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
PROFILES_DIR = ROOT / "data" / "app_profiles"
PROFILES_VIEW = ROOT / "src" / "views" / "profiles_view.rs"
PO_DIR = ROOT / "po"

EXPECTED_WARNING = (
    "Enabling a preset allows inbound traffic on its ports from all networks."
)


class BundledAppProfilesSecurityTests(unittest.TestCase):
    def test_unauthenticated_docker_2375_profile_is_removed(self):
        self.assertFalse((PROFILES_DIR / "docker").exists())
        profile_files = sorted(p for p in PROFILES_DIR.iterdir() if p.is_file())
        self.assertGreater(len(profile_files), 0)
        for profile in profile_files:
            content = profile.read_text(encoding="utf-8")
            self.assertNotIn("2375", content, f"Port 2375 found in {profile.name}")

    def test_profiles_view_and_locales_warn_about_all_networks_inbound(self):
        source = PROFILES_VIEW.read_text(encoding="utf-8")
        self.assertIn(EXPECTED_WARNING, source)

        po_files = sorted(PO_DIR.glob("*.po"))
        self.assertEqual(len(po_files), 29)
        for po_file in po_files:
            text = po_file.read_text(encoding="utf-8")
            self.assertNotIn("data/app_profiles/docker", text, po_file.name)
            self.assertNotIn("Docker container runtime API", text, po_file.name)
            self.assertIn(f'msgid "{EXPECTED_WARNING}"', text, po_file.name)


if __name__ == "__main__":
    unittest.main()
