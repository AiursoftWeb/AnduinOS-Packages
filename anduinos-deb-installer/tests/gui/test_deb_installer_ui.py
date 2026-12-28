"""Headless GTK4/Libadwaita GUI tests for `anduinos-deb-installer` (Glass Card v1.3 focus tier)."""

from __future__ import annotations

import pathlib
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk

from anduinos_deb_installer.i18n import reload_translations
from anduinos_deb_installer.models import DebReport, PackageChange
from anduinos_deb_installer.window import DebInstallerApplication, DebInstallerWindow

PKG_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _pump(limit: int = 80) -> None:
    ctx = GLib.MainContext.default()
    count = 0
    while ctx.pending() and count < limit:
        ctx.iteration(False)
        count += 1


def _collect_labels(widget: Gtk.Widget) -> list[str]:
    out: list[str] = []

    def _walk(w: Gtk.Widget) -> None:
        if isinstance(w, Gtk.Label):
            t = w.get_text()
            if t:
                out.append(t)
        child = w.get_first_child()
        while child is not None:
            _walk(child)
            child = child.get_next_sibling()

    _walk(widget)
    return out


class DebInstallerGuiTests(unittest.TestCase):
    app: DebInstallerApplication

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = DebInstallerApplication()
        cls.app.register(None)

    def tearDown(self) -> None:
        reload_translations(locale_tag="en_US", locale_dir=str(PKG_ROOT / "locale"))

    def test_picker_and_all_review_states_dark_and_light(self) -> None:
        clicked: list[str] = []
        app = self.app

        for scheme in ("dark", "light"):
            win = DebInstallerWindow(
                app,
                color_scheme=scheme,
                on_install=lambda rep: clicked.append(rep.package_name),
            )
            win.present()
            _pump()
            self.assertEqual(win.stack.get_visible_child_name(), "picker")
            self.assertTrue(win.has_css_class(f"deb-{scheme}"))

            # 1. Clean install with extra dependencies
            rep_install = DebReport(
                file_path="/tmp/visual-studio-code_1.96.0_amd64.deb",
                file_name="visual-studio-code_1.96.0_amd64.deb",
                file_size_bytes=98 * 1024 * 1024,
                status="install",
                package_name="code",
                version="1.96.0-1734526110",
                architecture="amd64",
                host_architecture="amd64",
                summary="Code editing. Redefined.",
                description="Visual Studio Code is a lightweight but powerful source code editor.",
                maintainer="Microsoft Corporation <vscode@microsoft.com>",
                homepage="https://code.visualstudio.com/",
                section="devel",
                sha256="a" * 64,
                installed_size_bytes=395 * 1024 * 1024,
                download_size_bytes=4 * 1024 * 1024,
                to_install=(
                    PackageChange(name="libxss1", action="install", target_version="1:1.2.3-1", size_bytes=12000),
                    PackageChange(name="libasound2t64", action="install", target_version="1.2.12", size_bytes=420000),
                ),
            )
            win.load_report(rep_install)
            _pump()
            self.assertEqual(win.stack.get_visible_child_name(), "review")
            self.assertTrue(win.primary_btn.get_sensitive())
            self.assertTrue(win.primary_btn.has_css_class("suggested-action"))
            win.primary_btn.emit("clicked")
            _pump()
            self.assertIn("code", clicked)

            # 2. Downgrade shows destructive/warning affordance and remains installable
            rep_down = DebReport(
                file_path="/tmp/demo_1.0.deb",
                file_name="demo_1.0.deb",
                file_size_bytes=200 * 1024,
                status="downgrade",
                package_name="demo-tool",
                version="1.0-1",
                architecture="all",
                host_architecture="amd64",
                installed_version="2.0-1",
                summary="Downgrade demo",
                warning_message="Installing an older version than the one currently installed may cause compatibility issues.",
            )
            win.load_report(rep_down)
            _pump()
            self.assertTrue(win.primary_btn.get_sensitive())
            self.assertTrue(win.primary_btn.has_css_class("destructive-action"))

            # 3. Incompatible arch disables primary button
            rep_arch = DebReport(
                file_path="/tmp/demo_arm64.deb",
                file_name="demo_arm64.deb",
                file_size_bytes=120 * 1024,
                status="incompatible_arch",
                package_name="demo-arm",
                version="1.0-1",
                architecture="arm64",
                host_architecture="amd64",
                error_message="This package is built for arm64, which is not compatible with this computer (amd64).",
            )
            win.load_report(rep_arch)
            _pump()
            self.assertFalse(win.primary_btn.get_sensitive())

            # 4. Broken deps & Invalid corrupt file disable primary button
            for bad_status in ("broken_deps", "invalid"):
                rep_bad = DebReport(
                    file_path="/tmp/bad.deb",
                    file_name="bad.deb",
                    file_size_bytes=1024,
                    status=bad_status,
                    package_name="bad-pkg" if bad_status == "broken_deps" else "",
                    version="1.0" if bad_status == "broken_deps" else "",
                    architecture="all" if bad_status == "broken_deps" else "",
                    host_architecture="amd64",
                    missing_deps=("libmissing (>= 2.0)",) if bad_status == "broken_deps" else (),
                    error_message="Cannot install package.",
                )
                win.load_report(rep_bad)
                _pump()
                self.assertFalse(win.primary_btn.get_sensitive())

            # 5. Narrow compact window size stays well within bounds
            win.set_default_size(480, 540)
            _pump()
            min_w, _nat_w, _mb, _nb = win.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(min_w, 480)

            win.destroy()
            _pump()

    def test_multilocale_zh_cn_and_fallback_toast(self) -> None:
        reload_translations(locale_tag="zh_CN", locale_dir=str(PKG_ROOT / "locale"))
        win = DebInstallerWindow(self.app, color_scheme="dark")
        win.present()
        _pump()

        rep = DebReport(
            file_path="/tmp/demo_1.0_all.deb",
            file_name="demo_1.0_all.deb",
            file_size_bytes=160 * 1024,
            status="install",
            package_name="demo-pkg",
            version="1.0-1",
            architecture="all",
            host_architecture="amd64",
            summary="Sample Chinese test package",
        )
        win.load_report(rep)
        _pump()
        labels = " ".join(_collect_labels(win))
        self.assertIn("软件包安装器", labels)
        self.assertIn("准备就绪，可以安装", labels)

        # Clicking primary button without Step 11 helper shows localized toast cleanly
        win.primary_btn.emit("clicked")
        _pump()
        self.assertIsNotNone(win._active_toast)

        win.destroy()
        _pump()


if __name__ == "__main__":
    unittest.main()
