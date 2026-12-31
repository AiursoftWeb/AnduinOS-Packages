"""Headless GTK4/Libadwaita GUI tests for Step 13.5 (Top Charts tab, instant Queued badges, Download Queue dialog)."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import threading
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
from anduinos_app_center.transactions import FlatpakTask, FlatpakTransactionQueue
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


def _make_app(app_id: str, name: str, cat: str = "Office", monthly: int = 50000) -> AppEntry:
    return AppEntry(
        app_id=app_id,
        name=name,
        summary=f"{name} productivity suite",
        description=f"{name} detailed description",
        developer=f"{name} Team",
        license="GPL-3.0",
        homepage="https://flathub.org",
        version="1.0.0",
        release_date="2026-12-01",
        verified=True,
        verified_by=f"{name.lower()}.org",
        categories=[cat],
        monthly_installs=monthly,
    )


class _StubChartsQueueEngine(StoreEngine):
    def __init__(self, cache_root: pathlib.Path, *, chart_ok: bool = True) -> None:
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
        self._chart_ok = chart_ok
        self.chart_requests: list[tuple[str, int]] = []
        apps = [
            _make_app("org.onlyoffice.desktopeditors", "ONLYOFFICE", "Office", 180000),
            _make_app("org.gnome.Evince", "Document Viewer", "Office", 120000),
            _make_app("com.github.johnfactotum.Foliate", "Foliate", "Office", 95000),
            _make_app("com.github.xournalpp.xournalpp", "Xournal++", "Office", 80000),
            _make_app("org.gnome.gitlab.somas.Apostrophe", "Apostrophe", "Office", 62000),
            _make_app("org.videolan.VLC", "VLC", "AudioVideo", 220000),
            _make_app("org.blender.Blender", "Blender", "Graphics", 150000),
        ]
        self.catalog.apps = {a.app_id: a for a in apps}
        self.feeds = LiveDiscoverFeeds(
            popular_ids=[a.app_id for a in apps],
            trending_ids=[a.app_id for a in apps[:4]],
            favorites_ids=[a.app_id for a in apps[2:]],
            recently_added_ids=[a.app_id for a in apps[:3]],
            recently_updated_ids=[a.app_id for a in apps[:3]],
            loaded_from_api=True,
        )

    def fetch_chart_page_async(self, chart_key: str, page: int, on_ready, *, per_page: int = 50) -> None:
        self.chart_requests.append((chart_key, page))
        if not self._chart_ok:
            on_ready(chart_key, page, False)
            return
        ids = list(self.apps.keys())
        if page == 1:
            batch = ids[:4]
        else:
            batch = ids[4:]
        existing = self.chart_ids.get(chart_key, []) if page > 1 else []
        merged = list(existing) + [aid for aid in batch if aid not in existing]
        self.chart_ids[chart_key] = merged
        self.chart_loaded_pages[chart_key] = page
        self.chart_total_pages[chart_key] = 2
        on_ready(chart_key, page, True)


class ChartsAndQueueGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        Adw.init()
        cls.app = Adw.Application(application_id="com.anduinos.AppCenter.ChartsQueueUiTest")
        cls.app.register(None)

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_top_charts_sidebar_tab_discover_link_and_pagination(self) -> None:
        engine = _StubChartsQueueEngine(self.tmp_path / "charts")
        win = StoreWindow(self.app, engine=engine, auto_load=False)
        try:
            _pump()
            # 1. Sidebar has dedicated Top Charts tab
            self.assertIn("charts", win._nav_rows)

            # 2. Discover Top 9 header link is now "Full Charts →" (never "All Work & Office →")
            buttons = [w for w in _walk(win.content_box) if isinstance(w, Gtk.Button)]
            labels = [b.get_label() for b in buttons if b.get_label()]
            self.assertNotIn("All Work & Office →", labels)
            full_btn = next((b for b in buttons if b.get_label() == "Full Charts →"), None)
            self.assertIsNotNone(full_btn)
            assert full_btn is not None

            # 3. Clicking "Full Charts →" switches to Top Charts tab and loads page 1
            full_btn.emit("clicked")
            _pump()
            self.assertEqual(win.current_nav, "charts")
            self.assertEqual(win.get_title(), "App Center")
            self.assertFalse(hasattr(win, "page_title_lbl"))
            self.assertIn(("popular", 1), engine.chart_requests)

            grid_labels = [w.get_text() for w in _walk(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertIn("#1", grid_labels)
            self.assertIn("ONLYOFFICE", grid_labels)
            self.assertIn("Showing #1–#4", grid_labels)

            # 4. Clicking Load More appends page 2 (#5..#7)
            load_more = next(
                (b for b in _walk(win.content_box) if isinstance(b, Gtk.Button) and b.get_label() == "Load More"),
                None,
            )
            self.assertIsNotNone(load_more)
            assert load_more is not None
            load_more.emit("clicked")
            _pump()
            self.assertIn(("popular", 2), engine.chart_requests)
            grid_labels = [w.get_text() for w in _walk(win.content_box) if isinstance(w, Gtk.Label)]
            self.assertIn("Showing #1–#7", grid_labels)
            self.assertIn("Blender", grid_labels)

            # 5. Switching chart pills triggers fetch for trending
            win.select_chart("trending")
            _pump()
            self.assertIn(("trending", 1), engine.chart_requests)

            # 6. Narrow-window layout budget (must stay <= 730px min width)
            min_w, _nat_w, _mb, _nb = win.content_box.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(min_w, 730, f"Top Charts content_box min width too wide: {min_w}px")
        finally:
            win.close()
            _pump()
            engine.close()

    def test_category_page_queued_cards_show_queued_immediately_and_queue_dialog_reorders(self) -> None:
        engine = _StubChartsQueueEngine(self.tmp_path / "queue")
        gate = threading.Event()

        def _holding_factory(cmd: list[str], env: dict[str, str], _slave: int | None) -> subprocess.Popen[bytes]:
            code = (
                "import sys, time\n"
                "print('Installing 1/2… ████ 42%  12.4 MB/s  00:18', flush=True)\n"
                "time.sleep(30)\n"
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

        q = FlatpakTransactionQueue(process_factory=_holding_factory, use_pty=False)
        win = StoreWindow(self.app, engine=engine, tx_queue=q, auto_load=False)
        try:
            _pump()
            win.select_nav("cat:work")
            _pump()

            a1 = engine.apps["org.onlyoffice.desktopeditors"]
            a2 = engine.apps["org.gnome.Evince"]
            a3 = engine.apps["com.github.johnfactotum.Foliate"]

            # 1. Start task #1 (ONLYOFFICE) and wait until it reports 42% + 12.4 MB/s
            win._enqueue_install_app(a1)
            for _ in range(120):
                _pump(2)
                if q.active_task is not None and q.active_task.progress >= 42:
                    break
                import time
                time.sleep(0.02)
            self.assertIsNotNone(q.active_task)
            assert q.active_task is not None
            self.assertEqual(q.active_task.speed_text, "12.4 MB/s")
            self.assertEqual(q.active_task.eta_seconds, 18)

            # 2. Click Get on task #2 and #3 while on cat:work (the exact bug scenario!)
            win._enqueue_install_app(a2)
            win._enqueue_install_app(a3)
            _pump(32)

            # Cards on cat:work MUST IMMEDIATELY show "Queued" pills (no longer frozen on "Get"!)
            pills_a2 = win._progress_pills.get(a2.app_id, [])
            pills_a3 = win._progress_pills.get(a3.app_id, [])
            self.assertTrue(pills_a2, "Queued card for Document Viewer did not render a Queued pill!")
            self.assertTrue(pills_a3, "Queued card for Foliate did not render a Queued pill!")
            self.assertEqual(pills_a2[0].get_text(), "Queued")
            self.assertEqual(pills_a3[0].get_text(), "Queued")

            # Bottom-left pill shows live speed + queued count
            self.assertIn("12.4 MB/s", win.task_sub_lbl.get_text())
            self.assertIn("2 queued", win.task_sub_lbl.get_text())

            # 3. Clicking bottom-left pill opens DownloadQueueDialog with speed, ETA, and reorder controls
            dlg = win.open_download_queue()
            _pump()
            dlg_labels = [w.get_text() for w in _walk(dlg) if isinstance(w, Gtk.Label)]
            self.assertTrue(any("12.4 MB/s" in t for t in dlg_labels), dlg_labels)
            self.assertTrue(any("18s left" in t for t in dlg_labels), dlg_labels)
            self.assertIn("Up Next (2)", dlg_labels)
            self.assertIn("Document Viewer", dlg_labels)
            self.assertIn("Foliate", dlg_labels)

            # 4. Prioritize Foliate (move to front ahead of Document Viewer)
            self.assertTrue(q.move_to_front(a3.app_id))
            _pump()
            _act, queued_after, _hist = q.snapshot()
            self.assertEqual([t.app_id for t in queued_after], [a3.app_id, a2.app_id])

            # 5. Remove Document Viewer from queue cleanly without interrupting ONLYOFFICE
            self.assertTrue(q.cancel(a2.app_id))
            _pump()
            _act2, queued_after2, hist_after2 = q.snapshot()
            self.assertEqual([t.app_id for t in queued_after2], [a3.app_id])
            self.assertEqual(hist_after2[0].app_id, a2.app_id)
            self.assertEqual(hist_after2[0].status, "cancelled")

            dlg.close()
            _pump()
        finally:
            gate.set()
            q.shutdown()
            win.close()
            _pump()
            engine.close()


if __name__ == "__main__":
    unittest.main()
