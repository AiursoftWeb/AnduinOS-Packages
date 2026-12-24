"""GTK GUI tests for Flathub AppStream sync banner on the OOBE Apps page."""

import importlib.machinery
import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[2] / "assets" / "anduinos-oobe"
_loader = importlib.machinery.SourceFileLoader("oobe_apps_catalog_gui", str(SCRIPT))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
oobe = importlib.util.module_from_spec(_spec)
_loader.exec_module(oobe)


class AppsCatalogSyncGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not oobe.Gtk.init_check() or oobe.Gdk.Display.get_default() is None:
            raise unittest.SkipTest("GTK display unavailable; run with xvfb-run")
        oobe.Adw.init()

    def setUp(self):
        settings = oobe.Gtk.Settings.get_default()
        self._orig_anim = settings.get_property("gtk-enable-animations")
        settings.set_property("gtk-enable-animations", False)

    def tearDown(self):
        settings = oobe.Gtk.Settings.get_default()
        settings.set_property("gtk-enable-animations", self._orig_anim)

    def settle(self):
        loop = oobe.GLib.MainLoop()
        oobe.GLib.timeout_add(80, lambda: (loop.quit(), False)[1])
        loop.run()

    def _build_window(self, online):
        factories = [
            lambda: oobe.Gtk.Label(label="Previous"),
            lambda: oobe.create_apps_page(),
            lambda: oobe.Gtk.Label(label="Next"),
        ]
        completed_list = subprocess.CompletedProcess(
            args=["flatpak"], returncode=0, stdout="", stderr=""
        )
        with (
            patch.object(oobe.OobeWindow, "_get_page_factories", return_value=factories),
            patch.object(oobe, "internet_connection_ready", return_value=online),
            patch.object(oobe.subprocess, "run", return_value=completed_list),
        ):
            window = oobe.OobeWindow(None, True)
        return window

    def test_offline_keeps_banner_hidden_and_skips_flatpak(self):
        window = self._build_window(online=False)
        try:
            window.present()
            with (
                patch.object(oobe, "internet_connection_ready", return_value=False),
                patch.object(oobe.threading, "Thread") as thread_cls,
            ):
                window.carousel.scroll_to(window._pages[1], False)
                self.settle()
                page = window._content_page(window._pages[1])
                self.assertEqual(page._catalog_sync_state["status"], "idle")
                self.assertFalse(page._catalog_status_box.get_visible())
                thread_cls.assert_not_called()
        finally:
            window.destroy()

    def test_online_shows_spinner_hides_on_success_and_does_not_rerun(self):
        window = self._build_window(online=True)
        try:
            window.present()
            with (
                patch.object(oobe, "internet_connection_ready", return_value=True),
                patch.object(oobe, "_refresh_flathub_appstream", return_value=(True, "")) as refresh,
                patch.object(oobe.threading, "Thread") as thread_cls,
            ):
                window.carousel.scroll_to(window._pages[1], False)
                self.settle()
                page = window._content_page(window._pages[1])

                # While background worker is running: visible spinner + label, nav stays enabled
                self.assertEqual(page._catalog_sync_state["status"], "running")
                self.assertTrue(page._catalog_status_box.get_visible())
                self.assertTrue(page._catalog_spinner.get_visible())
                self.assertTrue(page._catalog_spinner.get_spinning())
                self.assertFalse(page._catalog_retry_btn.get_visible())
                self.assertEqual(page._catalog_label.get_label(), "Fetching app list…")
                self.assertFalse(page._catalog_label.has_css_class("error"))
                self.assertTrue(window.next_btn.get_sensitive())
                self.assertTrue(window.back_btn.get_sensitive())
                self.assertEqual(thread_cls.call_count, 1)

                # Re-entering while still running must not spawn a second thread
                window.carousel.scroll_to(window._pages[0], False)
                self.settle()
                window.carousel.scroll_to(window._pages[1], False)
                self.settle()
                self.assertEqual(thread_cls.call_count, 1)

                # Finish worker cleanly -> banner disappears
                thread_cls.call_args.kwargs["target"]()
                self.settle()
                refresh.assert_called_once()
                self.assertEqual(page._catalog_sync_state["status"], "done")
                self.assertFalse(page._catalog_status_box.get_visible())
                self.assertFalse(page._catalog_spinner.get_spinning())

                # Navigating away and returning after success must not re-sync
                window.carousel.scroll_to(window._pages[2], False)
                self.settle()
                window.carousel.scroll_to(window._pages[1], False)
                self.settle()
                self.assertEqual(thread_cls.call_count, 1)
                self.assertFalse(page._catalog_status_box.get_visible())
        finally:
            window.destroy()

    def test_online_failure_shows_red_error_and_retry_recovers(self):
        window = self._build_window(online=True)
        try:
            window.present()
            with (
                patch.object(oobe, "internet_connection_ready", return_value=True),
                patch.object(
                    oobe,
                    "_refresh_flathub_appstream",
                    side_effect=[(False, "network unreachable"), (True, "")],
                ) as refresh,
                patch.object(oobe.threading, "Thread") as thread_cls,
            ):
                window.carousel.scroll_to(window._pages[1], False)
                self.settle()
                page = window._content_page(window._pages[1])
                self.assertEqual(thread_cls.call_count, 1)

                # Simulate first attempt failing
                thread_cls.call_args.kwargs["target"]()
                self.settle()
                self.assertEqual(page._catalog_sync_state["status"], "failed")
                self.assertTrue(page._catalog_status_box.get_visible())
                self.assertFalse(page._catalog_spinner.get_visible())
                self.assertFalse(page._catalog_spinner.get_spinning())
                self.assertTrue(page._catalog_label.has_css_class("error"))
                self.assertIn("Failed to fetch app list", page._catalog_label.get_label())
                self.assertTrue(page._catalog_retry_btn.get_visible())

                # Click Retry -> spinner returns, then succeeds and banner hides
                page._catalog_retry_btn.emit("clicked")
                self.settle()
                self.assertEqual(thread_cls.call_count, 2)
                self.assertEqual(page._catalog_sync_state["status"], "running")
                self.assertTrue(page._catalog_spinner.get_visible())
                self.assertTrue(page._catalog_spinner.get_spinning())
                self.assertFalse(page._catalog_label.has_css_class("error"))
                self.assertFalse(page._catalog_retry_btn.get_visible())

                thread_cls.call_args.kwargs["target"]()
                self.settle()
                self.assertEqual(refresh.call_count, 2)
                self.assertEqual(page._catalog_sync_state["status"], "done")
                self.assertFalse(page._catalog_status_box.get_visible())
        finally:
            window.destroy()


if __name__ == "__main__":
    unittest.main()
