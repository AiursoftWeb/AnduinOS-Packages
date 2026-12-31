"""Headless GTK4/Libadwaita GUI tests for Step 13 (`System Apps` companion tab & Installed pointer)."""

from __future__ import annotations

import pathlib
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
from anduinos_app_center.models import AppEntry, InstalledFlatpak, SystemAppItem
from anduinos_app_center.system_apps_page import filter_system_apps
from anduinos_app_center.window import StoreWindow


def _pump(cycles: int = 16) -> None:
    ctx = GLib.MainContext.default()
    for _ in range(cycles):
        while ctx.pending():
            ctx.iteration(False)


def _walk_widgets(root: Gtk.Widget) -> list[Gtk.Widget]:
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


class _StubSystemAppsEngine(StoreEngine):
    def __init__(
        self,
        cache_root: pathlib.Path,
        *,
        with_apt_manager: bool = True,
        system_apps: list[SystemAppItem] | None = None,
        system_apps_ok: bool = True,
        with_installed_flatpak: bool = True,
    ) -> None:
        super().__init__(
            cache_root=cache_root,
            locale_tag="en_US",
            flatpak_env=FlatpakEnvironment(
                system_root=cache_root / "none-sys",
                user_root=cache_root / "none-usr",
                runner=lambda cmd, _t: None,
            ),
            api_client=FlathubApiClient(
                cache_root / "api",
                cache_root / "shots",
                http_get=lambda _u, _t: b"{}",
            ),
            which_fn=(
                (lambda cmd: "/usr/bin/anduinos-apt-apps-manager" if cmd == "anduinos-apt-apps-manager" else None)
                if with_apt_manager
                else (lambda _cmd: None)
            ),
        )
        self._stub_system_apps = system_apps if system_apps is not None else [
            SystemAppItem(
                desktop_id="firefox.desktop",
                package_name="firefox-anduinos",
                name="Firefox",
                summary="Browse the World Wide Web",
                icon_name="applications-internet-symbolic",
                version="134.0",
                installed_size_bytes=265_000_000,
                is_protected=False,
            ),
            SystemAppItem(
                desktop_id="remmina.desktop",
                package_name="remmina",
                name="Remmina",
                summary="Connect to remote desktops",
                icon_name="network-workgroup-symbolic",
                version="1.4.43",
                installed_size_bytes=1_300_000,
                is_protected=False,
            ),
            SystemAppItem(
                desktop_id="com.anduinos.ControlPanel.desktop",
                package_name="anduinos-control-panel",
                name="Control Panel",
                summary="Manage AnduinOS system settings",
                icon_name="preferences-system-symbolic",
                version="2.1.2-2",
                installed_size_bytes=1_200_000,
                is_protected=True,
                protection_reason="Built-in core system component.",
            ),
        ]
        self._stub_system_apps_ok = system_apps_ok
        self.opened_targets: list[str | None] = []

        vlc = AppEntry(
            app_id="org.videolan.VLC",
            name="VLC",
            summary="Open-source multimedia player",
            description="Plays almost every video format.",
            developer="VideoLAN",
            license="GPL-2.0+",
            homepage="https://www.videolan.org",
            version="3.0.21",
            release_date="2026-10-01",
            verified=True,
            verified_by="videolan.org",
            categories=["AudioVideo"],
            installed=with_installed_flatpak,
            install_scope="system" if with_installed_flatpak else "",
            installed_version="3.0.21" if with_installed_flatpak else "",
        )
        self.catalog._apps = {vlc.app_id: vlc}
        if with_installed_flatpak:
            self.installed_map = {
                vlc.app_id: InstalledFlatpak(
                    app_id=vlc.app_id,
                    scope="system",
                    version="3.0.21",
                    size="120 MB",
                    origin="flathub",
                )
            }

    def fetch_system_apps(self) -> tuple[list[SystemAppItem], bool]:
        if not self._stub_system_apps_ok:
            return [], False
        return list(self._stub_system_apps), True

    def open_system_apps_manager(self, *, desktop_id: str | None = None) -> tuple[bool, str]:
        self.opened_targets.append(desktop_id)
        return True, ""


class SystemAppsCompanionGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()
        cls.app = Adw.Application(application_id="com.anduinos.AppCenter.SystemAppsUiTest")
        cls.app.register(None)

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_pure_filter_system_apps(self) -> None:
        items = [
            SystemAppItem("firefox.desktop", "firefox-anduinos", "Firefox", "Web browser", is_protected=False),
            SystemAppItem("cp.desktop", "anduinos-control-panel", "Control Panel", "Settings", is_protected=True),
        ]
        self.assertEqual(len(filter_system_apps(items, mode="all")), 2)
        self.assertEqual([i.desktop_id for i in filter_system_apps(items, mode="removable")], ["firefox.desktop"])
        self.assertEqual([i.desktop_id for i in filter_system_apps(items, mode="protected")], ["cp.desktop"])
        self.assertEqual([i.desktop_id for i in filter_system_apps(items, mode="all", query="fire")], ["firefox.desktop"])
        self.assertEqual([i.desktop_id for i in filter_system_apps(items, mode="all", query="control-panel")], ["cp.desktop"])
        self.assertEqual(filter_system_apps(items, mode="protected", query="fire"), [])

    def test_absent_companion_hides_tab_and_installed_pointer_and_falls_back(self) -> None:
        engine = _StubSystemAppsEngine(self.tmp_path / "absent", with_apt_manager=False)
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="system_apps")
        try:
            _pump()
            self.assertNotIn("system_apps", win._nav_rows)
            self.assertEqual(win.current_nav, "discover")

            # Installed page must NOT display the System Apps pointer card when companion is absent
            win.select_nav("installed")
            _pump()
            labels = [w.get_text() for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertFalse(any("preinstalled system apps" in txt.lower() for txt in labels))

            # Explicit select_nav("system_apps") gracefully redirects to discover
            win.select_nav("system_apps")
            _pump()
            self.assertEqual(win.current_nav, "discover")
        finally:
            win.close()
            _pump()
            engine.close()

    def test_present_companion_renders_tab_installed_pointer_filters_and_handoff(self) -> None:
        engine = _StubSystemAppsEngine(self.tmp_path / "present", with_apt_manager=True)
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            self.assertIn("system_apps", win._nav_rows)

            # 1. Installed page shows subtle pointer card and clicking Browse System Apps navigates cleanly
            win.select_nav("installed")
            _pump()
            buttons = [w for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Button)]
            browse_btn = next((b for b in buttons if b.get_label() == "Browse System Apps"), None)
            self.assertIsNotNone(browse_btn)
            assert browse_btn is not None
            browse_btn.emit("clicked")
            _pump(24)

            self.assertEqual(win.current_nav, "system_apps")
            self.assertEqual(win.get_title(), "App Center")
            self.assertFalse(hasattr(win, "page_title_lbl"))
            self.assertIsNotNone(win._system_apps)
            self.assertEqual(len(win._system_apps or []), 3)

            # 2. Clicking "Open System Apps" launches standalone browse mode (desktop_id=None)
            buttons = [w for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Button)]
            open_mgr_btn = next((b for b in buttons if b.get_label() == "Open System Apps"), None)
            self.assertIsNotNone(open_mgr_btn)
            assert open_mgr_btn is not None
            open_mgr_btn.emit("clicked")
            _pump()
            self.assertEqual(engine.opened_targets[-1], None)

            # 3. Filter pills update grid in place
            win.system_apps_builder._set_filter_mode("protected")
            _pump()
            grid_labels = [
                w.get_text()
                for w in _walk_widgets(win.system_apps_builder._grid_host)
                if isinstance(w, Gtk.Label)
            ]
            self.assertIn("Control Panel", grid_labels)
            self.assertNotIn("Firefox", grid_labels)

            # 4. Inline filter search narrows cards without rebuilding filter_entry
            entry_before = win.system_apps_builder.filter_entry
            self.assertIsNotNone(entry_before)
            win.system_apps_builder._set_filter_mode("all")
            assert entry_before is not None
            entry_before.set_text("fire")
            _pump()
            self.assertIs(win.system_apps_builder.filter_entry, entry_before)
            grid_labels = [
                w.get_text()
                for w in _walk_widgets(win.system_apps_builder._grid_host)
                if isinstance(w, Gtk.Label)
            ]
            self.assertIn("Firefox", grid_labels)
            self.assertNotIn("Remmina", grid_labels)

            # 5. Inspecting an APT app card launches `anduinos-apt-apps-manager --desktop-id=...`
            win.inspect_system_app(win._system_apps[0])
            self.assertEqual(engine.opened_targets[-1], "firefox.desktop")

            # 6. Narrow-window layout budget check (must stay <= 730px min width at 820px)
            min_w, _nat_w, _mb, _nb = win.content_box.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(min_w, 730, f"System Apps content_box min width too wide: {min_w}px")
        finally:
            win.close()
            _pump()
            engine.close()

    def test_installed_pointer_also_shown_when_zero_flatpaks_installed(self) -> None:
        engine = _StubSystemAppsEngine(
            self.tmp_path / "empty-fp",
            with_apt_manager=True,
            with_installed_flatpak=False,
        )
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="installed")
        try:
            _pump()
            buttons = [w for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Button)]
            self.assertTrue(any(b.get_label() == "Browse System Apps" for b in buttons))
        finally:
            win.close()
            _pump()
            engine.close()

    def test_error_fallback_renders_retry_and_open_manager(self) -> None:
        engine = _StubSystemAppsEngine(
            self.tmp_path / "err",
            with_apt_manager=True,
            system_apps_ok=False,
        )
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            win.select_nav("system_apps")
            _pump(24)
            buttons = [w for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Button)]
            labels = {b.get_label() for b in buttons}
            self.assertIn("Retry", labels)
            self.assertIn("Open System Apps", labels)
        finally:
            win.close()
            _pump()
            engine.close()


if __name__ == "__main__":
    unittest.main()
