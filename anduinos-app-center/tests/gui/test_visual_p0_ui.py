"""Headless GTK4/Libadwaita GUI tests for Track A #3 (#2978-P0 Visual Foundation)."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.models import AppEntry, FlatpakRemote
from anduinos_app_center.theme import STORE_CSS, TINT_KEYS, build_css_provider
from anduinos_app_center.window import StoreWindow


def _pump(limit: int = 80) -> None:
    ctx = GLib.MainContext.default()
    count = 0
    while ctx.pending() and count < limit:
        ctx.iteration(False)
        count += 1


def _walk(widget: Gtk.Widget) -> list[Gtk.Widget]:
    out: list[Gtk.Widget] = [widget]
    child = widget.get_first_child()
    while child is not None:
        out.extend(_walk(child))
        child = child.get_next_sibling()
    return out


class _StubP0Engine(StoreEngine):
    def __init__(self, tmp_dir: pathlib.Path) -> None:
        api = FlathubApiClient(
            api_cache_dir=tmp_dir / "api",
            shot_cache_dir=tmp_dir / "shots",
            http_get=lambda _u, _t: (_ for _ in ()).throw(OSError("offline in test")),
        )

        def _which(cmd: str) -> str | None:
            if cmd in ("anduinos-system-updater", "anduinos-apt-apps-manager"):
                return f"/usr/bin/{cmd}"
            return None

        super().__init__(
            cache_root=tmp_dir / "cache",
            locale_tag="en_US",
            flatpak_env=FlatpakEnvironment(runner=lambda _c, _t: None),  # type: ignore[arg-type]
            api_client=api,
            which_fn=_which,
        )
        self.remotes = [
            FlatpakRemote(name="flathub", url="https://dl.flathub.org/repo/", scope="system")
        ]
        cat_samples = (
            ("work", "Office"),
            ("create", "Graphics"),
            ("develop", "Development"),
            ("play", "Game"),
            ("chat", "Network"),
            ("utilities", "Utility"),
        )
        for cat, freedesktop_cat in cat_samples:
            aid = f"org.example.{cat.title()}"
            self.catalog.apps[aid] = AppEntry(
                app_id=aid,
                name=f"Sample {cat.title()}",
                summary=f"Sample app for {cat}",
                description="",
                developer="Example Dev",
                license="GPL-3.0",
                homepage="https://example.org",
                version="1.0",
                release_date="2026-12-01",
                verified=True,
                verified_by="example.org",
                categories=[freedesktop_cat],
                monthly_installs=50000,
            )

    def load_catalog(self, force_rebuild: bool = False):  # type: ignore[override]
        return list(self.catalog.apps.values())

    def fetch_discover_feeds(self):  # type: ignore[override]
        return None


class VisualP0FoundationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()
        cls.app = Adw.Application(application_id="com.anduinos.AppCenter.VisualP0GuiTest")
        cls.app.register(None)

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_glass_card_v13_thin_skin_css_budget_and_hygiene(self) -> None:
        errors: list[str] = []
        build_css_provider(error_sink=errors)
        self.assertEqual(errors, [], f"CSS parsing errors: {errors}")

        non_blank = [line for line in STORE_CSS.splitlines() if line.strip()]
        self.assertLessEqual(
            len(non_blank),
            165,
            f"Glass Card v1.3 thin-skin CSS must stay concise (<=165 lines), got {len(non_blank)}",
        )
        for forbidden in (
            "overlay-split-view > border",
            "popover > contents",
            "popover > arrow",
            "scale trough",
            "color-mix(in oklch",
            "color-mix(",
            ".store-sidebar-controls",
            ".shot-stage-contain",
        ):
            self.assertNotIn(forbidden, STORE_CSS, f"Forbidden CSS pattern present: {forbidden}")
        self.assertIn(
            "button.hero-dot-btn.hero-dot-active:hover .hero-dot-pip",
            STORE_CSS,
            "Active Hero carousel dot must retain accent color when hovered in dark mode",
        )

    def test_sidebar_window_handle_alignment_badges_and_no_redundant_header_title(self) -> None:
        engine = _StubP0Engine(self.tmp_path / "p0")
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            # 1. Start window controls hosted in Gtk.WindowHandle synced to notify::empty
            self.assertIsInstance(win._start_controls_handle, Gtk.WindowHandle)
            self.assertIs(win._start_controls_handle.get_child(), win._start_controls)
            self.assertEqual(
                win._start_controls_handle.get_visible(),
                not win._start_controls.get_empty(),
            )
            self.assertIsInstance(win._brand_handle, Gtk.WindowHandle)

            # 2. No redundant HeaderBar page title label; window title still updates cleanly
            self.assertFalse(hasattr(win, "page_title_lbl"))
            self.assertIn("App Center", win.get_title() or "")

            # 3. Sidebar count badges vertically centered (20px pills, never stretched vertically)
            self.assertEqual(win.installed_badge.get_valign(), Gtk.Align.CENTER)
            self.assertEqual(win.installed_badge.get_halign(), Gtk.Align.END)
            self.assertTrue(win.installed_badge.has_css_class("store-nav-badge"))
            self.assertIsNotNone(win.updates_badge)
            assert win.updates_badge is not None
            self.assertEqual(win.updates_badge.get_valign(), Gtk.Align.CENTER)
            self.assertEqual(win.updates_badge.get_halign(), Gtk.Align.END)
            self.assertTrue(win.updates_badge.has_css_class("store-nav-badge"))
        finally:
            win.close()
            _pump()
            engine.close()

    def test_all_six_category_masthead_icons_are_centered_in_adw_bin(self) -> None:
        engine = _StubP0Engine(self.tmp_path / "cats")
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            win._catalog_loaded = True
            for cat_key in TINT_KEYS:
                win.select_nav(f"cat:{cat_key}")
                _pump()
                plates = [
                    w
                    for w in _walk(win.content_box)
                    if w.has_css_class("showcase-masthead-icon")
                ]
                self.assertEqual(len(plates), 1, f"Expected 1 masthead icon plate on cat:{cat_key}")
                plate = plates[0]
                self.assertIsInstance(plate, Adw.Bin, f"icon_plate on cat:{cat_key} must be Adw.Bin")
                assert isinstance(plate, Adw.Bin)
                child = plate.get_child()
                self.assertIsInstance(child, Gtk.Image)
                assert isinstance(child, Gtk.Image)
                self.assertEqual(child.get_halign(), Gtk.Align.CENTER)
                self.assertEqual(child.get_valign(), Gtk.Align.CENTER)
                self.assertFalse(plate.get_hexpand())
                self.assertFalse(plate.get_vexpand())
        finally:
            win.close()
            _pump()
            engine.close()


if __name__ == "__main__":
    unittest.main()
