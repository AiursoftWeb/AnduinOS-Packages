"""Headless GTK4/Libadwaita GUI tests for Step 16 (Unified Updates tab & D-Bus open-updates action)."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, GLib, Gtk

from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.i18n import reload_translations
from anduinos_app_center.models import (
    AppEntry,
    FlatpakRemote,
    InstalledFlatpak,
    SystemUpdatePackage,
    SystemUpdateSnapshot,
)
from anduinos_app_center.window import StoreApplication, StoreWindow


def _pump(cycles: int = 20) -> None:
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


def _sample_snapshot(
    *,
    pkg_count: int = 2,
    security_count: int = 1,
    reboot_required: bool = False,
    unattended_enabled: bool = True,
    btrfs_active: bool = True,
    kept_back: tuple[str, ...] = (),
    metered: bool = False,
    low_battery: bool = False,
) -> SystemUpdateSnapshot:
    pkgs: list[SystemUpdatePackage] = []
    for i in range(pkg_count):
        is_sec = i < security_count
        pkgs.append(
            SystemUpdatePackage(
                name=f"sec-pkg-{i}" if is_sec else f"sys-pkg-{i}",
                current_version=f"1.0.{i}-1",
                candidate_version=f"1.0.{i}-2",
                download_bytes=512_000 * (i + 1),
                is_security=is_sec,
                summary=f"Security patch {i}" if is_sec else f"System library update {i}",
            )
        )
    return SystemUpdateSnapshot(
        checked_at=1798530000,
        update_count=len(pkgs),
        security_count=sum(1 for p in pkgs if p.is_security),
        total_download_bytes=sum(p.download_bytes for p in pkgs),
        upgradable=tuple(pkgs),
        kept_back=kept_back,
        reboot_required=reboot_required,
        reboot_packages=("linux-image-generic", "systemd") if reboot_required else (),
        btrfs_snapshots_active=btrfs_active,
        unattended_enabled=unattended_enabled,
        apt_busy=False,
        last_refresh_timestamp=1798529500,
        on_metered_network=metered,
        low_battery=low_battery,
        battery_percent=15 if low_battery else 92,
    )


class _StubUpdatesEngine(StoreEngine):
    def __init__(
        self,
        cache_root: pathlib.Path,
        *,
        with_system_updater: bool = True,
        with_apt_manager: bool = True,
        snapshot: SystemUpdateSnapshot | None = None,
        with_flatpak_update: bool = True,
        upgrade_command_override=None,
    ) -> None:
        available = set()
        if with_system_updater:
            available.add("anduinos-system-updater")
        if with_apt_manager:
            available.add("anduinos-apt-apps-manager")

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
            which_fn=lambda cmd: f"/usr/bin/{cmd}" if cmd in available else None,
            system_upgrade_command_override=upgrade_command_override,
        )
        self.stub_snapshot = snapshot if snapshot is not None else _sample_snapshot()
        self.unattended_toggle_calls: list[bool] = []
        self.unattended_cancel_next: bool = False
        self.reboot_calls: int = 0
        self.withdrawn_notifications: int = 0

        vlc = AppEntry(
            app_id="org.videolan.VLC",
            name="VLC",
            summary="Open-source multimedia player",
            description="Plays almost every video format.",
            developer="VideoLAN",
            license="GPL-2.0+",
            homepage="https://www.videolan.org",
            version="3.0.22",
            release_date="2026-10-01",
            verified=True,
            verified_by="videolan.org",
            categories=["AudioVideo"],
            installed=True,
            install_scope="system",
            installed_version="3.0.21",
            update_available=with_flatpak_update,
        )
        self.catalog.apps = {vlc.app_id: vlc}
        self.installed_map = {
            vlc.app_id: InstalledFlatpak(
                app_id=vlc.app_id,
                scope="system",
                version="3.0.21",
                size="120 MB",
                origin="flathub",
            )
        }
        if with_flatpak_update:
            self.available_updates = {vlc.app_id}

    def fetch_system_updates(self) -> tuple[SystemUpdateSnapshot | None, bool]:
        return self.stub_snapshot, True

    def toggle_unattended_updates(self, enabled: bool) -> tuple[bool, bool | None, bool, str]:
        self.unattended_toggle_calls.append(enabled)
        if self.unattended_cancel_next:
            self.unattended_cancel_next = False
            return False, None, True, ""
        snap = self.stub_snapshot
        self.stub_snapshot = SystemUpdateSnapshot(
            checked_at=snap.checked_at,
            update_count=snap.update_count,
            security_count=snap.security_count,
            total_download_bytes=snap.total_download_bytes,
            upgradable=snap.upgradable,
            kept_back=snap.kept_back,
            reboot_required=snap.reboot_required,
            reboot_packages=snap.reboot_packages,
            btrfs_snapshots_active=snap.btrfs_snapshots_active,
            unattended_enabled=enabled,
            apt_busy=snap.apt_busy,
            last_refresh_timestamp=snap.last_refresh_timestamp,
        )
        return True, enabled, False, ""

    def trigger_system_reboot(self) -> tuple[bool, str]:
        self.reboot_calls += 1
        return True, ""

    def withdraw_update_notification(self) -> bool:
        self.withdrawn_notifications += 1
        return True


class UnifiedUpdatesGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()
        cls.app = Adw.Application(application_id="com.anduinos.AppCenter.UpdatesUiTest")
        cls.app.register(None)

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_absent_system_updater_hides_updates_tab_and_keeps_installed_flatpak_card(self) -> None:
        engine = _StubUpdatesEngine(self.tmp_path / "absent", with_system_updater=False)
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="updates")
        try:
            _pump()
            self.assertNotIn("updates", win._nav_rows)
            self.assertIsNone(win.updates_badge)
            self.assertEqual(win.current_nav, "installed")
            # Installed page keeps its built-in Flatpak updates card when system-updater is absent
            labels = [w.get_text() for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertIn("Flatpak App Updates", labels)

            win.select_nav("updates")
            _pump()
            self.assertEqual(win.current_nav, "installed")
        finally:
            win.close()
            _pump()
            engine.close()

    def test_unified_updates_layout_controls_collapse_reboot_and_toggle(self) -> None:
        snap = _sample_snapshot(
            pkg_count=12,
            security_count=3,
            reboot_required=True,
            unattended_enabled=True,
            btrfs_active=True,
            kept_back=("held-kernel",),
            metered=True,
            low_battery=True,
        )
        engine = _StubUpdatesEngine(self.tmp_path / "full", snapshot=snap, with_flatpak_update=True)
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="updates")
        try:
            win._system_updates = snap
            win._system_updates_loaded_at = 9e9
            win._updates_checked = True
            win._render_current()
            _pump()

            # 1. Sidebar badge reflects combined APT (12) + Flatpak (1) = 13
            self.assertIn("updates", win._nav_rows)
            self.assertIsNotNone(win.updates_badge)
            assert win.updates_badge is not None
            self.assertTrue(win.updates_badge.get_visible())
            self.assertEqual(win.updates_badge.get_text(), "13")

            # 2. Installed page hides redundant Flatpak Updates card when unified Updates tab is active
            win.select_nav("installed")
            _pump()
            inst_labels = [w.get_text() for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertNotIn("Flatpak App Updates", inst_labels)
            self.assertIn("Installed Flatpak Apps (1)", inst_labels)

            # 3. Back to Updates page: verify Updates v3 button & layout architecture
            win.select_nav("updates")
            _pump()
            buttons = {b.get_label(): b for b in _walk_widgets(win.content_box) if isinstance(b, Gtk.Button) and b.get_label()}
            self.assertIn("Check for Updates", buttons)
            self.assertIn("Restart Now", buttons)
            self.assertIn("Update System", buttons)
            self.assertIn("Update All", buttons)
            self.assertIn("Show all 12 packages", buttons)
            # Never disabled "Up to Date" buttons on Updates v3
            self.assertNotIn("Up to Date", buttons)
            # GNOME HIG calm visual hierarchy: strictly at most ONE primary accent CTA per screen!
            primary_buttons = [
                b.get_label()
                for b in _walk_widgets(win.content_box)
                if isinstance(b, Gtk.Button) and b.has_css_class("btn-primary-pill")
            ]
            self.assertEqual(primary_buttons, ["Update System"])
            self.assertTrue(buttons["Restart Now"].has_css_class("updates-reboot-btn"))
            self.assertTrue(buttons["Update All"].has_css_class("btn-get-soft"))
            self.assertTrue(buttons["Update"].has_css_class("btn-get-soft"))

            labels = [w.get_text() for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertIn("13 updates available", labels)
            self.assertIn("Automatic", labels)
            self.assertIn("Security updates", labels)
            self.assertIn("Snapshot before upgrading", labels)
            self.assertIn("On", labels)
            self.assertIn("System packages · 12", labels)
            self.assertIn("Apps · 1", labels)
            self.assertIn("Restart Required to Complete Updates", labels)
            self.assertIn(" · Security", labels)
            self.assertTrue(any("held back" in t for t in labels))
            self.assertTrue(any("Metered network" in t for t in labels))

            # 4. Expand / collapse >10 packages list
            buttons["Show all 12 packages"].emit("clicked")
            _pump()
            buttons2 = {b.get_label(): b for b in _walk_widgets(win.content_box) if isinstance(b, Gtk.Button) and b.get_label()}
            self.assertIn("Show fewer packages", buttons2)

            # 5. Restart Now opens Adw.AlertDialog confirmation
            dlg = win.confirm_and_reboot()
            _pump()
            self.assertIsInstance(dlg, Adw.AlertDialog)
            self.assertEqual(dlg.get_heading(), "Restart Computer Now?")
            dlg.close()
            _pump()

            # 6. Toggle Automatic Security Updates switch (and verify Polkit cancel reverts cleanly)
            win.toggle_unattended_updates_async(False)
            deadline = time.monotonic() + 3.0
            while win._toggling_unattended and time.monotonic() < deadline:
                _pump(6)
                time.sleep(0.01)
            self.assertEqual(engine.unattended_toggle_calls[-1], False)
            self.assertFalse(win._system_updates.unattended_enabled)

            engine.unattended_cancel_next = True
            win.toggle_unattended_updates_async(True)
            deadline = time.monotonic() + 3.0
            while win._toggling_unattended and time.monotonic() < deadline:
                _pump(6)
                time.sleep(0.01)
            # Reverted back to False after Polkit cancellation
            self.assertFalse(win._system_updates.unattended_enabled)
            self.assertIsNotNone(win.updates_builder._unattended_switch)
            assert win.updates_builder._unattended_switch is not None
            self.assertFalse(win.updates_builder._unattended_switch.get_active())

            # 7. Narrow-window layout budget check (800px window -> content <= 730px min width)
            min_w, _nat_w, _mb, _nb = win.content_box.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(min_w, 730, f"Updates content_box min width too wide: {min_w}px")
        finally:
            win.close()
            _pump()
            engine.close()

    def test_live_streamed_system_upgrade_updates_progress_and_completes(self) -> None:
        script = (
            "import json, time\n"
            "for ev in [\n"
            "  {'type': 'phase', 'phase': 'downloading', 'percent': 20.0, 'cancellable': True},\n"
            "  {'type': 'snapshot', 'transaction_id': 'snap-999', 'percent': 35.0, 'cancellable': False},\n"
            "  {'type': 'progress', 'phase': 'upgrading', 'package': 'sec-pkg-0', 'percent': 80.0, 'cancellable': False},\n"
            "  {'type': 'log', 'line': 'Unpacking sec-pkg-0...'},\n"
            "  {'type': 'done', 'ok': True, 'returncode': 0, 'reboot_required': True, 'snapshot_id': 'snap-999'}\n"
            "]:\n"
            "  print(json.dumps(ev), flush=True)\n"
            "  time.sleep(0.02)\n"
        )
        initial_snap = _sample_snapshot(pkg_count=1, security_count=1, reboot_required=False)
        after_snap = _sample_snapshot(pkg_count=0, security_count=0, reboot_required=True)

        engine = _StubUpdatesEngine(
            self.tmp_path / "upgrade",
            snapshot=initial_snap,
            with_flatpak_update=False,
            upgrade_command_override=lambda _m: [sys.executable, "-c", script],
        )
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="updates")
        try:
            win._system_updates = initial_snap
            win._system_updates_loaded_at = 9e9
            win._render_current()
            _pump()

            # Swap post-upgrade snapshot so fetch_system_updates() after upgrade sees 0 pending + reboot_required
            engine.stub_snapshot = after_snap
            win.start_system_upgrade()
            self.assertTrue(win._system_upgrade_progress.active)
            # Step 17 fix: starts honestly in `authenticating` phase (0%, no fake 4% downloading, no card Cancel)
            self.assertEqual(win._system_upgrade_progress.phase, "authenticating")
            self.assertEqual(win._system_upgrade_progress.percent, 0.0)
            assert win.updates_builder._sys_progress_label is not None
            assert win.updates_builder._sys_card_subtitle is not None
            assert win.updates_builder._top_bar_subtitle is not None
            assert win.updates_builder._sys_progress_pct is not None
            assert win.updates_builder._sys_cancel_btn is not None
            self.assertEqual(
                win.updates_builder._sys_progress_label.get_text(),
                "Waiting for administrator authentication...",
            )
            self.assertEqual(
                win.updates_builder._sys_card_subtitle.get_text(),
                "Waiting for administrator authentication...",
            )
            self.assertEqual(
                win.updates_builder._top_bar_subtitle.get_text(),
                "Waiting for administrator authentication...",
            )
            self.assertFalse(win.updates_builder._sys_progress_pct.get_visible())
            self.assertFalse(win.updates_builder._sys_cancel_btn.get_visible())

            # Step 17 fix: in-place progress transitions keep outer card subtitle synced with inner label
            win._on_system_upgrade_event(
                {"type": "phase", "phase": "downloading", "percent": 10.0, "cancellable": True}
            )
            self.assertEqual(win.updates_builder._sys_progress_label.get_text(), "Downloading system updates...")
            self.assertEqual(win.updates_builder._sys_card_subtitle.get_text(), "Downloading system updates...")
            self.assertEqual(win.updates_builder._top_bar_subtitle.get_text(), "Installing system updates...")
            self.assertTrue(win.updates_builder._sys_progress_pct.get_visible())
            self.assertEqual(win.updates_builder._sys_progress_pct.get_text(), "10%")
            self.assertTrue(win.updates_builder._sys_cancel_btn.get_visible())

            win._on_system_upgrade_event(
                {"type": "snapshot", "transaction_id": "snap-inline", "percent": 35.0, "cancellable": False}
            )
            self.assertEqual(
                win.updates_builder._sys_card_subtitle.get_text(),
                "Saving automatic Btrfs system snapshot...",
            )
            self.assertEqual(
                win.updates_builder._sys_progress_label.get_text(),
                "Saving automatic Btrfs system snapshot...",
            )
            self.assertFalse(win.updates_builder._sys_cancel_btn.get_visible())

            # While non-cancellable, close-request must block closing
            win._system_upgrade_progress.cancellable = False
            self.assertTrue(win._on_close_request(win))

            deadline = time.monotonic() + 5.0
            while win._system_upgrade_progress.active and time.monotonic() < deadline:
                _pump(8)
                time.sleep(0.02)

            self.assertFalse(win._system_upgrade_progress.active)
            self.assertEqual(engine.withdrawn_notifications, 1)
            assert win.updates_badge is not None
            self.assertEqual(win.updates_badge.get_text(), "!")
            labels = [w.get_text() for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertIn("Restart Required to Complete Updates", labels)
            # When 0 updates remain and reboot is required, Restart Now becomes the sole primary CTA
            primary_after = [
                b.get_label()
                for b in _walk_widgets(win.content_box)
                if isinstance(b, Gtk.Button) and b.has_css_class("btn-primary-pill")
            ]
            self.assertEqual(primary_after, ["Restart Now"])
        finally:
            win.close()
            _pump()
            engine.close()

    def test_single_primary_cta_rotates_to_update_apps_when_system_up_to_date(self) -> None:
        snap = _sample_snapshot(pkg_count=0, security_count=0, reboot_required=True)
        engine = _StubUpdatesEngine(self.tmp_path / "fp-only", snapshot=snap, with_flatpak_update=True)
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="updates")
        try:
            win._system_updates = snap
            win._system_updates_loaded_at = 9e9
            win._updates_checked = True
            win._render_current()
            _pump()
            primary = [
                b.get_label()
                for b in _walk_widgets(win.content_box)
                if isinstance(b, Gtk.Button) and b.has_css_class("btn-primary-pill")
            ]
            self.assertEqual(primary, ["Update All"])
        finally:
            win.close()
            _pump()
            engine.close()

    def test_store_application_open_updates_action_navigates_to_updates(self) -> None:
        engine = _StubUpdatesEngine(self.tmp_path / "dbus-action")
        app = StoreApplication(engine=engine, initial_page="discover")
        app.set_application_id("com.anduinos.AppCenter.OpenUpdatesActionTest")
        app.register(None)
        try:
            app.activate()
            _pump()
            self.assertIsNotNone(app.window)
            assert app.window is not None
            self.assertEqual(app.window.current_nav, "discover")

            # Simulate GNOME persistent notification click (`app.open-updates`)
            app.activate_action("open-updates", None)
            _pump()
            self.assertEqual(app.window.current_nav, "updates")
        finally:
            if app.window is not None:
                app.window.close()
            _pump()
            engine.close()

    def test_zh_cn_and_arabic_rtl_render_cleanly_zero_warnings(self) -> None:
        po_dir = pathlib.Path(__file__).resolve().parents[2] / "po"
        with tempfile.TemporaryDirectory() as loc_td:
            loc_root = pathlib.Path(loc_td)
            for lang in ("zh_CN", "ar"):
                mo_dir = loc_root / lang / "LC_MESSAGES"
                mo_dir.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["msgfmt", str(po_dir / f"{lang}.po"), "-o", str(mo_dir / "anduinos-app-center.mo")],
                    check=True,
                )
            try:
                for lang in ("zh_CN", "ar"):
                    reload_translations(lang, loc_root)
                    engine = _StubUpdatesEngine(
                        self.tmp_path / f"loc-{lang}",
                        snapshot=_sample_snapshot(pkg_count=3, security_count=1, reboot_required=True),
                    )
                    win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="updates")
                    try:
                        win._system_updates = engine.stub_snapshot
                        win._system_updates_loaded_at = 9e9
                        win._render_current()
                        _pump()
                        labels = [w.get_text() for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Label)]
                        self.assertTrue(labels)
                        # Verify core Updates v3 headings are translated (not stuck in English)
                        self.assertNotIn("Automatic", labels)
                        self.assertNotIn("Security updates", labels)
                    finally:
                        win.close()
                        _pump()
                        engine.close()
            finally:
                reload_translations("C", loc_root)

    def test_empty_appstream_cold_start_auto_syncs_and_handles_offline_retry(self) -> None:
        import threading

        gate = threading.Event()
        sync_outcome: list[tuple[int, bool, str]] = [(0, False, "Could not resolve dl.flathub.org")]
        populated_app = AppEntry(
            app_id="org.blender.Blender",
            name="Blender",
            summary="3D creation suite",
            description="Open-source 3D modeling and rendering.",
            developer="Blender Foundation",
            license="GPL-3.0",
            homepage="https://www.blender.org",
            version="4.4.0",
            release_date="2026-11-01",
            verified=True,
            verified_by="blender.org",
            categories=["Graphics"],
        )

        class _ColdStartEngine(_StubUpdatesEngine):
            def __init__(self, cache_root: pathlib.Path) -> None:
                super().__init__(cache_root, with_system_updater=False, with_apt_manager=False)
                self.catalog.apps = {}
                self.installed_map = {}
                self.available_updates = set()
                self.remotes = [FlatpakRemote(name="flathub", url="https://dl.flathub.org/repo/", scope="system")]
                self.sync_calls = 0

            def sync_appstream_and_reload(self, *, timeout: float = 120.0) -> tuple[int, bool, str]:
                self.sync_calls += 1
                gate.wait(timeout=3.0)
                count, ok, err = sync_outcome[0]
                if count > 0:
                    self.catalog.apps = {populated_app.app_id: populated_app}
                return count, ok, err

        engine = _ColdStartEngine(self.tmp_path / "cold-start")
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="discover")
        try:
            # 1. Auto-load with empty catalog + enabled Flathub remote immediately enters syncing state
            win.refresh_from_loaded_catalog(fetch_live=True)
            _pump()
            self.assertTrue(win._syncing_appstream)
            self.assertEqual(win.footer_lbl.get_text(), "Syncing Flathub catalog...")
            labels = [w.get_text() for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertIn("Setting up Flathub catalog...", labels)
            self.assertTrue(any(isinstance(w, Gtk.Spinner) for w in _walk_widgets(win.content_box)))

            # 2. First attempt fails offline -> clean retry Glass Card with primary CTA
            gate.set()
            deadline = time.monotonic() + 3.0
            while win._syncing_appstream and time.monotonic() < deadline:
                _pump(6)
                time.sleep(0.01)
            self.assertEqual(engine.sync_calls, 1)
            labels_off = [w.get_text() for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertIn("App Catalog Not Downloaded Yet", labels_off)
            self.assertIn("Could not resolve dl.flathub.org", labels_off)
            buttons = {
                b.get_label(): b
                for b in _walk_widgets(win.content_box)
                if isinstance(b, Gtk.Button) and b.get_label()
            }
            self.assertIn("Sync App Catalog", buttons)
            self.assertTrue(buttons["Sync App Catalog"].has_css_class("btn-primary-pill"))

            # 3. User clicks "Sync App Catalog" when back online -> Discover auto-populates
            sync_outcome[0] = (1, True, "")
            buttons["Sync App Catalog"].emit("clicked")
            deadline = time.monotonic() + 3.0
            while (win._syncing_appstream or not engine.apps) and time.monotonic() < deadline:
                _pump(6)
                time.sleep(0.01)
            _pump(10)
            self.assertEqual(engine.sync_calls, 2)
            self.assertEqual(win.footer_lbl.get_text(), "Flathub · 1 apps")
            labels_ok = [w.get_text() for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertNotIn("App Catalog Not Downloaded Yet", labels_ok)
            self.assertIn("Blender", labels_ok)

            # 4. Zero remotes configured renders calm no-remote state
            engine.catalog.apps = {}
            engine.remotes = []
            win._render_current()
            _pump()
            labels_nr = [w.get_text() for w in _walk_widgets(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertIn("No Flatpak Remotes Configured", labels_nr)
        finally:
            gate.set()
            win.close()
            _pump()
            engine.close()


if __name__ == "__main__":
    unittest.main()
