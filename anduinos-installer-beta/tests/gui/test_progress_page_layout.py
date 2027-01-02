"""The progress steps must remain scrollable inside a short window."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pages
from helpers import valid_plan
from test_guided_storage_graph import guided_plan
from gi.repository import Adw, GLib, Gtk
from installer_core.model import SecureBoot
from anduinos_secureboot.enrollment import EnrollmentTutorial
from ui import load_visual_style


def _descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _descendants(child)
        child = child.get_next_sibling()


def _settle():
    loop = GLib.MainLoop()
    GLib.timeout_add(350, lambda: (loop.quit(), GLib.SOURCE_REMOVE)[1])
    loop.run()


class ProgressPageLayoutTests(unittest.TestCase):
    def test_display_compatibility_is_listed_for_detected_intel_graphics(self):
        for visible in (False, True):
            with self.subTest(visible=visible), (
                patch("installer_core.executor.intel_integrated_graphics_visible", return_value=visible)
            ), patch("pages.threading.Thread"), patch("pages.GLib.timeout_add_seconds", return_value=0):
                page = pages.build_progress_page(valid_plan(), {"lang": "en_US"}, Adw.NavigationView())
                titles = [w.get_text() for w in _descendants(page) if isinstance(w, Gtk.Label)]
                self.assertEqual("Prepare display compatibility mode" in titles, visible)

    def test_native_preview_uses_real_executor_and_development_stays_simulated(self):
        for development in (False, True):
            with self.subTest(development=development):
                plan = SimpleNamespace(
                    regional=SimpleNamespace(input_methods=()),
                    platform=SimpleNamespace(secure_boot=SecureBoot.DISABLED),
                )
                with (
                    patch("pages.ordered_progress_steps", return_value=[]),
                    patch("pages.threading.Thread") as thread,
                    patch("pages.GLib.timeout_add_seconds", return_value=0),
                ):
                    pages.build_progress_page(plan, {
                        "lang": "en_US",
                        "development_mode": development,
                        "_encryption_preview": True,
                    }, Adw.NavigationView())
                with (
                    patch("pages.ExecutorClient") as native,
                    patch("pages.DevelopmentExecutorClient") as simulated,
                ):
                    native.return_value.run.return_value = (True, "")
                    simulated.return_value.run.return_value = (True, "")
                    thread.call_args.kwargs["target"]()
                if development:
                    simulated.assert_called_once_with()
                    native.assert_not_called()
                else:
                    native.assert_called_once_with(destructive_test=True, has_pro_entitlement=False)
                    simulated.assert_not_called()
                _settle()

    def test_output_shows_fallback_step_only_when_creating_an_esp(self):
        for plan, expected in ((valid_plan(), True), (guided_plan()[0], False)):
            with self.subTest(new_esp=expected):
                window = Adw.Window(default_width=1000, default_height=780)
                self.addCleanup(window.destroy)
                navigation = Adw.NavigationView()
                window.set_content(navigation)
                with (patch("pages.threading.Thread"),
                      patch("pages.GLib.timeout_add_seconds", return_value=0)):
                    page = pages.build_progress_page(
                        plan, {"lang": "en_US", "development_mode": True}, navigation)
                navigation.add(page)
                window.present()
                toggle = next(w for w in _descendants(page) if isinstance(w, Gtk.ToggleButton))
                toggle.set_active(True)
                _settle()
                titles = [w.get_text() for w in _descendants(page)
                          if isinstance(w, Gtk.Label) and w.get_visible()]
                self.assertEqual("Create fallback boot chain" in titles, expected)
                window.destroy()

    def test_mok_instructions_appear_once_after_success(self):
        for development in (False, True):
            for secure_boot in (SecureBoot.ENABLED, SecureBoot.DISABLED):
                with self.subTest(development=development, secure_boot=secure_boot):
                    window = Adw.Window()
                    self.addCleanup(window.destroy)
                    navigation = Adw.NavigationView()
                    window.set_content(navigation)
                    plan = SimpleNamespace(
                        regional=SimpleNamespace(input_methods=()),
                        platform=SimpleNamespace(secure_boot=secure_boot))
                    with (patch('pages.ordered_progress_steps', return_value=[]),
                          patch('pages.threading.Thread') as thread,
                          patch('pages.GLib.timeout_add_seconds', return_value=0)):
                        page = pages.build_progress_page(
                            plan, {'lang': 'en_US', 'development_mode': development}, navigation)
                    navigation.add(page)
                    window.present()
                    client = 'DevelopmentExecutorClient' if development else 'ExecutorClient'
                    with patch('pages.' + client) as executor:
                        executor.return_value.run.return_value = (True, '')
                        thread.call_args.kwargs['target']()
                    _settle()
                    text = '\n'.join(w.get_text() for w in _descendants(page)
                                     if isinstance(w, Gtk.Label) and w.get_mapped())
                    self.assertEqual(text.count('Enroll MOK'),
                                     1 if secure_boot is SecureBoot.ENABLED else 0)
                    tutorial = next(w for w in _descendants(page)
                                    if isinstance(w, EnrollmentTutorial))
                    self.assertEqual(tutorial.get_visible(),
                                     secure_boot is SecureBoot.ENABLED and not development)
                    self.assertEqual(tutorial.get_mapped(), tutorial.get_visible())
                    window.destroy()

    def test_toggle_preserves_live_progress_and_logs_and_failure_opens_output(self):
        window = Adw.Window(default_width=720, default_height=520)
        self.addCleanup(window.destroy)
        navigation = Adw.NavigationView()
        window.set_content(navigation)
        plan = SimpleNamespace(
            regional=SimpleNamespace(input_methods=()),
            platform=SimpleNamespace(secure_boot=SecureBoot.DISABLED),
        )
        with (patch("pages.ordered_progress_steps", return_value=[
                  ("copy-system", "Copy AnduinOS system")]),
              patch("pages.threading.Thread") as thread,
              patch("pages.GLib.timeout_add_seconds", return_value=0)):
            page = pages.build_progress_page(
                plan, {"lang": "en_US", "development_mode": True}, navigation
            )
        navigation.add(page)
        window.present()
        _settle()
        widgets = list(_descendants(page))
        toggle = next(w for w in widgets if isinstance(w, Gtk.ToggleButton))
        modes = next(w for w in widgets if isinstance(w, Gtk.Stack)
                     and w.get_child_by_name("output") is not None)
        progress = next(w for w in widgets if isinstance(w, Gtk.ProgressBar))
        log_view = next(w for w in widgets if isinstance(w, Gtk.TextView))
        self.assertEqual(modes.get_pages().get_n_items(), 2)
        self.assertEqual(modes.get_visible_child_name(), "discover")
        self.assertFalse(any(isinstance(w, Gtk.Label)
                             and w.get_label() == "Installing AnduinOS"
                             for w in widgets))

        def run(_plan, log, update_progress, update_status, *, encryption_credentials=None):
            self.assertIsNone(encryption_credentials)
            log("first line")
            update_progress("copy-system", 2, 5)
            update_status("copy-system", "running", "copying")
            _settle()
            self.assertTrue(any(isinstance(w, Gtk.Label)
                                and w.get_label() == "Copy AnduinOS system"
                                and w.get_mapped() for w in widgets))
            for active in (True, False, True, False):
                toggle.set_active(active)
                _settle()
                self.assertEqual(modes.get_visible_child_name(),
                                 "output" if active else "discover")
                self.assertTrue(progress.get_mapped())
                self.assertAlmostEqual(progress.get_fraction(), .4)
                if active:
                    log_scroll = log_view.get_parent()
                    self.assertIsInstance(log_scroll, Gtk.ScrolledWindow)
                    self.assertEqual(log_view.get_margin_start(), 0)
                    self.assertEqual(log_view.get_margin_end(), 0)
                    self.assertGreaterEqual(log_view.get_width(),
                                            log_scroll.get_width() - 20)
                toggle_ok, toggle_bounds = toggle.compute_bounds(window)
                progress_ok, progress_bounds = progress.compute_bounds(window)
                mode_ok, mode_bounds = modes.compute_bounds(window)
                self.assertTrue(toggle_ok and progress_ok and mode_ok)
                self.assertGreaterEqual(toggle_bounds.get_y(),
                                        mode_bounds.get_y() + mode_bounds.get_height())
                self.assertLessEqual(toggle_bounds.get_y() + toggle_bounds.get_height(),
                                     progress_bounds.get_y())
                self.assertLessEqual(toggle_bounds.get_x() + toggle_bounds.get_width(),
                                     window.get_width())
            log("last line")
            return False, "Simulated copy failure"

        with patch("pages.DevelopmentExecutorClient") as client:
            client.return_value.run.side_effect = run
            thread.call_args.kwargs["target"]()
        _settle()
        self.assertTrue(toggle.get_active())
        self.assertEqual(modes.get_visible_child_name(), "output")
        self.assertTrue(progress.get_mapped())
        buffer = log_view.get_buffer()
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), False),
                         "first line\nlast line\nERROR: Simulated copy failure\n")

    def test_completed_installation_fits_and_both_columns_scroll(self):
        window = Adw.Window(default_width=720, default_height=520)
        self.addCleanup(window.destroy)
        load_visual_style(window.get_display())
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        navigation = Adw.NavigationView()
        toolbar.set_content(navigation)
        window.set_content(toolbar)
        plan = SimpleNamespace(
            regional=SimpleNamespace(input_methods=()),
            platform=SimpleNamespace(secure_boot=SecureBoot.ENABLED),
        )
        steps = [(str(index), f"Step {index}") for index in range(35)]
        fake_thread = lambda target, daemon: SimpleNamespace(start=target)
        with (patch("pages.ordered_progress_steps", return_value=steps),
              patch("pages.ExecutorClient") as client,
              patch("pages.threading.Thread", side_effect=fake_thread),
              patch("pages.GLib.timeout_add_seconds", return_value=0)):
            client.return_value.run.return_value = (True, "")
            page = pages.build_progress_page(
                plan, {"lang": "en_US", "development_mode": False}, navigation
            )
        navigation.add(page)
        window.present()
        _settle()

        widgets = list(_descendants(page))
        step_scroll = next(
            widget for widget in widgets
            if isinstance(widget, Gtk.ScrolledWindow)
            and widget.get_min_content_width() == 285
        )
        result_scroll = next(
            widget for widget in widgets
            if isinstance(widget, Gtk.ScrolledWindow)
            and any(child.has_css_class("installer-card")
                    for child in _descendants(widget))
        )
        frames = [widget for widget in widgets
                  if isinstance(widget, Gtk.Frame)
                  and widget.has_css_class("progress-card")]
        progress = next(widget for widget in widgets
                        if isinstance(widget, Gtk.ProgressBar))
        self.assertEqual(len(frames), 2)
        toggle = next(widget for widget in widgets
                      if isinstance(widget, Gtk.ToggleButton)
                      and widget.get_label() == "Output")
        self.assertFalse(toggle.get_active())
        tutorial = next(w for w in widgets if isinstance(w, EnrollmentTutorial))
        self.assertTrue(tutorial.get_mapped())
        self.assertAlmostEqual(tutorial.get_height(), tutorial.get_width() / 1.6, delta=1)
        adjustment = result_scroll.get_vadjustment()
        # Mapping can precede allocation during the completion transition.
        for _ in range(5):
            if adjustment.get_page_size() > 0:
                break
            _settle()
        self.assertGreater(adjustment.get_page_size(), 0)
        adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
        _settle()
        reboot = next(w for w in widgets if isinstance(w, Gtk.Button)
                      and any(isinstance(child, Gtk.Label) and 'Restart and Enroll' in child.get_text()
                              for child in _descendants(w)))
        _, button_bounds = reboot.compute_bounds(window)
        _, visible_bounds = result_scroll.compute_bounds(window)
        self.assertLessEqual(button_bounds.get_y() + button_bounds.get_height(),
                             visible_bounds.get_y() + visible_bounds.get_height())
        self.assertTrue(reboot.get_sensitive())
        window.set_default_size(1280, 800)
        _settle()
        adjustment.set_value(0)
        _settle()
        _, visible_bounds = result_scroll.compute_bounds(window)
        for widget in (tutorial, reboot):
            _, bounds = widget.compute_bounds(window)
            self.assertGreaterEqual(bounds.get_y(), visible_bounds.get_y())
            self.assertLessEqual(bounds.get_y() + bounds.get_height(),
                                 visible_bounds.get_y() + visible_bounds.get_height())
        for widget in (result_scroll, progress):
            ok, bounds = widget.compute_bounds(window)
            self.assertTrue(ok)
            self.assertLessEqual(bounds.get_x() + bounds.get_width(),
                                 window.get_width())
            self.assertLessEqual(bounds.get_y() + bounds.get_height(),
                                 window.get_height())

        toggle.set_active(True)
        _settle()
        for widget in (*frames, step_scroll, progress):
            ok, bounds = widget.compute_bounds(window)
            self.assertTrue(ok)
            self.assertLessEqual(bounds.get_x() + bounds.get_width(),
                                 window.get_width())
            self.assertLessEqual(bounds.get_y() + bounds.get_height(),
                                 window.get_height())
        step_adjustment = step_scroll.get_vadjustment()
        step_adjustment.set_value(
            step_adjustment.get_upper() - step_adjustment.get_page_size()
        )
        _settle()
        last_step = next(widget for widget in widgets
                         if isinstance(widget, Gtk.Label)
                         and widget.get_label() == "Step 34")
        _, step_bounds = last_step.compute_bounds(window)
        _, scroll_bounds = step_scroll.compute_bounds(window)
        self.assertLessEqual(step_bounds.get_y() + step_bounds.get_height(),
                             scroll_bounds.get_y() + scroll_bounds.get_height())

        toggle.set_active(False)
        _settle()
        result_adjustment = result_scroll.get_vadjustment()
        result_adjustment.set_value(
            result_adjustment.get_upper() - result_adjustment.get_page_size()
        )
        _settle()
        reboot_button = next(widget for widget in widgets
                             if isinstance(widget, Gtk.Button)
                             and widget.has_css_class("suggested-action")
                             and widget in _descendants(result_scroll))
        _, button_bounds = reboot_button.compute_bounds(window)
        _, result_bounds = result_scroll.compute_bounds(window)
        self.assertLessEqual(button_bounds.get_y() + button_bounds.get_height(),
                             result_bounds.get_y() + result_bounds.get_height())

    def test_last_installation_step_is_reachable_at_720x520(self):
        window = Adw.Window(default_width=720, default_height=520)
        self.addCleanup(window.destroy)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        navigation = Adw.NavigationView()
        toolbar.set_content(navigation)
        window.set_content(toolbar)
        plan = SimpleNamespace(
            regional=SimpleNamespace(input_methods=()),
            platform=SimpleNamespace(secure_boot=SecureBoot.DISABLED),
        )
        steps = [(str(index), f"Step {index}") for index in range(35)]
        with (patch("pages.ordered_progress_steps", return_value=steps),
              patch("pages.threading.Thread"),
              patch("pages.GLib.timeout_add_seconds", return_value=0)):
            page = pages.build_progress_page(
                plan, {"lang": "en_US", "development_mode": True}, navigation
            )
        navigation.add(page)
        window.present()
        _settle()

        widgets = list(_descendants(page))
        toggle = next(widget for widget in widgets
                      if isinstance(widget, Gtk.ToggleButton)
                      and widget.get_label() == "Output")
        self.assertFalse(toggle.get_active())
        toggle.set_active(True)
        _settle()
        step_scroll = next(
            widget for widget in widgets
            if isinstance(widget, Gtk.ScrolledWindow)
            and widget.get_min_content_width() == 285
        )
        adjustment = step_scroll.get_vadjustment()
        self.assertGreater(adjustment.get_upper(), adjustment.get_page_size())
        adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
        _settle()

        last_step = next(
            widget for widget in widgets
            if isinstance(widget, Gtk.Label) and widget.get_label() == "Step 34"
        )
        scroll_ok, scroll_bounds = step_scroll.compute_bounds(window)
        step_ok, step_bounds = last_step.compute_bounds(window)
        self.assertTrue(scroll_ok)
        self.assertTrue(step_ok)
        self.assertLessEqual(
            scroll_bounds.get_y() + scroll_bounds.get_height(),
            window.get_height(),
        )
        self.assertLessEqual(
            step_bounds.get_y() + step_bounds.get_height(),
            scroll_bounds.get_y() + scroll_bounds.get_height(),
        )

    def test_completed_view_displays_brand_logo_and_factual_meta_pills(self):
        from installer_core.model import Firmware

        window = Adw.Window(default_width=1060, default_height=700)
        self.addCleanup(window.destroy)
        navigation = Adw.NavigationView()
        window.set_content(navigation)
        plan = SimpleNamespace(
            regional=SimpleNamespace(input_methods=()),
            platform=SimpleNamespace(
                firmware=Firmware.UEFI,
                secure_boot=SecureBoot.DISABLED,
            ),
        )
        shared = {
            "lang": "en_US",
            "development_mode": False,
            "disk": "/dev/vda",
            "filesystem": "btrfs",
            "disk_password": "secret",
        }
        fake_thread = lambda target, daemon: SimpleNamespace(start=target)
        with (patch("pages.ordered_progress_steps", return_value=[]),
              patch("pages.ExecutorClient") as client,
              patch("pages.threading.Thread", side_effect=fake_thread),
              patch("pages.GLib.timeout_add_seconds", return_value=0)):
            client.return_value.run.return_value = (True, "")
            page = pages.build_progress_page(plan, shared, navigation)
        navigation.add(page)
        window.present()
        _settle()
        widgets = list(_descendants(page))
        self.assertTrue(any(w.has_css_class("complete-result-card") for w in widgets))
        self.assertTrue(any(w.has_css_class("complete-status-badge") for w in widgets))
        pill_texts = [
            w.get_text() for w in widgets
            if isinstance(w, Gtk.Label) and w.get_mapped()
        ]
        self.assertIn("/dev/vda · Btrfs", pill_texts)
        self.assertIn("LUKS2", pill_texts)
        self.assertIn("UEFI", pill_texts)

    def test_progress_page_reads_real_plan_recovery_enabled_property_for_slides(self):
        from dataclasses import replace

        for include_recovery in (False, True):
            with self.subTest(include_recovery=include_recovery):
                base_plan = valid_plan()
                plan = replace(
                    base_plan,
                    storage=replace(base_plan.storage, include_recovery=include_recovery),
                )
                self.assertIs(plan.recovery_enabled, include_recovery)
                with (
                    patch("pages.load_slides", wraps=pages.load_slides) as mock_slides,
                    patch("pages.threading.Thread"),
                    patch("pages.GLib.timeout_add_seconds", return_value=0),
                ):
                    page = pages.build_progress_page(
                        plan,
                        {"lang": "en_US", "has_pro_entitlement": include_recovery},
                        Adw.NavigationView(),
                    )
                self.assertIsInstance(page, Adw.NavigationPage)
                mock_slides.assert_called_once()
                self.assertIs(
                    mock_slides.call_args.kwargs["include_recovery"],
                    include_recovery,
                )
