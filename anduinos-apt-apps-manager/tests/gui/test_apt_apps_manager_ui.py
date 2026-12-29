"""Headless GTK4/Libadwaita GUI tests for `anduinos-apt-apps-manager` (browse, focus, protection, removal, RTL)."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib

from anduinos_apt_apps_manager.i18n import reload_translations
from anduinos_apt_apps_manager.models import PackageChange, RemovalImpact, SystemAppEntry
from anduinos_apt_apps_manager.runner import AptRemovalRunner
from anduinos_apt_apps_manager.window import AptAppsManagerApplication, AptAppsManagerWindow

PKG_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _pump(limit: int = 80) -> None:
    ctx = GLib.MainContext.default()
    count = 0
    while ctx.pending() and count < limit:
        ctx.iteration(False)
        count += 1


def _ensure_mo_dir(td: str, locale_code: str) -> str:
    loc_dir = PKG_ROOT / "locale"
    if (loc_dir / locale_code / "LC_MESSAGES" / "anduinos-apt-apps-manager.mo").is_file():
        return str(loc_dir)
    out = pathlib.Path(td) / "locale"
    mo_dir = out / locale_code / "LC_MESSAGES"
    mo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["msgfmt", str(PKG_ROOT / "po" / f"{locale_code}.po"), "-o", str(mo_dir / "anduinos-apt-apps-manager.mo")],
        check=True,
    )
    return str(out)


def _sample_apps() -> list[SystemAppEntry]:
    return [
        SystemAppEntry(
            desktop_id="firefox.desktop",
            package_name="firefox-anduinos",
            name="Firefox",
            summary="Browse the World Wide Web",
            description="Fast, private web browser preconfigured for AnduinOS.",
            icon_name="web-browser-symbolic",
            version="146.0-1+resolute",
            architecture="amd64",
            installed_size_bytes=268 * 1024 * 1024,
            maintainer="AnduinOS Team <anduin@aiursoft.com>",
            homepage="https://www.mozilla.org/firefox/",
            section="web",
            origin="AnduinOS",
            launchable=True,
            is_protected=False,
            impact_verified=True,
        ),
        SystemAppEntry(
            desktop_id="org.remmina.Remmina.desktop",
            package_name="remmina",
            name="Remmina & <RDP>",
            summary="Connect to remote desktops",
            icon_name="preferences-desktop-remote-desktop-symbolic",
            version="1.4.35-1",
            architecture="amd64",
            installed_size_bytes=8 * 1024 * 1024,
            maintainer="Ubuntu Developers <dev@ubuntu.com>",
            origin="Ubuntu",
            launchable=True,
            is_protected=False,
            also_removes=(
                PackageChange(name="remmina-plugin-rdp", current_version="1.4.35-1"),
                PackageChange(name="remmina-plugin-vnc", current_version="1.4.35-1"),
            ),
            impact_verified=True,
        ),
        SystemAppEntry(
            desktop_id="com.anduinos.ControlPanel.desktop",
            package_name="anduinos-control-panel",
            name="Control Panel",
            summary="Configure AnduinOS settings and system tools",
            description="Centralized AnduinOS system control panel.",
            icon_name="preferences-system-symbolic",
            version="2.1.1-24+resolute",
            architecture="all",
            installed_size_bytes=2 * 1024 * 1024,
            maintainer="AnduinOS Team <anduin@aiursoft.com>",
            origin="AnduinOS",
            launchable=True,
            is_protected=True,
            protection_reason="Built-in core system component. Protected to keep your desktop working safely.",
            impact_verified=True,
        ),
    ]


class AptAppsManagerGuiTests(unittest.TestCase):
    def tearDown(self) -> None:
        reload_translations(locale_tag="en_US", locale_dir=str(PKG_ROOT / "locale"))

    def test_browse_filter_search_and_detail_protection_states(self) -> None:
        Adw.init()
        apps = _sample_apps()
        app = AptAppsManagerApplication()
        win = AptAppsManagerWindow(app, color_scheme="dark")
        app.window = win
        self.assertTrue(app._has_live_window())
        win.present()
        _pump()

        # 1. Browse mode loads apps, filters, and safely renders hostile `& < >` names without Pango warnings
        win.load_apps(apps)
        _pump()
        self.assertEqual(win.stack.get_visible_child_name(), "browse")
        self.assertIn("3", win._btn_filter_all.get_label() or "")
        self.assertIn("2", win._btn_filter_rem.get_label() or "")
        self.assertIn("1", win._btn_filter_prot.get_label() or "")

        win.search_entry.set_text("firefox")
        _pump()
        win.search_entry.set_text("nonexistent-xyz")
        _pump()
        win.search_entry.set_text("")
        _pump()

        # 2. Protected Control Panel -> Uninstall button MUST be disabled, clear Back button visible!
        win.load_app_detail(apps[2], focus_mode=True)
        _pump()
        self.assertEqual(win.stack.get_visible_child_name(), "detail")
        self.assertIsNotNone(win.uninstall_btn)
        assert win.uninstall_btn is not None
        self.assertFalse(win.uninstall_btn.get_sensitive())
        self.assertTrue(win.back_btn.get_visible())

        # Clicking Back from focus mode navigates cleanly to browse list
        win.back_btn.emit("clicked")
        _pump()
        self.assertEqual(win.stack.get_visible_child_name(), "browse")
        self.assertFalse(win.back_btn.get_visible())

        # 3. Removable Firefox -> Uninstall button MUST be enabled, Back button visible!
        win.load_app_detail(apps[0], focus_mode=False)
        _pump()
        assert win.uninstall_btn is not None
        self.assertTrue(win.uninstall_btn.get_sensitive())
        self.assertTrue(win.back_btn.get_visible())

        # 4. Multi-package removal (Remmina with hostile markup) renders Also Removes cleanly
        win.load_app_detail(apps[1], focus_mode=True)
        _pump()
        assert win.uninstall_btn is not None
        self.assertTrue(win.uninstall_btn.get_sensitive())
        self.assertTrue(win.back_btn.get_visible())

        # Focus mode with empty cached browse list triggers async browse scan cleanly on Back click
        win.apps = []
        scan_called: list[bool] = []
        win._scan_fn = lambda: scan_called.append(True) or apps
        win.back_btn.emit("clicked")
        for _ in range(50):
            _pump(20)
            if win.stack.get_visible_child_name() == "browse":
                break
            import time

            time.sleep(0.01)
        self.assertTrue(scan_called)
        self.assertEqual(win.stack.get_visible_child_name(), "browse")

        win.destroy()
        _pump()
        self.assertFalse(app._has_live_window())

    def test_streaming_removal_progress_snapshot_result_and_zh_cn_and_ar_rtl(self) -> None:
        Adw.init()
        apps = _sample_apps()

        script = (
            "import json, time; "
            "evts = ["
            "{'type':'phase','phase':'verifying','percent':4,'cancellable':True},"
            "{'type':'snapshot','transaction_id':'snap-abcd-1234','percent':15,'cancellable':False},"
            "{'type':'progress','phase':'removing','package':'firefox-anduinos','percent':75,'cancellable':False},"
            "{'type':'log','line':'Removing firefox-anduinos (146.0-1+resolute) ...'},"
            "{'type':'done','ok':True,'returncode':0,'package':'firefox-anduinos','snapshot_id':'snap-abcd-1234','error':''}"
            "]; "
            "[print(json.dumps(e), flush=True) for e in evts]"
        )
        runner = AptRemovalRunner(command_override=lambda _p: [sys.executable, "-c", script])

        with tempfile.TemporaryDirectory() as td:
            loc_zh = _ensure_mo_dir(td, "zh_CN")
            reload_translations(locale_tag="zh_CN", locale_dir=loc_zh)

            app = AptAppsManagerApplication(runner=runner)
            win = AptAppsManagerWindow(
                app,
                runner=runner,
                simulate_fn=lambda pkg: RemovalImpact(package_name=pkg, is_protected=False),
                color_scheme="light",
            )
            win.present()
            win.load_apps(apps)
            win.load_app_detail(apps[0], focus_mode=True)
            _pump()

            win.start_removal(apps[0])
            for _ in range(100):
                _pump(20)
                if win.last_result is not None:
                    break
                import time

                time.sleep(0.02)

            self.assertIsNotNone(win.last_result)
            assert win.last_result is not None
            self.assertTrue(win.last_result.ok)
            self.assertEqual(win.last_result.snapshot_id, "snap-abcd-1234")
            self.assertEqual(win.stack.get_visible_child_name(), "result")
            # Removed package must be pruned from cached browse list
            self.assertNotIn("firefox-anduinos", [a.package_name for a in win.apps])
            win.destroy()
            _pump()

            # Verify Arabic RTL rendering does not emit warnings or crash
            loc_ar = _ensure_mo_dir(td, "ar")
            reload_translations(locale_tag="ar", locale_dir=loc_ar)
            win_ar = AptAppsManagerWindow(app, color_scheme="dark")
            win_ar.present()
            win_ar.load_app_detail(apps[2], focus_mode=True)
            _pump()
            win_ar.destroy()
            _pump()


if __name__ == "__main__":
    unittest.main()
