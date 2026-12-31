"""Unit & live session D-Bus tests for Step 09 (`org.gnome.Software` bridge & 5ms preflight router)."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

from anduinos_app_center.dbus_bridge import (
    OrgGnomeSoftwareBridge,
    classify_desktop_target,
    dispatch_details_target,
    extract_action_string,
)


def _write_desktop(directory: pathlib.Path, filename: str, body: str) -> pathlib.Path:
    directory.mkdir(parents=True, exist_ok=True)
    p = directory / filename
    p.write_text(body, encoding="utf-8")
    return p


class DesktopPreflightClassifierTests(unittest.TestCase):
    def test_classifies_flatpak_apt_subdesktop_uninstalled_and_uri(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fp_dir = root / "var/lib/flatpak/exports/share/applications"
            sys_dir = root / "usr/share/applications"

            _write_desktop(
                fp_dir,
                "org.videolan.VLC.desktop",
                "[Desktop Entry]\nName=VLC\nExec=/usr/bin/flatpak run org.videolan.VLC\nX-Flatpak=org.videolan.VLC\n",
            )
            _write_desktop(
                fp_dir,
                "org.videolan.VLC-openbd.desktop",
                "[Desktop Entry]\nName=VLC Blu-ray\nX-Flatpak=org.videolan.VLC\n",
            )
            _write_desktop(
                sys_dir,
                "firefox.desktop",
                "[Desktop Entry]\nName=Firefox\nName[zh_CN]=火狐浏览器\nExec=firefox %u\n",
            )
            _write_desktop(
                sys_dir,
                "com.anduinos.ControlPanel.desktop",
                "[Desktop Entry]\nName=Control Panel\nExec=/usr/bin/anduinos-control-panel\n",
            )

            dirs = [fp_dir, sys_dir]

            # 1. Flatpak app & sub-desktop alias resolve to parent Flatpak app_id
            t_vlc = classify_desktop_target("org.videolan.VLC.desktop", app_dirs=dirs)
            self.assertEqual(t_vlc.kind, "flatpak")
            self.assertEqual(t_vlc.app_id, "org.videolan.VLC")

            t_vlc_sub = classify_desktop_target("org.videolan.VLC-openbd.desktop", app_dirs=dirs)
            self.assertEqual(t_vlc_sub.kind, "flatpak")
            self.assertEqual(t_vlc_sub.app_id, "org.videolan.VLC")

            # 2. System APT apps (including reverse-DNS AnduinOS apps!) classify as APT
            t_ff = classify_desktop_target("firefox.desktop", app_dirs=dirs, locale_tag="zh_CN")
            self.assertEqual(t_ff.kind, "apt")
            self.assertEqual(t_ff.desktop_id, "firefox.desktop")
            self.assertEqual(t_ff.display_name, "火狐浏览器")

            t_cp = classify_desktop_target("com.anduinos.ControlPanel.desktop", app_dirs=dirs)
            self.assertEqual(t_cp.kind, "apt")
            self.assertEqual(t_cp.desktop_id, "com.anduinos.ControlPanel.desktop")
            self.assertEqual(t_cp.display_name, "Control Panel")

            # 3. Uninstalled reverse-DNS ID (e.g. from Control Panel) routes to Flatpak catalog lookup
            t_krita = classify_desktop_target("org.kde.krita.desktop", app_dirs=dirs)
            self.assertEqual(t_krita.kind, "flatpak")
            self.assertEqual(t_krita.app_id, "org.kde.krita")

            # 4. URIs & .flatpakref files classify as file_or_uri
            t_uri = classify_desktop_target("appstream://org.gimp.GIMP", app_dirs=dirs)
            self.assertEqual(t_uri.kind, "file_or_uri")

    def test_dispatch_5ms_handoff_to_apt_manager_and_fallback_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fp_dir = root / "var/lib/flatpak/exports/share/applications"
            sys_dir = root / "usr/share/applications"
            _write_desktop(fp_dir, "org.videolan.VLC.desktop", "[Desktop Entry]\nName=VLC\nX-Flatpak=org.videolan.VLC\n")
            _write_desktop(sys_dir, "firefox.desktop", "[Desktop Entry]\nName=Firefox\nExec=firefox %u\n")
            dirs = [fp_dir, sys_dir]

            spawned: list[list[str]] = []

            # A. APT app with anduinos-apt-apps-manager installed -> invisible 5ms direct handoff
            r1 = dispatch_details_target(
                "firefox.desktop",
                app_dirs=dirs,
                which_fn=lambda cmd: "/usr/bin/anduinos-apt-apps-manager" if cmd == "anduinos-apt-apps-manager" else None,
                spawn_fn=lambda cmd: spawned.append(cmd),
                store_exe="/usr/bin/anduinos-app-center",
            )
            self.assertEqual(r1.route, "apt_apps_manager")
            self.assertEqual(spawned[-1], ["/usr/bin/anduinos-apt-apps-manager", "--desktop-id", "firefox.desktop"])

            # B. APT app without companion manager -> crisp system-app notice in App Center
            r2 = dispatch_details_target(
                "firefox.desktop",
                app_dirs=dirs,
                which_fn=lambda _cmd: None,
                spawn_fn=lambda cmd: spawned.append(cmd),
                store_exe="/usr/bin/anduinos-app-center",
            )
            self.assertEqual(r2.route, "store_system_notice")
            self.assertEqual(spawned[-1], ["/usr/bin/anduinos-app-center", "--system-app-notice", "Firefox"])

            # C. Flatpak app -> App Center Detail Drawer
            r3 = dispatch_details_target(
                "org.videolan.VLC.desktop",
                app_dirs=dirs,
                which_fn=lambda cmd: "/usr/bin/anduinos-apt-apps-manager" if cmd == "anduinos-apt-apps-manager" else None,
                spawn_fn=lambda cmd: spawned.append(cmd),
                store_exe="/usr/bin/anduinos-app-center",
            )
            self.assertEqual(r3.route, "store_flatpak")
            self.assertEqual(spawned[-1], ["/usr/bin/anduinos-app-center", "--details-flatpak", "org.videolan.VLC"])

            # D. CLI preflight (`spawn_store_fallback=False`) MUST NOT double-spawn App Center when companion is absent
            before_count = len(spawned)
            r4 = dispatch_details_target(
                "firefox.desktop",
                app_dirs=dirs,
                which_fn=lambda _cmd: None,
                spawn_fn=lambda cmd: spawned.append(cmd),
                store_exe="/usr/bin/anduinos-app-center",
                spawn_store_fallback=False,
            )
            self.assertEqual(r4.route, "store_system_notice")
            self.assertEqual(len(spawned), before_count)

            # E. Local `.deb` package routes to `anduinos-deb-installer` with `--` separator (leading-dash safe!)
            r5 = dispatch_details_target(
                "file:///tmp/demo.deb",
                app_dirs=dirs,
                which_fn=lambda cmd: "/usr/bin/anduinos-deb-installer" if cmd == "anduinos-deb-installer" else None,
                spawn_fn=lambda cmd: spawned.append(cmd),
                store_exe="/usr/bin/anduinos-app-center",
            )
            self.assertEqual(r5.route, "deb_installer")
            self.assertEqual(spawned[-1], ["/usr/bin/anduinos-deb-installer", "--", "file:///tmp/demo.deb"])

            r6 = dispatch_details_target(
                "-evil.deb",
                app_dirs=dirs,
                which_fn=lambda cmd: "/usr/bin/anduinos-deb-installer" if cmd == "anduinos-deb-installer" else None,
                spawn_fn=lambda cmd: spawned.append(cmd),
                store_exe="/usr/bin/anduinos-app-center",
            )
            self.assertEqual(r6.route, "deb_installer")
            self.assertEqual(spawned[-1], ["/usr/bin/anduinos-deb-installer", "--", "-evil.deb"])

    def test_cli_details_preflight_handoff_is_zero_gtk_and_fast(self) -> None:
        """Invoking `anduinos-app-center --details firefox.desktop` hands off without importing GTK4."""
        import json
        import os

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            xdg_home = root / "xdg_data"
            apps_dir = xdg_home / "applications"
            bin_dir = root / "bin"
            bin_dir.mkdir(parents=True)
            log_file = root / "apt_mgr_args.json"
            _write_desktop(
                apps_dir,
                "demo-apt-browser.desktop",
                "[Desktop Entry]\nName=Demo Browser\nExec=demo-browser %u\n",
            )
            mock_mgr = bin_dir / "anduinos-apt-apps-manager"
            mock_mgr.write_text(
                f"#!/usr/bin/env python3\nimport json, sys\nopen({str(log_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n",
                encoding="utf-8",
            )
            mock_mgr.chmod(0o755)

            pkg_src = pathlib.Path(__file__).resolve().parents[1] / "src"
            cli = pkg_src / "anduinos-app-center"
            env = dict(os.environ)
            env["PYTHONPATH"] = str(pkg_src)
            env["XDG_DATA_HOME"] = str(xdg_home)
            env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
            # Strip DISPLAY/WAYLAND_DISPLAY so any accidental GTK4 init would immediately fail
            env.pop("DISPLAY", None)
            env.pop("WAYLAND_DISPLAY", None)

            t0 = time.monotonic()
            proc = subprocess.run(
                [sys.executable, str(cli), "--details", "demo-apt-browser.desktop"],
                env=env,
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(proc.returncode, 0, f"STDERR:\n{proc.stderr}")
            self.assertLess(elapsed, 1.5, f"Preflight took too long: {elapsed:.3f}s")

            # Wait briefly for detached mock process to flush its JSON file
            for _ in range(40):
                if log_file.is_file() and log_file.read_text(encoding="utf-8").strip():
                    break
                time.sleep(0.02)
            self.assertTrue(log_file.is_file(), "Mock anduinos-apt-apps-manager was not invoked")
            self.assertEqual(json.loads(log_file.read_text(encoding="utf-8")), ["--desktop-id", "demo-apt-browser.desktop"])

            # Invoking graphical Store without DISPLAY/WAYLAND_DISPLAY MUST fail fast cleanly (exit 1, zero Gtk-CRITICAL)
            t1 = time.monotonic()
            no_disp = subprocess.run(
                [sys.executable, str(cli)],
                env=env,
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            self.assertEqual(no_disp.returncode, 1)
            self.assertLess(time.monotonic() - t1, 2.0)
            self.assertIn("--diagnostics", no_disp.stderr)
            self.assertNotIn("Gtk-CRITICAL", no_disp.stderr)
            self.assertNotIn("Traceback", no_disp.stderr)

    def test_extract_action_string_handles_gnome_shell_tuple_and_bare_string(self) -> None:
        self.assertEqual(extract_action_string([("org.videolan.VLC.desktop", "")]), "org.videolan.VLC.desktop")
        self.assertEqual(extract_action_string(["firefox.desktop"]), "firefox.desktop")
        self.assertEqual(extract_action_string([]), "")

    def test_bridge_action_routing_modes_and_search(self) -> None:
        spawned: list[list[str]] = []
        bridge = OrgGnomeSoftwareBridge(
            which_fn=lambda _c: None,
            spawn_fn=lambda cmd: spawned.append(cmd),
            store_exe="/usr/bin/anduinos-app-center",
        )
        bridge.handle_action("set-mode", ["installed"])
        self.assertEqual(spawned[-1], ["/usr/bin/anduinos-app-center", "--page", "installed"])

        # updates falls back to installed when system-updater is absent
        bridge.handle_action("set-mode", ["updates"])
        self.assertEqual(spawned[-1], ["/usr/bin/anduinos-app-center", "--page", "installed"])

        # system-apps falls back to discover when apt-apps-manager is absent
        bridge.handle_action("set-mode", ["system-apps"])
        self.assertEqual(spawned[-1], ["/usr/bin/anduinos-app-center", "--page", "discover"])

        bridge_with_apt = OrgGnomeSoftwareBridge(
            which_fn=lambda c: "/usr/bin/anduinos-apt-apps-manager" if c == "anduinos-apt-apps-manager" else None,
            spawn_fn=lambda cmd: spawned.append(cmd),
            store_exe="/usr/bin/anduinos-app-center",
        )
        bridge_with_apt.handle_action("set-mode", ["system-apps"])
        self.assertEqual(spawned[-1], ["/usr/bin/anduinos-app-center", "--page", "system_apps"])

        bridge.handle_action("search", ["photoshop"])
        self.assertEqual(spawned[-1], ["/usr/bin/anduinos-app-center", "--search-gui", "photoshop"])

        bridge.handle_open(["appstream://org.kde.krita"])
        self.assertEqual(spawned[-1], ["/usr/bin/anduinos-app-center", "appstream://org.kde.krita"])

        # Wayland activation-token & desktop-startup-id propagation
        from anduinos_app_center.dbus_bridge import _build_child_env

        env = _build_child_env({"activation-token": "tok-123", "desktop-startup-id": "start-456"})
        self.assertIsNotNone(env)
        assert env is not None
        self.assertEqual(env["XDG_ACTIVATION_TOKEN"], "tok-123")
        self.assertEqual(env["DESKTOP_STARTUP_ID"], "start-456")
        self.assertIsNone(_build_child_env({}))


class LiveSessionDbusBridgeTests(unittest.TestCase):
    def test_real_dbus_session_activate_details_and_zero_daemon_auto_exit(self) -> None:
        """Spawn real OrgGnomeSoftwareBridge on an isolated dbus-run-session, invoke via gdbus, verify 0-daemon exit."""
        import shutil

        if not shutil.which("dbus-run-session") or not shutil.which("gdbus"):
            self.skipTest("dbus-run-session or gdbus not installed")

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fp_dir = root / "var/lib/flatpak/exports/share/applications"
            sys_dir = root / "usr/share/applications"
            _write_desktop(fp_dir, "org.videolan.VLC.desktop", "[Desktop Entry]\nName=VLC\nX-Flatpak=org.videolan.VLC\n")
            _write_desktop(sys_dir, "firefox.desktop", "[Desktop Entry]\nName=Firefox\nExec=firefox %u\n")
            log_file = root / "dispatched.log"
            pkg_src = str(pathlib.Path(__file__).resolve().parents[1] / "src")

            driver = root / "run_dbus_check.sh"
            driver.write_text(
                f"""#!/usr/bin/env bash
