"""Headless GTK4/Libadwaita GUI tests for Track A #5 (#2978-P1 Six-Page Visual Polish + Updates v3)."""

from __future__ import annotations

import colorsys
import hashlib
import pathlib
import subprocess
import tempfile
import unittest

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.models import (
    AppEntry,
    AppLiveDetail,
    FlatpakRemote,
    InstalledFlatpak,
    SystemAppItem,
    SystemUpdatePackage,
    SystemUpdateSnapshot,
)
from anduinos_app_center.widgets import (
    make_async_media_frame,
    normalize_brand_rgb,
    probe_screenshot_traits,
)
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


class _StubP1Engine(StoreEngine):
    def __init__(self, tmp_dir: pathlib.Path) -> None:
        api = FlathubApiClient(
            api_cache_dir=tmp_dir / "api",
            shot_cache_dir=tmp_dir / "shots",
            http_get=lambda _u, _t: (_ for _ in ()).throw(OSError("offline in test")),
        )
        super().__init__(
            cache_root=tmp_dir / "cache",
            locale_tag="en_US",
            flatpak_env=FlatpakEnvironment(
                system_root=tmp_dir / "none-sys",
                user_root=tmp_dir / "none-usr",
                runner=lambda cmd, _t: subprocess.CompletedProcess(cmd, 0, "", ""),
            ),
            api_client=api,
            which_fn=lambda cmd: (
                f"/usr/bin/{cmd}"
                if cmd in ("anduinos-system-updater", "anduinos-apt-apps-manager")
                else None
            ),
        )
        self.remotes = [
            FlatpakRemote(name="flathub", url="https://dl.flathub.org/repo/", scope="system")
        ]
        samples = (
            ("org.blender.Blender", "Blender", "Free and open source 3D creation suite", "Blender Foundation", "GPL-3.0", "4.3.2", True, "4.3.1", True, 412000),
            ("com.obsproject.Studio", "OBS Studio", "Live streaming and video recording", "OBS Project", "GPL-2.0", "31.0.0", True, "30.2.3", True, 310000),
            ("org.gimp.GIMP", "GNU Image Manipulation Program", "Create images and edit photographs", "GIMP Team", "GPL-3.0", "3.0.0", True, "3.0.0", False, 290000),
            ("org.kde.krita", "Krita", "Digital painting & illustration", "KDE", "GPL-3.0", "5.2.6", False, "", False, 210000),
        )
        for aid, name, summary, dev, lic, ver, inst, inst_ver, upd, monthly in samples:
            self.catalog.apps[aid] = AppEntry(
                app_id=aid,
                name=name,
                summary=summary,
                description=f"Full description for {name}.",
                developer=dev,
                license=lic,
                homepage="https://example.org",
                version=ver,
                release_date="2026-12-01",
                verified=True,
                verified_by=dev,
                categories=["Graphics"],
                monthly_installs=monthly,
                installed=inst,
                install_scope="system" if inst else "",
                installed_version=inst_ver,
                update_available=upd,
            )
            if inst:
                self.installed_map[aid] = InstalledFlatpak(
                    app_id=aid,
                    scope="system",
                    version=inst_ver,
                    size="200 MB",
                    origin="flathub",
                )
            if upd:
                self.available_updates.add(aid)

    def load_catalog(self, force_rebuild: bool = False):  # type: ignore[override]
        return list(self.catalog.apps.values())

    def fetch_discover_feeds(self):  # type: ignore[override]
        return None


