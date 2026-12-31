"""Headless GTK4/Libadwaita GUI tests for AnduinOS App Center Step 05 UI."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.models import (
    AppEntry,
    ExerunnerMatch,
    FlatpakRemote,
    InstalledFlatpak,
    LiveDiscoverFeeds,
)
from anduinos_app_center.theme import TINT_KEYS, build_css_provider
from anduinos_app_center import widgets as store_widgets
from anduinos_app_center.widgets import CATEGORIES, extract_dominant_rgb, make_sparkline_widget
from anduinos_app_center.window import StoreApplication, StoreWindow


def _pump(limit: int = 80) -> None:
    ctx = GLib.MainContext.default()
    count = 0
    while ctx.pending() and count < limit:
        ctx.iteration(False)
        count += 1


def _write_solid_png(path: pathlib.Path, r: float, g: float, b: float, size: int = 64) -> str:
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    cr = cairo.Context(surface)
    cr.set_source_rgba(r, g, b, 1.0)
    cr.rectangle(8, 8, size - 16, size - 16)
    cr.fill()
    surface.write_to_png(str(path))
    return str(path)


class _StubEngine(StoreEngine):
    """Deterministic zero-network StoreEngine for headless GTK4 GUI tests."""

    def __init__(
        self,
        tmp_dir: pathlib.Path,
        *,
        with_live_feeds: bool = True,
        with_exe_runner: bool = True,
        with_companions: bool = False,
        circuit_open: bool = False,
    ) -> None:
        api = FlathubApiClient(
            api_cache_dir=tmp_dir / "api",
            shot_cache_dir=tmp_dir / "shots",
            http_get=lambda _u, _t: (_ for _ in ()).throw(OSError("offline in test")),
        )
        if circuit_open:
            api._shots_circuit_open = True

        def _which(cmd: str) -> str | None:
            if cmd == "anduinos-exe-runner" and with_exe_runner:
                return "/usr/bin/anduinos-exe-runner"
            if with_companions and cmd in ("anduinos-system-updater", "anduinos-apt-apps-manager"):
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

        icon_blue = _write_solid_png(tmp_dir / "blue.png", 0.12, 0.45, 0.95)
        icon_purple = _write_solid_png(tmp_dir / "purple.png", 0.65, 0.22, 0.92)
        icon_green = _write_solid_png(tmp_dir / "green.png", 0.12, 0.78, 0.42)
        icon_amber = _write_solid_png(tmp_dir / "amber.png", 0.94, 0.56, 0.10)

        specs = [
            ("org.blender.Blender", "Blender", "3D creation suite", ["Graphics", "3DGraphics"], icon_amber, True, 250000),
            ("com.obsproject.Studio", "OBS Studio", "Live streaming & recording", ["AudioVideo", "Video"], icon_blue, True, 420000),
            ("org.kde.krita", "Krita", "Digital painting & illustration", ["Graphics", "2DGraphics"], icon_purple, True, 310000),
            ("org.kde.kdenlive", "Kdenlive", "Non-linear video editor", ["AudioVideo", "Video"], icon_blue, True, 280000),
            ("org.inkscape.Inkscape", "Inkscape", "Vector graphics editor", ["Graphics", "VectorGraphics"], icon_purple, True, 190000),
            ("org.gimp.GIMP", "GIMP", "GNU Image Manipulation Program", ["Graphics", "RasterGraphics"], icon_amber, True, 360000),
            ("com.github.tchx84.Flatseal", "Flatseal", "Manage Flatpak permissions", ["Utility", "System"], icon_blue, True, 510000),
            ("org.libreoffice.LibreOffice", "LibreOffice", "Full office productivity suite", ["Office"], icon_green, True, 480000),
            ("md.obsidian.Obsidian", "Obsidian", "Markdown knowledge base", ["Office"], icon_purple, False, 390000),
            ("org.telegram.desktop", "Telegram", "Fast cloud messaging", ["Network", "Chat"], icon_blue, True, 440000),
            ("com.discordapp.Discord", "Discord", "Voice and text chat", ["Network", "Chat"], icon_purple, False, 530000),
            ("com.bitwarden.desktop", "Bitwarden", "Open source password manager", ["Utility", "Security"], icon_blue, True, 260000),
            ("com.valvesoftware.Steam", "Steam", "PC gaming platform", ["Game"], icon_blue, False, 610000),
            ("com.heroicgameslauncher.hgl", "Heroic Games Launcher", "Epic & GOG launcher", ["Game"], icon_green, True, 175000),
            ("org.prismlauncher.PrismLauncher", "Prism Launcher", "Custom Minecraft launcher", ["Game"], icon_green, True, 220000),
            ("com.visualstudio.code", "Visual Studio Code", "Code editing redefined", ["Development", "IDE"], icon_blue, False, 590000),
            ("io.podman_desktop.PodmanDesktop", "Podman Desktop", "Containers & Kubernetes UI", ["Development"], icon_purple, True, 92000),
            ("io.dbeaver.DBeaverCommunity", "DBeaver Community", "Universal database tool", ["Development"], icon_amber, True, 85000),
            ("org.localsend.localsend_app", "LocalSend", "Local network file sharing", ["Utility", "Network"], icon_green, True, 305000),
            ("io.github.peazip.PeaZip", "PeaZip", "Archive manager", ["Utility", "Archiving"], icon_green, True, 115000),
            ("org.videolan.VLC", "VLC", "Universal media player", ["AudioVideo", "Player"], icon_amber, True, 470000),
            ("org.qbittorrent.qBittorrent", "qBittorrent", "Open source BitTorrent client", ["Network", "P2P"], icon_blue, True, 205000),
        ]

        for aid, name, summary, cats, icon_path, verified, monthly in specs:
            self.catalog.apps[aid] = AppEntry(
                app_id=aid,
                name=name,
                summary=summary,
                description=f"{name} full description for GUI testing.",
                developer=f"{name} Team",
                license="GPL-3.0",
                homepage="https://www.anduinos.com",
                version="4.2.0",
                release_date="2026-12-20",
                verified=verified,
                verified_by=f"{name} Org" if verified else "",
                categories=list(cats),
                icon_path=icon_path,
                thumb_url="",
                screenshots=[],
                installed=(aid == "com.github.tchx84.Flatseal"),
                install_scope="system" if aid == "com.github.tchx84.Flatseal" else "",
                monthly_installs=monthly,
            )

        self.installed_map = {
            "com.github.tchx84.Flatseal": InstalledFlatpak(
                app_id="com.github.tchx84.Flatseal",
                scope="system",
                version="2.3.0",
                size="4.2 MB",
            )
        }

        if with_live_feeds:
            self.feeds = LiveDiscoverFeeds(
                app_of_day_id="org.blender.Blender",
                apps_of_week_ids=["com.obsproject.Studio", "org.kde.krita", "org.kde.kdenlive"],
                trending_ids=[
                    "org.localsend.localsend_app",
                    "com.heroicgameslauncher.hgl",
                    "md.obsidian.Obsidian",
                    "org.prismlauncher.PrismLauncher",
                    "io.podman_desktop.PodmanDesktop",
                    "com.bitwarden.desktop",
                ],
                favorites_ids=[
                    "com.github.tchx84.Flatseal",
                    "org.kde.krita",
                    "org.localsend.localsend_app",
                    "md.obsidian.Obsidian",
                    "org.videolan.VLC",
                ],
                recently_added_ids=[
                    "io.podman_desktop.PodmanDesktop",
                    "io.dbeaver.DBeaverCommunity",
                    "io.github.peazip.PeaZip",
                ],
                recently_updated_ids=[
                    "org.blender.Blender",
                    "com.obsproject.Studio",
                    "org.kde.kdenlive",
                    "org.inkscape.Inkscape",
                    "org.libreoffice.LibreOffice",
                    "org.qbittorrent.qBittorrent",
                ],
                popular_ids=[
                    "com.valvesoftware.Steam",
                    "com.visualstudio.code",
                    "com.discordapp.Discord",
                    "com.github.tchx84.Flatseal",
                    "org.libreoffice.LibreOffice",
                    "org.videolan.VLC",
                    "org.telegram.desktop",
                    "com.obsproject.Studio",
                    "md.obsidian.Obsidian",
                ],
                total_downloads=5_250_000_000,
                verified_apps=2336,
                total_apps=3429,
                featured_fav_id="com.github.tchx84.Flatseal",
                featured_fav_series=[1800 + (i * 37) % 600 for i in range(60)],
                featured_fav_avg_daily=2150,
                featured_fav_total=4_200_000,
                loaded_from_api=True,
            )

    def fetch_category_live_async(self, cat_key: str, on_ready) -> None:
        # Keep deterministic offline behavior during GUI tests
        return

    def search_apps(
        self,
        query: str,
        *,
        limit: int = 48,
        include_windows_alternatives: bool = True,
    ) -> tuple[list[ExerunnerMatch], list[AppEntry]]:
        q = query.strip().lower()
        exe_matches: list[ExerunnerMatch] = []
        if include_windows_alternatives and "photoshop" in q:
            exe_matches = [
                ExerunnerMatch(
                    app_id="org.kde.krita",
                    app_name="Krita",
                    target="Adobe Photoshop",
                    template="native_alternative",
                    is_alternative=True,
                    heading="Native Linux alternative",
                    reason="Full digital painting & photo editing suite",
                )
            ]
        hits = [
            app
            for app in self.apps.values()
            if q in app.name.lower() or q in app.summary.lower() or q in app.app_id.lower()
        ][:limit]
        return exe_matches, hits


class AppCenterGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()
        cls.app = StoreApplication()
        cls.app.set_application_id("com.anduinos.AppCenter.DiscoverGuiTest")
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.tmp_path = pathlib.Path(cls._tmpdir.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def test_css_parses_with_zero_gtk_warnings(self) -> None:
        errors: list[str] = []
        provider = build_css_provider(error_sink=errors)
        self.assertIsNotNone(provider)
        self.assertEqual(errors, [], f"GTK4 CSS parser reported warnings/errors: {errors}")

    def test_dominant_rgb_extraction_and_sparkline(self) -> None:
        red_png = _write_solid_png(self.tmp_path / "swatch-red.png", 0.92, 0.12, 0.18)
        r, g, b = extract_dominant_rgb(red_png)
        self.assertGreater(r, 0.75)
        self.assertLess(g, 0.30)
        self.assertLess(b, 0.35)

        # Missing path falls back cleanly without raising
        fr, fg, fb = extract_dominant_rgb(str(self.tmp_path / "nonexistent.png"))
        self.assertTrue(0.0 <= fr <= 1.0 and 0.0 <= fg <= 1.0 and 0.0 <= fb <= 1.0)

        spark = make_sparkline_widget([100, 140, 120, 180, 220, 210], height=48)
        self.assertIsInstance(spark, Gtk.DrawingArea)
        self.assertEqual(spark.get_content_height(), 48)

    def test_discover_8_screens_dark_light_and_category_tints(self) -> None:
        engine = _StubEngine(self.tmp_path / "full", with_live_feeds=True)
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            self.assertTrue(win.has_css_class("store-window"))
            self.assertTrue(
                win.left_split.get_show_sidebar(),
                "248px navigation sidebar must be visible by default on desktop widths",
            )

            # Verify Dark and Light toggles cleanly
            win.set_dark_mode(True)
            _pump()
            self.assertTrue(win.has_css_class("store-dark"))
            self.assertFalse(win.has_css_class("store-light"))

            win.set_dark_mode(False)
            _pump()
            self.assertTrue(win.has_css_class("store-light"))
            self.assertFalse(win.has_css_class("store-dark"))

            # All multi-scale Discover sections rendered
            expected_sections = [
                "hero",
                "quick_chips",
                "apps_of_week",
                "regional",
                "trending",
                "bento_spotlight",
                "collections",
                "favorites",
                "new_on_flathub",
                "fresh_releases",
                "top_charts",
                "category_portals",
            ]
            self.assertEqual(win.discover_builder.rendered_sections, expected_sections)

            # Concise live Flathub footer fits 248px sidebar without ellipsis
            self.assertEqual(win.footer_lbl.get_text(), "5.25B downloads · 2,336 verified")

            # Lazy load more appends both preset spotlight rows then hides button
            self.assertTrue(win.discover_builder.load_next_spotlight())
            self.assertTrue(win.discover_builder.load_next_spotlight())
            self.assertFalse(win.discover_builder.load_next_spotlight())
            self.assertIsNotNone(win.discover_builder.load_more_btn)
            self.assertFalse(win.discover_builder.load_more_btn.get_visible())

            # Optional companion tabs must stay hidden when companions are absent
            self.assertNotIn("updates", win._nav_rows)
            self.assertNotIn("system_apps", win._nav_rows)

            # Dynamic ambient tinting across all 6 categories
            for cat_key, _lbl, _ic, _sub in CATEGORIES:
                win.select_nav(f"cat:{cat_key}")
                _pump()
                self.assertEqual(win.active_tint, cat_key)
                self.assertTrue(win.has_css_class(f"tint-{cat_key}"))
                for other in TINT_KEYS:
                    if other != cat_key:
                        self.assertFalse(win.has_css_class(f"tint-{other}"))

            # Curated Collection subpage applies collection tint and returns cleanly
            win.select_nav("col:creator-studio")
            _pump()
            self.assertEqual(win.active_tint, "create")
            self.assertTrue(win.has_css_class("tint-create"))

            win.select_nav("discover")
            _pump()
            self.assertIsNone(win.active_tint)

            # Detail drawer opens and closes cleanly
            win.open_app_detail(engine.apps["org.blender.Blender"])
            _pump()
            self.assertTrue(win.drawer_split.get_show_sidebar())
            self.assertEqual(win.selected_app.app_id, "org.blender.Blender")
            win.close_app_detail()
            _pump()
            self.assertFalse(win.drawer_split.get_show_sidebar())
        finally:
            win.close()
            _pump()
            engine.close()

    def test_offline_degradation_hides_online_shelves_and_renders_cleanly(self) -> None:
        engine = _StubEngine(
            self.tmp_path / "offline",
            with_live_feeds=False,
            circuit_open=True,
        )
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            sections = win.discover_builder.rendered_sections
            self.assertIn("hero", sections)
            self.assertIn("regional", sections)
            self.assertIn("collections", sections)
            self.assertIn("top_charts", sections)
            self.assertIn("category_portals", sections)
            # Online-only feeds auto-hide cleanly when offline
            self.assertNotIn("trending", sections)
            self.assertNotIn("favorites", sections)
            self.assertNotIn("new_on_flathub", sections)
            self.assertNotIn("fresh_releases", sections)

            # Local file install confirmation defaults safely to cancel
            dlg = win._confirm_install_file("/tmp/demo.flatpakref", "Demo App", "org.example.Demo")
            self.assertEqual(dlg.get_default_response(), "cancel")
            self.assertIn("Only install files from sources you trust.", dlg.get_body())
            dlg.close()

            # Empty search without exe-runner must not suggest Photoshop
            win_no_exe = StoreWindow(
                self.app,
                engine=_StubEngine(self.tmp_path / "no_exe", with_live_feeds=False, with_exe_runner=False),
                auto_load=False,
            )
            try:
                _pump()
                win_no_exe.search_entry.set_text("nonexistent-xyz-app")
                win_no_exe.run_search_now()
                _pump()
                first = win_no_exe.content_box.get_first_child()
                self.assertIsInstance(first, Adw.StatusPage)
                self.assertEqual(first.get_description(), "Try a different search term or browse categories.")
            finally:
                win_no_exe.close()
                _pump()
        finally:
            win.close()
            _pump()
            engine.close()

    def test_spotlight_search_exe_banner_and_companion_tabs(self) -> None:
        engine = _StubEngine(
            self.tmp_path / "companions",
            with_live_feeds=False,
            with_exe_runner=True,
            with_companions=True,
        )
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            # When companions are present, optional tabs appear automatically
            self.assertIn("updates", win._nav_rows)
            self.assertIn("system_apps", win._nav_rows)

            win.select_nav("cat:develop")
            _pump()
            self.assertIs(win.nav_list.get_selected_row(), win._nav_rows["cat:develop"])

            win.search_entry.set_text("photoshop")
            win.run_search_now()
            _pump()
            # Active search clears sidebar category highlight so users know search is global
            self.assertIsNone(win.nav_list.get_selected_row())
            first = win.content_box.get_first_child()
            self.assertIsNotNone(first)
            self.assertTrue(first.has_css_class("exe-banner-card"))

            # Spurious GTK4 row-selected (e.g. sidebar un-collapse focus restore on window resize)
            # must NEVER hijack active search results or leave a ghost sidebar highlight
            win.nav_list.select_row(win._nav_rows["installed"])
            _pump()
            self.assertEqual(win.search_entry.get_text(), "photoshop")
            self.assertEqual(win.current_nav, "cat:develop")
            self.assertIsNone(win.nav_list.get_selected_row())

            # Explicit sidebar row activation DOES navigate & auto-collapses narrow overlay sidebar
            win.left_split.set_collapsed(True)
            win.left_split.set_show_sidebar(True)
            win.nav_list.emit("row-activated", win._nav_rows["discover"])
            _pump()
            self.assertEqual(win.current_nav, "discover")
            self.assertEqual(win.search_entry.get_text(), "")
            self.assertFalse(win.left_split.get_show_sidebar())

            # Re-entering a Collection subpage and activating Discover returns to Discover cleanly
            win.select_nav("col:creator-studio")
            _pump()
            self.assertEqual(win.current_nav, "col:creator-studio")
            win.nav_list.emit("row-activated", win._nav_rows["discover"])
            _pump()
            self.assertEqual(win.current_nav, "discover")

            # Re-verify clearing search restores previous category highlight
            win.select_nav("cat:develop")
            win.search_entry.set_text("photoshop")
            win.run_search_now()
            _pump()
            win.search_entry.set_text("")
            win.run_search_now()
            _pump()
            self.assertEqual(win.current_nav, "cat:develop")
            self.assertIs(win.nav_list.get_selected_row(), win._nav_rows["cat:develop"])
        finally:
            win.close()
            _pump()
            engine.close()

    def test_window_minimum_width_fits_narrow_desktop_without_clipping(self) -> None:
        engine = _StubEngine(self.tmp_path / "width", with_live_feeds=True)
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            navs = (
                "discover",
                "installed",
                "cat:work",
                "cat:create",
                "cat:develop",
                "cat:play",
                "cat:chat",
                "cat:utilities",
                "col:creator-studio",
                "col:linux-gaming",
                "col:windows-switchers",
            )
            for nav in navs:
                win.select_nav(nav)
                _pump()
                content_min_w, _c_nat, _c1, _c2 = win.content_box.measure(Gtk.Orientation.HORIZONTAL, -1)
                self.assertLessEqual(
                    content_min_w,
                    720,
                    f"Page {nav!r} content_box min width {content_min_w}px risks clipping at 780x560 minimum window",
                )
                min_w, _nat_w, _b1, _b2 = win.measure(Gtk.Orientation.HORIZONTAL, -1)
                self.assertLessEqual(
                    min_w,
                    780,
                    f"Page {nav!r} window min width {min_w}px exceeds 780px minimum desktop window",
                )
        finally:
            win.close()
            _pump()
            engine.close()

    def test_icon_cache_lru_is_bounded_and_arm64_empty_collections_hide_cleanly(self) -> None:
        # 1. Verify _ICON_CACHE enforces bounded LRU cap (prevents unbounded RAM growth)
        orig_cap = store_widgets._MAX_ICON_TEXTURES
        store_widgets._ICON_CACHE.clear()
        try:
            store_widgets._MAX_ICON_TEXTURES = 3
            icon_dir = self.tmp_path / "lru_icons"
            icon_dir.mkdir(parents=True, exist_ok=True)
            paths = [
                _write_solid_png(icon_dir / f"ic_{i}.png", 0.2 * (i % 5), 0.4, 0.7, 32)
                for i in range(6)
            ]
            for p in paths:
                self.assertIsNotNone(store_widgets._load_cached_icon_texture(p))
                self.assertLessEqual(len(store_widgets._ICON_CACHE), 3)
            # Only the 3 most recently loaded icons remain cached
            self.assertEqual(list(store_widgets._ICON_CACHE.keys()), paths[-3:])
        finally:
            store_widgets._MAX_ICON_TEXTURES = orig_cap
            store_widgets._ICON_CACHE.clear()

        # 2. Simulate an ARM64 / minimal mirror where NO curated collection or spotlight preset matches
        engine = _StubEngine(self.tmp_path / "arm64_minimal", with_live_feeds=False)
        only_app = AppEntry(
            app_id="org.example.Arm64OnlyApp",
            name="ARM64 Native Tool",
            summary="Cross-architecture sample app",
            description="Minimal test app.",
            developer="ARM64 Dev",
            license="MIT",
            homepage="",
            version="1.0",
            release_date="2026-12-20",
            verified=True,
            verified_by="example.org",
            categories=["Utility"],
        )
        engine.catalog.apps.clear()
        engine.catalog.apps[only_app.app_id] = only_app
        engine.installed_map.clear()

        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            # Empty collections must be omitted cleanly instead of rendering 0-app cards
            self.assertNotIn("collections", win.discover_builder.rendered_sections)
            self.assertNotIn("collections", win.discover_builder.section_anchors)
            # Load More button must stay hidden when no extra spotlight presets have apps
            self.assertIsNotNone(win.discover_builder.load_more_btn)
            self.assertFalse(win.discover_builder.load_more_btn.get_visible())

            # Navigating directly to an empty collection renders a clean StatusPage fallback
            win.select_nav("col:linux-gaming")
            _pump()
            found_status = False
            child = win.content_box.get_first_child()
            while child is not None:
                if isinstance(child, Adw.StatusPage):
                    found_status = True
                    break
                child = child.get_next_sibling()
            self.assertTrue(found_status, "Empty collection subpage must render an Adw.StatusPage fallback")
        finally:
            win.close()
            _pump()
            engine.close()


if __name__ == "__main__":
    unittest.main()
