"""Headless GTK4/Libadwaita GUI tests for App Center top-bar MenuButton and Adw.AboutDialog."""

from __future__ import annotations

import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from anduinos_app_center import APP_ID
from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.i18n import reload_translations
from anduinos_app_center.models import FlatpakRemote
from anduinos_app_center.window import StoreApplication, StoreWindow

PKG_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _pump(limit: int = 80) -> None:
    ctx = GLib.MainContext.default()
    count = 0
    while ctx.pending() and count < limit:
        ctx.iteration(False)
        count += 1


class _StubAboutEngine(StoreEngine):
    def __init__(self, tmp_dir: pathlib.Path) -> None:
        api = FlathubApiClient(
            api_cache_dir=tmp_dir / "api",
            shot_cache_dir=tmp_dir / "shots",
            http_get=lambda _u, _t: (_ for _ in ()).throw(OSError("offline in test")),
        )
        super().__init__(
            cache_root=tmp_dir / "cache",
            locale_tag="en_US",
            flatpak_env=FlatpakEnvironment(runner=lambda _c, _t: None),  # type: ignore[arg-type]
            api_client=api,
            which_fn=lambda _cmd: None,
        )
        self.remotes = [
            FlatpakRemote(name="flathub", url="https://dl.flathub.org/repo/", scope="system")
        ]

    def load_catalog(self, force_rebuild: bool = False):  # type: ignore[override]
        return []

    def fetch_discover_feeds(self):  # type: ignore[override]
        return None


class AboutDialogGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self._td.name)

    def tearDown(self) -> None:
        reload_translations(locale_tag="C", locale_dir=None)
        self._td.cleanup()

    def test_header_menu_button_and_about_dialog_action(self) -> None:
        engine = _StubAboutEngine(self.tmp_path / "en")
        app = StoreApplication(engine=engine)
        app.set_application_id("com.anduinos.AppCenter.AboutDialogGuiTest")
        app.register(None)
        win = StoreWindow(app, engine=engine, auto_load=False)
        app.window = win
        try:
            _pump()
            self.assertIsInstance(win.menu_button, Gtk.MenuButton)
            self.assertEqual(win.menu_button.get_icon_name(), "open-menu-symbolic")
            self.assertEqual(win.menu_button.get_tooltip_text(), "Main Menu")

            model = win.menu_button.get_menu_model()
            self.assertIsNotNone(model)
            assert model is not None
            items = [
                (
                    model.get_item_attribute_value(i, "label", GLib.VariantType.new("s")).get_string(),
                    model.get_item_attribute_value(i, "action", GLib.VariantType.new("s")).get_string(),
                )
                for i in range(model.get_n_items())
            ]
            self.assertEqual(
                items,
                [
                    ("Flathub Software Source…", "app.flathub-source"),
                    ("About App Center", "app.about"),
                ],
            )

            fake_proc = subprocess.CompletedProcess(
                args=["dpkg-query", "-W", "-f=${Version}", "anduinos-app-center"],
                returncode=0,
                stdout="0.8.1-12+resolute\n",
                stderr="",
            )
            with mock.patch("anduinos_app_center.subprocess.run", return_value=fake_proc):
                app.activate_action("about", None)
                _pump()

            dialog = app.about_dialog
            self.assertIsInstance(dialog, Adw.AboutDialog)
            assert dialog is not None
            self.assertEqual(dialog.get_application_icon(), APP_ID)
            self.assertEqual(dialog.get_application_name(), "App Center")
            self.assertEqual(dialog.get_developer_name(), "AnduinOS Team")
            self.assertEqual(dialog.get_version(), "0.8.1-12+resolute")
            self.assertEqual(
                dialog.get_comments(),
                "Discover, install, and manage applications on AnduinOS.",
            )
            self.assertEqual(dialog.get_website(), "https://www.anduinos.com")
            self.assertEqual(
                dialog.get_issue_url(),
                "https://github.com/AiursoftWeb/AnduinOS-Packages/issues",
            )
            self.assertEqual(dialog.get_license_type(), Gtk.License.GPL_3_0)
            self.assertEqual(dialog.get_copyright(), "© 2026 AnduinOS Team")
            dialog.force_close()
            _pump()
        finally:
            win.close()
            _pump()
            engine.close()

    def test_about_dialog_zh_cn_localization(self) -> None:
        loc_dir = self.tmp_path / "locale"
        mo_dir = loc_dir / "zh_CN" / "LC_MESSAGES"
        mo_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "msgfmt",
                "--check",
                "--check-format",
                str(PKG_ROOT / "po" / "zh_CN.po"),
                "-o",
                str(mo_dir / "anduinos-app-center.mo"),
            ],
            check=True,
        )
        prev_lang = os.environ.get("LANGUAGE")
        try:
            os.environ["LANGUAGE"] = "zh_CN"
            reload_translations(locale_tag="zh_CN", locale_dir=str(loc_dir))
            engine = _StubAboutEngine(self.tmp_path / "zh")
            app = StoreApplication(engine=engine)
            app.set_application_id("com.anduinos.AppCenter.AboutDialogZhGuiTest")
            app.register(None)
            win = StoreWindow(app, engine=engine, auto_load=False)
            app.window = win
            try:
                _pump()
                self.assertEqual(win.menu_button.get_tooltip_text(), "主菜单")
                model = win.menu_button.get_menu_model()
                assert model is not None
                labels = [
                    model.get_item_attribute_value(i, "label", GLib.VariantType.new("s")).get_string()
                    for i in range(model.get_n_items())
                ]
                self.assertEqual(labels, ["Flathub 软件源…", "关于应用中心"])

                dialog = app.show_about_dialog(version="0.8.1-12+resolute")
                _pump()
                self.assertEqual(dialog.get_application_name(), "应用中心")
                self.assertEqual(dialog.get_developer_name(), "AnduinOS 团队")
                self.assertEqual(
                    dialog.get_comments(),
                    "在 AnduinOS 上发现、安装和管理应用。",
                )
                dialog.force_close()
                _pump()
            finally:
                win.close()
                _pump()
                engine.close()
        finally:
            if prev_lang is None:
                os.environ.pop("LANGUAGE", None)
            else:
                os.environ["LANGUAGE"] = prev_lang


if __name__ == "__main__":
    unittest.main()
