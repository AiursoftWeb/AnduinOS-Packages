"""GTK4/Adwaita GUI tests for bare-metal GPU llvmpipe software rendering warning (#2970)."""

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
    DeviceKind,
    DriverOption,
    GraphicsScan,
    HardwareDevice,
    PackageState,
    PrintingState,
    SoftwareRenderingState,
    XboxState,
    XboxStatus,
)
from anduinos_driver_center.displays import DisplaysState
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


class SoftwareRenderingUiTests(unittest.TestCase):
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
            application_id="com.anduinos.DriverCenter.SoftwareRenderingUiTest",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        cls.app.register(None)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "_fwupd_patcher"):
            cls._fwupd_patcher.stop()

    def _make_window(self, graphics: GraphicsScan) -> dc_app.DriverCenterWindow:
        with patch.object(dc_app.DriverCenterWindow, "refresh"), \
                patch.object(dc_app.FirmwareManager, "start"), \
                patch.object(dc_app.ComputerPage, "reload"):
            win = dc_app.DriverCenterWindow(self.app, has_pro_entitlement=False)
        self.addCleanup(win.destroy)
        win._apply_scan(
            graphics,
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
            DisplaysState(),
        )
        _flush()
        return win

    def test_bare_metal_llvmpipe_warning_appears_on_home_and_jumps_to_gpu_page(self) -> None:
        gpu = HardwareDevice(
            identifier="/sys/devices/pci0000:00/0000:00:01.0/0000:01:00.0",
            vendor="NVIDIA Corporation",
            model="GeForce RTX 4070",
            kind=DeviceKind.GRAPHICS,
            options=(
                DriverOption(
                    package="nvidia-driver-570-open",
                    description="NVIDIA open kernel driver",
                    recommended=True,
                    installed=False,
                ),
            ),
        )
        scan = GraphicsScan(
            devices=(gpu,),
            software_rendering=SoftwareRenderingState(
                active=True,
                renderer="llvmpipe (LLVM 22.1.2, 256 bits)",
                virtualized=False,
            ),
        )
        win = self._make_window(scan)
        home = win.stack.get_child_by_name("home")
        home_texts = [w.get_label() for w in _walk(home) if isinstance(w, Gtk.Label)]
        self.assertTrue(any("Graphics acceleration unavailable" in t for t in home_texts))
        self.assertTrue(any("llvmpipe (LLVM 22.1.2, 256 bits)" in t for t in home_texts))

        cta = next(
            (w for w in _walk(home) if isinstance(w, Gtk.Button) and w.get_label() == "Open graphics drivers"),
            None,
        )
        self.assertIsNotNone(cta)
        assert cta is not None
        cta.emit("clicked")
        _flush()
        self.assertEqual(win.stack.get_visible_child_name(), "graphics-0")

        gpu_page = win.stack.get_child_by_name("graphics-0")
        banners = [w for w in _walk(gpu_page) if isinstance(w, Adw.Banner)]
        self.assertTrue(any("llvmpipe (LLVM 22.1.2, 256 bits)" in b.get_title() for b in banners))

    def test_virtual_machine_or_hardware_gpu_shows_no_llvmpipe_warning(self) -> None:
        for sw in (
            SoftwareRenderingState(active=False, virtualized=True, virtualization="kvm"),
            SoftwareRenderingState(active=False, renderer="NVIDIA GeForce RTX 4090/PCIe/SSE2", virtualized=False),
        ):
            with self.subTest(sw=sw):
                win = self._make_window(GraphicsScan(software_rendering=sw))
                home = win.stack.get_child_by_name("home")
                home_texts = [w.get_label() for w in _walk(home) if isinstance(w, Gtk.Label)]
                self.assertFalse(any("Graphics acceleration unavailable" in t for t in home_texts))
                self.assertTrue(any("No Action Needed" in t for t in home_texts))


if __name__ == "__main__":
    unittest.main()
