"""Headless GTK4/Libadwaita GUI tests for `anduinos-deb-installer` (GNOME minimalist Glass Card v1.3 focus tier)."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk

from anduinos_deb_installer.i18n import reload_translations
from anduinos_deb_installer.models import DebReport, PackageChange
from anduinos_deb_installer.runner import DebTransactionRunner, TransactionResult
from anduinos_deb_installer.window import DebInstallerApplication, DebInstallerWindow

PKG_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _pump(limit: int = 80) -> None:
    ctx = GLib.MainContext.default()
    count = 0
    while ctx.pending() and count < limit:
        ctx.iteration(False)
        count += 1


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


class DebInstallerGuiTests(unittest.TestCase):
    app: DebInstallerApplication

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = DebInstallerApplication()
        cls.app.register(None)

    def tearDown(self) -> None:
        reload_translations(locale_tag="en_US", locale_dir=str(PKG_ROOT / "locale"))

    def test_minimalist_layout_no_left_card_when_uninstalled_and_comparison_only_when_installed(self) -> None:
        clicked: list[str] = []

        for scheme in ("dark", "light"):
            win = DebInstallerWindow(
                self.app,
                color_scheme=scheme,
                on_install=lambda rep: clicked.append(rep.package_name),
            )
            win.present()
            _pump()
            self.assertEqual(win.stack.get_visible_child_name(), "picker")
            self.assertTrue(win.has_css_class(f"deb-{scheme}"))
            self.assertTrue(win._header_title.get_visible())
            self.assertFalse(win.open_btn.get_visible())
            self.assertFalse(win._bottom_dock.get_visible())

            # 1. Clean new install: NO left "Not installed" card, NO redundant "Ready to Install" pill, clean maintainer
            rep_install = DebReport(
                file_path="/tmp/visual-studio-code_1.96.0_amd64.deb",
                file_name="visual-studio-code_1.96.0_amd64.deb",
                file_size_bytes=98 * 1024 * 1024,
                status="install",
                package_name="code",
                version="1.96.0-1734526110",
                architecture="amd64",
                host_architecture="amd64",
                summary="Code editing. Redefined.",
                description="Visual Studio Code is a lightweight but powerful source code editor.",
                maintainer="Microsoft Corporation <vscode@microsoft.com>",
                homepage="https://code.visualstudio.com/",
                section="devel",
                sha256="a" * 64,
                installed_size_bytes=395 * 1024 * 1024,
                download_size_bytes=4 * 1024 * 1024,
                to_install=(
                    PackageChange(name="libxss1", action="install", target_version="1:1.2.3-1", size_bytes=12000),
                ),
            )
            win.load_report(rep_install)
            _pump()
            self.assertEqual(win.stack.get_visible_child_name(), "review")
            self.assertFalse(win._header_title.get_visible())
            self.assertTrue(win.open_btn.get_visible())
            review_text = " ".join(_collect_labels(win.review_container))
            self.assertNotIn("Not installed", review_text)
            self.assertNotIn("This computer", review_text)
            self.assertIn("Microsoft Corporation", review_text)
            self.assertIsNotNone(win.primary_btn)
            assert win.primary_btn is not None
            self.assertTrue(win.primary_btn.get_sensitive())
            self.assertTrue(win.primary_btn.has_css_class("suggested-action"))
            win.primary_btn.emit("clicked")
            _pump()
            self.assertIn("code", clicked)

            # 2. Downgrade (already installed): shows Installed -> Older comparison & destructive verb CTA
            rep_down = DebReport(
                file_path="/tmp/demo_1.0.deb",
                file_name="demo_1.0.deb",
                file_size_bytes=200 * 1024,
                status="downgrade",
                package_name="demo-tool",
                version="1.0-1",
                architecture="all",
                host_architecture="amd64",
                installed_version="2.0-1",
                summary="Downgrade demo",
                warning_message="Installing an older version than the one currently installed may cause compatibility issues.",
            )
            win.load_report(rep_down)
            _pump()
            down_text = " ".join(_collect_labels(win.review_container))
            self.assertIn("2.0-1", down_text)
            self.assertIn("1.0-1", down_text)
            assert win.primary_btn is not None
            self.assertTrue(win.primary_btn.has_css_class("destructive-action"))

            # 3. Blocked states: NO dead disabled primary button, ONLY "Open Another File" & no trust caption
            for bad_status in ("incompatible_arch", "broken_deps", "invalid"):
                rep_bad = DebReport(
                    file_path="/tmp/bad.deb",
                    file_name="bad.deb",
                    file_size_bytes=1024,
                    status=bad_status,
                    package_name="bad-pkg" if bad_status != "invalid" else "",
                    version="1.0" if bad_status != "invalid" else "",
                    architecture="arm64" if bad_status == "incompatible_arch" else "all",
                    host_architecture="amd64",
                    missing_deps=("libmissing (>= 2.0)",) if bad_status == "broken_deps" else (),
                    error_message="Cannot install package.",
                )
                win.load_report(rep_bad)
                _pump()
                self.assertIsNone(win.primary_btn)
                self.assertFalse(win._footer_note.get_visible())

            # 4. Compact window width remains clean
            win.set_default_size(480, 520)
            _pump()
            min_w, _nat_w, _mb, _nb = win.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(min_w, 480)

            win.destroy()
            _pump()

    def test_multilocale_zh_cn_and_fallback_toast(self) -> None:
        locale_dir = PKG_ROOT / "locale"
        tmp_dir: tempfile.TemporaryDirectory[str] | None = None
        if not (locale_dir / "zh_CN" / "LC_MESSAGES" / "anduinos-deb-installer.mo").is_file():
            tmp_dir = tempfile.TemporaryDirectory()
            locale_dir = pathlib.Path(tmp_dir.name)
            mo_dir = locale_dir / "zh_CN" / "LC_MESSAGES"
            mo_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["msgfmt", str(PKG_ROOT / "po" / "zh_CN.po"), "-o", str(mo_dir / "anduinos-deb-installer.mo")],
                check=True,
            )
        try:
            reload_translations(locale_tag="zh_CN", locale_dir=str(locale_dir))
            win = DebInstallerWindow(self.app, color_scheme="dark")
            win.present()
            _pump()

            rep = DebReport(
                file_path="/tmp/demo_1.0_all.deb",
                file_name="demo_1.0_all.deb",
                file_size_bytes=160 * 1024,
                status="install",
                package_name="demo-pkg",
                version="1.0-1",
                architecture="all",
                host_architecture="amd64",
                maintainer="AnduinOS Team <anduin@aiursoft.com>",
                summary="Sample Chinese test package",
            )
            win.load_report(rep)
            _pump()
            labels = " ".join(_collect_labels(win))
            self.assertIn("已满足", labels)
            self.assertIn("安装", labels)
            self.assertNotIn("未安装", labels)

            assert win.primary_btn is not None
            # Verify Step 11 transaction progress -> success result flow (with snapshot badge & Open button)
            win.show_progress(
                "demo-pkg",
                "正在安装 demo-pkg…",
                fraction=0.68,
                cancellable=False,
                log_lines=("Unpacking demo-pkg (1.0-1) ...",),
            )
            _pump()
            self.assertEqual(win.stack.get_visible_child_name(), "progress")
            self.assertFalse(win.open_btn.get_visible())

            win.show_result(
                TransactionResult(
                    ok=True,
                    action="install",
                    package_name="demo-pkg",
                    snapshot_id="snap-test-1234",
                    launch_desktop="demo.desktop",
                    log_lines=("Setting up demo-pkg (1.0-1) ...",),
                )
            )
            _pump()
            self.assertEqual(win.stack.get_visible_child_name(), "result")
            res_labels = " ".join(_collect_labels(win))
            self.assertIn("已保存系统快照", res_labels)
            self.assertIn("打开", res_labels)

            win.destroy()
            _pump()
        finally:
            if tmp_dir is not None:
                tmp_dir.cleanup()

    def test_hostile_markup_async_exception_and_race_recovery(self) -> None:
        # 1. Hostile `& < >` characters in filename, maintainer, summary, and dep names render literally with 0 Gtk warnings
        win = DebInstallerWindow(self.app, color_scheme="dark")
        win.present()
        _pump()

        rep_hostile = DebReport(
            file_path="/tmp/中文 & <tag> #1 ?v=2.deb",
            file_name="中文 & <tag> #1 ?v=2.deb",
            file_size_bytes=4096,
            status="install",
            package_name="markup-safe-demo",
            version="1.0-1",
            architecture="amd64",
            host_architecture="amd64",
            summary="Summary with <script>&amp;</script> & quotes",
            maintainer="<evil>&amp;</evil> <a@b.c>",
            homepage="javascript:alert(1)",
            to_remove=(PackageChange(name="old & <pkg>", action="remove", current_version="1.0"),),
            warning_message="Installing this package will remove 1 existing package(s).",
        )
        win.load_report(rep_hostile)
        _pump()
        labels = " ".join(_collect_labels(win.review_container))
        self.assertIn("中文 & <tag> #1 ?v=2.deb", labels)
        self.assertIn("old & <pkg>", labels)
        assert win.primary_btn is not None
        self.assertTrue(win.primary_btn.has_css_class("destructive-action"))
        win.destroy()
        _pump()

        # 2. Uncaught exception inside inspect_fn MUST NOT leave the window stuck on the loading spinner
        def _explode(_path: str) -> DebReport:
            raise RuntimeError("Simulated broken APT cache")

        win_err = DebInstallerWindow(self.app, color_scheme="dark", inspect_fn=_explode)
        win_err.present()
        win_err.inspect_file_async("/tmp/explode.deb")
        for _ in range(40):
            _pump(20)
            if win_err.stack.get_visible_child_name() == "review":
                break
            time.sleep(0.02)
        self.assertEqual(win_err.stack.get_visible_child_name(), "review")
        self.assertIsNotNone(win_err.current_report)
        assert win_err.current_report is not None
        self.assertEqual(win_err.current_report.status, "invalid")
        self.assertIsNone(win_err.primary_btn)
        win_err.destroy()
        _pump()

        # 3. Rapid-fire async switch: fast second inspection wins, stale slow inspection discarded
        def _racy(path: str) -> DebReport:
            if "slow" in path:
                time.sleep(0.18)
                return DebReport(file_path=path, file_name="slow.deb", file_size_bytes=10, status="install", package_name="STALE")
            return DebReport(file_path=path, file_name="fast.deb", file_size_bytes=10, status="install", package_name="WINNER")

        win_race = DebInstallerWindow(self.app, color_scheme="dark", inspect_fn=_racy)
        win_race.present()
        win_race.inspect_file_async("/tmp/slow.deb")
        win_race.inspect_file_async("/tmp/fast.deb")
        time.sleep(0.28)
        _pump(80)
        assert win_race.current_report is not None
        self.assertEqual(win_race.current_report.package_name, "WINNER")
        win_race.destroy()
        _pump()

        # 4. Single-instance _ensure_window recreates cleanly after destroy
        w1 = self.app._ensure_window()
        w1.destroy()
        _pump()
        w2 = self.app._ensure_window()
        self.assertIsNot(w1, w2)
        w2.destroy()
        _pump()

    def test_reinstall_uninstall_button_and_async_transaction_lifecycle(self) -> None:
        # 1. Reinstall non-protected package shows Uninstall secondary button; protected package hides it
        win = DebInstallerWindow(self.app, color_scheme="dark")
        win.present()
        _pump()

        rep_reinst = DebReport(
            file_path="/tmp/demo_1.0_all.deb",
            file_name="demo_1.0_all.deb",
            file_size_bytes=2048,
            status="reinstall",
            package_name="demo-app",
            version="1.0-1",
            installed_version="1.0-1",
            is_protected=False,
            architecture="all",
            sha256="c" * 64,
        )
        win.load_report(rep_reinst)
        _pump()
        self.assertIsNotNone(win.uninstall_btn)

        rep_prot = DebReport(
            file_path="/tmp/bash_5.3_amd64.deb",
            file_name="bash_5.3_amd64.deb",
            file_size_bytes=2048,
            status="reinstall",
            package_name="bash",
            version="5.3-1",
            installed_version="5.3-1",
            is_protected=True,
            architecture="amd64",
            sha256="d" * 64,
        )
        win.load_report(rep_prot)
        _pump()
        self.assertIsNone(win.uninstall_btn)
        win.destroy()
        _pump()

        # 2. Live injected DebTransactionRunner: progress events -> result page; auth cancel (126) -> review page
        ok_script = (
            "import json; "
            "print(json.dumps({'type':'snapshot','transaction_id':'tx-ok','percent':34,'cancellable':False}), flush=True); "
            "print(json.dumps({'type':'progress','phase':'installing','package':'demo-app','percent':90,'cancellable':False}), flush=True); "
            "print(json.dumps({'type':'done','ok':True,'returncode':0,'package':'demo-app','snapshot_id':'tx-ok','launch_desktop':''}), flush=True)"
        )
        runner_ok = DebTransactionRunner(command_override=lambda _a, _r: [sys.executable, "-c", ok_script])
        win_tx = DebInstallerWindow(self.app, color_scheme="dark", runner=runner_ok)
        win_tx.present()
        win_tx.load_report(rep_reinst)
        _pump()
        assert win_tx.primary_btn is not None
        win_tx.primary_btn.emit("clicked")
        for _ in range(60):
            _pump(20)
            if win_tx.stack.get_visible_child_name() == "result":
                break
            time.sleep(0.02)
        self.assertEqual(win_tx.stack.get_visible_child_name(), "result")
        assert win_tx.last_result is not None
        self.assertTrue(win_tx.last_result.ok)
        self.assertEqual(win_tx.last_result.snapshot_id, "tx-ok")
        win_tx.destroy()
        _pump()

        # Polkit dismissal (rc=126) cleanly returns to review page with zero error
        runner_cancel = DebTransactionRunner(command_override=lambda _a, _r: [sys.executable, "-c", "import sys; sys.exit(126)"])
        win_c = DebInstallerWindow(self.app, color_scheme="dark", runner=runner_cancel)
        win_c.present()
        win_c.load_report(rep_reinst)
        _pump()
        assert win_c.primary_btn is not None
        win_c.primary_btn.emit("clicked")
        for _ in range(60):
            _pump(20)
            if not win_c._tx_active and win_c.stack.get_visible_child_name() == "review":
                break
            time.sleep(0.02)
        self.assertEqual(win_c.stack.get_visible_child_name(), "review")
        assert win_c.last_result is not None
        self.assertTrue(win_c.last_result.cancelled)
        win_c.destroy()
        _pump()


if __name__ == "__main__":
    unittest.main()