set -euo pipefail
PYTHONPATH={pkg_src!r} python3 - << 'EOFPY' &
import json, pathlib
from anduinos_app_center.dbus_bridge import OrgGnomeSoftwareBridge

log = pathlib.Path({str(log_file)!r})
def record(cmd):
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(cmd) + "\\n")

bridge = OrgGnomeSoftwareBridge(
    idle_exit_ms=500,
    app_dirs=[pathlib.Path({str(fp_dir)!r}), pathlib.Path({str(sys_dir)!r})],
    which_fn=lambda c: "/usr/bin/anduinos-apt-apps-manager" if c == "anduinos-apt-apps-manager" else None,
    spawn_fn=record,
    store_exe="/usr/bin/anduinos-app-center",
)
raise SystemExit(bridge.run())
EOFPY
BRIDGE_PID=$!
sleep 0.25

# 1. Exact GNOME Shell 50 right-click call for Flatpak VLC: (sava{{sv}}) with ('org.videolan.VLC.desktop', '')
gdbus call --session --dest org.gnome.Software --object-path /org/gnome/Software \
  --method org.gtk.Actions.Activate details "[<('org.videolan.VLC.desktop', '')>]" "{{}}"

# 2. Exact GNOME Shell 50 right-click call for APT Firefox: must route to anduinos-apt-apps-manager!
gdbus call --session --dest org.gnome.Software --object-path /org/gnome/Software \
  --method org.gtk.Actions.Activate details "[<('firefox.desktop', '')>]" "{{}}"

# 3. DescribeAll must list 'details'
gdbus call --session --dest org.gnome.Software --object-path /org/gnome/Software \
  --method org.gtk.Actions.DescribeAll

# 4. Bridge MUST auto-exit cleanly within ~1.5s (0 resident background daemon!)
wait $BRIDGE_PID
""",
                encoding="utf-8",
            )
            t0 = time.monotonic()
            res = subprocess.run(
                ["dbus-run-session", "--", "bash", str(driver)],
                capture_output=True,
                text=True,
                timeout=12.0,
                check=False,
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(res.returncode, 0, f"D-Bus bridge test failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}")
            self.assertLess(elapsed, 4.0, "Bridge took too long to auto-exit")
            self.assertIn("'details'", res.stdout)

            lines = [line for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(
                lines,
                [
                    '["/usr/bin/anduinos-app-center", "--details-flatpak", "org.videolan.VLC"]',
                    '["/usr/bin/anduinos-apt-apps-manager", "--desktop-id", "firefox.desktop"]',
                ],
            )


if __name__ == "__main__":
    unittest.main()
