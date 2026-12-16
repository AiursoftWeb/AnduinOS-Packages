import importlib.machinery
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock


def load_helper():
    loader = importlib.machinery.SourceFileLoader("yubikey_helper", "data/helper")
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.helper = load_helper()
        self.helper.SUDOERS_DIR = str(self.root / "sudoers.d")
        self.helper.MANAGED_SUDOERS = str(
            self.root / "sudoers.d" / "90-anduinos-passwordless-admin"
        )
        self.helper.SUDO_STATE = str(
            self.root / "var/lib/anduinos-passwordless-sudo/users"
        )
        self.helper.METADATA = str(self.root / "enrollments.json")
        Path(self.helper.SUDOERS_DIR).mkdir()
        gdm_pam = self.root / "gdm-password"
        sudo_pam = self.root / "sudo"
        gdm_pam.write_text("@include common-auth\n", encoding="utf-8")
        sudo_pam.write_text("@include common-auth\n", encoding="utf-8")
        self.helper.PAM_CONFIG = {
            "gdm": (str(gdm_pam), str(self.root / "gdm-mappings")),
            "sudo": (str(sudo_pam), str(self.root / "sudo-mappings")),
        }
        self.helper.validate_sudoers = lambda: None
        self.helper.validate_user = lambda _username: None
        self.helper.has_usable_password = lambda _username: True

    def tearDown(self):
        self.temp.cleanup()

    def test_disable_removes_only_users_unconditional_rules(self):
        legacy = Path(self.helper.SUDOERS_DIR) / "legacy"
        legacy.write_text(
            "alice ALL=(ALL) NOPASSWD:ALL\n"
            "alice ALL=(ALL:ALL) NOPASSWD: /usr/bin/apt\n"
            "bob ALL=(ALL:ALL) NOPASSWD: ALL\n",
            encoding="utf-8",
        )
        metadata = {"enrollments": [], "passwordless_sudo_users": ["alice"]}

        self.helper.set_passwordless_sudo("alice", False, metadata)

        self.assertEqual(
            legacy.read_text(encoding="utf-8"),
            "alice ALL=(ALL:ALL) NOPASSWD: /usr/bin/apt\n"
            "bob ALL=(ALL:ALL) NOPASSWD: ALL\n",
        )
        self.assertEqual(metadata["passwordless_sudo_users"], ["bob"])
        self.assertEqual(Path(self.helper.SUDO_STATE).read_text(), "bob\n")

    def test_enable_writes_a_visudo_compatible_dropin_shape(self):
        metadata = {"enrollments": []}
        self.helper.set_passwordless_sudo("alice", True, metadata)
        managed = Path(self.helper.MANAGED_SUDOERS)
        self.assertEqual(
            managed.read_text(encoding="utf-8"),
            "alice ALL=(ALL:ALL) NOPASSWD: ALL\n",
        )
        self.assertEqual(managed.stat().st_mode & 0o777, 0o440)
        self.assertEqual(metadata["passwordless_sudo_users"], ["alice"])
        self.assertEqual(Path(self.helper.SUDO_STATE).read_text(), "alice\n")

    def test_enable_preserves_another_managed_user(self):
        managed = Path(self.helper.MANAGED_SUDOERS)
        managed.write_text(
            "bob ALL=(ALL:ALL) NOPASSWD: ALL\n",
            encoding="utf-8",
        )
        metadata = {"enrollments": [], "passwordless_sudo_users": ["bob"]}

        self.helper.set_passwordless_sudo("alice", True, metadata)

        self.assertEqual(
            managed.read_text(encoding="utf-8"),
            "alice ALL=(ALL:ALL) NOPASSWD: ALL\n"
            "bob ALL=(ALL:ALL) NOPASSWD: ALL\n",
        )
        self.assertEqual(
            metadata["passwordless_sudo_users"],
            ["alice", "bob"],
        )
        self.assertEqual(
            Path(self.helper.SUDO_STATE).read_text(),
            "alice\nbob\n",
        )

    def test_installer_policy_is_visible_and_can_be_disabled(self):
        managed = Path(self.helper.MANAGED_SUDOERS)
        managed.write_text(
            "alice ALL=(ALL:ALL) NOPASSWD: ALL\n",
            encoding="utf-8",
        )
        metadata = {"enrollments": [], "passwordless_sudo_users": []}

        self.helper.repair_integrations(metadata)
        self.assertEqual(metadata["passwordless_sudo_users"], ["alice"])
        self.assertEqual(Path(self.helper.SUDO_STATE).read_text(), "alice\n")

        self.helper.set_passwordless_sudo("alice", False, metadata)
        self.assertEqual(managed.read_text(), "")
        self.assertEqual(metadata["passwordless_sudo_users"], [])
        self.assertEqual(Path(self.helper.SUDO_STATE).read_text(), "")

    def test_state_ignores_dropins_that_sudo_ignores(self):
        ignored = Path(self.helper.SUDOERS_DIR) / "editor.backup"
        ignored.write_text(
            "alice ALL=(ALL:ALL) NOPASSWD: ALL\n",
            encoding="utf-8",
        )
        effective = Path(self.helper.SUDOERS_DIR) / "local-admins"
        effective.write_text(
            "bob ALL=(ALL:ALL) NOPASSWD: ALL\n",
            encoding="utf-8",
        )

        self.assertEqual(
            self.helper.read_effective_passwordless_users(), ["bob"]
        )

    def test_failed_validation_restores_shared_policy_and_state(self):
        managed = Path(self.helper.MANAGED_SUDOERS)
        managed.write_text(
            "bob ALL=(ALL:ALL) NOPASSWD: ALL\n",
            encoding="utf-8",
        )
        managed.chmod(0o440)
        state = Path(self.helper.SUDO_STATE)
        state.parent.mkdir(parents=True)
        state.write_text("bob\n", encoding="utf-8")
        state.chmod(0o644)
        checks = 0

        def reject_changed_policy():
            nonlocal checks
            checks += 1
            if checks == 2:
                raise RuntimeError("visudo rejected changed policy")

        self.helper.validate_sudoers = reject_changed_policy
        metadata = {"enrollments": [], "passwordless_sudo_users": ["bob"]}

        with self.assertRaisesRegex(RuntimeError, "visudo rejected"):
            self.helper.set_passwordless_sudo("alice", True, metadata)

        self.assertEqual(
            managed.read_text(), "bob ALL=(ALL:ALL) NOPASSWD: ALL\n"
        )
        self.assertEqual(managed.stat().st_mode & 0o777, 0o440)
        self.assertEqual(state.read_text(), "bob\n")
        self.assertEqual(state.stat().st_mode & 0o777, 0o644)

    def test_shared_policy_symlink_is_rejected_without_touching_target(self):
        victim = self.root / "victim"
        victim.write_text("keep\n", encoding="utf-8")
        Path(self.helper.MANAGED_SUDOERS).symlink_to(victim)
        metadata = {"enrollments": [], "passwordless_sudo_users": []}

        with self.assertRaises(SystemExit):
            self.helper.set_passwordless_sudo("alice", True, metadata)

        self.assertEqual(victim.read_text(), "keep\n")
        self.assertTrue(Path(self.helper.MANAGED_SUDOERS).is_symlink())

    def test_repair_rebuilds_mappings_and_pam_from_metadata(self):
        gdm_pam = self.root / "gdm-password"
        sudo_pam = self.root / "sudo"
        gdm_mapping = self.root / "gdm-mappings"
        sudo_mapping = self.root / "sudo-mappings"
        gdm_pam.write_text("@include common-auth\n", encoding="utf-8")
        sudo_pam.write_text("@include common-auth\n", encoding="utf-8")
        self.helper.PAM_CONFIG = {
            "gdm": (str(gdm_pam), str(gdm_mapping)),
            "sudo": (str(sudo_pam), str(sudo_mapping)),
        }
        self.helper.validate_common = lambda _username, _serial: None
        credential = "A" * 40 + ",B"
        metadata = {
            "enrollments": [
                {
                    "username": "alice",
                    "serial": "1234",
                    "purpose": "gdm",
                    "credential": credential,
                },
                {
                    "username": "alice",
                    "serial": "1234",
                    "purpose": "sudo",
                    "credential": credential,
                },
            ]
        }

        self.helper.repair_integrations(metadata)

        self.assertEqual(gdm_mapping.read_text(), f"alice:{credential}\n")
        self.assertEqual(sudo_mapping.read_text(), f"alice:{credential}\n")
        self.assertIn(
            "# Managed by anduinos-yubikey-manager (gdm)",
            gdm_pam.read_text(),
        )
        self.assertIn(
            "# Managed by anduinos-yubikey-manager (sudo)",
            sudo_pam.read_text(),
        )

    @mock.patch("subprocess.run")
    def test_install_git_uses_a_fixed_noninteractive_apt_command(self, run):
        run.return_value = mock.Mock(returncode=0, stdout="")

        self.helper.install_git()

        args, kwargs = run.call_args
        self.assertEqual(args[0], ["/usr/bin/apt-get", "install", "-y", "git"])
        self.assertEqual(kwargs["env"]["DEBIAN_FRONTEND"], "noninteractive")
        self.assertEqual(kwargs["stderr"], self.helper.subprocess.STDOUT)

    @mock.patch("subprocess.run")
    def test_install_git_reports_apt_output_on_failure(self, run):
        run.return_value = mock.Mock(returncode=100, stdout="apt-get details")
        self.helper.fail = mock.Mock(side_effect=RuntimeError)

        with self.assertRaises(RuntimeError):
            self.helper.install_git()

        self.helper.fail.assert_called_once_with("apt-get details")


    def test_gdm_modes_generate_expected_pam_blocks_and_positions(self):
        gdm_pam = Path(self.helper.PAM_CONFIG["gdm"][0])
        gdm_pam.write_text(
            "#%PAM-1.0\n"
            "# Comment mentioning common-auth should be ignored\n"
            "auth requisite pam_nologin.so\n"
            "@include common-auth\n"
            "auth optional pam_gnome_keyring.so\n"
            "# Administrator-managed U2F rule\n"
            "auth sufficient pam_u2f.so authfile=/etc/admin-keys\n",
            encoding="utf-8",
        )
        metadata = {
            "enrollments": [
                {
                    "username": "alice",
                    "serial": "1234",
                    "purpose": "gdm",
                    "credential": "A" * 40 + ",B",
                }
            ]
        }

        self.helper.set_gdm_mode("lockscreen-only", metadata)
        lines = gdm_pam.read_text(encoding="utf-8").splitlines()
        self.assertEqual(metadata["gdm_mode"], "lockscreen-only")
        start = lines.index("# Managed by anduinos-yubikey-manager (gdm)")
        end = lines.index("# End managed by anduinos-yubikey-manager (gdm)")
        common = lines.index("@include common-auth")
        self.assertLess(end, common)
        block = lines[start + 1 : end]
        self.assertEqual(len(block), 2)
        self.assertIn("pam_exec.so quiet seteuid", block[0])
        self.assertIn("pam-session-locked", block[0])
        self.assertIn("auth sufficient pam_u2f.so", block[1])
        self.assertNotIn("nouserok", block[1])
        self.assertIn("auth sufficient pam_u2f.so authfile=/etc/admin-keys", lines)

        self.helper.set_gdm_mode("two-factor", metadata)
        lines = gdm_pam.read_text(encoding="utf-8").splitlines()
        self.assertEqual(metadata["gdm_mode"], "two-factor")
        start = lines.index("# Managed by anduinos-yubikey-manager (gdm)")
        end = lines.index("# End managed by anduinos-yubikey-manager (gdm)")
        common = lines.index("@include common-auth")
        keyring = lines.index("auth optional pam_gnome_keyring.so")
        self.assertEqual(start, common + 1)
        self.assertLess(end, keyring)
        block = lines[start + 1 : end]
        self.assertEqual(len(block), 1)
        self.assertIn("auth required pam_u2f.so", block[0])
        self.assertIn("nouserok", block[0])
        self.assertNotIn("pam-session-locked", gdm_pam.read_text(encoding="utf-8"))
        self.assertIn("auth sufficient pam_u2f.so authfile=/etc/admin-keys", lines)

        self.helper.set_gdm_mode("passwordless", metadata)
        lines = gdm_pam.read_text(encoding="utf-8").splitlines()
        self.assertEqual(metadata["gdm_mode"], "passwordless")
        start = lines.index("# Managed by anduinos-yubikey-manager (gdm)")
        end = lines.index("# End managed by anduinos-yubikey-manager (gdm)")
        common = lines.index("@include common-auth")
        self.assertLess(end, common)
        block = lines[start + 1 : end]
        self.assertEqual(len(block), 1)
        self.assertIn("auth sufficient pam_u2f.so", block[0])
        self.assertNotIn("nouserok", block[0])
        self.assertIn("auth sufficient pam_u2f.so authfile=/etc/admin-keys", lines)

    def test_set_gdm_mode_without_enrollments_only_persists_preference(self):
        gdm_pam = Path(self.helper.PAM_CONFIG["gdm"][0])
        metadata = {"enrollments": []}

        self.helper.set_gdm_mode("two-factor", metadata)

        self.assertEqual(metadata["gdm_mode"], "two-factor")
        self.assertEqual(gdm_pam.read_text(encoding="utf-8"), "@include common-auth\n")

    def test_set_gdm_mode_rejects_password_modes_for_passwordless_accounts(self):
        self.helper.has_usable_password = lambda _username: False
        metadata = {
            "enrollments": [
                {
                    "username": "alice",
                    "serial": "1234",
                    "purpose": "gdm",
                    "credential": "A" * 40 + ",B",
                }
            ]
        }
        for mode in ("lockscreen-only", "two-factor"):
            with self.subTest(mode=mode):
                with self.assertRaises(SystemExit):
                    self.helper.set_gdm_mode(mode, metadata)

    def test_repair_migrates_legacy_gdm_and_protects_passwordless_accounts(self):
        gdm_pam = Path(self.helper.PAM_CONFIG["gdm"][0])
        gdm_pam.write_text(
            "# Managed by anduinos-yubikey-manager (gdm)\n"
            "auth sufficient pam_u2f.so authfile=/old/path cue\n"
            "@include common-auth\n",
            encoding="utf-8",
        )
        self.helper.validate_common = lambda _username, _serial: None
        credential = "A" * 40 + ",B"
        metadata = {
            "enrollments": [
                {
                    "username": "alice",
                    "serial": "1234",
                    "purpose": "gdm",
                    "credential": credential,
                }
            ]
        }

        self.helper.repair_integrations(metadata)
        self.assertEqual(metadata["gdm_mode"], "lockscreen-only")
        gdm_text = gdm_pam.read_text(encoding="utf-8")
        self.assertIn("pam-session-locked", gdm_text)
        self.assertNotIn("/old/path", gdm_text)

        # Account without usable password preserves passwordless on upgrade.
        self.helper.has_usable_password = lambda _username: False
        legacy_nopass = {
            "enrollments": [
                {
                    "username": "alice",
                    "serial": "1234",
                    "purpose": "gdm",
                    "credential": credential,
                }
            ]
        }
        self.helper.repair_integrations(legacy_nopass)
        self.assertEqual(legacy_nopass["gdm_mode"], "passwordless")
        self.assertNotIn("pam-session-locked", gdm_pam.read_text(encoding="utf-8"))


