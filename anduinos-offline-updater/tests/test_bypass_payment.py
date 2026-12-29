"""Unit tests for --bypass-payment and GPL notice in anduinos-offline-updater."""
from __future__ import annotations

import io
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from anduinos_offline_updater import cli, license_gate, privileged


class FakeTty(io.StringIO):
    def isatty(self) -> bool:
        return True


class BypassPaymentTests(unittest.TestCase):
    def test_emit_notice_plain_tty_and_no_color(self) -> None:
        plain = io.StringIO()
        license_gate.emit_bypass_payment_notice(plain)
        self.assertIn("https://www.anduinos.com/pro", plain.getvalue())
        self.assertIn("GPL", plain.getvalue())
        self.assertNotIn("\033[1;31m", plain.getvalue())

        tty = FakeTty()
        with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=False):
            os.environ.pop("NO_COLOR", None)
            license_gate.emit_bypass_payment_notice(tty)
        self.assertTrue(tty.getvalue().startswith("\033[1;31m"))
        self.assertTrue(tty.getvalue().endswith("\033[0m\n"))

        tty_nocolor = FakeTty()
        with mock.patch.dict(os.environ, {"NO_COLOR": "1", "TERM": "xterm-256color"}, clear=False):
            license_gate.emit_bypass_payment_notice(tty_nocolor)
        self.assertNotIn("\033[1;31m", tty_nocolor.getvalue())

    def test_license_gate_bypass_payment_unlocks_both_layers(self) -> None:
        fake_unlicensed = mock.Mock(licensed=False)
        with mock.patch.object(license_gate, "_read_system_license", return_value=fake_unlicensed):
            self.assertFalse(license_gate.is_pro_activated())
            self.assertTrue(license_gate.is_pro_activated(bypass_payment=True))
            license_gate.require_pro_license_exact(bypass_payment=True)

    def test_cli_gui_and_helper_forward_bypass_payment(self) -> None:
        err = io.StringIO()
        with mock.patch("sys.stderr", err), \
             mock.patch("anduinos_offline_updater.gui.main", return_value=0) as m_gui:
            rc = cli.main(["--bypass-payment"])
        self.assertEqual(rc, 0)
        self.assertIn("https://www.anduinos.com/pro", err.getvalue())
        m_gui.assert_called_once_with(bypass_payment=True)

        # Privileged helper accepts --bypass-payment and forwards to require_pro_license_exact
        out = io.StringIO()
        with mock.patch("os.geteuid", return_value=0), \
             mock.patch.object(privileged, "require_pro_license_exact") as m_req, \
             mock.patch.object(privileged.jobs, "start", return_value={"state": "complete"}) as m_start, \
             mock.patch("sys.stdout", out):
            rc2 = privileged.main(["start", "abc", "deadbeef", "--bypass-payment"])
        self.assertEqual(rc2, 0)
        m_req.assert_called_once_with(bypass_payment=True)
        m_start.assert_called_once_with("abc", "deadbeef", 0, bypass_payment=True)


if __name__ == "__main__":
    unittest.main()
