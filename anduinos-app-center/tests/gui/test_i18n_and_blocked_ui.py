"""Headless GTK4 GUI tests for Step 08: blocked Flathub/China-mirror visual guardrails & multi-locale layout."""

from __future__ import annotations

import pathlib
import subprocess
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
from anduinos_app_center.i18n import reload_translations
from anduinos_app_center.models import AppEntry, FlatpakRemote, InstalledFlatpak
from anduinos_app_center.window import StoreApplication, StoreWindow


PKG_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _pump(limit: int = 80) -> None:
    ctx = GLib.MainContext.default()
    count = 0
    while ctx.pending() and count < limit:
        ctx.iteration(False)
        count += 1


def _write_png(path: pathlib.Path, r: float, g: float, b: float) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 64, 64)
    cr = cairo.Context(surface)
    cr.set_source_rgba(r, g, b, 1.0)
    cr.rectangle(0, 0, 64, 64)
    cr.fill()
    surface.write_to_png(str(path))
    return str(path)


def _collect_labels(widget: Gtk.Widget) -> list[str]:
    out: list[str] = []

    def _walk(w: Gtk.Widget) -> None:
        if isinstance(w, Gtk.Label):
            t = w.get_text()
            if t:
                out.append(t)
        child = w.get_first_child()
        while child is not None:
            _walk(child)
            child = child.get_next_sibling()

    _walk(widget)
    return out


class _BlockedStubEngine(StoreEngine):
    """Simulates China-mirror environment where local AppStream works but flathub.org & dl.flathub.org are blocked."""

    def __init__(self, tmp_dir: pathlib.Path, *, locale_tag: str = "en_US") -> None:
        api = FlathubApiClient(
            api_cache_dir=tmp_dir / "api",
            shot_cache_dir=tmp_dir / "shots",
            shot_circuit_threshold=3,
            api_circuit_threshold=3,
            http_get=lambda _u, _t: (_ for _ in ()).throw(OSError("blocked")),
        )
        super().__init__(
            cache_root=tmp_dir / "cache",
            locale_tag=locale_tag,
            flatpak_env=FlatpakEnvironment(runner=lambda _c, _t: None),  # type: ignore[arg-type]
            api_client=api,
            which_fn=lambda _cmd: None,
        )
        self.remotes = [
            FlatpakRemote(name="flathub", url="https://mirrors.ustc.edu.cn/flathub", scope="system")
        ]
        icons = [
            _write_png(tmp_dir / "i1.png", 0.85, 0.35, 0.12),
            _write_png(tmp_dir / "i2.png", 0.20, 0.55, 0.90),
            _write_png(tmp_dir / "i3.png", 0.15, 0.72, 0.45),
        ]
        specs = [
            ("org.gimp.GIMP", "GIMP", "Create images and edit photographs", ["Graphics"], True),
            ("org.kde.krita", "Krita", "Digital painting and illustration", ["Graphics"], True),
            ("org.videolan.VLC", "VLC", "Open-source media player", ["AudioVideo"], True),
            ("org.blender.Blender", "Blender", "3D creation suite", ["Graphics"], False),
            ("com.obsproject.Studio", "OBS Studio", "Live streaming and recording", ["AudioVideo"], True),
            ("com.visualstudio.code", "VS Code", "Code editing redefined", ["Development"], True),
        ]
        for idx, (aid, name, summ, cats, installed) in enumerate(specs):
            self.catalog.apps[aid] = AppEntry(
                app_id=aid,
                name=name,
                summary=summ,
                description=f"{name}: {summ}",
                developer="Community",
                license="GPL-3.0",
                homepage="https://example.org",
                version="1.2.3",
                release_date="2026-12-01",
                verified=True,
                verified_by="example.org",
                categories=cats,
                icon_path=icons[idx % len(icons)],
                thumb_url=f"https://dl.flathub.org/media/{aid}/shot1.png",
                screenshots=[
                    f"https://dl.flathub.org/media/{aid}/shot1.png",
                    f"https://dl.flathub.org/media/{aid}/shot2.png",
                    f"https://dl.flathub.org/media/{aid}/shot3.png",
                ],
                remote_name="flathub",
                installed=installed,
                install_scope="system" if installed else "",
                update_available=(aid == "org.videolan.VLC"),
            )
            if installed:
                self.installed_map[aid] = InstalledFlatpak(
                    app_id=aid,
                    version="1.2.3",
                    scope="system",
                    origin="flathub",
                    size="120 MB",
                )
        self.available_updates = {"org.videolan.VLC"}

    def fetch_app_detail_async(self, app: AppEntry, on_ready) -> None:
        return


