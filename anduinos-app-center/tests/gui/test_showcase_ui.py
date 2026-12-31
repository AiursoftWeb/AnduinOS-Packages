"""Headless GTK4/Libadwaita GUI tests for Step 13.6 (Showcase View for Collections, Categories & Top Charts Podium)."""

from __future__ import annotations

import pathlib
import subprocess
import tempfile
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, GLib, Gtk

from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.models import AppEntry, LiveDiscoverFeeds
from anduinos_app_center.widgets import build_appstream_meta_line, extract_appstream_blurb
from anduinos_app_center.window import StoreWindow


def _pump(cycles: int = 24) -> None:
    ctx = GLib.MainContext.default()
    for _ in range(cycles):
        while ctx.pending():
            ctx.iteration(False)


def _walk(root: Gtk.Widget) -> list[Gtk.Widget]:
    out: list[Gtk.Widget] = []
    stack: list[Gtk.Widget] = [root]
    while stack:
        w = stack.pop()
        out.append(w)
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    return out


def _make_app(
    app_id: str,
    name: str,
    *,
    summary: str = "",
    description: str = "",
    cat: str = "Graphics",
    monthly: int = 45000,
    installed: bool = False,
    license_str: str = "GPL-3.0",
) -> AppEntry:
    return AppEntry(
        app_id=app_id,
        name=name,
        summary=summary or f"{name} creative studio tool",
        description=description or f"{name} offers rich desktop workflows and native performance for creators.",
        developer=f"{name} Project",
        license=license_str,
        homepage="https://flathub.org",
        version="2.4.0",
        release_date="2026-12-15",
        verified=True,
        verified_by=f"{name.lower()}.org",
        categories=[cat],
        monthly_installs=monthly,
        installed=installed,
    )


class _StubShowcaseEngine(StoreEngine):
    def __init__(self, cache_root: pathlib.Path) -> None:
        super().__init__(
            cache_root=cache_root,
            locale_tag="en_US",
            flatpak_env=FlatpakEnvironment(
                system_root=cache_root / "none-sys",
                user_root=cache_root / "none-usr",
                runner=lambda cmd, _t: subprocess.CompletedProcess(cmd, 0, "", ""),
            ),
            api_client=FlathubApiClient(
                cache_root / "api",
                cache_root / "shots",
                http_get=lambda _u, _t: b"{}",
            ),
            which_fn=lambda _c: None,
        )
        apps = [
            _make_app("org.blender.Blender", "Blender", summary="3D creation suite", monthly=240000),
            _make_app("org.kde.krita", "Krita", summary="Digital painting", monthly=185000, installed=True),
            _make_app("com.obsproject.Studio", "OBS Studio", summary="Live streaming & recording", monthly=210000),
            _make_app("org.kde.kdenlive", "Kdenlive", summary="Video editor", monthly=145000),
            _make_app("org.inkscape.Inkscape", "Inkscape", summary="Vector editor", monthly=120000),
            _make_app("org.gimp.GIMP", "GIMP", summary="Image manipulation program", monthly=195000),
            _make_app("org.audacityteam.Audacity", "Audacity", summary="Audio editor", monthly=110000),
            _make_app("com.bambulab.BambuStudio", "Bambu Studio", summary="3D printing slicer", monthly=98000),
            _make_app("org.darktable.Darktable", "Darktable", summary="RAW photography workflow", monthly=76000),
            _make_app("org.shotcut.Shotcut", "Shotcut", summary="Cross-platform video editor", monthly=68000),
            _make_app("org.ardour.Ardour", "Ardour", summary="Digital audio workstation", monthly=54000),
            _make_app("org.pitivi.Pitivi", "Pitivi", summary="Intuitive video editor", monthly=42000),
        ]
        self.catalog.apps = {a.app_id: a for a in apps}
        self.category_live_order["create"] = [a.app_id for a in apps]
        self.chart_ids["popular"] = [a.app_id for a in apps]
        self.chart_loaded_pages["popular"] = 1
        self.chart_total_pages["popular"] = 1
        self.feeds = LiveDiscoverFeeds(
            popular_ids=[a.app_id for a in apps],
            loaded_from_api=True,
        )

    def fetch_category_live_async(self, cat_key: str, on_ready) -> None:
        return


class ShowcaseViewGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()
        cls.app = Adw.Application(application_id="com.anduinos.AppCenter.ShowcaseUiTest")
        cls.app.register(None)

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_appstream_blurb_and_meta_line_formatting(self) -> None:
        short_app = _make_app(
            "org.kde.kdenlive",
            "Kdenlive",
            summary="Video editor",
            description="Kdenlive is a non-linear multi-track video editor for Linux desktops.",
            license_str="GPL-3.0-or-later",
        )
        blurb = extract_appstream_blurb(short_app, prefer_rich=True)
        self.assertIn("Video editor", blurb)
        self.assertIn("multi-track", blurb)

        meta = build_appstream_meta_line(short_app)
        self.assertEqual(meta, "Kdenlive Project · GPL-3.0-or-later")

        # Markdown emphasis is stripped while upstream packaging disclaimers stay intact
        vscode_app = _make_app(
            "com.visualstudio.code",
            "Visual Studio Code",
            summary="Code editing. Redefined",
            description=(
                "**NOTE: This is the proprietary Microsoft build of Visual Studio Code, "
                "packaged into a Flatpak. This repackaging is not supported by Microsoft.**\n\n"
                "Visual Studio Code is a lightweight yet powerful **source code editor** for Linux."
            ),
        )
        vs_blurb = extract_appstream_blurb(vscode_app, prefer_rich=True)
        self.assertNotIn("**", vs_blurb)
        self.assertIn("NOTE:", vs_blurb)
        self.assertIn("not supported by Microsoft", vs_blurb)

        # Already descriptive summaries (>=26 chars) stay concise and skip disclaimers
        sober_app = _make_app(
            "org.vinegarhq.Sober",
            "Sober",
            summary="Play, chat & explore on Roblox",
            description="Not affiliated with Roblox. Research project, use at your own risk.",
        )
        self.assertEqual(extract_appstream_blurb(sober_app, prefer_rich=True), "Play, chat & explore on Roblox")

    def test_collection_showcase_hero_carousel_and_full_visual_gallery(self) -> None:
        engine = _StubShowcaseEngine(self.tmp_path / "col")
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            win.select_nav("col:creator-studio")
            _pump()

            self.assertEqual(win.active_tint, "create")
            self.assertTrue(win.has_css_class("tint-create"))

            widgets = _walk(win.content_box)
            labels = [w.get_text() for w in widgets if isinstance(w, Gtk.Label)]
            self.assertIn("8 Handpicked · 1 Installed", labels)
            self.assertIn("Featured Highlights", labels)
            self.assertIn("More in This Collection", labels)
            self.assertTrue(any("1/5" in t for t in labels), labels)

            # Hero #1 + 7 remaining collection apps all render as rich visual showcase cards (zero duplicates, zero plain tiles)
            cinema_cards = [w for w in widgets if w.has_css_class("cinema-poster-card")]
            self.assertEqual(len(cinema_cards), 7)
            compact_cards = [w for w in widgets if w.has_css_class("glass-card-interactive")]
            self.assertEqual(len(compact_cards), 0)
            slide_chips = [
                w
                for w in widgets
                if isinstance(w, Gtk.Button)
                and (w.has_css_class("showcase-slide-chip") or w.has_css_class("showcase-slide-chip-active"))
            ]
            self.assertEqual(len(slide_chips), 5)

            # Carousel Next / Prev buttons cycle smoothly
            next_btn = next(
                (w for w in widgets if isinstance(w, Gtk.Button) and w.get_icon_name() == "go-next-symbolic"),
                None,
            )
            self.assertIsNotNone(next_btn)
            assert next_btn is not None
            next_btn.emit("clicked")
            _pump()
            labels_after = [w.get_text() for w in _walk(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertTrue(any("2/5" in t for t in labels_after), labels_after)

            prev_btn = next(
                (
                    w
                    for w in _walk(win.content_box)
                    if isinstance(w, Gtk.Button) and w.get_icon_name() == "go-previous-symbolic"
                ),
                None,
            )
            self.assertIsNotNone(prev_btn)
            assert prev_btn is not None
            prev_btn.emit("clicked")
            _pump()
            labels_back = [w.get_text() for w in _walk(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertTrue(any("1/5" in t for t in labels_back), labels_back)

            # Narrow-window width budget
            min_w, _nat_w, _mb, _nb = win.content_box.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(min_w, 730, f"Collection showcase min width too wide: {min_w}px")
        finally:
            win.close()
            _pump()
            engine.close()

    def test_category_showcase_renders_hero_8_visual_cards_and_directory_tail(self) -> None:
        engine = _StubShowcaseEngine(self.tmp_path / "cat")
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            win.select_nav("cat:create")
            _pump()

            self.assertEqual(win.active_tint, "create")
            widgets = _walk(win.content_box)
            labels = [w.get_text() for w in widgets if isinstance(w, Gtk.Label)]
            self.assertIn("Ranked by Flathub Popularity", labels)
            self.assertIn("Featured Highlights", labels)
            self.assertIn("Visual Highlights", labels)
            self.assertIn("More in Create & Media", labels)

            # Hero (#1) + 8 visual showcase cards (#2..#9); remaining 3 apps (#10..#12) form the compact directory tail
            cinema_cards = [w for w in widgets if w.has_css_class("cinema-poster-card")]
            self.assertEqual(len(cinema_cards), 8)
            compact_cards = [w for w in widgets if w.has_css_class("glass-card-interactive")]
            self.assertEqual(len(compact_cards), 3)

            min_w, _nat_w, _mb, _nb = win.content_box.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(min_w, 730, f"Category showcase min width too wide: {min_w}px")
        finally:
            win.close()
            _pump()
            engine.close()

    def test_top_charts_renders_visual_podium_above_ranked_list(self) -> None:
        engine = _StubShowcaseEngine(self.tmp_path / "charts")
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            win.select_nav("charts")
            _pump()

            widgets = _walk(win.content_box)
            podium_cards = [w for w in widgets if w.has_css_class("cinema-poster-card")]
            self.assertEqual(len(podium_cards), 3)
            self.assertTrue(any(w.has_css_class("poster-badge-gold") for w in widgets))
            self.assertTrue(any(w.has_css_class("poster-badge-silver") for w in widgets))
            self.assertTrue(any(w.has_css_class("poster-badge-bronze") for w in widgets))

            # Remaining 9 apps (#4..#12) in 2-col compact ranked list
            list_cards = [w for w in widgets if w.has_css_class("glass-card-interactive")]
            self.assertEqual(len(list_cards), 9)

            min_w, _nat_w, _mb, _nb = win.content_box.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(min_w, 730, f"Top Charts podium min width too wide: {min_w}px")
        finally:
            win.close()
            _pump()
            engine.close()

    def test_rtl_showcase_carousel_uses_gtk_native_directional_icons(self) -> None:
        engine = _StubShowcaseEngine(self.tmp_path / "rtl")
        prev_dir = Gtk.Widget.get_default_direction()
        Gtk.Widget.set_default_direction(Gtk.TextDirection.RTL)
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            win.select_nav("col:creator-studio")
            _pump()
            nav_btns = [
                w
                for w in _walk(win.content_box)
                if isinstance(w, Gtk.Button) and w.has_css_class("showcase-nav-btn")
            ]
            self.assertEqual(len(nav_btns), 2)
            # GTK4/Adwaita natively resolves go-previous-symbolic-rtl / go-next-symbolic-rtl outward
            by_tip = {b.get_tooltip_text(): b.get_icon_name() for b in nav_btns}
            self.assertEqual(by_tip.get("Previous spotlight"), "go-previous-symbolic")
            self.assertEqual(by_tip.get("Next spotlight"), "go-next-symbolic")
        finally:
            win.close()
            Gtk.Widget.set_default_direction(prev_dir)
            _pump()
            engine.close()


if __name__ == "__main__":
    unittest.main()
