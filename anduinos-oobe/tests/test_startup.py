import importlib.machinery
import io
import os
import pathlib
import sys
import unittest
from unittest import mock


SCRIPT = pathlib.Path(__file__).parents[1] / "assets" / "anduinos-oobe"
oobe = importlib.machinery.SourceFileLoader(
    "anduinos_oobe_startup", str(SCRIPT)
).load_module()


class _TtyStringIO(io.StringIO):
    def isatty(self):
        return True


class StartupTests(unittest.TestCase):
    def test_live_detection_requires_the_dracut_runtime_contract(self):
        with (
            mock.patch.object(
                oobe.os.path,
                "isfile",
                side_effect=lambda path: path in {
                    "/run/anduinos-live/environment",
                    "/run/anduinos-live/rootfs.squashfs",
                },
            ),
            mock.patch.object(oobe.os.path, "isdir", return_value=True),
        ):
            self.assertTrue(oobe.is_live_environment())

        with mock.patch.object(oobe.os.path, "isfile", return_value=False):
            self.assertFalse(oobe.is_live_environment())

    def test_bypass_payment_notice_uses_red_ansi_on_tty_and_plain_otherwise(self):
        tty_buf = _TtyStringIO()
        with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=False):
            os.environ.pop("NO_COLOR", None)
            oobe._emit_bypass_payment_notice(stream=tty_buf)
        tty_out = tty_buf.getvalue()
        self.assertTrue(tty_out.startswith("\033[1;31m"))
        self.assertTrue(tty_out.endswith("\033[0m\n"))
        self.assertIn("https://www.anduinos.com/pro", tty_out)

        plain_buf = io.StringIO()
        oobe._emit_bypass_payment_notice(stream=plain_buf)
        plain_out = plain_buf.getvalue()
        self.assertNotIn("\033[", plain_out)
        self.assertIn("https://www.anduinos.com/pro", plain_out)

        no_color_buf = _TtyStringIO()
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}, clear=False):
            oobe._emit_bypass_payment_notice(stream=no_color_buf)
        self.assertNotIn("\033[", no_color_buf.getvalue())

    def test_main_handles_bypass_payment_flag_and_strips_it(self):
        created = {}

        class FakeApp:
            def __init__(self, bypass_payment=False):
                created["bypass_payment"] = bypass_payment
                self.is_oobe = False

            def run(self, argv):
                created["run_argv"] = argv
                created["sys_argv"] = list(sys.argv)
                return 0

        with (
            mock.patch.object(sys, "argv", ["anduinos-oobe", "--bypass-payment"]),
            mock.patch.object(oobe, "_emit_bypass_payment_notice") as emit_mock,
            mock.patch.object(oobe, "OobeApp", FakeApp),
        ):
            rc = oobe.main()

        self.assertEqual(rc, 0)
        emit_mock.assert_called_once()
        self.assertTrue(created["bypass_payment"])
        self.assertEqual(created["sys_argv"], ["anduinos-oobe"])

    def test_force_edition_standard_downgrades_oobe_preview_only(self):
        import types

        oobe_shell = oobe._oobe_shell
        pro_status = mock.Mock(is_pro_edition=True, licensed=True)
        std_status = mock.Mock(is_pro_edition=False, licensed=False)

        fake_pkg = types.ModuleType("anduinos_license")
        fake_state = types.ModuleType("anduinos_license.state")
        fake_state.read_system_license = mock.Mock(return_value=pro_status)
        fake_pkg.state = fake_state

        with mock.patch.dict(
            sys.modules,
            {"anduinos_license": fake_pkg, "anduinos_license.state": fake_state},
        ):
            for val in ("standard", "STANDARD", " community "):
                with mock.patch.dict(os.environ, {"ANDUINOS_FORCE_EDITION": val}, clear=False):
                    self.assertTrue(oobe_shell.is_forced_standard_edition())
                    self.assertFalse(oobe_shell.detect_pro_edition())

            with mock.patch.dict(os.environ, {"ANDUINOS_FORCE_EDITION": ""}, clear=False):
                self.assertFalse(oobe_shell.is_forced_standard_edition())
                self.assertTrue(oobe_shell.detect_pro_edition())

            # Security guard: ANDUINOS_FORCE_EDITION=pro must NEVER spoof Pro entitlement
            fake_state.read_system_license.return_value = std_status
            with mock.patch.dict(os.environ, {"ANDUINOS_FORCE_EDITION": "pro"}, clear=False):
                self.assertFalse(oobe_shell.is_forced_standard_edition())
                self.assertFalse(oobe_shell.detect_pro_edition())


if __name__ == "__main__":
    unittest.main()
