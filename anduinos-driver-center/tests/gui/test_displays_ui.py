"""GTK4/Adwaita GUI tests for the Driver Center Displays tab and Overview health check."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT.parent / "anduinos-secureboot-toolkit" / "src"))

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, GLib, Gtk

from anduinos_driver_center import app as dc_app
from anduinos_driver_center.core import (
    AudioState,
    GraphicsScan,
    PackageState,
    PrintingState,
    XboxState,
    XboxStatus,
)
from anduinos_driver_center.displays import DisplayInfo, DisplaysState
from anduinos_driver_center.encryption import EncryptionState
from anduinos_driver_center.fingerprint import FingerprintState
from anduinos_driver_center.recovery import RecoveryState
from anduinos_secureboot.identity import IdentityStatus
from anduinos_secureboot.model import DkmsState, GrubState, SecureBootState


def _flush() -> None:
    ctx = GLib.MainContext.default()
    while ctx.pending():
        ctx.iteration(False)


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


def _ready_sb() -> SecureBootState:
    return SecureBootState(
        False, True, True, True, "serial", boot_loader="shim", setup_mode=False,
        signing_identity=IdentityStatus(
            purpose="unified", enrollment="enrolled",
            key_present=True, key_valid=True, defaults_ready=True,
        ),
        grub=GrubState(
            installed=True, signature="valid", enrollment="enrolled",
            deployment="ready", active_chain="trusted",
        ),
    )


class DisplaysUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Gtk.init()
        Adw.init()
        try:
            gi.require_version("Fwupd", "2.0")
            from gi.repository import Fwupd  # noqa: F401
        except (ValueError, ImportError, RuntimeError):
            cls._fwupd_patcher = patch("anduinos_driver_center.firmware._fwupd_bindings")
            mock = cls._fwupd_patcher.start()
            mock.return_value.Client.new.return_value = Mock()
        cls.app = Adw.Application(
            application_id="com.anduinos.DriverCenter.DisplaysUiTest",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        cls.app.register(None)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "_fwupd_patcher"):
            cls._fwupd_patcher.stop()

    def _make_window(self, displays: DisplaysState) -> dc_app.DriverCenterWindow:
        with patch.object(dc_app.DriverCenterWindow, "refresh"), \
                patch.object(dc_app.FirmwareManager, "start"), \
                patch.object(dc_app.ComputerPage, "reload"):
            win = dc_app.DriverCenterWindow(self.app, has_pro_entitlement=False)
        self.addCleanup(win.destroy)
        win._apply_scan(
            GraphicsScan(),
            _ready_sb(),
            XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False),
            DkmsState(),
            AudioState(
                PackageState("firmware-sof-anduinos", True, "1"),
                PackageState("alsa-ucm-conf-anduinos", True, "1"),
                True, True, (), (),
            ),
            PrintingState(True, True, (), (), None, (), (), (), ()),
            RecoveryState(None, (), PackageState("anduinos-recovery-env", False, None), None, None, None),
            EncryptionState(),
            FingerprintState(),
            displays,
        )
        _flush()
        return win

    def test_warning_display_appears_in_overview_hero_and_displays_tab(self) -> None:
        d = DisplayInfo(
            connector="DP-1",
            display_name='Philips & Sons <27">',
            product="27M2N6500P",
            width=2560,
            height=1440,
            current_refresh_hz=60.0,
            max_refresh_hz=280.0,
            is_primary=True,
            vrr_supported=True,
            min_refresh_hz=48,
            hdr_supported=True,
            supported_refresh_rates=(280.0, 240.0, 120.0, 60.0),
        )
        win = self._make_window(DisplaysState(displays=(d,), available=True))
        home = win.stack.get_child_by_name("home")
        home_texts = [w.get_label() for w in _walk(home) if isinstance(w, Gtk.Label)]
        self.assertTrue(any("280 Hz" in t and "60 Hz" in t for t in home_texts))

        win._select_page("displays")
        _flush()
        self.assertEqual(win.stack.get_visible_child_name(), "displays")
        page = win.stack.get_child_by_name("displays")
        page_texts = [w.get_label() for w in _walk(page) if isinstance(w, Gtk.Label)]
        self.assertTrue(any("60 Hz" in t for t in page_texts))
        self.assertTrue(any("280 Hz" in t for t in page_texts))

    def test_healthy_120hz_display_has_no_overview_warning(self) -> None:
        d = DisplayInfo(
            connector="DP-1",
            display_name="Philips 27M2N6500P",
            product="27M2N6500P",
            width=2560,
            height=1440,
            current_refresh_hz=120.0,
            max_refresh_hz=280.0,
            is_primary=True,
        )
        win = self._make_window(DisplaysState(displays=(d,), available=True))
        home = win.stack.get_child_by_name("home")
        home_texts = [w.get_label() for w in _walk(home) if isinstance(w, Gtk.Label)]
        self.assertTrue(any("All Systems Ready" in t for t in home_texts))
        self.assertIsNotNone(win.stack.get_child_by_name("displays"))


if __name__ == "__main__":
    unittest.main()
