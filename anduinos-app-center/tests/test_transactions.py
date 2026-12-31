"""Pure-Python unit tests for FlatpakTransactionQueue, progress math, and target parsing (Step 07)."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from anduinos_app_center.models import AppEntry
from anduinos_app_center.transactions import (
    FlatpakTask,
    FlatpakTransactionQueue,
    extract_flatpak_error,
    parse_flatpak_progress,
    parse_incoming_target,
    strip_ansi,
)


def _make_app(
    app_id: str,
    name: str,
    *,
    remote: str = "flathub",
    installed: bool = False,
    scope: str = "system",
) -> AppEntry:
    return AppEntry(
        app_id=app_id,
        name=name,
        summary=f"{name} summary",
        description="",
        developer="Dev",
        license="GPL-3.0",
        homepage="",
        version="1.0",
        release_date="2026-12-01",
        verified=True,
        verified_by="dev.org",
        remote_name=remote,
        installed=installed,
        install_scope=scope if installed else "",
    )


def _python_script_factory(script_for_cmd):
    """Return a ProcessFactory spawning real `python3 -c` subprocesses with PIPE output."""
    recorded: list[list[str]] = []
    procs: list[subprocess.Popen[bytes]] = []

    def _factory(cmd: list[str], env: dict[str, str], _slave_fd: int | None) -> subprocess.Popen[bytes]:
        recorded.append(list(cmd))
        code = script_for_cmd(cmd)
        proc = subprocess.Popen(
            [sys.executable, "-u", "-c", code],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        procs.append(proc)
        return proc

    return _factory, recorded, procs


class TargetParserTests(unittest.TestCase):
    def test_appstream_uri_variants(self) -> None:
        t1 = parse_incoming_target("appstream://org.kde.krita")
        self.assertIsNotNone(t1)
        assert t1 is not None
        self.assertEqual(t1.kind, "app_id")
        self.assertEqual(t1.app_id, "org.kde.krita")

        t2 = parse_incoming_target("appstream:org.kde.krita.desktop?source=shell#top")
        self.assertIsNotNone(t2)
        assert t2 is not None
        self.assertEqual(t2.kind, "app_id")
        self.assertEqual(t2.app_id, "org.kde.krita")

    def test_flatpak_https_uri(self) -> None:
        raw = "flatpak+https://dl.flathub.org/repo/appstream/org.videolan.VLC.flatpakref"
        t = parse_incoming_target(raw)
        self.assertIsNotNone(t)
        assert t is not None
        self.assertEqual(t.kind, "flatpakref_url")
        self.assertEqual(t.app_id, "org.videolan.VLC")
        self.assertEqual(t.uri, "https://dl.flathub.org/repo/appstream/org.videolan.VLC.flatpakref")

    def test_local_flatpakref_and_file_uri(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "my app.flatpakref"
            p.write_text(
                "[Flatpak Ref]\nName=com.github.tchx84.Flatseal\nTitle=Flatseal\nUrl=https://dl.flathub.org/repo/\n",
                encoding="utf-8",
            )
            t1 = parse_incoming_target(str(p))
            self.assertIsNotNone(t1)
            assert t1 is not None
            self.assertEqual(t1.kind, "flatpakref")
            self.assertEqual(t1.app_id, "com.github.tchx84.Flatseal")
            self.assertEqual(t1.title, "Flatseal")
            self.assertEqual(t1.file_path, str(p))

            t2 = parse_incoming_target(p.as_uri())
            self.assertIsNotNone(t2)
            assert t2 is not None
            self.assertEqual(t2.kind, "flatpakref")
            self.assertEqual(t2.app_id, "com.github.tchx84.Flatseal")
            self.assertEqual(t2.file_path, str(p))

    def test_local_flatpak_bundle_and_plain_id_and_invalid(self) -> None:
        tb = parse_incoming_target("/tmp/CustomTool.flatpak")
        self.assertIsNotNone(tb)
        assert tb is not None
        self.assertEqual(tb.kind, "flatpak_bundle")
        self.assertEqual(tb.title, "CustomTool")
        self.assertEqual(tb.file_path, "/tmp/CustomTool.flatpak")

        tp = parse_incoming_target("org.gimp.GIMP.desktop")
        self.assertIsNotNone(tp)
        assert tp is not None
        self.assertEqual(tp.kind, "app_id")
        self.assertEqual(tp.app_id, "org.gimp.GIMP")

        self.assertIsNone(parse_incoming_target(""))
        self.assertIsNone(parse_incoming_target("   "))
        self.assertIsNone(parse_incoming_target("--unknown-flag"))


class ProgressParserTests(unittest.TestCase):
    def test_ansi_strip_and_single_step_progress(self) -> None:
        raw = "\x1b[1G\x1b[2KDownloading [=====>     ] 42%"
        self.assertEqual(strip_ansi(raw), "Downloading [=====>     ] 42%")
        pct, step = parse_flatpak_progress(raw)
        self.assertEqual(pct, 42)
        self.assertIsNone(step)

    def test_multi_step_smooth_overall_math(self) -> None:
        step = None
        samples = [
            ("Installing 1/3 org.gnome.Platform", None, (1, 3)),
            ("Installing 1/3… ████████          60%", 20, (1, 3)),
            ("Installing 2/3… ████████████      50%", 50, (2, 3)),
            (" 3/3 [===========>] 90%", 96, (3, 3)),
            ("No percent info here", None, (3, 3)),
        ]
        for line, expected_pct, expected_step in samples:
            pct, step = parse_flatpak_progress(line, step)
            self.assertEqual(pct, expected_pct, f"Mismatch on line: {line!r}")
            self.assertEqual(step, expected_step)

    def test_extract_flatpak_error_strips_trailing_progress_prefix_and_humanizes(self) -> None:
        raw_polkit = [
            "Installing 2/2… ████████████████████ 100%error: Failed to install com.github.tchx84.Flatseal: "
            "Flatpak system operation Deploy not allowed for user",
        ]
        self.assertEqual(extract_flatpak_error(raw_polkit), "Administrator permission is required")

        raw_net = [
            "error: Unable to load summary from remote flathub: Could not resolve hostname",
        ]
        self.assertEqual(extract_flatpak_error(raw_net), "Could not reach Flathub — check your network")

        raw_other = [
            "error: Failed to install org.fake.App: Ref org.fake.App not found in remote flathub",
        ]
        self.assertEqual(extract_flatpak_error(raw_other), "Ref org.fake.App not found in remote flathub")


class CommandBuildTests(unittest.TestCase):
    def test_commands_never_use_noninteractive_and_respect_scope(self) -> None:
        t_inst = FlatpakTask(1, "install", "org.gimp.GIMP", "GIMP", remote_name="flathub")
        cmds = t_inst.build_commands()
        self.assertEqual(cmds, [["flatpak", "install", "--system", "-y", "--or-update", "flathub", "org.gimp.GIMP"]])
        self.assertNotIn("--noninteractive", cmds[0])

        t_un_sys = FlatpakTask(2, "uninstall", "org.gimp.GIMP", "GIMP", scope="system")
        self.assertEqual(t_un_sys.build_commands(), [["flatpak", "uninstall", "--system", "-y", "org.gimp.GIMP"]])

        t_un_usr = FlatpakTask(3, "uninstall", "org.gimp.GIMP", "GIMP", scope="user")
        self.assertEqual(t_un_usr.build_commands(), [["flatpak", "uninstall", "--user", "-y", "org.gimp.GIMP"]])

        t_upd_usr = FlatpakTask(4, "update", "org.gimp.GIMP", "GIMP", scope="user")
        self.assertEqual(t_upd_usr.build_commands(), [["flatpak", "update", "--user", "-y", "org.gimp.GIMP"]])

        t_all_sys = FlatpakTask(5, "update_all", "", "All", include_user=False)
        self.assertEqual(t_all_sys.build_commands(), [["flatpak", "update", "--system", "-y"]])

        t_all_both = FlatpakTask(6, "update_all", "", "All", include_user=True)
        self.assertEqual(
            t_all_both.build_commands(),
            [
                ["flatpak", "update", "--system", "-y"],
                ["flatpak", "update", "--user", "-y"],
            ],
        )

        t_file = FlatpakTask(7, "install_file", "", "Local", file_path="/tmp/foo.flatpakref")
        self.assertEqual(t_file.build_commands(), [["flatpak", "install", "--system", "-y", "--or-update", "/tmp/foo.flatpakref"]])

        t_url = FlatpakTask(8, "install_file", "", "Remote", file_path="https://example.org/app/install")
        self.assertEqual(
            t_url.build_commands(),
            [["flatpak", "install", "--system", "-y", "--or-update", "--from", "https://example.org/app/install"]],
        )


class TransactionQueueTests(unittest.TestCase):
    def test_serial_execution_progress_and_deduplication(self) -> None:
        events: list[tuple[str, str]] = []
        progress_seen: dict[str, list[int]] = {}
        lock = threading.Lock()

        def _script(cmd: list[str]) -> str:
            return (
                "import sys, time\n"
                "for line in ['1/2 20%', '1/2 80%', '2/2 50%', '2/2 100%']:\n"
                "    sys.stdout.write(line + '\\r')\n"
                "    sys.stdout.flush()\n"
                "    time.sleep(0.02)\n"
            )

        factory, recorded, _procs = _python_script_factory(_script)

        def _on_prog(t: FlatpakTask) -> None:
            with lock:
                progress_seen.setdefault(t.app_id, []).append(t.progress)

        def _on_state(t: FlatpakTask) -> None:
            with lock:
                events.append((t.app_id, t.status))

        q = FlatpakTransactionQueue(
            on_progress=_on_prog,
            on_state_change=_on_state,
            process_factory=factory,
            use_pty=False,
        )
        try:
            a1 = _make_app("org.gimp.GIMP", "GIMP")
            a2 = _make_app("org.kde.krita", "Krita")

            t1, added1 = q.enqueue_install(a1)
            t1_dup, added_dup = q.enqueue_install(a1)
            t2, added2 = q.enqueue_install(a2)

            self.assertTrue(added1)
            self.assertFalse(added_dup)
            self.assertIs(t1, t1_dup)
            self.assertTrue(added2)

            self.assertTrue(q.wait_idle(timeout=5.0))
            self.assertEqual(len(recorded), 2)
            self.assertEqual(t1.status, "succeeded")
            self.assertEqual(t2.status, "succeeded")
            self.assertEqual(t1.progress, 100)
            self.assertEqual(t2.progress, 100)

            # Verify strictly monotonic progress and strict serial completion (a1 succeeded before a2 running)
            self.assertEqual(progress_seen["org.gimp.GIMP"], sorted(progress_seen["org.gimp.GIMP"]))
            self.assertIn(100, progress_seen["org.gimp.GIMP"])
            idx_a1_done = events.index(("org.gimp.GIMP", "succeeded"))
            idx_a2_run = events.index(("org.kde.krita", "running"))
            self.assertLess(idx_a1_done, idx_a2_run)
        finally:
            q.shutdown()

    def test_cancel_queued_and_cancel_running_subprocess(self) -> None:
        started_event = threading.Event()
        states: list[tuple[str, str]] = []

        def _script(cmd: list[str]) -> str:
            return (
                "import sys, time\n"
                "print('1/1 10%', flush=True)\n"
                "time.sleep(30)\n"
            )

        factory, recorded, procs = _python_script_factory(_script)

        def _on_prog(t: FlatpakTask) -> None:
            if t.progress >= 10:
                started_event.set()

        q = FlatpakTransactionQueue(
            on_progress=_on_prog,
            on_state_change=lambda t: states.append((t.app_id, t.status)),
            process_factory=factory,
            use_pty=False,
        )
        try:
            a1 = _make_app("org.blender.Blender", "Blender")
            a2 = _make_app("org.inkscape.Inkscape", "Inkscape")

            t1, _ = q.enqueue_install(a1)
            t2, _ = q.enqueue_install(a2)

            # Wait until t1 is actively streaming inside subprocess
            self.assertTrue(started_event.wait(timeout=4.0))

            # Cancel queued t2 first: must never spawn a subprocess for Inkscape
            self.assertTrue(q.cancel("org.inkscape.Inkscape"))
            self.assertEqual(t2.status, "cancelled")

            # Now cancel running t1: must terminate subprocess cleanly without hanging
            t0 = time.monotonic()
            self.assertTrue(q.cancel_active())
            self.assertTrue(q.wait_idle(timeout=4.0))
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 3.0)
            self.assertEqual(t1.status, "cancelled")
            self.assertEqual(len(recorded), 1)
            self.assertIsNotNone(procs[0].poll(), "Cancelled subprocess must be reaped (zero zombie)")
        finally:
            q.shutdown()

    def test_nonzero_exit_reports_clean_error_message(self) -> None:
        def _script(_cmd: list[str]) -> str:
            return (
                "import sys\n"
                "print('Looking for matches...', flush=True)\n"
                "print('error: Nothing matches org.fake.Missing in remote flathub', flush=True)\n"
                "sys.exit(1)\n"
            )

        factory, _recorded, _procs = _python_script_factory(_script)
        q = FlatpakTransactionQueue(process_factory=factory, use_pty=False)
        try:
            t, _ = q.enqueue_install(_make_app("org.fake.Missing", "Missing"))
            self.assertTrue(q.wait_idle(timeout=5.0))
            self.assertEqual(t.status, "failed")
            self.assertIn("Nothing matches org.fake.Missing", t.error)
        finally:
            q.shutdown()

    def test_update_all_two_scopes_scales_smoothly(self) -> None:
        prog_ticks: list[int] = []

        def _script(_cmd: list[str]) -> str:
            return "print('50%', flush=True)\nprint('100%', flush=True)\n"

        factory, recorded, _procs = _python_script_factory(_script)
        q = FlatpakTransactionQueue(
            on_progress=lambda t: prog_ticks.append(t.progress),
            process_factory=factory,
            use_pty=False,
        )
        try:
            t, added = q.enqueue_update_all(include_user=True)
            self.assertTrue(added)
            self.assertTrue(q.wait_idle(timeout=5.0))
            self.assertEqual(t.status, "succeeded")
            self.assertEqual(len(recorded), 2)
            self.assertEqual(prog_ticks, sorted(prog_ticks))
            self.assertIn(25, prog_ticks)
            self.assertIn(75, prog_ticks)
            self.assertEqual(prog_ticks[-1], 100)
        finally:
            q.shutdown()

    def test_launch_app_builds_expected_command(self) -> None:
        launched: list[list[str]] = []
        q = FlatpakTransactionQueue(launch_runner=lambda cmd: launched.append(cmd))
        try:
            ok1, err1 = q.launch_app("org.kde.krita", "system")
            self.assertTrue(ok1)
            self.assertEqual(err1, "")
            self.assertEqual(launched[-1], ["flatpak", "run", "--system", "org.kde.krita"])

            ok2, _ = q.launch_app("org.kde.krita", "user")
            self.assertTrue(ok2)
            self.assertEqual(launched[-1], ["flatpak", "run", "--user", "org.kde.krita"])

            ok3, err3 = q.launch_app("")
            self.assertFalse(ok3)
            self.assertTrue(bool(err3))
        finally:
            q.shutdown()

    def test_parse_flatpak_metrics_and_eta_formatting(self) -> None:
        from anduinos_app_center.transactions import format_eta, parse_flatpak_metrics

        pct, step, speed, eta, xfer = parse_flatpak_metrics(
            "Installing 1/2… ████████████░░░░ 50%  12.4\u00a0MB/s  00:18  14.2 MB / 48.0 MB"
        )
        self.assertEqual(pct, 25)
        self.assertEqual(step, (1, 2))
        self.assertEqual(speed, "12.4 MB/s")
        self.assertEqual(eta, 18)
        self.assertEqual(xfer, "14.2 MB / 48.0 MB")

        pct2, step2, speed2, eta2, _xfer2 = parse_flatpak_metrics(
            "Downloading… 80% 850.2 kB/s 1:02:15", (2, 2)
        )
        self.assertEqual(pct2, 90)
        self.assertEqual(step2, (2, 2))
        self.assertEqual(speed2, "850.2 kB/s")
        self.assertEqual(eta2, 3735)

        self.assertEqual(format_eta(None), "")
        self.assertEqual(format_eta(0), "")
        self.assertEqual(format_eta(12), "12s left")
        self.assertEqual(format_eta(125), "2m 5s left")
        self.assertEqual(format_eta(900), "15m left")
        self.assertEqual(format_eta(3720), "1h 2m left")

    def test_queue_reordering_prioritize_move_and_clear_queued(self) -> None:
        started_a = threading.Event()
        release_a = threading.Event()
        run_order: list[str] = []

        def _script(cmd: list[str]) -> str:
            aid = cmd[-1]
            if aid == "org.app.A":
                return "import sys, time\nprint('1/1 20% 5.0 MB/s 00:05', flush=True)\ntime.sleep(0.5)\n"
            return "print('1/1 100%', flush=True)\n"

        factory, recorded, _procs = _python_script_factory(_script)

        def _on_prog(t: FlatpakTask) -> None:
            if t.app_id == "org.app.A" and t.progress >= 20:
                started_a.set()

        def _on_state(t: FlatpakTask) -> None:
            if t.status == "running":
                run_order.append(t.app_id)

        q = FlatpakTransactionQueue(
            on_progress=_on_prog,
            on_state_change=_on_state,
            process_factory=factory,
            use_pty=False,
        )
        try:
            a = _make_app("org.app.A", "App A")
            b = _make_app("org.app.B", "App B")
            c = _make_app("org.app.C", "App C")
            d = _make_app("org.app.D", "App D")

            q.enqueue_install(a)
            self.assertTrue(started_a.wait(timeout=4.0))
            q.enqueue_install(b)
            q.enqueue_install(c)
            q.enqueue_install(d)

            # Move D to front -> queue order becomes [D, B, C]
            self.assertTrue(q.move_to_front("org.app.D"))
            self.assertFalse(q.move_to_front("org.app.D"))  # already at front
            # Move C up 1 -> queue order becomes [D, C, B]
            self.assertTrue(q.move_task("org.app.C", -1))
            _act, queued, _hist = q.snapshot()
            self.assertEqual([t.app_id for t in queued], ["org.app.D", "org.app.C", "org.app.B"])

            # Wait for all 4 to finish in the exact reordered sequence!
            self.assertTrue(q.wait_idle(timeout=8.0))
            self.assertEqual(run_order, ["org.app.A", "org.app.D", "org.app.C", "org.app.B"])
            _act2, queued2, hist2 = q.snapshot()
            self.assertIsNone(_act2)
            self.assertEqual(queued2, [])
            self.assertEqual(len(hist2), 4)
            q.clear_history()
            self.assertEqual(q.snapshot()[2], [])
        finally:
            release_a.set()
            q.shutdown()


if __name__ == "__main__":
    unittest.main()
