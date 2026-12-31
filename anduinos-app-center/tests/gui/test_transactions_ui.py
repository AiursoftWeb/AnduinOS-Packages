"""Headless GTK4 GUI tests for Step 07 Flatpak transactions, Installed page, and URI/file opening."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.models import AppEntry, FlatpakRemote, InstalledFlatpak
from anduinos_app_center.theme import build_css_provider
from anduinos_app_center.transactions import FlatpakTransactionQueue
from anduinos_app_center.window import StoreApplication, StoreWindow, _parse_gui_command_line


def _pump(limit: int = 120) -> None:
    ctx = GLib.MainContext.default()
    count = 0
    while ctx.pending() and count < limit:
        ctx.iteration(False)
        count += 1


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _pump(60)
        if predicate():
            return True
        time.sleep(0.015)
    _pump(60)
    return bool(predicate())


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


def _find_buttons(widget: Gtk.Widget) -> dict[str, Gtk.Button]:
    found: dict[str, Gtk.Button] = {}

    def _walk(w: Gtk.Widget) -> None:
        if isinstance(w, Gtk.Button):
            lbl = w.get_label()
            if lbl:
                found[lbl] = w
        child = w.get_first_child()
        while child is not None:
            _walk(child)
            child = child.get_next_sibling()

    _walk(widget)
    return found


class _TxStubEngine(StoreEngine):
    """Zero-network deterministic StoreEngine backed by mutable installed/updates state."""

    def __init__(
        self,
        tmp_dir: pathlib.Path,
        *,
        has_system_updater: bool = False,
        updates_online: bool = True,
    ) -> None:
        self._has_system_updater = has_system_updater
        self._updates_online = updates_online
        self._fake_installed: dict[str, InstalledFlatpak] = {
            "com.obsproject.Studio": InstalledFlatpak(
                app_id="com.obsproject.Studio",
                version="31.0.1",
                scope="system",
                origin="flathub",
                size="360 MB",
            ),
            "org.videolan.VLC": InstalledFlatpak(
                app_id="org.videolan.VLC",
                version="3.0.21",
                scope="user",
                origin="flathub",
                size="140 MB",
            ),
        }
        self._fake_updates: set[str] = {"com.obsproject.Studio"}

        api = FlathubApiClient(
            api_cache_dir=tmp_dir / "api",
            shot_cache_dir=tmp_dir / "shots",
            http_get=lambda _u, _t: (_ for _ in ()).throw(OSError("offline in test")),
        )
        super().__init__(
            cache_root=tmp_dir / "cache",
            locale_tag="en_US",
            flatpak_env=FlatpakEnvironment(runner=lambda _c, _t: None),  # type: ignore[arg-type]
            api_client=api,
            which_fn=(
                (lambda cmd: "/usr/bin/anduinos-system-updater" if cmd == "anduinos-system-updater" else None)
                if has_system_updater
                else (lambda _cmd: None)
            ),
        )
        self.remotes = [FlatpakRemote(name="flathub", url="https://dl.flathub.org/repo/", scope="system")]

        apps = [
            AppEntry(
                app_id="com.obsproject.Studio",
                name="OBS Studio",
                summary="Live streaming and screen recording",
                description="Streaming studio",
                developer="OBS Project",
                license="GPL-2.0",
                homepage="https://obsproject.com",
                version="31.0.2",
                release_date="2026-12-10",
                verified=True,
                verified_by="obsproject.com",
                categories=["AudioVideo"],
                icon_path=_write_png(tmp_dir / "obs.png", 0.14, 0.22, 0.34),
                remote_name="flathub",
            ),
            AppEntry(
                app_id="org.videolan.VLC",
                name="VLC",
                summary="Universal open-source media player",
                description="Media player",
                developer="VideoLAN",
                license="GPL-2.0",
                homepage="https://videolan.org",
                version="3.0.21",
                release_date="2026-10-01",
                verified=True,
                verified_by="videolan.org",
                categories=["AudioVideo"],
                icon_path=_write_png(tmp_dir / "vlc.png", 0.90, 0.45, 0.08),
                remote_name="flathub",
            ),
            AppEntry(
                app_id="org.gimp.GIMP",
                name="GIMP",
                summary="Create images and edit photographs",
                description="GNU Image Manipulation Program",
                developer="The GIMP Team",
                license="GPL-3.0",
                homepage="https://www.gimp.org",
                version="3.0.2",
                release_date="2026-12-01",
                verified=True,
                verified_by="gimp.org",
                categories=["Graphics"],
                icon_path=_write_png(tmp_dir / "gimp.png", 0.32, 0.28, 0.22),
                remote_name="flathub",
            ),
        ]
        for a in apps:
            self.catalog.apps[a.app_id] = a
        self.refresh_installed()

    def refresh_installed(self) -> dict[str, InstalledFlatpak]:
        self.installed_map = dict(self._fake_installed)
        for aid, app in self.apps.items():
            inst = self.installed_map.get(aid)
            if inst is not None:
                app.installed = True
                app.install_scope = inst.scope
                app.installed_version = inst.version
                app.installed_size = inst.size
                app.update_available = aid in self.available_updates
            else:
                app.installed = False
                app.install_scope = ""
                app.installed_version = ""
                app.installed_size = ""
                app.update_available = False
        return self.installed_map

    def refresh_updates_with_status(self) -> tuple[set[str], bool]:
        if not self._updates_online:
            return set(self.available_updates), False
        self.available_updates = set(self._fake_updates) & set(self.installed_map.keys())
        for aid, app in self.apps.items():
            app.update_available = app.installed and (aid in self.available_updates)
        return self.available_updates, True

    def refresh_updates(self) -> set[str]:
        updates, _ok = self.refresh_updates_with_status()
        return updates

    def fetch_app_detail_async(self, app: AppEntry, on_ready) -> None:
        return


class TransactionsGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()
        cls.app = StoreApplication()
        cls.app.set_application_id("com.anduinos.AppCenter.TransactionsGuiTest")
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.tmp_path = pathlib.Path(cls._tmpdir.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def test_css_still_zero_warnings(self) -> None:
        errors: list[str] = []
        build_css_provider(error_sink=errors)
        self.assertEqual(errors, [])

    def test_install_zero_rebuild_progress_launch_and_uninstall_confirm(self) -> None:
        engine = _TxStubEngine(self.tmp_path / "lifecycle")
        launched: list[list[str]] = []
        observed_cmds: list[list[str]] = []

        def _spawn(cmd: list[str], env: dict[str, str], _slave_fd: int | None) -> subprocess.Popen[bytes]:
            observed_cmds.append(list(cmd))
            if cmd[1] == "install":
                engine._fake_installed["org.gimp.GIMP"] = InstalledFlatpak(
                    app_id="org.gimp.GIMP",
                    version="3.0.2",
                    scope="system",
                    origin="flathub",
                    size="210 MB",
                )
            elif cmd[1] == "uninstall":
                engine._fake_installed.pop("org.gimp.GIMP", None)
            code = (
                "import sys, time\n"
                "for p in ('1/2 50%', '2/2 50%', '2/2 100%'):\n"
                "    print(p, flush=True)\n"
                "    time.sleep(0.06)\n"
            )
            return subprocess.Popen(
                [sys.executable, "-u", "-c", code],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
                close_fds=True,
            )

        tx_queue = FlatpakTransactionQueue(
            process_factory=_spawn,
            launch_runner=lambda cmd: launched.append(cmd),
            use_pty=False,
        )
        win = StoreWindow(self.app, engine=engine, tx_queue=tx_queue, auto_load=False)
        try:
            gimp = engine.apps["org.gimp.GIMP"]
            win.open_app_detail(gimp, fetch_live=False)
            _pump()
            self.assertEqual(win.installed_badge.get_text(), "2")

            # Capture exact GtkScrolledWindow identity to prove zero DOM rebuild during progress ticks
            scroll_before = win.detail_drawer.drawer_scroll
            self.assertIsNotNone(scroll_before)

            btns = _find_buttons(win.drawer_box)
            self.assertIn("Install", btns)
            btns["Install"].emit("clicked")

            # Wait until progress bar ticks in-place
            saw_mid_progress = _wait_until(
                lambda: (
                    win.task_box.get_visible()
                    and win.detail_drawer._action_progress_bar is not None
                    and win.detail_drawer._action_progress_bar.get_fraction() > 0.1
                ),
                timeout=3.0,
            )
            self.assertTrue(saw_mid_progress, "Expected active in-place progress tick")
            self.assertIs(
                win.detail_drawer.drawer_scroll,
                scroll_before,
                "Detail drawer DOM MUST NOT rebuild on progress ticks!",
            )
            self.assertIn("Installing GIMP", win.task_label.get_text())

            # Wait for completion -> badge becomes 3, task_box hides, drawer flips to Open + Uninstall
            finished = _wait_until(
                lambda: (not win.task_box.get_visible()) and win.installed_badge.get_text() == "3",
                timeout=4.0,
            )
            self.assertTrue(finished, "Install did not complete cleanly")
            self.assertIs(win.detail_drawer.drawer_scroll, scroll_before)
            self.assertEqual(
                observed_cmds[0],
                ["flatpak", "install", "--system", "-y", "--or-update", "flathub", "org.gimp.GIMP"],
            )

            btns_after = _find_buttons(win.drawer_box)
            self.assertIn("Open", btns_after)
            self.assertIn("Uninstall", btns_after)

            # Launch app via Open button
            btns_after["Open"].emit("clicked")
            _pump()
            self.assertEqual(launched, [["flatpak", "run", "--system", "org.gimp.GIMP"]])

            # Click Uninstall -> opens Adw.AlertDialog; cancel first does nothing
            btns_after["Uninstall"].emit("clicked")
            _pump()
            self.assertIsNotNone(win._confirm_dialog)
            dlg = win._confirm_dialog
            assert dlg is not None
            dlg.emit("response", "cancel")
            _pump()
            self.assertEqual(len(observed_cmds), 1)

            # Click Uninstall again and confirm -> uninstalls GIMP cleanly
            btns_after["Uninstall"].emit("clicked")
            _pump()
            dlg2 = win._confirm_dialog
            assert dlg2 is not None
            dlg2.emit("response", "uninstall")

            uninstalled = _wait_until(
                lambda: (not win.task_box.get_visible()) and win.installed_badge.get_text() == "2",
                timeout=4.0,
            )
            self.assertTrue(uninstalled, "Uninstall did not complete cleanly")
            self.assertEqual(observed_cmds[1], ["flatpak", "uninstall", "--system", "-y", "org.gimp.GIMP"])
            self.assertIn("Install", _find_buttons(win.drawer_box))
        finally:
            win.close()
            _pump()

    def test_cancel_active_task_from_bottom_left_pill(self) -> None:
        engine = _TxStubEngine(self.tmp_path / "cancel_pill")

        def _spawn(_cmd: list[str], env: dict[str, str], _slave_fd: int | None) -> subprocess.Popen[bytes]:
            code = "import time\nprint('15%', flush=True)\ntime.sleep(30)\n"
            return subprocess.Popen(
                [sys.executable, "-u", "-c", code],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
                close_fds=True,
            )

        tx_queue = FlatpakTransactionQueue(process_factory=_spawn, use_pty=False)
        win = StoreWindow(self.app, engine=engine, tx_queue=tx_queue, auto_load=False)
        try:
            gimp = engine.apps["org.gimp.GIMP"]
            win.open_app_detail(gimp, fetch_live=False)
            _pump()
            _find_buttons(win.drawer_box)["Install"].emit("clicked")

            running = _wait_until(lambda: win.task_box.get_visible() and win.task_bar.get_fraction() >= 0.1, timeout=3.0)
            self.assertTrue(running)

            win.task_cancel_btn.emit("clicked")
            cancelled = _wait_until(
                lambda: (not win.task_box.get_visible()) and ("Install" in _find_buttons(win.drawer_box)),
                timeout=4.0,
            )
            self.assertTrue(cancelled)
        finally:
            win.close()
            _pump()

    def test_installed_page_updates_check_update_all_and_width_containment(self) -> None:
        engine = _TxStubEngine(self.tmp_path / "installed_updates", has_system_updater=False)
        ran_cmds: list[list[str]] = []

        def _spawn(cmd: list[str], env: dict[str, str], _slave_fd: int | None) -> subprocess.Popen[bytes]:
            ran_cmds.append(list(cmd))
            if cmd[1] == "update":
                engine._fake_updates.clear()
            return subprocess.Popen(
                [sys.executable, "-u", "-c", "print('50%', flush=True)\nprint('100%', flush=True)\n"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
                close_fds=True,
            )

        tx_queue = FlatpakTransactionQueue(process_factory=_spawn, use_pty=False)
        win = StoreWindow(self.app, engine=engine, tx_queue=tx_queue, auto_load=False, initial_page="installed")
        try:
            _pump()
            btns = _find_buttons(win.content_box)
            self.assertIn("Check Updates", btns)
            self.assertIn("Update All Flatpaks", btns)
            # Installed page cards expose 1-click Open buttons instead of non-clickable Installed badges
            self.assertIn("Open", btns)

            # Trigger on-demand check updates -> discovers OBS Studio update
            btns["Check Updates"].emit("clicked")
            found = _wait_until(
                lambda: any("Updates Available (1)" in lbl for lbl in _collect_labels(win.content_box)),
                timeout=3.0,
            )
            self.assertTrue(found, "Expected 'Updates Available (1)' section after check")
            self.assertIn("Update All (1)", _find_buttons(win.content_box))

            # Verify width containment at narrow 780x560 layout (<= 720px)
            min_w, _nat_w, _mb, _nb = win.content_box.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(min_w, 720, f"Installed page too wide for narrow layout: {min_w}px")

            # Open OBS drawer -> must show Update button alongside Open & Uninstall
            win.open_app_detail(engine.apps["com.obsproject.Studio"], fetch_live=False)
            _pump()
            self.assertIn("Update", _find_buttons(win.drawer_box))

            # Click Update All (1) -> runs both --system and --user (VLC is user scope!)
            _find_buttons(win.content_box)["Update All (1)"].emit("clicked")
            done = _wait_until(
                lambda: (not win.task_box.get_visible()) and len(ran_cmds) == 2 and (not engine.available_updates),
                timeout=4.0,
            )
            self.assertTrue(done)
            self.assertEqual(
                ran_cmds,
                [
                    ["flatpak", "update", "--system", "-y"],
                    ["flatpak", "update", "--user", "-y"],
                ],
            )
            # Open drawer's Update button clears and header button switches to disabled 'Up to Date'
            self.assertNotIn("Update", _find_buttons(win.drawer_box))
            btns_final = _find_buttons(win.content_box)
            self.assertIn("Up to Date", btns_final)
            self.assertFalse(btns_final["Up to Date"].get_sensitive())
            self.assertIn("All installed Flatpak apps are up to date", "\n".join(_collect_labels(win.content_box)))
        finally:
            win.close()
            _pump()

    def test_offline_check_updates_does_not_claim_up_to_date(self) -> None:
        engine = _TxStubEngine(self.tmp_path / "offline_check", updates_online=False)
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="installed")
        try:
            _pump()
            _find_buttons(win.content_box)["Check Updates"].emit("clicked")
            settled = _wait_until(lambda: not win._checking_updates, timeout=3.0)
            self.assertTrue(settled)
            self.assertFalse(win._updates_checked)
            self.assertNotIn("Up to Date", _find_buttons(win.content_box))
            self.assertNotIn("All installed Flatpak apps are up to date", "\n".join(_collect_labels(win.content_box)))
        finally:
            win.close()
            _pump()

    def test_narrow_collapsed_sidebar_shows_bottom_progress_strip_and_cancels(self) -> None:
        engine = _TxStubEngine(self.tmp_path / "narrow_progress")

        def _spawn(_cmd: list[str], env: dict[str, str], _slave_fd: int | None) -> subprocess.Popen[bytes]:
            code = "import time\nprint('25%', flush=True)\ntime.sleep(30)\n"
            return subprocess.Popen(
                [sys.executable, "-u", "-c", code],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
                close_fds=True,
            )

        tx_queue = FlatpakTransactionQueue(process_factory=_spawn, use_pty=False)
        win = StoreWindow(self.app, engine=engine, tx_queue=tx_queue, auto_load=False)
        try:
            win.left_split.set_collapsed(True)
            _pump()
            win.tx_queue.enqueue_install(engine.apps["org.gimp.GIMP"])
            shown = _wait_until(
                lambda: (
                    win.narrow_task_box.get_visible()
                    and (not win.task_box.get_visible())
                    and win.narrow_task_bar.get_fraction() >= 0.2
                ),
                timeout=3.0,
            )
            self.assertTrue(shown, "Narrow bottom progress bar must be visible when sidebar is collapsed")
            # Card progress pill in content_box must also tick in-place!
            win.search_entry.set_text("GIMP")
            win.run_search_now()
            _pump()
            self.assertIn("org.gimp.GIMP", win._progress_pills)

            win.narrow_task_cancel_btn.emit("clicked")
            cleared = _wait_until(lambda: not win.narrow_task_box.get_visible(), timeout=4.0)
            self.assertTrue(cleared)
        finally:
            win.close()
            _pump()

    def test_installed_page_hides_flatpak_updates_card_when_system_updater_present(self) -> None:
        engine = _TxStubEngine(self.tmp_path / "with_updater", has_system_updater=True)
        win = StoreWindow(self.app, engine=engine, auto_load=False, initial_page="installed")
        try:
            _pump()
            btns = _find_buttons(win.content_box)
            self.assertNotIn("Check Updates", btns)
            self.assertNotIn("Update All Flatpaks", btns)
        finally:
            win.close()
            _pump()

    def test_incoming_uri_flatpakref_and_bundle_targets(self) -> None:
        engine = _TxStubEngine(self.tmp_path / "targets")
        ran_cmds: list[list[str]] = []

        def _spawn(cmd: list[str], env: dict[str, str], _slave_fd: int | None) -> subprocess.Popen[bytes]:
            ran_cmds.append(list(cmd))
            return subprocess.Popen(
                [sys.executable, "-u", "-c", "print('100%', flush=True)\n"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
                close_fds=True,
            )

        tx_queue = FlatpakTransactionQueue(process_factory=_spawn, use_pty=False)
        win = StoreWindow(self.app, engine=engine, tx_queue=tx_queue, auto_load=False)
        try:
            # 1. appstream:// URI opens Detail Drawer directly
            self.assertTrue(win.handle_incoming_target("appstream://org.gimp.GIMP"))
            _pump()
            self.assertTrue(win.detail_drawer.is_open)
            self.assertEqual(win.selected_app.app_id, "org.gimp.GIMP")
            win.close_app_detail()
            _pump()

            # 2. Local .flatpakref matching catalog app opens Detail Drawer directly
            ref_path = self.tmp_path / "obs.flatpakref"
            ref_path.write_text("[Flatpak Ref]\nName=com.obsproject.Studio\nTitle=OBS Studio\n", encoding="utf-8")
            self.assertTrue(win.handle_incoming_target(str(ref_path)))
            _pump()
            self.assertTrue(win.detail_drawer.is_open)
            self.assertEqual(win.selected_app.app_id, "com.obsproject.Studio")

            # 3. Local .flatpak bundle (not in catalog) prompts confirmation and enqueues install_file
            bundle = self.tmp_path / "CustomApp.flatpak"
            bundle.write_bytes(b"fake")
            self.assertTrue(win.handle_incoming_target(str(bundle)))
            _pump()
            self.assertIsNotNone(win._confirm_dialog)
            dlg = win._confirm_dialog
            assert dlg is not None
            dlg.emit("response", "install")
            done = _wait_until(lambda: len(ran_cmds) == 1 and (not win.task_box.get_visible()), timeout=4.0)
            self.assertTrue(done)
            self.assertEqual(ran_cmds[0], ["flatpak", "install", "--system", "-y", "--or-update", str(bundle)])

            # 4. Command-line helper resolves relative local path and normalizes --mode=system-apps
            page, target, scheme = _parse_gui_command_line(
                ["--mode=system-apps", "--color-scheme=dark", "obs.flatpakref"],
                cwd=str(self.tmp_path),
            )
            self.assertEqual(page, "system_apps")
            self.assertEqual(target, str(ref_path.resolve()))
            self.assertEqual(scheme, "dark")
        finally:
            win.close()
            _pump()


if __name__ == "__main__":
    unittest.main()