class VisualP1SixPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()
        cls.app = Adw.Application(application_id="com.anduinos.AppCenter.VisualP1GuiTest")
        cls.app.register(None)

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_updates_v3_up_to_date_hides_empty_groups_and_has_single_green_icon(self) -> None:
        engine = _StubP1Engine(self.tmp_path / "u3-ok")
        for app in engine.catalog.apps.values():
            app.update_available = False
        engine.available_updates.clear()
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="updates")
        try:
            snap = SystemUpdateSnapshot(
                checked_at=1798530000,
                update_count=0,
                security_count=0,
                total_download_bytes=0,
                upgradable=(),
                kept_back=(),
                reboot_required=False,
                reboot_packages=(),
                btrfs_snapshots_active=True,
                unattended_enabled=True,
                apt_busy=False,
                last_refresh_timestamp=1798529500,
            )
            win._system_updates = snap
            win._system_updates_loaded_at = 9e9
            win._system_updates_loading = False
            win._updates_checked = True
            win._render_current()
            _pump()

            widgets = _walk(win.content_box)
            labels = [w.get_text() for w in widgets if isinstance(w, Gtk.Label)]
            buttons = [w.get_label() for w in widgets if isinstance(w, Gtk.Button) and w.get_label()]

            self.assertIn("Everything is up to date", labels)
            self.assertIn("Automatic", labels)
            self.assertIn("Security updates", labels)
            self.assertIn("Snapshot before upgrading", labels)
            self.assertIn("On", labels)
            # Empty collections must NOT render at all
            self.assertFalse(any(t.startswith("System packages") for t in labels))
            self.assertFalse(any(t.startswith("Apps") for t in labels))
            self.assertNotIn("Up to Date", buttons)
            self.assertEqual(buttons, ["Check for Updates"])
            # Strictly 1 status icon on the entire up-to-date page (excluding Gtk.Switch internal glyphs)
            images = [
                w
                for w in widgets
                if isinstance(w, Gtk.Image) and not isinstance(w.get_parent(), Gtk.Switch)
            ]
            self.assertEqual(len(images), 1)
            self.assertEqual(images[0].get_icon_name(), "object-select-symbolic")
        finally:
            win.close()
            _pump()
            engine.close()

    def test_updates_v3_pending_strict_icons_inline_security_and_boxed_list(self) -> None:
        engine = _StubP1Engine(self.tmp_path / "u3-pend")
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="updates")
        try:
            pkgs = (
                SystemUpdatePackage("linux-image-generic", "6.8.0-49", "6.8.0-51", 92_000_000, True, "Kernel"),
                SystemUpdatePackage("mesa-vulkan-drivers", "24.2.3", "24.2.6", 12_000_000, False, "Mesa"),
            )
            snap = SystemUpdateSnapshot(
                checked_at=1798530000,
                update_count=2,
                security_count=1,
                total_download_bytes=104_000_000,
                upgradable=pkgs,
                kept_back=(),
                reboot_required=False,
                reboot_packages=(),
                btrfs_snapshots_active=True,
                unattended_enabled=True,
                apt_busy=False,
                last_refresh_timestamp=1798529500,
            )
            win._system_updates = snap
            win._system_updates_loaded_at = 9e9
            win._system_updates_loading = False
            win._updates_checked = True
            win._render_current()
            _pump()

            widgets = _walk(win.content_box)
            labels = [w.get_text() for w in widgets if isinstance(w, Gtk.Label)]
            self.assertIn("4 updates available", labels)
            self.assertIn("Automatic", labels)
            self.assertIn("System packages · 2", labels)
            self.assertIn("Apps · 2", labels)
            # Inline red security label, zero security pill
            sec_labels = [w for w in widgets if isinstance(w, Gtk.Label) and w.has_css_class("updates-sec-inline")]
            self.assertEqual(len(sec_labels), 1)
            self.assertEqual(sec_labels[0].get_text(), " · Security")
            self.assertFalse(any(w.has_css_class("updates-security-pill") for w in widgets))
            # 3 boxed lists (Automatic + System packages + Apps)
            boxed = [w for w in widgets if isinstance(w, Gtk.ListBox) and w.has_css_class("updates-boxed-list")]
            self.assertEqual(len(boxed), 3)
            # Icons: 1 top down-arrow + 2 app icons (32px) = 3 total (excluding Gtk.Switch internal glyphs)
            images = [
                w
                for w in widgets
                if isinstance(w, Gtk.Image) and not isinstance(w.get_parent(), Gtk.Switch)
            ]
            self.assertEqual(len(images), 3)
            self.assertEqual(images[0].get_icon_name(), "go-down-symbolic")
            self.assertEqual(sum(1 for i in images if i.get_pixel_size() == 32), 2)
        finally:
            win.close()
            _pump()
            engine.close()

    def test_discover_installed_charts_drawer_and_system_apps_p1_contracts(self) -> None:
        engine = _StubP1Engine(self.tmp_path / "p1-all")
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="discover")
        try:
            win._catalog_loaded = True
            win._render_current()
            _pump()

            # 1. Discover: lightweight segmented bar + accent eyebrow (zero badge-aotd-pill)
            disc_widgets = _walk(win.content_box)
            self.assertTrue(any(w.has_css_class("seg-bar") for w in disc_widgets))
            self.assertTrue(any(w.has_css_class("seg-tab-active") for w in disc_widgets))
            self.assertTrue(any(w.has_css_class("hero-eyebrow") for w in disc_widgets))
            self.assertFalse(any(w.has_css_class("badge-aotd-pill") for w in disc_widgets))

            # 2. Installed: balanced 2-column grid
            win.select_nav("installed")
            _pump()
            grids = [w for w in _walk(win.content_box) if isinstance(w, Gtk.Grid)]
            self.assertTrue(grids)
            grid = grids[0]
            self.assertIsNotNone(grid.get_child_at(0, 0))
            self.assertIsNotNone(grid.get_child_at(1, 0))
            self.assertIsNone(grid.get_child_at(2, 0), "Installed grid must be 2-column balanced")

            # 3. Top Charts: lightweight segmented tabs instead of primary-pill button wall
            win.select_nav("charts")
            _pump()
            chart_widgets = _walk(win.content_box)
            seg_tabs = [w for w in chart_widgets if isinstance(w, Gtk.Button) and w.has_css_class("seg-tab")]
            self.assertEqual(len(seg_tabs), 5)
            self.assertEqual(sum(1 for b in seg_tabs if b.has_css_class("seg-tab-active")), 1)

            # 4. System Apps: short title "Files" keeps shield snug (hexpand=False, width_chars=-1)
            win._system_apps = [
                SystemAppItem(
                    desktop_id="org.gnome.Nautilus.desktop",
                    name="Files",
                    summary="Access and organize files",
                    icon_name="org.gnome.Nautilus",
                    package_name="nautilus",
                    is_protected=True,
                    protection_reason="Core desktop file manager",
                    installed_size_bytes=12_000_000,
                )
            ]
            win._system_apps_loaded_at = 9e9
            win.select_nav("system_apps")
            _pump()
            sa_widgets = _walk(win.content_box)
            files_lbl = next(
                w for w in sa_widgets if isinstance(w, Gtk.Label) and w.get_text() == "Files"
            )
            self.assertFalse(files_lbl.get_hexpand())
            self.assertEqual(files_lbl.get_width_chars(), -1)
            self.assertTrue(any(w.has_css_class("seg-tab-active") for w in sa_widgets))

            # 5. Detail Drawer: horizontal action bar, borderless 4-col stats, positive sparkline avg fallback
            blender = engine.catalog.apps["org.blender.Blender"]
            live = AppLiveDetail(
                download_bytes=312_000_000,
                installed_bytes=920_000_000,
                installs_total=4_800_000,
                avg_daily=0,  # Intentionally 0 with non-zero series to test fallback calculation!
                daily_series=[100, 120, 140, 160, 180, 200],
                whats_new_version="4.3.2",
                whats_new_text="Improved GPU rendering.",
            )
            engine.api._detail_cache[blender.app_id] = live
            win.open_app_detail(blender, fetch_live=False)
            _pump()
            drawer_widgets = _walk(win.drawer_box)
            self.assertIsNotNone(win.detail_drawer._action_col)
            assert win.detail_drawer._action_col is not None
            self.assertEqual(
                win.detail_drawer._action_col.get_orientation(),
                Gtk.Orientation.HORIZONTAL,
            )
            vdivs = [w for w in drawer_widgets if w.has_css_class("drawer-stat-vdiv")]
            self.assertEqual(len(vdivs), 3, "4-column stats strip must have 3 hairline vertical dividers")
            glass_cards = [w for w in drawer_widgets if w.has_css_class("glass-card")]
            self.assertEqual(len(glass_cards), 1, "Only Permissions & Safety should use glass-card in drawer")
            drawer_labels = [w.get_text() for w in drawer_widgets if isinstance(w, Gtk.Label)]
            self.assertIn("~150 / day", drawer_labels)
        finally:
            win.close()
            _pump()
            engine.close()

    def test_discover_visual_revival_aura_dots_capsule_gallery_and_sidebar_focus(self) -> None:
        # 1. Brand RGB normalization: grayscale falls back to slate-cobalt; chromatic clamps to [0.38..0.78] / [0.55..0.88]
        self.assertEqual(normalize_brand_rgb(0.2, 0.2, 0.2), (0.28, 0.50, 0.88))
        r, g, b = normalize_brand_rgb(1.0, 0.0, 0.0)
        _h, s, v = colorsys.rgb_to_hsv(r, g, b)
        self.assertGreaterEqual(s, 0.37)
        self.assertLessEqual(s, 0.79)
        self.assertGreaterEqual(v, 0.54)
        self.assertLessEqual(v, 0.89)

        # 2. Generate realistic test PNGs: (a) transparent-margin white portrait window, (b) opaque bright-white landscape, (c) dark opaque
        alpha_png = self.tmp_path / "counters-alpha-white.png"
        surf_a = cairo.ImageSurface(cairo.FORMAT_ARGB32, 320, 420)
        cr_a = cairo.Context(surf_a)
        cr_a.set_source_rgba(0, 0, 0, 0)
        cr_a.paint()
        cr_a.set_source_rgba(0.98, 0.98, 0.99, 1.0)
        cr_a.rectangle(48, 36, 224, 348)
        cr_a.fill()
        surf_a.write_to_png(str(alpha_png))

        white_png = self.tmp_path / "fractal-opaque-white.png"
        surf_w = cairo.ImageSurface(cairo.FORMAT_RGB24, 640, 400)
        cr_w = cairo.Context(surf_w)
        cr_w.set_source_rgb(0.98, 0.98, 0.99)
        cr_w.paint()
        surf_w.write_to_png(str(white_png))

        dark_png = self.tmp_path / "dark-opaque.png"
        surf_d = cairo.ImageSurface(cairo.FORMAT_RGB24, 640, 400)
        cr_d = cairo.Context(surf_d)
        cr_d.set_source_rgb(0.10, 0.14, 0.22)
        cr_d.paint()
        surf_d.write_to_png(str(dark_png))

        self.assertEqual(probe_screenshot_traits(str(alpha_png)), (True, True))
        self.assertEqual(probe_screenshot_traits(str(white_png)), (False, True))
        self.assertEqual(probe_screenshot_traits(str(dark_png)), (False, False))

        engine = _StubP1Engine(self.tmp_path / "revival")
        blender = engine.catalog.apps["org.blender.Blender"]
        obs = engine.catalog.apps["com.obsproject.Studio"]
        gimp = engine.catalog.apps["org.gimp.GIMP"]

        # Seed screenshot cache directly so fast-path gallery framing renders synchronously
        for app_obj, png_path, url in (
            (blender, alpha_png, "https://example.org/counters.png"),
            (obs, white_png, "https://example.org/fractal.png"),
            (gimp, dark_png, "https://example.org/dark.png"),
        ):
            app_obj.thumb_url = url
            digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
            target = engine.api.shot_cache_dir / f"{digest}.png"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(png_path.read_bytes())

        # 3. Verify make_async_media_frame preserves permanent Cairo backdrop and applies alpha/bright framing
        frame_alpha = make_async_media_frame(
            engine, blender, blender.thumb_url, 436, 228, frameless=True, hero_mode=True, fallback_show_icon=False
        )
        self.assertIsInstance(frame_alpha, Gtk.Overlay)
        self.assertTrue(frame_alpha.has_css_class("shot-frame-hero"))
        alpha_walk = _walk(frame_alpha)
        self.assertTrue(any(isinstance(w, Gtk.DrawingArea) for w in alpha_walk))
        self.assertTrue(any(w.has_css_class("shot-floating-alpha") for w in alpha_walk))
        self.assertTrue(any(w.has_css_class("shot-bright-tamed") for w in alpha_walk))
        self.assertFalse(any(w.has_css_class("shot-window-mount") for w in alpha_walk))
        self.assertFalse(any(w.has_css_class("shot-stage-contain") for w in alpha_walk))

        frame_white = make_async_media_frame(
            engine, obs, obs.thumb_url, 260, 164, frameless=True, fallback_show_icon=False
        )
        white_walk = _walk(frame_white)
        self.assertTrue(any(isinstance(w, Gtk.DrawingArea) for w in white_walk))
        self.assertTrue(any(isinstance(w, Gtk.AspectFrame) for w in white_walk))
        self.assertTrue(any(w.has_css_class("shot-window-mount") for w in white_walk))
        self.assertTrue(any(w.has_css_class("shot-window-clip") for w in white_walk))
        self.assertTrue(any(w.has_css_class("shot-bright-tamed") for w in white_walk))

        frame_dark = make_async_media_frame(
            engine, gimp, gimp.thumb_url, 260, 164, frameless=True, fallback_show_icon=False
        )
        dark_walk = _walk(frame_dark)
        self.assertTrue(any(w.has_css_class("shot-window-mount") for w in dark_walk))
        self.assertFalse(any(w.has_css_class("shot-bright-tamed") for w in dark_walk))

        # 4. Full StoreWindow verification: Hero Overlay aura, 6px/22px dot pips, .seg-track click sync, sidebar focus-on-click=False
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="discover")
        try:
            win._catalog_loaded = True
            win._render_current()
            _pump()

            # Every sidebar nav row disables click focus to prevent lingering grey hover/focus box
            for row in win._nav_rows.values():
                self.assertFalse(row.get_focus_on_click())

            disc_widgets = _walk(win.content_box)
            # Hero uses Gtk.Overlay with ambient DrawingArea backdrop + transparent hero media stage
            hero_overlays = [
                w
                for w in disc_widgets
                if isinstance(w, Gtk.Overlay)
                and (w.has_css_class("hero-glass-aotd") or w.has_css_class("hero-glass-card"))
            ]
            self.assertEqual(len(hero_overlays), 1)
            self.assertIsInstance(hero_overlays[0].get_child(), Gtk.DrawingArea)
            self.assertTrue(any(w.has_css_class("shot-frame-hero") for w in disc_widgets))

            # Hero carousel dots: zero Unicode ●/○ text, nested .hero-dot-pip, active dot switches on click
            dot_btns = [
                w for w in disc_widgets if isinstance(w, Gtk.Button) and w.has_css_class("hero-dot-btn")
            ]
            self.assertGreaterEqual(len(dot_btns), 2)
            for db in dot_btns:
                self.assertIsNone(db.get_label())
                child = db.get_child()
                self.assertIsNotNone(child)
                assert child is not None
                self.assertTrue(child.has_css_class("hero-dot-pip"))
            self.assertEqual(sum(1 for db in dot_btns if db.has_css_class("hero-dot-active")), 1)
            self.assertTrue(dot_btns[0].has_css_class("hero-dot-active"))
            dot_btns[1].emit("clicked")
            _pump()
            dot_btns_after = [
                w
                for w in _walk(win.content_box)
                if isinstance(w, Gtk.Button) and w.has_css_class("hero-dot-btn")
            ]
            self.assertTrue(dot_btns_after[1].has_css_class("hero-dot-active"))
            self.assertFalse(dot_btns_after[0].has_css_class("hero-dot-active"))

            # Shared capsule track (.seg-track) updates .seg-tab-active on click
            self.assertTrue(any(w.has_css_class("seg-track") for w in _walk(win.content_box)))
            seg_tabs = [
                w
                for w in _walk(win.content_box)
                if isinstance(w, Gtk.Button) and w.has_css_class("seg-tab")
            ]
            self.assertEqual(len(seg_tabs), 6)
            self.assertTrue(seg_tabs[0].has_css_class("seg-tab-active"))
            seg_tabs[1].emit("clicked")
            _pump()
            self.assertTrue(seg_tabs[1].has_css_class("seg-tab-active"))
            self.assertFalse(seg_tabs[0].has_css_class("seg-tab-active"))
        finally:
            win.close()
            _pump()
            engine.close()


if __name__ == "__main__":
    unittest.main()