class Step08I18nAndBlockedGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()
        cls.app = StoreApplication()
        cls.app.set_application_id("com.anduinos.AppCenter.Step08I18nGuiTest")
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.tmp_path = pathlib.Path(cls._tmpdir.name)
        cls.locale_root = cls.tmp_path / "compiled_locale"
        for po in sorted((PKG_ROOT / "po").glob("*.po")):
            out = cls.locale_root / po.stem / "LC_MESSAGES"
            out.mkdir(parents=True, exist_ok=True)
            res = subprocess.run(
                ["msgfmt", "--check", "--check-format", str(po), "-o", str(out / "anduinos-app-center.mo")],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode != 0:
                raise RuntimeError(f"msgfmt failed for {po}: {res.stderr}")

    @classmethod
    def tearDownClass(cls) -> None:
        reload_translations("C")
        Gtk.Widget.set_default_direction(Gtk.TextDirection.LTR)
        cls._tmpdir.cleanup()

    def test_blocked_screenshots_drawer_uses_single_frosted_showcase(self) -> None:
        reload_translations("C")
        engine = _BlockedStubEngine(self.tmp_path / "blocked_drawer")
        # Trip screenshot circuit breaker (simulating dl.flathub.org blocked in China)
        for i in range(3):
            engine.api.fetch_screenshot_sync(f"https://dl.flathub.org/blocked-{i}.png")
        self.assertTrue(engine.api.screenshot_circuit_open)

        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            win.open_app_detail(engine.apps["org.gimp.GIMP"], fetch_live=False)
            _pump()
            labels = "\n".join(_collect_labels(win.drawer_box))
            # Single clean brand showcase: omits redundant "Click to zoom" when all shots are blocked
            self.assertNotIn("Click to zoom", labels)
            self.assertIn("Permissions & Safety", labels)
        finally:
            win.close()
            _pump()

    def test_multi_locale_discover_installed_and_drawer_fit_narrow_window(self) -> None:
        # Exercise CJK, notorious long European languages (German/Russian), and RTL Arabic
        cases = [
            ("zh_CN", Gtk.TextDirection.LTR, "应用中心"),
            ("de_DE", Gtk.TextDirection.LTR, None),
            ("ru_RU", Gtk.TextDirection.LTR, None),
            ("ar_SA", Gtk.TextDirection.RTL, None),
        ]
        try:
            for loc, direction, expected_brand in cases:
                with self.subTest(locale=loc):
                    reload_translations(loc, self.locale_root)
                    Gtk.Widget.set_default_direction(direction)
                    engine = _BlockedStubEngine(self.tmp_path / f"loc_{loc}", locale_tag=loc)
                    win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="installed")
                    try:
                        _pump()
                        if expected_brand is not None:
                            self.assertEqual(win.get_title(), expected_brand)
                        # Installed page with Updates Available must fit narrow 780x560 layout (<= 720px)
                        min_w, _nat, _mb, _nb = win.content_box.measure(Gtk.Orientation.HORIZONTAL, -1)
                        self.assertLessEqual(
                            min_w,
                            720,
                            f"[{loc}] Installed content_box min_width={min_w}px exceeds 720px narrow budget",
                        )
                        # Discover page must also fit narrow 780x560 layout (<= 720px)
                        win.select_nav("discover")
                        _pump()
                        d_min_w, _d_nat, _dmb, _dnb = win.content_box.measure(Gtk.Orientation.HORIZONTAL, -1)
                        self.assertLessEqual(
                            d_min_w,
                            720,
                            f"[{loc}] Discover content_box min_width={d_min_w}px exceeds 720px narrow budget",
                        )
                        # Detail Drawer must fit 590px pane cleanly (<= 540px)
                        win.open_app_detail(engine.apps["org.videolan.VLC"], fetch_live=False)
                        _pump()
                        dr_min_w, _dr_nat, _drmb, _drnb = win.drawer_box.measure(Gtk.Orientation.HORIZONTAL, -1)
                        self.assertLessEqual(
                            dr_min_w,
                            540,
                            f"[{loc}] Detail drawer min_width={dr_min_w}px exceeds 540px pane budget",
                        )
                    finally:
                        win.close()
                        _pump()
        finally:
            reload_translations("C")
            Gtk.Widget.set_default_direction(Gtk.TextDirection.LTR)


if __name__ == "__main__":
    unittest.main()