def load_session_locked():
    loader = importlib.machinery.SourceFileLoader(
        "yubikey_session_locked", "data/pam-session-locked"
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class PamSessionLockedTests(unittest.TestCase):
    def setUp(self):
        self.check = load_session_locked()

    def test_parses_systemd_session_ids_for_target_user_only(self):
        listing = (
            " 10 1003 lily seat0 6911   user    tty2 yes 24h ago\n"
            " 11 1003 lily -     7333   manager -    no  -\n"
            "267 1000 cici -     301315 user    -    no  -\n"
            "-bad 1003 lily -    9999   user    -    no  -\n"
        )
        self.assertEqual(self.check.parse_session_ids(listing, "lily"), ["10", "11"])
        self.assertEqual(self.check.parse_session_ids(listing, "cici"), ["267"])
        self.assertEqual(self.check.parse_session_ids(listing, "bob"), [])

    def test_identifies_locked_graphical_user_sessions_only(self):
        base = {
            "Name": "lily",
            "Class": "user",
            "Type": "wayland",
            "State": "active",
            "LockedHint": "yes",
        }
        self.assertTrue(self.check.is_locked_graphical_session(base, "lily"))
        self.assertTrue(
            self.check.is_locked_graphical_session(
                {**base, "Type": "x11", "State": "online"}, "lily"
            )
        )
        for overrides in (
            {"LockedHint": "no"},
            {"Class": "manager"},
            {"Class": "greeter"},
            {"Type": "tty"},
            {"Type": "unspecified"},
            {"State": "closing"},
            {"Name": "other"},
        ):
            with self.subTest(overrides=overrides):
                self.assertFalse(
                    self.check.is_locked_graphical_session({**base, **overrides}, "lily")
                )

    def test_fails_closed_when_username_invalid_or_loginctl_unavailable(self):
        self.assertFalse(self.check.user_has_locked_session(""))
        self.assertFalse(self.check.user_has_locked_session("../root"))
        with mock.patch.object(self.check, "loginctl_binary", return_value=None):
            self.assertFalse(self.check.user_has_locked_session("lily"))

    def test_returns_true_when_loginctl_reports_locked_wayland_session(self):
        listing = (
            " 10 1003 lily seat0 6911   user    tty2 yes 24h ago\n"
            " 11 1003 lily -     7333   manager -    no  -\n"
        )
        responses = [
            listing,
            "Name=lily\nType=wayland\nClass=user\nState=active\nLockedHint=yes\n",
        ]
        with mock.patch.object(
            self.check, "loginctl_binary", return_value="/usr/bin/loginctl"
        ), mock.patch.object(self.check, "run_loginctl", side_effect=responses):
            self.assertTrue(self.check.user_has_locked_session("lily"))


if __name__ == "__main__":
    unittest.main()
