"""Headless GTK4/Libadwaita GUI tests for the 2-Tab Flathub Software Source PreferencesDialog."""

from __future__ import annotations

import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib

import anduinos_app_center.flathub_source_dialog as flathub_ui
from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flathub_source import FLATHUB_SOURCES, MirrorMeasurement
from anduinos_app_center.flathub_source_dialog import FlathubSourceDialog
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


class _StubFlathubEngine(StoreEngine):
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
            FlatpakRemote(name="flathub", url=FLATHUB_SOURCES["official"], scope="system")
        ]

    def load_catalog(self, force_rebuild: bool = False):  # type: ignore[override]
        return []

    def fetch_discover_feeds(self):  # type: ignore[override]
        return None


class FlathubSourceDialogGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self._td.name)

    def tearDown(self) -> None:
        reload_translations(locale_tag="C", locale_dir=None)
        self._td.cleanup()

    def _make_app_window(self, suffix: str):
        engine = _StubFlathubEngine(self.tmp_path / suffix)
        app = StoreApplication(engine=engine)
        app.set_application_id(f"com.anduinos.AppCenter.FlathubSourceTest{suffix}")
        app.register(None)
        win = StoreWindow(app, engine=engine, auto_load=False)
        app.window = win
        _pump()
        return engine, app, win

    def test_open_from_main_menu_action_renders_two_native_tabs_and_moves_feedback(self) -> None:
        engine, app, win = self._make_app_window("Menu")
        try:
            with patch.object(flathub_ui, "current_flathub", return_value=FLATHUB_SOURCES["official"]):
                dialog = app.show_flathub_source_dialog(auto_load=False)
                dialog._flathub_read_complete(FLATHUB_SOURCES["official"])
                _pump()

            self.assertIsInstance(dialog, Adw.PreferencesDialog)
            self.assertEqual(dialog.get_title(), "Flathub Software Source")
            self.assertFalse(dialog.get_search_enabled())
            self.assertEqual(dialog.get_visible_page_name(), "automatic")
            self.assertEqual(dialog.current_source_text, FLATHUB_SOURCES["official"])
            self.assertFalse(dialog.reset_official_btn.get_sensitive())
            self.assertIs(dialog._feedback_owner, dialog.automatic_page)

            dialog.set_visible_page_name("advanced")
            _pump()
            self.assertEqual(dialog.get_visible_page_name(), "advanced")
            self.assertIs(dialog._feedback_owner, dialog.advanced_page)
            self.assertEqual(dialog.flathub_dropdown.get_model().get_n_items(), 4)
            self.assertEqual(dialog.flathub_dropdown.get_selected(), 1)
            self.assertFalse(dialog.flathub_custom.get_visible())

            dialog.force_close()
            _pump()
            self.assertIsNone(app.flathub_source_dialog)
        finally:
            win.close()
            _pump()
            engine.close()

    def test_custom_url_selection_reset_button_and_missing_flathub_busy_lock(self) -> None:
        dialog = FlathubSourceDialog(auto_load=False)
        dialog._flathub_read_complete("https://custom.example/flathub")
        self.assertEqual(dialog.current_row_auto.get_subtitle(), "https://custom.example/flathub")
        self.assertEqual(dialog.current_row_adv.get_subtitle(), "https://custom.example/flathub")
        self.assertEqual(dialog.flathub_dropdown.get_selected(), 0)
        self.assertTrue(dialog.flathub_custom.get_visible())
        self.assertEqual(dialog.flathub_custom.get_text(), "https://custom.example/flathub")
        self.assertEqual(dialog._selected_flathub_source(), "https://custom.example/flathub")
        self.assertTrue(dialog.reset_official_btn.get_sensitive())
        self.assertTrue(dialog.flathub_apply.get_sensitive())

        dialog._flathub_read_complete("")
        self.assertEqual(dialog.current_source_text, "Flathub is not configured.")
        self.assertEqual(dialog.flathub_dropdown.get_selected(), 1)
        self.assertTrue(dialog.reset_official_btn.get_sensitive())

        dialog._set_busy(True)
        self.assertFalse(dialog.get_can_close())
        self.assertFalse(dialog.flathub_fastest.get_sensitive())
        self.assertFalse(dialog.flathub_dropdown.get_sensitive())
        self.assertFalse(dialog.flathub_custom.get_sensitive())
        self.assertFalse(dialog.flathub_test.get_sensitive())
        self.assertFalse(dialog.flathub_apply.get_sensitive())
        self.assertFalse(dialog.reset_official_btn.get_sensitive())

        dialog._set_busy(False)
        self.assertTrue(dialog.get_can_close())
        self.assertTrue(dialog.flathub_apply.get_sensitive())

    def test_custom_speed_test_queries_only_selected_and_automatic_confirms_before_switch(self) -> None:
        dialog = FlathubSourceDialog(auto_load=False)
        dialog._flathub_read_complete(FLATHUB_SOURCES["official"])
        uri = "https://custom.example/flathub"
        dialog.flathub_dropdown.set_selected(0)
        dialog.flathub_custom.set_text(uri + "/")

        measurement = MirrorMeasurement(uri, 22.0, 48.5)
        with (
            patch.object(flathub_ui, "measure_flathub_mirrors", return_value=(measurement,)) as measure,
            patch.object(flathub_ui.threading, "Thread") as thread_cls,
            patch.object(flathub_ui.GLib, "idle_add", side_effect=lambda cb, *a: cb(*a)),
            patch.object(dialog, "_run_helper") as helper_run,
        ):
            thread_cls.side_effect = lambda target, daemon=True: type("T", (), {"start": lambda self: target()})()
            dialog._measure_flathub(automatic=False)
        measure.assert_called_once()
        self.assertEqual(measure.call_args.kwargs["candidates"], (uri,))
        helper_run.assert_not_called()
        self.assertIn("48.5 Mbps", dialog.status.get_label())

        sjtu = MirrorMeasurement(FLATHUB_SOURCES["sjtu"], 14.0, 92.0)
        with patch.object(dialog, "_confirm_flathub") as confirm:
            dialog._flathub_measured((sjtu,), True)
        confirm.assert_called_once_with(sjtu, automatic=True)
        # Dropdown label now displays live benchmark metrics
        model = dialog.flathub_dropdown.get_model()
        assert model is not None
        labels = [model.get_string(i) for i in range(model.get_n_items())]
        self.assertTrue(any("14 ms" in lbl and "92.0 Mbps" in lbl for lbl in labels))

    def test_invalid_custom_address_and_reapply_current_behavior(self) -> None:
        dialog = FlathubSourceDialog(auto_load=False)
        dialog._flathub_read_complete(FLATHUB_SOURCES["official"])
        dialog.flathub_dropdown.set_selected(0)
        dialog.flathub_custom.set_text("file:///tmp/repo")
        with patch.object(dialog, "_confirm_flathub") as confirm, patch.object(dialog, "_run_helper") as run:
            dialog._apply_flathub(None)
        confirm.assert_not_called()
        run.assert_not_called()
        self.assertIn("valid HTTP or HTTPS", dialog.status.get_label())

        # Reapplying the currently configured URL must still confirm so a disabled remote can be re-enabled
        dialog.flathub_dropdown.set_selected(1)
        with patch.object(dialog, "_confirm_flathub") as confirm:
            dialog._apply_flathub(None)
        confirm.assert_called_once_with(FLATHUB_SOURCES["official"], automatic=False)

    def test_switch_completion_toast_callback_and_auth_cancel(self) -> None:
        changed: list[str] = []
        dialog = FlathubSourceDialog(on_source_changed=changed.append, auto_load=False)
        dialog._flathub_read_complete(FLATHUB_SOURCES["official"])

        # Cancelled authentication (126) keeps old remote and does not invoke on_source_changed
        with (
            patch.object(dialog, "_run_helper", return_value=(126, "cancelled")) as run,
            patch.object(flathub_ui, "current_flathub", return_value=FLATHUB_SOURCES["official"]),
            patch.object(flathub_ui.GLib, "idle_add", side_effect=lambda cb, *a: cb(*a)),
            patch.object(dialog, "_show_toast") as toast,
        ):
            dialog._flathub_worker(FLATHUB_SOURCES["ustc"])
        run.assert_called_once_with("switch-flathub", FLATHUB_SOURCES["ustc"])
        self.assertEqual(dialog.current_source_text, FLATHUB_SOURCES["official"])
        self.assertEqual(changed, [])
        self.assertIn("Authentication was cancelled.", dialog.status.get_label())
        toast.assert_called_once()

        # Successful switch updates labels, collapses output, toasts, and triggers callback
        dialog.output_expander.set_visible(True)
        dialog.output_expander.set_expanded(True)
        with (
            patch.object(dialog, "_run_helper", return_value=(0, "System Flathub switched\n")) as run,
            patch.object(flathub_ui, "current_flathub", return_value=FLATHUB_SOURCES["sjtu"]),
            patch.object(flathub_ui.GLib, "idle_add", side_effect=lambda cb, *a: cb(*a)),
            patch.object(dialog, "_show_toast") as toast,
        ):
            dialog._flathub_worker(FLATHUB_SOURCES["sjtu"])
        run.assert_called_once_with("switch-flathub", FLATHUB_SOURCES["sjtu"])
        self.assertEqual(dialog.current_source_text, FLATHUB_SOURCES["sjtu"])
        self.assertEqual(changed, [FLATHUB_SOURCES["sjtu"]])
        self.assertFalse(dialog.output_expander.get_expanded())
        toast.assert_called_once_with("Flathub source switched.")

    def test_zh_cn_localized_dialog_copy(self) -> None:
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
            dialog = FlathubSourceDialog(auto_load=False)
            dialog._flathub_read_complete(FLATHUB_SOURCES["official"])
            self.assertEqual(dialog.get_title(), "Flathub 软件源")
            self.assertEqual(dialog.automatic_page.get_title(), "自动")
            self.assertEqual(dialog.advanced_page.get_title(), "高级")
            self.assertEqual(dialog.flathub_fastest.get_label(), "切换到最快镜像源")
            self.assertEqual(dialog.reset_official_btn.get_label(), "重置为官方源")
            self.assertEqual(dialog.flathub_test.get_label(), "测试所选镜像源")
            self.assertEqual(dialog.flathub_apply.get_label(), "应用所选镜像源")
        finally:
            if prev_lang is None:
                os.environ.pop("LANGUAGE", None)
            else:
                os.environ["LANGUAGE"] = prev_lang


if __name__ == "__main__":
    unittest.main()
