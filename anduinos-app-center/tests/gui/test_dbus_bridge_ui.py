"""Headless GTK4 GUI tests for Step 09 D-Bus / CLI entry routes (`--details-flatpak`, `--search-gui`, `--system-app-notice`)."""

from __future__ import annotations

import pathlib
import subprocess
import tempfile
import unittest

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib

from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.i18n import reload_translations
from anduinos_app_center.models import AppEntry, FlatpakRemote
from anduinos_app_center.window import (
    StoreApplication,
    StoreWindow,
    _extract_command_line_activation,
    _is_wayland_display,
    _parse_gui_command_line,
    _parse_gui_extras,
)

PKG_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _pump(limit: int = 80) -> None:
    ctx = GLib.MainContext.default()
    count = 0
    while ctx.pending() and count < limit:
        ctx.iteration(False)
        count += 1


def _write_icon(path: pathlib.Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 64, 64)
    cr = cairo.Context(surface)
    cr.set_source_rgba(0.95, 0.45, 0.12, 1.0)
    cr.rectangle(0, 0, 64, 64)
    cr.fill()
    surface.write_to_png(str(path))
    return str(path)


class _RoutingStubEngine(StoreEngine):
    def __init__(self, tmp_dir: pathlib.Path, *, locale_tag: str = "en_US") -> None:
        api = FlathubApiClient(
            api_cache_dir=tmp_dir / "api",
            shot_cache_dir=tmp_dir / "shots",
            http_get=lambda _u, _t: (_ for _ in ()).throw(OSError("offline")),
        )
        super().__init__(
            cache_root=tmp_dir / "cache",
            locale_tag=locale_tag,
            flatpak_env=FlatpakEnvironment(runner=lambda _c, _t: None),  # type: ignore[arg-type]
            api_client=api,
            which_fn=lambda _cmd: None,
        )
        self.remotes = [FlatpakRemote(name="flathub", url="https://dl.flathub.org/repo/", scope="system")]
        icon = _write_icon(tmp_dir / "vlc.png")
        vlc = AppEntry(
            app_id="org.videolan.VLC",
            name="VLC",
            summary="Play videos and audio streams",
            description="VLC media player plays almost any video or audio format.",
            developer="VideoLAN",
            license="GPL-2.0+",
            homepage="https://www.videolan.org/vlc/",
            version="3.0.21",
            release_date="2026-06-01",
            categories=["AudioVideo"],
            icon_path=icon,
            remote_name="flathub",
            installed=True,
            verified=True,
            verified_by="videolan.org",
        )
        blender = AppEntry(
            app_id="org.blender.Blender",
            name="Blender",
            summary="3D creation suite",
            description="Open source 3D modeling, animation, and rendering suite.",
            developer="Blender Foundation",
            license="GPL-3.0+",
            homepage="https://www.blender.org/",
            version="4.3.2",
            release_date="2026-08-01",
            categories=["Graphics"],
            icon_path=icon,
            remote_name="flathub",
            verified=True,
            verified_by="blender.org",
        )
        self.catalog.apps[vlc.app_id] = vlc
        self.catalog.apps[blender.app_id] = blender

    def fetch_app_detail_async(self, app: AppEntry, on_ready) -> None:
        return


