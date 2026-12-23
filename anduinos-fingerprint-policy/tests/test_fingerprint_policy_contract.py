"""Contract and coexistence tests for anduinos-fingerprint-policy."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET


PKG_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PKG_DIR.parent
PAM_SYNC_PATH = PKG_DIR / "scripts" / "pam-sync"
POSTINST_PATH = PKG_DIR / "scripts" / "postinst.sh"
PRERM_PATH = PKG_DIR / "scripts" / "prerm.sh"
YUBIKEY_HELPER_PATH = REPO_ROOT / "anduinos-yubikey-manager" / "data" / "helper"

SAMPLE_VENDOR_POLKIT = (
    "#%PAM-1.0\n"
    "\n"
    "@include common-auth\n"
    "@include common-account\n"
    "@include common-password\n"
    "session       required   pam_env.so readenv=1 user_readenv=0\n"
    "@include common-session-noninteractive\n"
)

SAMPLE_SUDO = (
    "#%PAM-1.0\n"
    "\n"
    "# Set up user limits from /etc/security/limits.conf.\n"
    "session    required   pam_limits.so\n"
    "\n"
    "session    required   pam_env.so readenv=1 user_readenv=0\n"
    "session    required   pam_env.so readenv=1 envfile=/etc/default/locale user_readenv=0\n"
    "\n"
    "@include common-auth\n"
    "@include common-account\n"
    "@include common-session-noninteractive\n"
)

SAMPLE_SUDO_I = (
    "#%PAM-1.0\n"
    "\n"
    "# Set up user limits from /etc/security/limits.conf.\n"
    "session    required   pam_limits.so\n"
    "\n"
    "session    required   pam_env.so readenv=1 user_readenv=0\n"
    "session    required   pam_env.so readenv=1 envfile=/etc/default/locale user_readenv=0\n"
    "\n"
    "@include common-auth\n"
    "@include common-account\n"
    "@include common-session\n"
)

SAMPLE_COMMON_AUTH_PLAIN = (
    "#%PAM-1.0\n"
    "auth [success=1 default=ignore] pam_unix.so nullok\n"
    "auth requisite pam_deny.so\n"
    "auth required pam_permit.so\n"
)

SAMPLE_COMMON_AUTH_FPRINTD = (
    "#%PAM-1.0\n"
    "auth [success=2 default=ignore] pam_fprintd.so max-tries=1 timeout=10\n"
    "auth [success=1 default=ignore] pam_unix.so nullok\n"
    "auth requisite pam_deny.so\n"
    "auth required pam_permit.so\n"
)

SAMPLE_GDM_PASSWORD = (
    "#%PAM-1.0\n"
    "auth requisite pam_nologin.so\n"
    "@include common-auth\n"
    "auth optional pam_gnome_keyring.so\n"
)

SAMPLE_SSHD = (
    "#%PAM-1.0\n"
    "@include common-auth\n"
    "@include common-account\n"
)


def _load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pam_sync = _load_module("anduinos_fingerprint_pam_sync", PAM_SYNC_PATH)


class PackageMetadataContractTests(unittest.TestCase):
    def test_aosproj_metadata_triggers_and_zero_conffiles(self):
        tree = ET.parse(PKG_DIR / "anduinos-fingerprint-policy.aosproj")
        root = tree.getroot()

        self.assertEqual(root.findtext(".//PackageName"), "anduinos-fingerprint-policy")
        self.assertEqual(root.findtext(".//TargetArchitectures"), "all")
        self.assertEqual(
            root.findtext(".//TargetSuites"),
            "noble-addon resolute-addon stonking-addon",
        )

        deps = {el.attrib["Include"] for el in root.findall(".//Dependency")}
        recs = {el.attrib["Include"] for el in root.findall(".//Recommend")}
        self.assertIn("python3", deps)
        self.assertIn("fprintd", recs)
        self.assertIn("libpam-fprintd", recs)
        self.assertNotIn("fprintd", deps)
        self.assertNotIn("libpam-fprintd", deps)

        triggers = {
            (el.attrib["Include"], el.attrib.get("Type"))
            for el in root.findall(".//DpkgTrigger")
        }
        self.assertEqual(
            triggers,
            {
                ("/usr/lib/pam.d/polkit-1", "interest-noawait"),
                ("/etc/pam.d/sudo", "interest-noawait"),
                ("/etc/pam.d/sudo-i", "interest-noawait"),
            },
        )

        # Must not ship static /etc/pam.d/polkit-1 conffile so `apt remove`
        # cleanly tears down policy without residual rc conffiles.
        etc_files = [
            el.attrib.get("Target", "")
            for el in root.findall(".//IncludeFile")
            if el.attrib.get("Target", "").startswith("/etc/")
        ]
        self.assertEqual(etc_files, [])

        scripts = {
            el.attrib["Target"] for el in root.findall(".//IncludeScript")
        }
        self.assertIn("/usr/libexec/anduinos-fingerprint-policy/pam-sync", scripts)

    def test_desktop_metapackage_recommends_without_hard_dependency(self):
        desktop_proj = REPO_ROOT / "anduinos-desktop" / "anduinos-desktop.aosproj"
        tree = ET.parse(desktop_proj)
        root = tree.getroot()

        deps = {el.attrib["Include"] for el in root.findall(".//Dependency")}
        recs = {el.attrib["Include"] for el in root.findall(".//Recommend")}
        self.assertIn("anduinos-fingerprint-policy", recs)
        self.assertNotIn("anduinos-fingerprint-policy", deps)

    def test_ci_wires_package_and_desktop_dependency(self):
        ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
        self.assertIn("anduinos-fingerprint-policy:", ci_text)
        self.assertIn("PACKAGE_DIR: anduinos-fingerprint-policy", ci_text)
        desktop_section = ci_text.split("\nanduinos-desktop:\n", 1)[1].split(
            "\nanduinos-", 1
        )[0]
        self.assertIn("- anduinos-fingerprint-policy", desktop_section)

    def test_maintainer_scripts_valid_posix_sh_and_executable(self):
        for script_path in (PAM_SYNC_PATH, POSTINST_PATH, PRERM_PATH):
            mode = stat.S_IMODE(script_path.stat().st_mode)
            self.assertTrue(mode & 0o111, f"{script_path} must be executable")
        for script_path in (POSTINST_PATH, PRERM_PATH):
            proc = subprocess.run(
                ["sh", "-n", str(script_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

        postinst_text = POSTINST_PATH.read_text(encoding="utf-8")
        self.assertIn("configure|triggered", postinst_text)
        self.assertIn("pam-sync apply", postinst_text)

        prerm_text = PRERM_PATH.read_text(encoding="utf-8")
        self.assertIn("remove|deconfigure", prerm_text)
        self.assertIn("upgrade|failed-upgrade", prerm_text)
        self.assertIn("pam-sync remove", prerm_text)


class PamSyncBehaviorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pam_dir = self.root / "etc" / "pam.d"
        self.vendor_dir = self.root / "usr" / "lib" / "pam.d"
        self.pam_dir.mkdir(parents=True)
        self.vendor_dir.mkdir(parents=True)

        (self.vendor_dir / "polkit-1").write_text(SAMPLE_VENDOR_POLKIT, encoding="utf-8")
        (self.pam_dir / "sudo").write_text(SAMPLE_SUDO, encoding="utf-8")
        (self.pam_dir / "sudo-i").write_text(SAMPLE_SUDO_I, encoding="utf-8")
        (self.pam_dir / "common-auth").write_text(
            SAMPLE_COMMON_AUTH_PLAIN, encoding="utf-8"
        )
        (self.pam_dir / "gdm-password").write_text(
            SAMPLE_GDM_PASSWORD, encoding="utf-8"
        )
        (self.pam_dir / "sshd").write_text(SAMPLE_SSHD, encoding="utf-8")
        for p in (
            self.vendor_dir / "polkit-1",
            self.pam_dir / "sudo",
            self.pam_dir / "sudo-i",
            self.pam_dir / "common-auth",
            self.pam_dir / "gdm-password",
            self.pam_dir / "sshd",
        ):
            os.chmod(p, 0o644)

    def tearDown(self):
        self._tmp.cleanup()

    def _assert_managed_before_common_auth(self, path: Path):
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertIn(pam_sync.START_MARKER, lines)
        self.assertIn(pam_sync.END_MARKER, lines)
        self.assertIn(pam_sync.PAM_LINE, lines)
        self.assertIn("max-tries=2 timeout=10", pam_sync.PAM_LINE)
        self.assertIn("module_unknown=ignore", pam_sync.PAM_LINE)
        self.assertIn("success=done", pam_sync.PAM_LINE)
        fp_idx = lines.index(pam_sync.PAM_LINE)
        common_idx = next(
            i for i, line in enumerate(lines) if "@include common-auth" in line
        )
        self.assertLess(fp_idx, common_idx)

    def test_apply_idempotency_and_clean_remove(self):
        rc = pam_sync.main(
            [
                "apply",
                "--pam-dir",
                str(self.pam_dir),
                "--vendor-pam-dir",
                str(self.vendor_dir),
            ]
        )
        self.assertEqual(rc, 0)

        for service in ("polkit-1", "sudo", "sudo-i"):
            target = self.pam_dir / service
            self.assertTrue(target.is_file(), service)
            self._assert_managed_before_common_auth(target)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)

        # Never touch common-auth, gdm-password, or sshd.
        self.assertEqual(
            (self.pam_dir / "common-auth").read_text(encoding="utf-8"),
            SAMPLE_COMMON_AUTH_PLAIN,
        )
        self.assertEqual(
            (self.pam_dir / "gdm-password").read_text(encoding="utf-8"),
            SAMPLE_GDM_PASSWORD,
        )
        self.assertEqual(
            (self.pam_dir / "sshd").read_text(encoding="utf-8"),
            SAMPLE_SSHD,
        )

        # Second apply is completely idempotent.
        for service in ("polkit-1", "sudo", "sudo-i"):
            status = pam_sync.sync_service(
                self.pam_dir,
                service,
                enable=True,
                vendor_pam_dir=self.vendor_dir,
            )
            self.assertEqual(status, "unchanged", service)

        # Remove restores sudo/sudo-i byte-for-byte and deletes unmodified polkit-1.
        rc = pam_sync.main(
            [
                "remove",
                "--pam-dir",
                str(self.pam_dir),
                "--vendor-pam-dir",
                str(self.vendor_dir),
            ]
        )
        self.assertEqual(rc, 0)
        self.assertFalse((self.pam_dir / "polkit-1").exists())
        self.assertEqual(
            (self.pam_dir / "sudo").read_text(encoding="utf-8"),
            SAMPLE_SUDO,
        )
        self.assertEqual(
            (self.pam_dir / "sudo-i").read_text(encoding="utf-8"),
            SAMPLE_SUDO_I,
        )

    def test_custom_etc_polkit_is_merged_and_preserved_on_remove(self):
        custom_polkit = (
            "#%PAM-1.0\n"
            "# Local admin custom audit note\n"
            "@include common-auth\n"
            "@include common-account\n"
            "@include common-password\n"
            "session       required   pam_env.so readenv=1 user_readenv=0\n"
            "@include common-session-noninteractive\n"
        )
        (self.pam_dir / "polkit-1").write_text(custom_polkit, encoding="utf-8")

        status = pam_sync.sync_service(
            self.pam_dir,
            "polkit-1",
            enable=True,
            vendor_pam_dir=self.vendor_dir,
        )
        self.assertEqual(status, "applied")
        self._assert_managed_before_common_auth(self.pam_dir / "polkit-1")
        self.assertIn(
            "# Local admin custom audit note",
            (self.pam_dir / "polkit-1").read_text(encoding="utf-8"),
        )

        status = pam_sync.sync_service(
            self.pam_dir,
            "polkit-1",
            enable=False,
            vendor_pam_dir=self.vendor_dir,
        )
        self.assertEqual(status, "removed")
        self.assertTrue((self.pam_dir / "polkit-1").is_file())
        self.assertEqual(
            (self.pam_dir / "polkit-1").read_text(encoding="utf-8"),
            custom_polkit,
        )

    def test_upgrade_replaces_older_managed_block_in_place(self):
        old_sudo = SAMPLE_SUDO.replace(
            "@include common-auth",
            "\n".join(
                [
                    pam_sync.START_MARKER,
                    "auth sufficient pam_fprintd.so max-tries=1 timeout=5",
                    pam_sync.END_MARKER,
                    "@include common-auth",
                ]
            ),
        )
        (self.pam_dir / "sudo").write_text(old_sudo, encoding="utf-8")

        status = pam_sync.sync_service(
            self.pam_dir, "sudo", enable=True, vendor_pam_dir=self.vendor_dir
        )
        self.assertEqual(status, "applied")
        updated = (self.pam_dir / "sudo").read_text(encoding="utf-8")
        self.assertEqual(updated.count(pam_sync.START_MARKER), 1)
        self.assertIn(pam_sync.PAM_LINE, updated)
        self.assertNotIn("max-tries=1 timeout=5", updated)

    def test_corrupted_unterminated_block_never_eats_common_auth(self):
        broken_sudo = SAMPLE_SUDO.replace(
            "@include common-auth",
            "\n".join(
                [
                    pam_sync.START_MARKER,
                    "auth sufficient pam_fprintd.so",
                    "@include common-auth",
                ]
            ),
        )
        (self.pam_dir / "sudo").write_text(broken_sudo, encoding="utf-8")

        status = pam_sync.sync_service(
            self.pam_dir, "sudo", enable=False, vendor_pam_dir=self.vendor_dir
        )
        self.assertEqual(status, "removed")
        self.assertEqual(
            (self.pam_dir / "sudo").read_text(encoding="utf-8"),
            SAMPLE_SUDO,
        )

    def test_defers_when_common_auth_already_enables_fprintd(self):
        # First apply normally, then simulate admin running pam-auth-update --enable fprintd.
        pam_sync.main(
            [
                "apply",
                "--pam-dir",
                str(self.pam_dir),
                "--vendor-pam-dir",
                str(self.vendor_dir),
            ]
        )
        self.assertTrue((self.pam_dir / "polkit-1").is_file())

        (self.pam_dir / "common-auth").write_text(
            SAMPLE_COMMON_AUTH_FPRINTD, encoding="utf-8"
        )
        self.assertEqual(
            pam_sync.sync_service(
                self.pam_dir, "polkit-1", enable=True, vendor_pam_dir=self.vendor_dir
            ),
            "removed-deferred-common-auth",
        )
        self.assertFalse((self.pam_dir / "polkit-1").exists())
        self.assertEqual(
            pam_sync.sync_service(
                self.pam_dir, "sudo", enable=True, vendor_pam_dir=self.vendor_dir
            ),
            "deferred-common-auth",
        )
        self.assertEqual(
            (self.pam_dir / "sudo").read_text(encoding="utf-8"),
            SAMPLE_SUDO,
        )
        # Re-applying while common-auth still has fprintd stays a clean skip.
        self.assertEqual(
            pam_sync.sync_service(
                self.pam_dir, "polkit-1", enable=True, vendor_pam_dir=self.vendor_dir
            ),
            "skipped-common-auth",
        )

    def test_skips_manual_fprintd_missing_anchor_symlinks_and_missing_files(self):
        manual_sudo = SAMPLE_SUDO.replace(
            "@include common-auth",
            "auth sufficient pam_fprintd.so\n@include common-auth",
        )
        (self.pam_dir / "sudo").write_text(manual_sudo, encoding="utf-8")
        self.assertEqual(
            pam_sync.sync_service(
                self.pam_dir, "sudo", enable=True, vendor_pam_dir=self.vendor_dir
            ),
            "skipped-manual",
        )
        self.assertEqual(
            (self.pam_dir / "sudo").read_text(encoding="utf-8"),
            manual_sudo,
        )
        # Remove must also leave admin's manual pam_fprintd untouched.
        self.assertEqual(
            pam_sync.sync_service(
                self.pam_dir, "sudo", enable=False, vendor_pam_dir=self.vendor_dir
            ),
            "unchanged",
        )
        self.assertEqual(
            (self.pam_dir / "sudo").read_text(encoding="utf-8"),
            manual_sudo,
        )

        # Missing anchor
        no_anchor = "#%PAM-1.0\nauth required pam_unix.so\n"
        (self.pam_dir / "sudo-i").write_text(no_anchor, encoding="utf-8")
        self.assertEqual(
            pam_sync.sync_service(
                self.pam_dir, "sudo-i", enable=True, vendor_pam_dir=self.vendor_dir
            ),
            "skipped-no-anchor",
        )
        self.assertEqual(
            (self.pam_dir / "sudo-i").read_text(encoding="utf-8"),
            no_anchor,
        )

        # Missing sudo-i and vendor polkit-1
        (self.pam_dir / "sudo-i").unlink()
        (self.vendor_dir / "polkit-1").unlink()
        self.assertEqual(
            pam_sync.sync_service(
                self.pam_dir, "sudo-i", enable=True, vendor_pam_dir=self.vendor_dir
            ),
            "missing",
        )
        self.assertEqual(
            pam_sync.sync_service(
                self.pam_dir, "polkit-1", enable=True, vendor_pam_dir=self.vendor_dir
            ),
            "missing",
        )

        # Symlink target is refused safely
        outside = self.root / "outside-target"
        outside.write_text("@include common-auth\n", encoding="utf-8")
        os.symlink(outside, self.pam_dir / "sudo-i")
        self.assertEqual(
            pam_sync.sync_service(
                self.pam_dir, "sudo-i", enable=True, vendor_pam_dir=self.vendor_dir
            ),
            "skipped-unsafe",
        )
        self.assertEqual(outside.read_text(encoding="utf-8"), "@include common-auth\n")

    def test_coexistence_with_anduinos_yubikey_manager_all_orders(self):
        self.assertTrue(
            YUBIKEY_HELPER_PATH.is_file(),
            f"Expected sibling helper at {YUBIKEY_HELPER_PATH}",
        )
        yubikey = _load_module("anduinos_yubikey_helper_test", YUBIKEY_HELPER_PATH)
        sudo_path = self.pam_dir / "sudo"
        orig_pam_config = dict(yubikey.PAM_CONFIG)
        try:
            yubikey.PAM_CONFIG["sudo"] = (
                str(sudo_path),
                "/etc/anduinos-yubikey-manager/sudo_u2f_mappings",
            )

            # Order 1: YubiKey first, then Fingerprint
            yubikey.ensure_pam("sudo", True)
            pam_sync.sync_service(
                self.pam_dir, "sudo", enable=True, vendor_pam_dir=self.vendor_dir
            )
            text = sudo_path.read_text(encoding="utf-8")
            self.assertIn("# Managed by anduinos-yubikey-manager (sudo)", text)
            self.assertIn("pam_u2f.so", text)
            self.assertIn(pam_sync.START_MARKER, text)
            self.assertIn(pam_sync.PAM_LINE, text)
            self.assertLess(text.index("pam_u2f.so"), text.index("@include common-auth"))
            self.assertLess(
                text.index("pam_fprintd.so"), text.index("@include common-auth")
            )

            # Removing YubiKey preserves Fingerprint
            yubikey.ensure_pam("sudo", False)
            text = sudo_path.read_text(encoding="utf-8")
            self.assertNotIn("pam_u2f.so", text)
            self.assertIn(pam_sync.START_MARKER, text)
            self.assertIn(pam_sync.PAM_LINE, text)

            # Order 2: Fingerprint already present, then YubiKey enabled
            yubikey.ensure_pam("sudo", True)
            text = sudo_path.read_text(encoding="utf-8")
            self.assertIn("pam_u2f.so", text)
            self.assertIn(pam_sync.PAM_LINE, text)

            # Removing Fingerprint preserves YubiKey
            pam_sync.sync_service(
                self.pam_dir, "sudo", enable=False, vendor_pam_dir=self.vendor_dir
            )
            text = sudo_path.read_text(encoding="utf-8")
            self.assertNotIn(pam_sync.START_MARKER, text)
            self.assertNotIn("pam_fprintd.so", text)
            self.assertIn("# Managed by anduinos-yubikey-manager (sudo)", text)
            self.assertIn("pam_u2f.so", text)

            # Removing YubiKey restores byte-for-byte original sudo
            yubikey.ensure_pam("sudo", False)
            self.assertEqual(sudo_path.read_text(encoding="utf-8"), SAMPLE_SUDO)
        finally:
            yubikey.PAM_CONFIG = orig_pam_config


if __name__ == "__main__":
    unittest.main()
