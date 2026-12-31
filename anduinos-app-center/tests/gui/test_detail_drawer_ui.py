"""Headless GTK4 GUI tests for the 590px Glass Detail Drawer & Screenshot Lightbox (Step 06).

Covers all 5 representative app archetypes per the design doc DoD:
  1. Verified official publisher with full live stats, 60-day Sparkline, What's New, and Verified Manifest permissions
  2. Community-packaged app without verification medal and offline fallback permissions
  3. Long multi-paragraph description with strict drawer width containment
  4. Multi-screenshot horizontal gallery + interactive click-to-zoom Lightbox (Prev/Next + Esc)
  5. 'More by <Developer>' sibling jump, Back history stack, stale async race protection, and Esc close
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.models import (
    AppEntry,
    AppLiveDetail,
    FlatpakRemote,
    InstalledFlatpak,
    PermissionBadge,
)
from anduinos_app_center.theme import build_css_provider
from anduinos_app_center.window import StoreApplication, StoreWindow


def _pump(limit: int = 80) -> None:
    ctx = GLib.MainContext.default()
    count = 0
    while ctx.pending() and count < limit:
        ctx.iteration(False)
        count += 1


def _write_png(path: pathlib.Path, r: float, g: float, b: float, w: int = 64, h: int = 64) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    cr = cairo.Context(surface)
    cr.set_source_rgba(r, g, b, 1.0)
    cr.rectangle(0, 0, w, h)
    cr.fill()
    surface.write_to_png(str(path))
    return str(path)


def _collect_labels(widget: Gtk.Widget) -> list[str]:
    texts: list[str] = []

    def _walk(w: Gtk.Widget) -> None:
        if isinstance(w, Gtk.Label):
            t = w.get_text()
            if t:
                texts.append(t)
        child = w.get_first_child()
        while child is not None:
            _walk(child)
            child = child.get_next_sibling()

    _walk(widget)
    return texts


class _DrawerStubEngine(StoreEngine):
    """Deterministic zero-network StoreEngine populated with 5 representative app archetypes."""

    def __init__(self, tmp_dir: pathlib.Path) -> None:
        shot_a = _write_png(tmp_dir / "shot_a.png", 0.14, 0.32, 0.72, 320, 180)
        shot_b = _write_png(tmp_dir / "shot_b.png", 0.52, 0.18, 0.72, 320, 180)
        shot_c = _write_png(tmp_dir / "shot_c.png", 0.12, 0.62, 0.44, 180, 260)
        self.shot_map = {
            "https://example.invalid/shot-a.png": shot_a,
            "https://example.invalid/shot-b.png": shot_b,
            "https://example.invalid/shot-c.png": shot_c,
        }

        api = FlathubApiClient(
            api_cache_dir=tmp_dir / "api",
            shot_cache_dir=tmp_dir / "shots",
            http_get=lambda _u, _t: (_ for _ in ()).throw(OSError("offline in test")),
        )
        # Serve local generated screenshots immediately for deterministic gallery/lightbox tests
        api.fetch_screenshot_async = lambda url, cb: cb(self.shot_map.get(url))  # type: ignore[method-assign]

        super().__init__(
            cache_root=tmp_dir / "cache",
            locale_tag="en_US",
            flatpak_env=FlatpakEnvironment(runner=lambda _c, _t: None),  # type: ignore[arg-type]
            api_client=api,
            which_fn=lambda _cmd: None,
        )
        self.remotes = [FlatpakRemote(name="flathub", url="https://dl.flathub.org/repo/", scope="system")]

        ic_obs = _write_png(tmp_dir / "obs.png", 0.12, 0.18, 0.28)
        ic_krita = _write_png(tmp_dir / "krita.png", 0.72, 0.24, 0.88)
        ic_kden = _write_png(tmp_dir / "kden.png", 0.20, 0.56, 0.90)
        ic_kate = _write_png(tmp_dir / "kate.png", 0.14, 0.66, 0.88)
        ic_obsid = _write_png(tmp_dir / "obsid.png", 0.48, 0.26, 0.90)

        long_desc = "\n\n".join(
            [
                f"Paragraph {i}: Professional open-source desktop software with rich plugins, hardware acceleration, "
                "non-destructive workflows, multi-track editing, and Wayland native portal integration."
                for i in range(1, 9)
            ]
        )

        # 1. Verified official publisher + multi-screenshot gallery + long description + installed
        self.catalog.apps["com.obsproject.Studio"] = AppEntry(
            app_id="com.obsproject.Studio",
            name="OBS Studio",
            summary="Live streaming and screen recording",
            description=long_desc,
            developer="OBS Project",
            license="GPL-2.0+",
            homepage="https://obsproject.com",
            version="31.0.2",
            release_date="2026-12-10",
            verified=True,
            verified_by="obsproject.com",
            categories=["AudioVideo", "Video"],
            icon_path=ic_obs,
            thumb_url="https://example.invalid/shot-a.png",
            screenshots=[
                "https://example.invalid/shot-a.png",
                "https://example.invalid/shot-b.png",
                "https://example.invalid/shot-c.png",
            ],
            installed=True,
            install_scope="system",
            installed_version="31.0.2",
            installed_size="312 MB",
            monthly_installs=420_000,
        )

        # 2. Community-packaged app (verified=False, no live detail cached)
        self.catalog.apps["md.obsidian.Obsidian"] = AppEntry(
            app_id="md.obsidian.Obsidian",
            name="Obsidian",
            summary="Markdown-based knowledge base",
            description="A powerful knowledge base on top of a local folder of plain text Markdown files.",
            developer="Obsidian",
            license="Proprietary",
            homepage="https://obsidian.md",
            version="1.8.4",
            release_date="2026-12-15",
            verified=False,
            verified_by="",
            categories=["Office"],
            icon_path=ic_obsid,
            thumb_url="",
            screenshots=[],
            installed=False,
            monthly_installs=390_000,
        )

        # 3-5. Same-developer KDE siblings for 'More by KDE' jump + Back stack testing
        self.catalog.apps["org.kde.krita"] = AppEntry(
            app_id="org.kde.krita",
            name="Krita",
            summary="Digital painting & illustration",
            description="Professional free and open source painting program built by KDE.",
            developer="KDE",
            license="GPL-3.0",
            homepage="https://krita.org",
            version="5.2.9",
            release_date="2026-12-01",
            verified=True,
            verified_by="kde.org",
            categories=["Graphics", "2DGraphics"],
            icon_path=ic_krita,
            thumb_url="https://example.invalid/shot-b.png",
            screenshots=["https://example.invalid/shot-b.png"],
            installed=False,
            monthly_installs=310_000,
        )
        self.catalog.apps["org.kde.kdenlive"] = AppEntry(
            app_id="org.kde.kdenlive",
            name="Kdenlive",
            summary="Non-linear video editor",
            description="Free and open source multi-track video editing software by KDE.",
            developer="KDE",
            license="GPL-3.0",
            homepage="https://kdenlive.org",
            version="25.04.1",
            release_date="2026-12-12",
            verified=True,
            verified_by="kde.org",
            categories=["AudioVideo", "Video"],
            icon_path=ic_kden,
            thumb_url="https://example.invalid/shot-a.png",
            screenshots=["https://example.invalid/shot-a.png"],
            installed=False,
            monthly_installs=280_000,
        )
        self.catalog.apps["org.kde.kate"] = AppEntry(
            app_id="org.kde.kate",
            name="Kate",
            summary="Advanced text editor",
            description="Feature-packed programmer's text editor by KDE.",
            developer="KDE",
            license="LGPL-2.1",
            homepage="https://kate-editor.org",
            version="25.04.1",
            release_date="2026-12-12",
            verified=True,
            verified_by="kde.org",
            categories=["Development"],
            icon_path=ic_kate,
            thumb_url="",
            screenshots=[],
            installed=False,
            monthly_installs=120_000,
        )

        self.installed_map = {
            "com.obsproject.Studio": InstalledFlatpak(
                app_id="com.obsproject.Studio",
                scope="system",
                version="31.0.2",
                size="312 MB",
            )
        }

        # Populate rich live details in api cache for OBS Studio and KDE apps
        self.live_details: dict[str, AppLiveDetail] = {
            "com.obsproject.Studio": AppLiveDetail(
                download_bytes=142_000_000,
                installed_bytes=368_000_000,
                installs_total=9_850_000,
                daily_series=[2100 + (i * 41) % 700 for i in range(60)],
                avg_daily=2450,
                whats_new_version="31.0.2",
                whats_new_date="2026-12-10",
                whats_new_text="• Improved PipeWire Wayland screen capture latency\n• Hardware AV1 encoder fixes",
                real_permissions=[
                    PermissionBadge("safe", "Wayland display", "Native sandboxed desktop rendering", "security-high-symbolic"),
                    PermissionBadge("standard", "Network access", "Can connect to the internet", "network-transmit-receive-symbolic"),
                    PermissionBadge("broad", "Home folder access", "Can read and write files in your home folder", "user-home-symbolic"),
                ],
                more_by_dev_ids=[],
                developer_label="OBS Project",
            ),
            "org.kde.krita": AppLiveDetail(
                download_bytes=98_000_000,
                installed_bytes=240_000_000,
                installs_total=6_100_000,
                daily_series=[1400 + (i * 29) % 500 for i in range(60)],
                avg_daily=1620,
                whats_new_version="5.2.9",
                whats_new_date="2026-12-01",
                whats_new_text="• Faster brush engine and tablet pressure curve tuning",
                real_permissions=[
                    PermissionBadge("safe", "Flatpak sandbox", "Isolated via Flathub", "security-high-symbolic"),
                ],
                more_by_dev_ids=["org.kde.kdenlive", "org.kde.kate"],
                developer_label="KDE",
            ),
            "org.kde.kdenlive": AppLiveDetail(
                download_bytes=115_000_000,
                installed_bytes=295_000_000,
                installs_total=5_400_000,
                daily_series=[1200 + (i * 23) % 450 for i in range(60)],
                avg_daily=1390,
                whats_new_version="25.04.1",
                whats_new_date="2026-12-12",
                whats_new_text="• Timeline proxy speedups",
                real_permissions=[
                    PermissionBadge("safe", "Flatpak sandbox", "Isolated via Flathub", "security-high-symbolic"),
                ],
                more_by_dev_ids=["org.kde.krita", "org.kde.kate"],
                developer_label="KDE",
            ),
        }
        for aid, detail in self.live_details.items():
            self.api._detail_cache[aid] = detail

    def fetch_app_detail_async(self, app: AppEntry, on_ready) -> None:
        # Keep deterministic offline tests without spawning background threads
        cached = self.api.get_cached_detail(app.app_id)
        if cached is not None:
            on_ready(cached)


class DetailDrawerGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()
        cls.app = StoreApplication()
        cls.app.set_application_id("com.anduinos.AppCenter.DetailDrawerGuiTest")
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.tmp_path = pathlib.Path(cls._tmpdir.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def test_step06_css_zero_warnings(self) -> None:
        errors: list[str] = []
        build_css_provider(error_sink=errors)
        self.assertEqual(errors, [], f"GTK4 CSS parser reported warnings: {errors}")

    def test_archetype1_and_3_verified_live_stats_long_description_and_permissions(self) -> None:
        engine = _DrawerStubEngine(self.tmp_path / "arch1")
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            obs = engine.apps["com.obsproject.Studio"]
            win.open_app_detail(obs)
            _pump()

            self.assertTrue(win.detail_drawer.is_open)
            self.assertEqual(win.selected_app.app_id, "com.obsproject.Studio")
            sections = win.detail_drawer.rendered_sections
            for required in ("hero_card", "stats_grid", "sparkline", "gallery", "whats_new", "about", "permissions"):
                self.assertIn(required, sections)

            labels = _collect_labels(win.drawer_box)
            joined = "\n".join(labels)
            self.assertIn("Live Flathub Stats", joined)
            self.assertIn("Verified · obsproject.com", joined)
            self.assertIn("142 MB", joined)
            self.assertIn("368 MB", joined)
            self.assertIn("9.8M total", joined)
            self.assertIn("31.0.2", joined)
            self.assertIn("Install Activity · Last 60 Days", joined)
            self.assertIn("What's New in 31.0.2", joined)
            self.assertIn("Permissions from Flathub", joined)
            self.assertIn("Safe", joined)
            self.assertIn("Standard", joined)
            self.assertIn("Broad", joined)
            # Installed app exposes Open + Uninstall buttons
            self.assertIn("Open", joined)
            self.assertIn("Uninstall", joined)

            # Long description & 3-shot gallery must never blow up 590px drawer min width
            drawer_min_w, _, _, _ = win.drawer_box.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(
                drawer_min_w,
                540,
                f"Detail drawer min width {drawer_min_w}px exceeds 590px glass pane budget",
            )
        finally:
            win.close()
            _pump()
            engine.close()

    def test_archetype2_community_app_offline_fallback(self) -> None:
        engine = _DrawerStubEngine(self.tmp_path / "arch2")
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            obsid = engine.apps["md.obsidian.Obsidian"]
            win.open_app_detail(obsid, fetch_live=False)
            _pump()

            label_list = _collect_labels(win.drawer_box)
            labels = "\n".join(label_list)
            self.assertIn("Community packaged on Flathub", labels)
            self.assertIn("—", label_list)
            self.assertNotIn("Flathub", label_list)
            self.assertNotIn("Live Flathub Stats", labels)
            self.assertNotIn("Permissions from Flathub", labels)
            self.assertIn("Install", labels)
            self.assertIn("Permissions unavailable", labels)
            self.assertNotIn("sparkline", win.detail_drawer.rendered_sections)
            self.assertNotIn("gallery", win.detail_drawer.rendered_sections)
            # Community unverified app must also stay well inside narrow 590px width budget
            drawer_min_w, _, _, _ = win.drawer_box.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(
                drawer_min_w,
                360,
                f"Community app drawer min width {drawer_min_w}px is bloated (non-ellipsizing pill regression)",
            )
        finally:
            win.close()
            _pump()
            engine.close()

    def test_archetype4_multi_screenshot_lightbox_and_esc_close(self) -> None:
        engine = _DrawerStubEngine(self.tmp_path / "arch4")
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            obs = engine.apps["com.obsproject.Studio"]
            win.open_app_detail(obs)
            _pump()

            dlg = win.detail_drawer.open_lightbox(obs, obs.screenshots, 0)
            _pump()
            state = win.detail_drawer.lightbox_state
            self.assertIsNotNone(state)
            self.assertIs(win.detail_drawer.active_lightbox, dlg)
            self.assertIs(state.dialog, dlg)
            self.assertEqual(state.counter_label.get_text(), "1 / 3")

            state.step_slide(1)
            _pump()
            self.assertEqual(state.counter_label.get_text(), "2 / 3")

            state.step_slide(1)
            _pump()
            self.assertEqual(state.counter_label.get_text(), "3 / 3")

            # First Esc closes Lightbox while keeping detail drawer open
            handled = win._on_key_pressed(None, Gdk.KEY_Escape, 0, Gdk.ModifierType(0))  # type: ignore[arg-type]
            _pump()
            self.assertTrue(handled)
            self.assertIsNone(win.detail_drawer.active_lightbox)
            self.assertIsNone(win.detail_drawer.lightbox_state)
            self.assertTrue(win.detail_drawer.is_open)

            # Second Esc closes the detail drawer cleanly
            handled2 = win._on_key_pressed(None, Gdk.KEY_Escape, 0, Gdk.ModifierType(0))  # type: ignore[arg-type]
            _pump()
            self.assertTrue(handled2)
            self.assertFalse(win.detail_drawer.is_open)
        finally:
            win.close()
            _pump()
            engine.close()

    def test_archetype5_more_by_developer_jump_back_stack_and_stale_callback_guard(self) -> None:
        engine = _DrawerStubEngine(self.tmp_path / "arch5")
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            krita = engine.apps["org.kde.krita"]
            kdenlive = engine.apps["org.kde.kdenlive"]

            win.open_app_detail(krita)
            _pump()
            self.assertIn("more_by_dev", win.detail_drawer.rendered_sections)
            labels = "\n".join(_collect_labels(win.drawer_box))
            self.assertIn("More by KDE", labels)
            self.assertIn("Kdenlive", labels)

            # Record request sequence before jumping to sibling
            stale_seq = win.detail_drawer._request_seq

            # Jump into sibling pushes Krita onto history stack
            win.detail_drawer.open_app(kdenlive, push_history=True)
            _pump()
            self.assertEqual(win.selected_app.app_id, "org.kde.kdenlive")
            self.assertEqual(len(win.detail_drawer.history_stack), 1)

            # A late async callback for Krita with old seq must be ignored cleanly
            stale_detail = AppLiveDetail(whats_new_version="9.9.9-stale", whats_new_text="STALE")
            win.detail_drawer._on_live_detail_ready("org.kde.krita", stale_seq, stale_detail)
            _pump()
            self.assertEqual(win.selected_app.app_id, "org.kde.kdenlive")
            self.assertNotIn("STALE", "\n".join(_collect_labels(win.drawer_box)))

            # Back returns seamlessly to Krita
            self.assertTrue(win.detail_drawer.go_back())
            _pump()
            self.assertEqual(win.selected_app.app_id, "org.kde.krita")
            self.assertEqual(len(win.detail_drawer.history_stack), 0)

            # Alt+Left keyboard shortcut also navigates back cleanly
            win.detail_drawer.open_app(kdenlive, push_history=True)
            _pump()
            self.assertEqual(win.selected_app.app_id, "org.kde.kdenlive")
            alt_handled = win._on_key_pressed(
                None,  # type: ignore[arg-type]
                Gdk.KEY_Left,
                0,
                Gdk.ModifierType.ALT_MASK,
            )
            _pump()
            self.assertTrue(alt_handled)
            self.assertEqual(win.selected_app.app_id, "org.kde.krita")
        finally:
            win.close()
            _pump()
            engine.close()

    def test_adversarial_edge_cases_empty_lightbox_proprietary_url_license_and_narrow_780x560(self) -> None:
        engine = _DrawerStubEngine(self.tmp_path / "adversarial")
        extreme = AppEntry(
            app_id="com.example.ExtremeTool",
            name="Super Long Application Title That Must Ellipsize Cleanly Inside The Glass Drawer",
            summary="Stress-test extreme metadata, duplicate screenshots, and proprietary SPDX URL",
            description="Long description body.",
            developer="Very Long Developer Consortium With Many Co-Maintainers",
            license="LicenseRef-proprietary=https://example.com/legal/very-long-license-agreement-v1.html",
            homepage="  https://example.com/project  ",
            version="0.3a-20261025-git-1481545-nightly",
            release_date="2026-12-20",
            verified=False,
            verified_by="",
            screenshots=[
                "https://example.invalid/shot-a.png",
                "https://example.invalid/shot-a.png",
                "https://example.invalid/shot-b.png",
            ],
            installed=False,
        )
        engine.catalog.apps[extreme.app_id] = extreme
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            # 1. Empty URL list must never raise IndexError
            self.assertIsNone(win.detail_drawer.open_lightbox(extreme, [], 0))
            self.assertIsNone(win.detail_drawer.active_lightbox)

            # 2. Extreme unverified app cleans proprietary URL license & deduplicates screenshots
            win.open_app_detail(extreme, fetch_live=False)
            _pump()
            labels = "\n".join(_collect_labels(win.drawer_box))
            self.assertIn("Proprietary", labels)
            self.assertNotIn("LicenseRef-proprietary", labels)
            self.assertIn("Screenshots (2)", labels)

            drawer_min_w, _, _, _ = win.drawer_box.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(drawer_min_w, 360)

            # 3. Lightbox supports Home/End/Left/Right keys via typed LightboxState and fits 780x560
            dlg = win.detail_drawer.open_lightbox(extreme, extreme.screenshots, 0)
            self.assertIsNotNone(dlg)
            state = win.detail_drawer.lightbox_state
            self.assertIsNotNone(state)
            _pump()
            self.assertEqual(state.counter_label.get_text(), "1 / 2")
            self.assertTrue(state.handle_key(None, Gdk.KEY_End, 0, Gdk.ModifierType(0)))
            _pump()
            self.assertEqual(state.counter_label.get_text(), "2 / 2")
            self.assertTrue(state.handle_key(None, Gdk.KEY_Home, 0, Gdk.ModifierType(0)))
            _pump()
            self.assertEqual(state.counter_label.get_text(), "1 / 2")

            dlg_min_w, _, _, _ = dlg.measure(Gtk.Orientation.HORIZONTAL, -1)
            dlg_min_h, _, _, _ = dlg.measure(Gtk.Orientation.VERTICAL, -1)
            self.assertLessEqual(dlg_min_w, 700)
            self.assertLessEqual(dlg_min_h, 500)
            win.detail_drawer.close_lightbox()
            _pump()
        finally:
            win.close()
            _pump()
            engine.close()


if __name__ == "__main__":
    unittest.main()
