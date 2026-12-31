from pathlib import Path
import sys
import subprocess
import unittest
import io
from unittest.mock import MagicMock, Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from anduinos_driver_center.app import DriverCenterWindow, _command_output_summary  # noqa: E402
from anduinos_driver_center import app
from anduinos_driver_center.recovery import RecoveryState
from anduinos_driver_center.core import PackageState
from anduinos_secureboot.model import DkmsState, SecureBootState, SecureBootStatus


class AppTests(unittest.TestCase):
    def test_recovery_disk_confirmation_defaults_to_cancel_and_sends_only_the_approved_plan(self):
        import json
        plan = dict(disk="/dev/vda", swap="/dev/vda2", new_device="/dev/vda4",
                    swap_bytes=512 * 1024 * 1024, remaining_bytes=256 * 1024 * 1024)
        state = RecoveryState(False, (), PackageState("anduinos-recovery-env", False, None),
                              None, False, False, {"reason": "ready", "plan": plan})
        window, button = Mock(_operation_running=False), Mock()
        with patch.object(app.Adw, "MessageDialog") as factory:
            DriverCenterWindow._confirm_recovery_repair(window, button, "prepare", state)
        dialog = factory.return_value
        dialog.set_default_response.assert_called_once_with("cancel")
        dialog.set_close_response.assert_called_once_with("cancel")
        self.assertIn("512", factory.call_args.kwargs["body"])
        self.assertIn("256", factory.call_args.kwargs["body"])
        callback = dialog.connect.call_args.args[1]
        callback(dialog, "cancel")
        window._run_action.assert_not_called()
        callback(dialog, "apply")
        self.assertEqual(window._run_action.call_args.args[1], ["recovery-prepare"])
        self.assertEqual(json.loads(window._run_action.call_args.kwargs["stdin"]), plan)

    def test_scan_builds_navigation_and_restores_selection_without_a_display(self):
        window = Mock()
        window.has_pro_entitlement = True
        window._computer_page = None
        window._selected_page_name = "home"
        rows = []
        window.device_list.append.side_effect = rows.append
        window.device_list.get_row_at_index.side_effect = lambda index: (
            rows[index] if index < len(rows) else None
        )
        window._device_row.side_effect = lambda *args, **kwargs: Mock()
        graphics = Mock(devices=(), intel=None)
        from anduinos_secureboot.identity import IdentityStatus
        from anduinos_secureboot.model import GrubState
        secure_boot = SecureBootState(
            False, True, True, True, "serial", boot_loader="shim", setup_mode=False,
            signing_identity=IdentityStatus(purpose="unified", enrollment="enrolled", key_present=True,
                                            key_valid=True, defaults_ready=True),
            grub=GrubState(installed=True, signature="valid", enrollment="enrolled", deployment="ready", active_chain="trusted"),
        )
        printing = Mock(printers=(), service_running=True, missing_required_packages=(),
                        disabled_printers=())
        xbox = Mock(status=app.XboxStatus.NOT_INSTALLED)

        with patch.object(app, "ComputerPage"), patch.object(app, "create_encryption_page"), \
             patch.object(app, "_", side_effect=lambda text: text):
            result = DriverCenterWindow._apply_scan(
                window, graphics, secure_boot, xbox, DkmsState(), Mock(ready=True), printing,
                RecoveryState(False, (), PackageState("anduinos-recovery-env", False, None),
                              None, False, False),
            )

        self.assertEqual(result, app.GLib.SOURCE_REMOVE)
        self.assertEqual([row.page_name for row in rows], [
            "home", "computer", "audio", "printing", "xbox", "firmware", "secure-boot", "encryption", "recovery",
        ])
        window._device_row.assert_any_call(
            "security-high-symbolic", "Secure Boot", "Disabled",
            section="Firmware & Security", tone=None,
        )
        self.assertEqual(window.stack.add_named.call_count, 9)
        window.device_list.select_row.assert_called_once_with(rows[0])
        window.refresh_button.set_sensitive.assert_called_once_with(True)
        self.assertFalse(window._rebuilding_navigation)

    def test_secure_boot_summary_distinguishes_disabled_from_unprepared(self):
        from dataclasses import replace
        from anduinos_secureboot.identity import IdentityStatus
        from anduinos_secureboot.model import GrubState
        identity = IdentityStatus(purpose="unified", enrollment="enrolled", key_present=True,
                                  key_valid=True, defaults_ready=True)
        ready = SecureBootState(False, True, True, True, "serial", boot_loader="shim", setup_mode=False,
            signing_identity=identity, grub=GrubState(installed=True, signature="valid", enrollment="enrolled", deployment="ready", active_chain="trusted"))
        modules = DkmsState()
        with patch.object(app, "_", side_effect=lambda text: text):
            self.assertEqual(app._secure_boot_summary(ready, modules), (
                "Disabled", "Secure Boot is disabled", "installed-pill"))
            for state, dkms in (
                (replace(ready, setup_mode=True), modules),
                (replace(ready, enrolled=False, signing_identity=replace(identity, enrollment="absent")), modules),
                (replace(ready, boot_loader="grub", grub=replace(ready.grub, deployment="pending")), modules),
                (replace(ready, configuration_present=False, signing_identity=replace(identity, defaults_ready=False)), modules),
                (replace(ready, grub=GrubState()), modules),
                (ready, DkmsState(modules=("driver",), untrusted_modules=("driver",))),
            ):
                with self.subTest(state=state, dkms=dkms):
                    self.assertEqual(app._secure_boot_summary(state, dkms)[0], "Action required")
            enabled = replace(ready, enabled=True, status=SecureBootStatus.ENABLED)
            self.assertEqual(app._secure_boot_summary(enabled, modules)[0], "Trusted")
            self.assertEqual(app._secure_boot_summary(replace(enabled, grub=GrubState()), modules)[0],
                             "Action required")
            self.assertEqual(app._secure_boot_summary(enabled, DkmsState(modules=("driver",), untrusted_modules=("driver",)))[0],
                             "Action required")
            for status, label in ((SecureBootStatus.UNKNOWN, "Unknown"),
                                  (SecureBootStatus.UNSUPPORTED, "Not available")):
                self.assertEqual(app._secure_boot_summary(replace(ready, status=status), modules)[0], label)

    def test_command_line_opens_requested_page_in_new_or_existing_window(self):
        for entitled in (False, True):
            for existing in (False, True):
                for arguments in ([], ["--page", "firmware"], ["--page=firmware"],
                                  ["--page", "secure-boot"], ["--page=secure-boot"],
                                  ["--page", "recovery"], ["--page=recovery"],
                                  ["--page", "encryption"], ["--page=encryption"],
                                  ["--page", "xbox"], ["--page=xbox"]):
                    with self.subTest(entitled=entitled, existing=existing, arguments=arguments):
                        page = arguments[-1].removeprefix("--page=") if arguments else "home"
                        expected = "home" if not entitled and page in {"recovery", "encryption"} else page
                        lic_state = app.SystemLicenseState.PRO_ACTIVATED if entitled else app.SystemLicenseState.COMMUNITY
                        application, command_line = Mock(has_pro_entitlement=entitled, license_state=lic_state), Mock()
                        command_line.get_arguments.return_value = ["driver-center", *arguments,
                                                                  *(["--bypass-payment"] if entitled else [])]
                        with patch.object(app, "DriverCenterWindow") as constructor:
                            window = Mock(has_pro_entitlement=entitled, license_state=lic_state) if existing else constructor.return_value
                            application.get_active_window.return_value = window if existing else None
                            self.assertEqual(app.DriverCenterApplication.do_command_line(application, command_line), 0)
                        if existing:
                            constructor.assert_not_called()
                            window._select_page.assert_called_once_with(expected)
                        else:
                            constructor.assert_called_once_with(application, initial_page=expected,
                                                                has_pro_entitlement=entitled,
                                                                license_state=lic_state)
                        window.present.assert_called_once()

    def test_main_selects_separate_community_and_bypass_sessions(self):
        for entitled in (False, True):
            arguments = ["driver-center"] + (["--bypass-payment"] if entitled else [])
            stderr = io.StringIO()
            with self.subTest(entitled=entitled), patch.object(app.sys, "argv", arguments), \
                 patch.object(app.sys, "stderr", stderr), \
                 patch.object(app.Adw, "init"), patch.object(app, "DriverCenterApplication") as factory:
                app.main()
                factory.assert_called_once_with(bypass_payment=entitled)
                factory.return_value.run.assert_called_once_with(arguments)
            output = stderr.getvalue()
            if entitled:
                self.assertIn("GPL", output)
                self.assertIn("https://www.anduinos.com/pro", output)
            else:
                self.assertEqual(output, "")
        normal, preview = app.DriverCenterApplication(), app.DriverCenterApplication(True)
        self.assertEqual(normal.get_application_id(), app.APP_ID)
        self.assertEqual(preview.get_application_id(), app.APP_ID + ".ProTest")
        self.assertFalse(normal.has_pro_entitlement)
        self.assertTrue(preview.has_pro_entitlement)

    def test_open_firmware_action_opens_new_or_switches_existing_window(self):
        for existing in (False, True):
            with self.subTest(existing=existing):
                lic_state = app.SystemLicenseState.COMMUNITY
                application = Mock(has_pro_entitlement=False, license_state=lic_state)
                with patch.object(app, "DriverCenterWindow") as constructor:
                    window = Mock() if existing else constructor.return_value
                    application.get_active_window.return_value = window if existing else None
                    app.DriverCenterApplication._open_firmware(application, Mock(), None)
                if existing:
                    constructor.assert_not_called()
                    self.assertEqual(window._selected_page_name, "firmware")
                    window._select_page.assert_called_once_with("firmware")
                else:
                    constructor.assert_called_once_with(
                        application,
                        initial_page="firmware",
                        has_pro_entitlement=False,
                        license_state=lic_state,
                    )
                window.present.assert_called_once()

    def test_community_scan_does_not_run_paid_storage_probes(self):
        for entitled in (False, True):
            window = Mock(has_pro_entitlement=entitled, _bypass_payment=entitled,
                          license_state=app.SystemLicenseState.PRO_ACTIVATED if entitled else app.SystemLicenseState.COMMUNITY)
            with self.subTest(entitled=entitled), \
                 patch.object(app, "read_system_license", return_value=Mock(state=app.SystemLicenseState.COMMUNITY, licensed=False)), \
                 patch.object(app, "scan_system", return_value=()) as scan, \
                 patch.object(app, "recovery_state") as recovery, \
                 patch.object(app, "encryption_state") as encryption, \
                 patch.object(app.GLib, "idle_add"), \
                 patch.object(app.threading, "Thread") as thread:
                thread.side_effect = lambda *, target, **kwargs: Mock(start=target)
                app.DriverCenterWindow.refresh(window)
                scan.assert_called_once()
                self.assertEqual(recovery.call_count, int(entitled))
                self.assertEqual(encryption.call_count, int(entitled))

    def test_unknown_page_or_argument_does_not_open_a_window(self):
        for arguments in (["--page"], ["--page=unknown"], ["--unexpected"]):
            with self.subTest(arguments=arguments):
                application, command_line = Mock(), Mock()
                command_line.get_arguments.return_value = ["driver-center", *arguments]
                with patch.object(app, "DriverCenterWindow") as constructor:
                    self.assertNotEqual(app.DriverCenterApplication.do_command_line(application, command_line), 0)
                constructor.assert_not_called()
                application.get_active_window.assert_not_called()
                command_line.printerr.assert_called_once()

    def test_all_package_actions_use_the_guarded_streaming_window(self):
        for action in ("install-xbox", "repair-xbox", "install", "repair-nvidia",
                       "install-recommended", "install-audio", "repair-audio",
                       "install-printing-support", "refresh-driver-info", "update"):
            with self.subTest(action=action):
                window, button = Mock(), Mock()
                DriverCenterWindow._run_action(window, button, [action])
                window._run_update_action.assert_called_once_with(button, [action], None, None, None, None)

    def run_action_result(self, result):
        window = Mock(_operation_running=False)
        button = Mock()
        process = MagicMock()
        process.__enter__.return_value = process
        process.stdout = io.StringIO(result.stdout + result.stderr)
        process.wait.return_value = result.returncode
        with (
            patch("anduinos_driver_center.operation_ui.OperationWindow"),
            patch("anduinos_driver_center.app.subprocess.Popen", return_value=process),
            patch("anduinos_driver_center.app.threading.Thread") as thread,
            patch("anduinos_driver_center.app.GLib.idle_add") as idle,
        ):
            thread.side_effect = lambda *, target, **kwargs: Mock(start=target)
            DriverCenterWindow._run_update_action(window, button, ["repair-nvidia", "nvidia-driver-610-open"])
        return idle.call_args.args[4]

    def test_failure_preserves_stderr_and_stdout(self):
        stdout = "+ apt-get install -y --reinstall nvidia-driver-610-open\n"
        stderr = "E: Unable to correct problems, you have held broken packages.\nDriver operation failed: apt-get exited with status 100\n"
        message = self.run_action_result(subprocess.CompletedProcess([], 1, stdout, stderr))
        self.assertEqual(message, (stdout + stderr).strip())

    def test_failure_preserves_multiline_stdout_without_stderr(self):
        stdout = "The following packages have unmet dependencies:\n nvidia-driver: Depends: unavailable-package\n"
        message = self.run_action_result(subprocess.CompletedProcess([], 1, stdout, ""))
        self.assertEqual(message, stdout.strip())

    def test_failure_preserves_stderr_without_stdout(self):
        message = self.run_action_result(subprocess.CompletedProcess([], 1, "", "Authorization failed\n"))
        self.assertEqual(message, "Authorization failed")

    def test_empty_failure_uses_unknown_error_dialog(self):
        message = self.run_action_result(subprocess.CompletedProcess([], 1, "", ""))
        window = Mock()
        button = Mock()
        DriverCenterWindow._action_done(window, button, "Apply", 1, message)
        window._action_error.assert_called_once_with(app._("unknown error"))
        window.refresh.assert_not_called()
        button.set_sensitive.assert_called_once_with(True)

    def test_success_uses_last_line_of_the_merged_output(self):
        message = self.run_action_result(subprocess.CompletedProcess([], 0, "command output\nDone\n", "warning"))
        self.assertEqual(message, "warning")

    def test_failure_dialog_has_scrollable_copyable_details(self):
        with (
            patch("anduinos_driver_center.app.Adw.MessageDialog") as dialog_type,
            patch("anduinos_driver_center.app.Gtk.TextView") as text_view_type,
            patch("anduinos_driver_center.app._scrolled_window") as scrolled_type,
        ):
            message = "E: Package unavailable\n" + "package details\n" * 200
            DriverCenterWindow._action_error(None, message)
        dialog = dialog_type.return_value
        scroll = dialog.set_extra_child.call_args.args[0]
        self.assertIs(scroll, scrolled_type.return_value)
        details = text_view_type.return_value
        scroll.set_child.assert_called_once_with(details)
        details.get_buffer.return_value.set_text.assert_called_once_with(message)
        self.assertFalse(text_view_type.call_args.kwargs["editable"])
        self.assertFalse(text_view_type.call_args.kwargs["cursor_visible"])
        self.assertEqual(scrolled_type.call_args.kwargs["max_content_height"], 360)
        self.assertNotIn(message, dialog_type.call_args.kwargs["heading"])
        dialog.present.assert_called_once()

    def test_recommended_install_uses_the_ubuntu_drivers_conclusion(self):
        output = """+ apt-get update
Reading package lists... Done
+ ubuntu-drivers install
All the available drivers are already installed.
Driver operation completed successfully.
"""
        self.assertEqual(
            _command_output_summary(output, "+ ubuntu-drivers install"),
            "All the available drivers are already installed.",
        )

    def test_command_summary_requires_the_requested_command_marker(self):
        self.assertIsNone(
            _command_output_summary(
                "Driver operation completed successfully.",
                "+ ubuntu-drivers install",
            )
        )


    def test_system_license_grants_pro_entitlement_without_bypass_flag(self):
        activated = Mock(state=app.SystemLicenseState.PRO_ACTIVATED, licensed=True)
        with patch.object(app, "read_system_license", return_value=activated):
            licensed = app.DriverCenterApplication(bypass_payment=False)
        self.assertEqual(licensed.get_application_id(), app.APP_ID)
        self.assertTrue(licensed.has_pro_entitlement)
        self.assertEqual(licensed.license_state, app.SystemLicenseState.PRO_ACTIVATED)

        community_status = Mock(state=app.SystemLicenseState.COMMUNITY, licensed=False)
        with patch.object(app, "read_system_license", return_value=community_status):
            community = app.DriverCenterApplication(bypass_payment=False)
        self.assertFalse(community.has_pro_entitlement)
        self.assertEqual(community.license_state, app.SystemLicenseState.COMMUNITY)

    def test_open_about_anduinos_launches_aosver(self):
        window = Mock()
        with patch.object(app.Gio.Subprocess, "new") as spawn:
            app.DriverCenterWindow._open_about_anduinos(window)
        spawn.assert_called_once_with(["aosver"], app.Gio.SubprocessFlags.NONE)


    def test_bypass_payment_notice_uses_red_ansi_only_on_color_tty_and_is_localized(self):
        import gettext
        import os

        class TtyStringIO(io.StringIO):
            def isatty(self):
                return True

        tty_stream = TtyStringIO()
        with patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=False):
            os.environ.pop("NO_COLOR", None)
            app._emit_bypass_payment_notice(stream=tty_stream)
        self.assertTrue(tty_stream.getvalue().startswith("\033[1;31m"))
        self.assertTrue(tty_stream.getvalue().endswith("\033[0m\n"))

        no_color_stream = TtyStringIO()
        with patch.dict(os.environ, {"NO_COLOR": "1", "TERM": "xterm-256color"}, clear=False):
            app._emit_bypass_payment_notice(stream=no_color_stream)
        self.assertNotIn("\033[", no_color_stream.getvalue())

        pipe_stream = io.StringIO()
        app._emit_bypass_payment_notice(stream=pipe_stream)
        self.assertNotIn("\033[", pipe_stream.getvalue())

        locale_dir = Path(__file__).resolve().parents[1] / "locale"
        catalog = gettext.translation("anduinos-driver-center", localedir=str(locale_dir), languages=["zh_CN"])
        self.assertEqual(
            catalog.gettext(app._bypass_payment_notice()),
            "朋友，使用这个参数，可以跳过付费，直接使用 AnduinOS 的付费功能，"
            "而且是完全合法的。AnduinOS 本身也尊重 GPL 协议。如果你的生活有困难，"
            "或急需这个功能，你可以这么做。但这会让我们团队无法得到开发的回报。"
            "所以，如果将来你的生活顺利了，请回头再买一份 Pro 版本的授权"
            "（https://www.anduinos.com/pro）。我们非常感谢你选择我们的系统。",
        )

    def test_glass_card_v13_css_compliance(self):
        css = app.GLASS_CARD_CSS
        for forbidden in (
            "overlay-split-view > border",
            "popover > contents",
            "popover > arrow",
            "color-mix(in oklch",
            "--accent-bg-color:",
            "@blue_4",
            "@blue_5",
            "navigation-list",
        ):
            self.assertNotIn(forbidden, css)
        for required in (
            "--sidebar-border-color:",
            "--popover-bg-color:",
            "list.navigation-sidebar",
            "var(--accent-bg-color)",
            "rgb(0 0 0 / 44%)",
            "rgb(15 23 42 / 8%)",
        ):
            self.assertIn(required, css)
        provider = app.Gtk.CssProvider()
        errors = []
        provider.connect("parsing-error", lambda _p, _s, err: errors.append(err.message))
        provider.load_from_data(css.encode("utf-8"))
        self.assertEqual(errors, [])

    def test_firmware_state_changed_preserves_fingerprint_and_displays_on_home(self):
        from anduinos_driver_center.firmware import FirmwareSnapshot

        window = Mock()
        window._firmware_row = None
        window._selected_page_name = "home"
        window.stack.get_child_by_name.side_effect = lambda name: object() if name == "home" else None
        window._graphics_scan = Mock()
        window._secure_boot = Mock()
        window._xbox = Mock()
        window._audio = Mock()
        window._printing = Mock()
        window._dkms = Mock()
        window._recovery = Mock()
        window._encryption = Mock()
        window._fingerprint = Mock()
        window._displays = Mock()
        window._home_page.return_value = Mock()

        DriverCenterWindow._firmware_state_changed(window, FirmwareSnapshot())

        window._home_page.assert_called_once_with(
            window._graphics_scan,
            window._secure_boot,
            window._xbox,
            window._audio,
            window._printing,
            window._dkms,
            window._recovery,
            window._encryption,
            window._fingerprint,
            window._displays,
        )

    def test_recovery_actions_route_to_dedicated_recovery_helper(self):
        for action, expected_helper in (
            ("recovery-prepare", app.RECOVERY_HELPER),
            ("recovery-install", app.RECOVERY_HELPER),
            ("recovery-boot", app.RECOVERY_HELPER),
            ("install-xbox", app.HELPER),
        ):
            with self.subTest(action=action):
                window = Mock(_operation_running=False)
                button = Mock()
                process = MagicMock()
                process.__enter__.return_value = process
                process.stdout = io.StringIO("ok\n")
                process.wait.return_value = 0
                with (
                    patch("anduinos_driver_center.operation_ui.OperationWindow"),
                    patch("anduinos_driver_center.app.subprocess.Popen", return_value=process) as popen,
                    patch("anduinos_driver_center.app.threading.Thread") as thread,
                    patch("anduinos_driver_center.app.GLib.idle_add"),
                ):
                    thread.side_effect = lambda *, target, **kwargs: Mock(start=target)
                    DriverCenterWindow._run_update_action(window, button, [action])
                self.assertEqual(popen.call_args.args[0], ["pkexec", expected_helper, action])


if __name__ == "__main__":
    unittest.main()