class DbusRouteGuiTests(unittest.TestCase):
    def tearDown(self) -> None:
        reload_translations(locale_tag="en_US", locale_dir=str(PKG_ROOT / "locale"))

    def test_details_flatpak_and_system_app_notice_dismisses_open_drawer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            loc_dir = PKG_ROOT / "locale"
            if not (loc_dir / "zh_CN" / "LC_MESSAGES" / "anduinos-app-center.mo").is_file():
                loc_dir = pathlib.Path(td) / "locale"
                mo_dir = loc_dir / "zh_CN" / "LC_MESSAGES"
                mo_dir.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["msgfmt", str(PKG_ROOT / "po" / "zh_CN.po"), "-o", str(mo_dir / "anduinos-app-center.mo")],
                    check=True,
                )
            reload_translations(locale_tag="zh_CN", locale_dir=str(loc_dir))
            engine = _RoutingStubEngine(pathlib.Path(td), locale_tag="zh_CN")
            app = StoreApplication(engine=engine)
            win = StoreWindow(
                app,
                engine=engine,
                auto_load=False,
                initial_target="org.videolan.VLC",
            )
            app.window = win
            self.assertTrue(app._has_live_window())
            win.present()
            _pump()

            # Flatpak details target opens VLC drawer immediately
            self.assertTrue(win.drawer_split.get_show_sidebar())
            self.assertIsNotNone(win.selected_app)
            assert win.selected_app is not None
            self.assertEqual(win.selected_app.app_id, "org.videolan.VLC")

            # Incoming APT system-app notice dismisses unrelated VLC drawer and pops localized Toast
            win.show_system_app_notice("Firefox")
            _pump()
            self.assertFalse(win.drawer_split.get_show_sidebar())
            self.assertIsNotNone(win._active_toast)
            assert win._active_toast is not None
            title = win._active_toast.get_title()
            self.assertIn("Firefox", title)
            self.assertIn("系统应用管理器", title)

            win.destroy()
            _pump()
            self.assertFalse(app._has_live_window())

    def test_search_gui_and_parser_flags(self) -> None:
        page, target, scheme = _parse_gui_command_line(["--details-flatpak", "org.videolan.VLC", "--color-scheme", "dark"])
        self.assertIsNone(page)
        self.assertEqual(target, "org.videolan.VLC")
        self.assertEqual(scheme, "dark")

        q, notice = _parse_gui_extras(["--search-gui", "blender", "--system-app-notice", "Firefox"])
        self.assertEqual(q, "blender")
        self.assertEqual(notice, "Firefox")

        with tempfile.TemporaryDirectory() as td:
            engine = _RoutingStubEngine(pathlib.Path(td), locale_tag="en_US")
            app = StoreApplication(engine=engine)
            win = StoreWindow(
                app,
                engine=engine,
                auto_load=False,
                initial_search="blender",
            )
            win.present()
            _pump()
            self.assertEqual(win.search_entry.get_text(), "blender")
            win.destroy()
            _pump()

    def test_extract_command_line_activation_distinguishes_tokens_and_timestamps(self) -> None:
        class _FakeCmdLine:
            def __init__(self, platform: dict[str, object] | None = None, env: dict[str, str] | None = None) -> None:
                self._platform = platform
                self._env = env or {}

            def get_platform_data(self):
                if self._platform is None:
                    return None
                return GLib.Variant(
                    "a{sv}",
                    {k: GLib.Variant("s", v) for k, v in self._platform.items()},
                )

            def getenv(self, name: str) -> str | None:
                return self._env.get(name)

        self.assertEqual(_extract_command_line_activation(None), ("", 0))
        self.assertEqual(
            _extract_command_line_activation(_FakeCmdLine(platform={"desktop-startup-id": "_TIME4242"})),
            ("", 4242),
        )
        # GLib >= 2.88 mirrors DESKTOP_STARTUP_ID="_TIME<n>" into activation-token; must NOT count as real token
        self.assertEqual(
            _extract_command_line_activation(
                _FakeCmdLine(platform={"activation-token": "_TIME533014", "desktop-startup-id": "_TIME533014"})
            ),
            ("", 533014),
        )
        # Real Mutter xdg_activation_v1 tokens carry a compositor prefix before _TIME<n>
        self.assertEqual(
            _extract_command_line_activation(
                _FakeCmdLine(platform={"activation-token": "e4b1c2d3-90af_TIME9988"})
            ),
            ("e4b1c2d3-90af_TIME9988", 0),
        )
        self.assertEqual(
            _extract_command_line_activation(
                _FakeCmdLine(platform={"activation-token": "mutter-token-abc", "desktop-startup-id": "_TIME12"})
            ),
            ("mutter-token-abc", 12),
        )
        self.assertEqual(
            _extract_command_line_activation(_FakeCmdLine(env={"XDG_ACTIVATION_TOKEN": "env-token-xyz"})),
            ("env-token-xyz", 0),
        )
        self.assertEqual(
            _extract_command_line_activation(_FakeCmdLine(platform={"desktop-startup-id": "wayland-token-raw"})),
            ("wayland-token-raw", 0),
        )

    def test_wayland_present_existing_window_remaps_inactive_without_token_and_preserves_maximized(self) -> None:
        class _GdkWaylandDisplay:
            def __init__(self) -> None:
                self.flushed = 0

            def flush(self) -> None:
                self.flushed += 1

        class _GdkX11Display:
            def flush(self) -> None:
                raise AssertionError("X11 path must not flush/remap")

        class _FakeWindow:
            def __init__(self, display: object, *, active: bool, maximized: bool) -> None:
                self._destroyed = False
                self._display = display
                self._active = active
                self._maximized = maximized
                self.events: list[str] = []

            def get_application(self) -> object:
                return object()

            def get_display(self) -> object:
                return self._display

            def is_active(self) -> bool:
                return self._active

            def is_maximized(self) -> bool:
                return self._maximized

            def set_visible(self, visible: bool) -> None:
                self.events.append(f"visible:{visible}")
                if not visible:
                    self._maximized = False

            def present(self) -> None:
                self.events.append("present")

            def maximize(self) -> None:
                self._maximized = True
                self.events.append("maximize")

        class _FakeCmd:
            def __init__(self, platform: dict[str, str] | None = None) -> None:
                self._platform = platform or {}

            def get_platform_data(self):
                return GLib.Variant("a{sv}", {k: GLib.Variant("s", v) for k, v in self._platform.items()})

            def getenv(self, _name: str) -> str | None:
                return None

        self.assertTrue(_is_wayland_display(_GdkWaylandDisplay()))
        self.assertFalse(_is_wayland_display(_GdkX11Display()))
        self.assertFalse(_is_wayland_display(None))

        app = StoreApplication()
        app._WAYLAND_REMAP_DELAY_MS = 10
        holds: list[str] = []
        app.hold = lambda: holds.append("hold")  # type: ignore[method-assign]
        app.release = lambda: holds.append("release")  # type: ignore[method-assign]

        # 1. Inactive Wayland window with only legacy _TIME startup id -> unmap, flush, remap, restore maximize
        wl_disp = _GdkWaylandDisplay()
        win = _FakeWindow(wl_disp, active=False, maximized=True)
        app.window = win  # type: ignore[assignment]
        app._present_existing_window(_FakeCmd({"desktop-startup-id": "_TIME4242"}))  # type: ignore[arg-type]
        self.assertEqual(win.events, ["visible:False"])
        self.assertEqual(wl_disp.flushed, 1)
        self.assertEqual(holds, ["hold"])

        # Rapid second activation while mid-remap must cancel prior timer cleanly and still restore maximize
        app._present_existing_window(_FakeCmd({"desktop-startup-id": "_TIME4250"}))  # type: ignore[arg-type]
        self.assertEqual(holds, ["hold", "release", "hold"])

        loop = GLib.MainLoop()
        GLib.timeout_add(60, lambda: (loop.quit(), False)[1])
        loop.run()
        self.assertEqual(win.events, ["visible:False", "visible:False", "present", "maximize"])
        self.assertEqual(holds, ["hold", "release", "hold", "release"])
        self.assertEqual(app._remap_source_id, 0)

        # 2. Already-active Wayland window -> direct present(), zero unmap flicker
        win_active = _FakeWindow(wl_disp, active=True, maximized=False)
        app.window = win_active  # type: ignore[assignment]
        app._present_existing_window(_FakeCmd({"desktop-startup-id": "_TIME4300"}))  # type: ignore[arg-type]
        self.assertEqual(win_active.events, ["present"])

        # 3. Inactive Wayland window WITH real compositor activation-token -> direct present(), zero unmap
        win_tok = _FakeWindow(wl_disp, active=False, maximized=False)
        app.window = win_tok  # type: ignore[assignment]
        app._present_existing_window(_FakeCmd({"activation-token": "real-xdg-token"}))  # type: ignore[arg-type]
        self.assertEqual(win_tok.events, ["present"])

        # 4. Non-Wayland (X11) inactive window -> direct present(), zero unmap
        win_x11 = _FakeWindow(_GdkX11Display(), active=False, maximized=False)
        app.window = win_x11  # type: ignore[assignment]
        app._present_existing_window(_FakeCmd({"desktop-startup-id": "_TIME4400"}))  # type: ignore[arg-type]
        self.assertEqual(win_x11.events, ["present"])

    def test_command_line_search_gui_closes_open_detail_drawer(self) -> None:
        class _FakeSearchCmd:
            def get_arguments(self) -> list[str]:
                return ["anduinos-app-center", "--search-gui=blender"]

            def get_cwd(self) -> str:
                return "/"

            def get_platform_data(self):
                return GLib.Variant("a{sv}", {"desktop-startup-id": GLib.Variant("s", "_TIME99")})

            def getenv(self, _name: str) -> str | None:
                return None

        with tempfile.TemporaryDirectory() as td:
            engine = _RoutingStubEngine(pathlib.Path(td), locale_tag="en_US")
            app = StoreApplication(engine=engine)
            win = StoreWindow(app, engine=engine, auto_load=False, initial_target="org.videolan.VLC")
            app.window = win
            win._catalog_loaded = True
            win.present()
            _pump()
            self.assertTrue(win.drawer_split.get_show_sidebar())

            rc = app.do_command_line(_FakeSearchCmd())  # type: ignore[arg-type]
            _pump()
            self.assertEqual(rc, 0)
            self.assertFalse(win.drawer_split.get_show_sidebar())
            self.assertEqual(win.search_entry.get_text(), "blender")
            win.destroy()
            _pump()


if __name__ == "__main__":
    unittest.main()
