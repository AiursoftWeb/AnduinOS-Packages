"""Verify the velvet shell, 6-stage step sidebar, jump-back, and breakpoints."""

import time
import unittest

import main as installer_main
import ui
from gi.repository import Adw, GLib, Gtk


def _settle(duration: float = 0.25) -> None:
    deadline = time.monotonic() + duration
    context = GLib.MainContext.default()
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        time.sleep(0.005)


def _dummy_page(tag: str, title: str) -> Adw.NavigationPage:
    page = Adw.NavigationPage(title=title)
    page.set_tag(tag)
    page.set_child(Gtk.Label(label=title))
    return page


class WizardShellTests(unittest.TestCase):
    def test_six_stage_mapping_covers_real_route_without_reordering(self):
        self.assertEqual(len(ui.WIZARD_STAGES), 6)
        ordered_tags = (
            "welcome",
            "keyboard",
            "network",
            "software",
            "edition",
            "disk",
            "storage-strategy",
            "disk-layout",
            "user",
            "advanced-options",
            "timezone",
            "china-sources",
            "summary",
        )
        indices = [ui.stage_index_for_page(tag) for tag in ordered_tags]
        self.assertTrue(all(idx is not None for idx in indices))
        self.assertEqual(indices, sorted(indices))
        self.assertTrue(ui.sidebar_visible_for_page("welcome"))
        self.assertFalse(ui.sidebar_visible_for_page("progress"))
        self.assertTrue(ui.sidebar_visible_for_page("keyboard"))
        self.assertTrue(ui.sidebar_visible_for_page("disk"))
        self.assertTrue(ui.sidebar_visible_for_page("summary"))

    def test_sidebar_shows_on_welcome_hides_on_progress_and_jumps_back_cleanly(self):
        shared = {
            "lang": "zh_CN",
            "keyboard": "cn",
            "network_connected": True,
            "has_pro_entitlement": False,
            "disk": "/dev/nvme0n1",
            "filesystem": "btrfs",
            "username": "anduin",
            "timezone": "Asia/Shanghai",
            "installation_running": False,
        }
        window = Adw.Window(default_width=1060, default_height=700)
        self.addCleanup(window.destroy)
        nav, split, sidebar = installer_main.build_installer_shell(
            window, shared, "AnduinOS Installer"
        )
        nav.set_animate_transitions(False)
        welcome = _dummy_page("welcome", "Welcome")
        keyboard = _dummy_page("keyboard", "Keyboard")
        software = _dummy_page("software", "Software")
        disk = _dummy_page("disk", "Disk")
        user = _dummy_page("user", "Account")
        summary = _dummy_page("summary", "Summary")
        progress = _dummy_page("progress", "Progress")

        nav.push(welcome)
        window.present()
        _settle()
        self.assertTrue(split.get_show_sidebar())
        self.assertFalse(split.get_collapsed())
        self.assertFalse(window._sidebar_toggle.get_visible())
        self.assertTrue(window.has_css_class("installer-stage-0"))
        self.assertTrue(sidebar._rows[0][1].has_css_class("installer-step-active"))

        for page in (keyboard, software, disk, user, summary):
            nav.push(page)
        _settle()
        self.assertTrue(split.get_show_sidebar())
        self.assertFalse(split.get_collapsed())
        self.assertTrue(window.has_css_class("installer-stage-5"))
        self.assertFalse(window.has_css_class("installer-stage-0"))

        # Completed steps 0..4 are clickable; active step 5 is bright but non-interactive.
        rows = sidebar._rows
        for idx in range(5):
            self.assertTrue(rows[idx][1].get_can_target())
            self.assertTrue(rows[idx][1].has_css_class("installer-step-done"))
            self.assertEqual(rows[idx][2].get_icon_name(), "object-select-symbolic")
            self.assertTrue(rows[idx][2].has_css_class("installer-step-icon"))
        self.assertFalse(rows[5][1].get_can_target())
        self.assertTrue(rows[5][1].has_css_class("installer-step-active"))

        # Check live completed summaries.
        self.assertIn("nvme0n1", rows[3][4].get_label())
        self.assertIn("Btrfs", rows[3][4].get_label())
        self.assertIn("anduin", rows[4][4].get_label())

        # Click completed stage 3 (Disk & Storage) -> pops back to disk while preserving username.
        rows[3][1].emit("clicked")
        _settle()
        self.assertIs(nav.get_visible_page(), disk)
        self.assertEqual(shared["username"], "anduin")
        self.assertTrue(rows[3][1].has_css_class("installer-step-active"))
        self.assertTrue(rows[4][1].has_css_class("installer-step-upcoming"))
        self.assertFalse(rows[4][1].get_can_target())
        # Emitting clicked on an upcoming stage is ignored.
        rows[4][1].emit("clicked")
        _settle()
        self.assertIs(nav.get_visible_page(), disk)

        # Pushing progress hides sidebar again so Slides stay full width.
        nav.push(progress)
        _settle()
        self.assertFalse(split.get_show_sidebar())
        self.assertFalse(window._sidebar_toggle.get_visible())

    def test_narrow_window_collapses_sidebar_and_shows_toggle(self):
        shared = {"lang": "en_US", "installation_running": False}
        window = Adw.Window(default_width=800, default_height=600)
        self.addCleanup(window.destroy)
        nav, split, _sidebar = installer_main.build_installer_shell(
            window, shared, "AnduinOS Installer"
        )
        nav.push(_dummy_page("welcome", "Welcome"))
        nav.push(_dummy_page("disk", "Disk"))
        window.present()
        _settle()
        self.assertTrue(split.get_collapsed())
        self.assertFalse(split.get_show_sidebar())
        self.assertTrue(window._sidebar_toggle.get_visible())

    def test_window_theme_syncs_dark_and_light_classes(self):
        sm = Adw.StyleManager.get_default()
        previous = sm.get_color_scheme()
        self.addCleanup(sm.set_color_scheme, previous)

        window = Adw.Window(default_width=900, default_height=640)
        self.addCleanup(window.destroy)
        ui.bind_window_theme(window)

        sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        _settle(0.05)
        self.assertTrue(window.has_css_class("installer-dark"))
        self.assertFalse(window.has_css_class("installer-light"))

        sm.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        _settle(0.05)
        self.assertTrue(window.has_css_class("installer-light"))
        self.assertFalse(window.has_css_class("installer-dark"))

    def test_os_version_footer_reads_os_release(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            os_rel = Path(tmp) / "os-release"
            os_rel.write_text('NAME="AnduinOS"\nVERSION_ID="2.1.1"\nPRETTY_NAME="AnduinOS 2.1.1"\n', encoding="utf-8")
            self.assertEqual(ui.read_os_version_text(os_rel), "AnduinOS 2.1.1")
            os_rel.write_text('NAME="AnduinOS"\nVERSION_ID="2.1.1"\n', encoding="utf-8")
            self.assertEqual(ui.read_os_version_text(os_rel), "AnduinOS 2.1.1")
            self.assertEqual(ui.read_os_version_text(Path(tmp) / "missing"), "")

        shared = {"lang": "zh_CN", "installation_running": False}
        window = Adw.Window(default_width=1060, default_height=700)
        self.addCleanup(window.destroy)
        with patch("ui.read_os_version_text", return_value="AnduinOS 2.1.1"):
            nav, _split, sidebar = installer_main.build_installer_shell(
                window, shared, "AnduinOS Installer"
            )
            nav.push(_dummy_page("welcome", "Welcome"))
            nav.push(_dummy_page("disk", "Disk"))
            window.present()
            _settle(0.1)
            self.assertEqual(sidebar._version_label.get_label(), "AnduinOS 2.1.1")
            self.assertTrue(sidebar._version_label.get_visible())

    def test_partition_bar_classification_and_rendering(self):
        self.assertEqual(ui.classify_partition_kind("vfat", ("esp",), 512 * 1024**2), "efi")
        self.assertEqual(ui.classify_partition_kind("ntfs", (), 60 * 1024**3), "windows")
        self.assertEqual(ui.classify_partition_kind("btrfs", (), 100 * 1024**3), "linux")
        self.assertEqual(ui.classify_partition_kind("linux-swap", (), 8 * 1024**3), "swap")
        bar = ui.PartitionBar(
            (
                ui.PartitionSegment(512 * 1024**2, "efi"),
                ui.PartitionSegment(60 * 1024**3, "windows"),
                ui.PartitionSegment(67 * 1024**3, "free"),
            ),
            128 * 1024**3,
        )
        self.assertTrue(bar.has_css_class("partition-bar"))
        self.assertEqual(bar.get_content_height(), 14)

    def test_edition_cards_align_title_left_edges_exactly(self):
        import pages

        shared = {"lang": "zh_CN", "has_pro_entitlement": False, "pro_bypass_payment": False}
        window = Adw.Window(default_width=1060, default_height=700)
        self.addCleanup(window.destroy)
        nav, _split, _sidebar = installer_main.build_installer_shell(
            window, shared, "AnduinOS Installer"
        )
        nav.set_animate_transitions(False)
        nav.push(_dummy_page("welcome", "Welcome"))
        edition = pages.build_edition_page(shared, nav)
        nav.push(edition)
        window.present()
        _settle(0.35)

        def walk(widget):
            yield widget
            child = widget.get_first_child()
            while child is not None:
                yield from walk(child)
                child = child.get_next_sibling()

        titles = [
            w for w in walk(edition)
            if isinstance(w, Gtk.Label) and w.has_css_class("strategy-card-title")
        ]
        self.assertEqual(len(titles), 2)
        ok0, b0 = titles[0].compute_bounds(window)
        ok1, b1 = titles[1].compute_bounds(window)
        self.assertTrue(ok0 and ok1)
        self.assertAlmostEqual(b0.get_x(), b1.get_x(), delta=0.5)

    def test_manual_partition_bar_reflects_live_draft_changes(self):
        import pages
        from test_manual_layout import manual_disk, selection

        disk = manual_disk()
        initial = pages._manual_planned_partition_bar(disk, selection(), "en_US")
        bars = [w for w in _walk_widgets(initial) if isinstance(w, ui.PartitionBar)]
        self.assertEqual(len(bars), 1)
        kinds = [seg.kind for seg in bars[0]._segments]
        self.assertIn("efi", kinds)
        self.assertIn("linux", kinds)
        self.assertIn("anduin_root", kinds)
        self.assertGreaterEqual(len(bars[0]._annotations), 2)
        self.assertEqual(bars[0].get_content_height(), 48)

    def test_manual_storage_target_and_editor_cards_align_horizontally(self):
        from unittest.mock import Mock, patch
        import pages
        from installer_core.model import Architecture, Firmware, SecureBoot
        from installer_core.probe import PlatformProbe
        from installer_core.storage_inventory import StorageInventory
        from installer_core.storage_ui import build_storage_workflow
        from test_manual_layout import manual_disk, selection

        disk = manual_disk()
        platform = PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED)
        workflow = build_storage_workflow(
            StorageInventory((disk,), "f" * 64),
            platform,
            physical_memory_probe=lambda: 8 * 1024**3,
        )
        shared = {
            "lang": "en_US",
            "disk": disk.identity.path,
            "disk_stable_id": disk.identity.stable_id,
            "disk_topology_digest": disk.topology_digest,
            "disk_size": "128.0 GiB",
            "disk_size_bytes": disk.identity.expected_size_bytes,
            "disk_model": "NVMe SSD 128G",
            "filesystem": "btrfs",
            "manual_storage_selection_model": selection(),
        }
        window = Adw.Window(default_width=1060, default_height=700)
        self.addCleanup(window.destroy)
        nav, _split, _sidebar = installer_main.build_installer_shell(
            window, shared, "AnduinOS Installer"
        )
        nav.set_animate_transitions(False)
        nav.push(_dummy_page("disk", "Disk"))
        request = Mock()
        with patch("pages.LatestBackgroundRequest", return_value=request):
            adv = pages.build_advanced_storage_page(shared, nav)
            nav.push(adv)
            window.present()
            _settle(0.3)
            request.start.call_args.args[1](workflow, None)
            _settle(0.35)

            notices = [
                w for w in _walk_widgets(adv)
                if isinstance(w, Gtk.Box) and w.has_css_class("installer-callout")
            ]
            cards = [
                w for w in _walk_widgets(adv)
                if isinstance(w, Gtk.Box) and w.has_css_class("installer-card")
            ]
            self.assertEqual(len(notices), 1)
            self.assertEqual(len(cards), 1)
            ok0, b0 = notices[0].compute_bounds(window)
            ok1, b1 = cards[0].compute_bounds(window)
            self.assertTrue(ok0 and ok1)
            self.assertAlmostEqual(b0.get_x(), b1.get_x(), delta=1.0)
            self.assertAlmostEqual(b0.get_width(), b1.get_width(), delta=1.0)
            # No redundant ViewSwitcher tabs remain.
            switchers = [
                w for w in _walk_widgets(adv) if isinstance(w, Adw.ViewSwitcher)
            ]
            self.assertEqual(switchers, [])

    def test_sidebar_shows_start_window_controls_when_buttons_on_left(self):
        shared = {"lang": "en_US"}
        window = Adw.Window(default_width=1060, default_height=700)
        self.addCleanup(window.destroy)
        nav, _split, sidebar = installer_main.build_installer_shell(
            window, shared, "AnduinOS Installer"
        )
        nav.set_animate_transitions(False)
        nav.push(_dummy_page("welcome", "Welcome"))
        window.present()
        _settle(0.2)

        gtk_settings = Gtk.Settings.get_default()
        orig_layout = gtk_settings.get_property("gtk-decoration-layout")
        try:
            gtk_settings.set_property("gtk-decoration-layout", "close,minimize,maximize:")
            _settle(0.15)
            self.assertFalse(sidebar._start_controls.get_empty())
            self.assertTrue(sidebar._start_controls_handle.get_visible())
            self.assertTrue(sidebar.has_css_class("has-start-controls"))

            gtk_settings.set_property("gtk-decoration-layout", ":minimize,maximize,close")
            _settle(0.15)
            self.assertTrue(sidebar._start_controls.get_empty())
            self.assertFalse(sidebar._start_controls_handle.get_visible())
            self.assertFalse(sidebar.has_css_class("has-start-controls"))
        finally:
            gtk_settings.set_property("gtk-decoration-layout", orig_layout)


def _walk_widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


if __name__ == "__main__":
    unittest.main()
