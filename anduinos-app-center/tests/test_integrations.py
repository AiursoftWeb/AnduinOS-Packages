"""Unit tests for optional companion probes, exe-runner --search-json integration, and StoreEngine."""

from __future__ import annotations

import gzip
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest

from anduinos_app_center.engine import StoreEngine
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.integrations import (
    SystemUpgradeClient,
    launch_system_apps_manager,
    parse_system_update_snapshot,
    probe_companions,
    query_exe_runner,
    query_system_apps,
    query_system_updates,
    request_system_reboot,
    set_unattended_updates,
)


class IntegrationsAndEngineTests(unittest.TestCase):
    def test_probe_companions_zero_hard_deps(self):
        none_avail = probe_companions(which=lambda _cmd: None)
        self.assertFalse(none_avail.exe_runner)
        self.assertFalse(none_avail.system_updater)
        self.assertFalse(none_avail.apt_apps_manager)
        self.assertFalse(none_avail.deb_installer)

        partial = probe_companions(
            which=lambda cmd: f"/usr/bin/{cmd}" if cmd in ("anduinos-exe-runner", "anduinos-system-updater") else None
        )
        self.assertTrue(partial.exe_runner)
        self.assertTrue(partial.system_updater)
        self.assertFalse(partial.apt_apps_manager)
        self.assertFalse(partial.deb_installer)

    def test_query_exe_runner_parses_schema_v1_and_handles_absence_or_errors(self):
        # Absent binary -> silent []
        self.assertEqual(query_exe_runner("photoshop", which=lambda _c: None), [])

        # Valid schema v1 response
        seen_cmds: list[list[str]] = []

        def ok_run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            seen_cmds.append(cmd)
            payload = {
                "schema_version": 1,
                "query": "photoshop",
                "results": [
                    {
                        "app_id": "org.gimp.GIMP",
                        "app_name": "GIMP",
                        "target": "Adobe Photoshop",
                        "template": "native_alternative",
                        "is_alternative": True,
                        "heading": "Looking for Adobe Photoshop?",
                        "reason": "Use GIMP natively.",
                        "match_kind": "exact",
                        "score": 100,
                    }
                ],
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

        matches = query_exe_runner(
            "photoshop",
            which=lambda _c: "/usr/bin/anduinos-exe-runner",
            runner=ok_run,
        )
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].app_id, "org.gimp.GIMP")
        self.assertIn("--search-json=photoshop", seen_cmds[0])
        self.assertIn("--alternatives-only", seen_cmds[0])

        # Leading-dash queries (e.g. `--help`) MUST be passed with `--search-json=` to avoid argparse flag confusion
        query_exe_runner(
            "--help",
            which=lambda _c: "/usr/bin/anduinos-exe-runner",
            runner=ok_run,
        )
        self.assertIn("--search-json=--help", seen_cmds[-1])

        # Timeout or invalid JSON -> silent []
        def boom(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            raise subprocess.TimeoutExpired(cmd, timeout)

        self.assertEqual(
            query_exe_runner("photoshop", which=lambda _c: "/usr/bin/anduinos-exe-runner", runner=boom),
            [],
        )
        self.assertEqual(
            query_exe_runner(
                "photoshop",
                which=lambda _c: "/usr/bin/anduinos-exe-runner",
                runner=lambda cmd, _t: subprocess.CompletedProcess(cmd, 0, stdout="not json", stderr=""),
            ),
            [],
        )

    def test_store_engine_search_intersects_exe_runner_with_local_catalog(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            sys_root = root / "flatpak-sys"
            active = sys_root / "appstream" / "flathub" / "x86_64" / "active"
            active.mkdir(parents=True)
            xml = """<?xml version="1.0" encoding="UTF-8"?>
<components>
  <component type="desktop-application">
    <id>org.gimp.GIMP</id>
    <name>GIMP</name>
    <summary>Image Editor</summary>
    <categories><category>Graphics</category></categories>
  </component>
</components>"""
            with gzip.open(active / "appstream.xml.gz", "wb") as gz:
                gz.write(xml.encode("utf-8"))

            def fake_flatpak(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
                if "remotes" in cmd and "--system" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, "flathub\thttps://mirrors.ustc.edu.cn/flathub\tFlathub\tsystem\n", "")
                if "list" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, "org.gimp.GIMP\tsystem\t3.0.2\t250 MB\tflathub\n", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            def fake_exe_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
                payload = {
                    "schema_version": 1,
                    "query": "photoshop",
                    "results": [
                        {
                            "app_id": "org.gimp.GIMP",
                            "app_name": "GIMP",
                            "target": "Adobe Photoshop",
                            "template": "native_alternative",
                            "is_alternative": True,
                            "heading": "Looking for Adobe Photoshop?",
                            "reason": "Try GIMP.",
                        },
                        {
                            "app_id": "org.kde.krita",
                            "app_name": "Krita",
                            "target": "Adobe Photoshop",
                            "template": "native_alternative",
                            "is_alternative": True,
                            "heading": "Looking for Adobe Photoshop?",
                            "reason": "Try Krita.",
                        },
                    ],
                }
                return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")

            engine = StoreEngine(
                cache_root=root / "cache",
                locale_tag="en_US",
                flatpak_env=FlatpakEnvironment(system_root=sys_root, user_root=root / "none", runner=fake_flatpak),
                api_client=FlathubApiClient(root / "cache/api", root / "cache/shots", http_get=lambda _u, _t: b"{}"),
                which_fn=lambda cmd: "/usr/bin/anduinos-exe-runner" if cmd == "anduinos-exe-runner" else None,
                exe_runner_exec=fake_exe_runner,
            )
            try:
                self.assertEqual(engine.ensure_catalog(), 1)
                self.assertTrue(engine.apps["org.gimp.GIMP"].installed)

                # Krita is NOT in local catalog so it is filtered out; GIMP survives!
                exe_matches, apps = engine.search_apps("photoshop")
                self.assertEqual([m.app_id for m in exe_matches], ["org.gimp.GIMP"])
                self.assertEqual(apps, [])

                # Repeated query uses in-memory cache without re-spawning exe-runner
                exe_matches_cached, _ = engine.search_apps("Photoshop")
                self.assertEqual([m.app_id for m in exe_matches_cached], ["org.gimp.GIMP"])

                # Direct FTS5 search finds GIMP
                _exe2, apps2 = engine.search_apps("gimp", include_windows_alternatives=False)
                self.assertEqual([a.app_id for a in apps2], ["org.gimp.GIMP"])
            finally:
                engine.close()

    def test_query_system_apps_and_launch_manager_zero_apt_imports(self):
        # Absent binary -> clean empty + False
        items, ok = query_system_apps(which=lambda _c: None)
        self.assertEqual(items, [])
        self.assertFalse(ok)

        launched, err = launch_system_apps_manager(which=lambda _c: None)
        self.assertFalse(launched)
        self.assertTrue(err)

        # Valid schema v1 JSON from `anduinos-apt-apps-manager --list-json`
        seen_cmds: list[list[str]] = []

        def fake_list(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            seen_cmds.append(cmd)
            payload = {
                "schema_version": 1,
                "count": 2,
                "apps": [
                    {
                        "desktop_id": "firefox.desktop",
                        "package_name": "firefox-anduinos",
                        "name": "Firefox",
                        "summary": "Browse the Web",
                        "icon_name": "firefox",
                        "version": "134.0",
                        "installed_size_bytes": 265_000_000,
                        "is_protected": False,
                        "protection_reason": "",
                        "launchable": True,
                    },
                    {
                        "desktop_id": "com.anduinos.ControlPanel.desktop",
                        "package_name": "anduinos-control-panel",
                        "name": "Control Panel",
                        "summary": "System settings",
                        "icon_name": "com.anduinos.ControlPanel",
                        "version": "2.1.2-2",
                        "installed_size_bytes": 1_200_000,
                        "is_protected": True,
                        "protection_reason": "Built-in core system component.",
                        "launchable": True,
                    },
                ],
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

        items, ok = query_system_apps(
            which=lambda c: "/usr/bin/anduinos-apt-apps-manager" if c == "anduinos-apt-apps-manager" else None,
            runner=fake_list,
        )
        self.assertTrue(ok)
        self.assertEqual(seen_cmds[0], ["/usr/bin/anduinos-apt-apps-manager", "--list-json"])
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].desktop_id, "firefox.desktop")
        self.assertFalse(items[0].is_protected)
        self.assertTrue(items[1].is_protected)

        # Bad JSON / non-zero exit / timeout degrade gracefully
        bad_items, bad_ok = query_system_apps(
            which=lambda _c: "/usr/bin/anduinos-apt-apps-manager",
            runner=lambda cmd, _t: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom"),
        )
        self.assertEqual(bad_items, [])
        self.assertFalse(bad_ok)

        # Launch browse mode & focused mode (including leading-dash desktop ID safety)
        spawned: list[list[str]] = []
        ok_b, _ = launch_system_apps_manager(
            which=lambda c: "/usr/bin/anduinos-apt-apps-manager" if c == "anduinos-apt-apps-manager" else None,
            spawn=lambda cmd: spawned.append(cmd),
        )
        self.assertTrue(ok_b)
        self.assertEqual(spawned[-1], ["/usr/bin/anduinos-apt-apps-manager"])

        ok_f, _ = launch_system_apps_manager(
            desktop_id="firefox.desktop",
            which=lambda c: "/usr/bin/anduinos-apt-apps-manager" if c == "anduinos-apt-apps-manager" else None,
            spawn=lambda cmd: spawned.append(cmd),
        )
        self.assertTrue(ok_f)
        self.assertEqual(spawned[-1], ["/usr/bin/anduinos-apt-apps-manager", "--desktop-id=firefox.desktop"])

        ok_dash, _ = launch_system_apps_manager(
            desktop_id="-weird.desktop",
            which=lambda c: "/usr/bin/anduinos-apt-apps-manager" if c == "anduinos-apt-apps-manager" else None,
            spawn=lambda cmd: spawned.append(cmd),
        )
        self.assertTrue(ok_dash)
        self.assertEqual(spawned[-1], ["/usr/bin/anduinos-apt-apps-manager", "--desktop-id=-weird.desktop"])

    def test_system_updates_query_parse_unattended_and_reboot(self):
        # Absent binary degrades cleanly
        self.assertEqual(query_system_updates(which=lambda _c: None), (None, False))
        ok, eff, canc, err = set_unattended_updates(True, which=lambda _c: None)
        self.assertFalse(ok)
        self.assertIsNone(eff)
        self.assertFalse(canc)
        self.assertTrue(err)
        ok_rb, err_rb = request_system_reboot(which=lambda _c: None)
        self.assertFalse(ok_rb)
        self.assertTrue(err_rb)

        # Invalid schema rejected
        self.assertIsNone(parse_system_update_snapshot({"schema_version": 99}))
        self.assertIsNone(parse_system_update_snapshot("not-a-dict"))

        # Valid schema v1 status payload
        payload = {
            "schema_version": 1,
            "checked_at": 1798530000,
            "last_refresh_timestamp": 1798529000,
            "reboot_required": True,
            "reboot_packages": ["linux-image-generic", "systemd"],
            "btrfs_snapshots_active": True,
            "unattended_enabled": True,
            "apt_busy": False,
            "on_metered_network": True,
            "low_battery": True,
            "battery_percent": 18,
            "kept_back": ["held-pkg"],
            "upgradable": [
                {
                    "name": "openssl",
                    "current_version": "3.0.13-1",
                    "candidate_version": "3.0.13-2",
                    "download_bytes": 1_500_000,
                    "is_security": True,
                    "summary": "Secure Sockets Layer toolkit",
                    "origin": "Ubuntu:resolute-security",
                    "section": "utils",
                },
                {
                    "name": "curl",
                    "current_version": "8.9.0-1",
                    "candidate_version": "8.9.0-2",
                    "download_bytes": 420_000,
                    "is_security": False,
                    "summary": "Command line URL transfer tool",
                },
            ],
        }
        seen: list[list[str]] = []

        def fake_status(cmd: list[str], _t: float) -> subprocess.CompletedProcess[str]:
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

        snap, ok_q = query_system_updates(
            which=lambda c: "/usr/bin/anduinos-system-updater" if c == "anduinos-system-updater" else None,
            runner=fake_status,
        )
        self.assertTrue(ok_q)
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual(seen[-1], ["/usr/bin/anduinos-system-updater", "--status-json"])
        self.assertEqual(snap.update_count, 2)
        self.assertEqual(snap.security_count, 1)
        self.assertEqual(snap.total_download_bytes, 1_920_000)
        self.assertTrue(snap.reboot_required)
        self.assertEqual(snap.reboot_packages, ("linux-image-generic", "systemd"))
        self.assertEqual(snap.kept_back, ("held-pkg",))
        self.assertTrue(snap.btrfs_snapshots_active)
        self.assertTrue(snap.unattended_enabled)
        self.assertTrue(snap.on_metered_network)
        self.assertTrue(snap.low_battery)
        self.assertEqual(snap.battery_percent, 18)

        # Toggle unattended on/off and Polkit 126 cancellation
        ok_u, eff_u, canc_u, _ = set_unattended_updates(
            False,
            which=lambda _c: "/usr/bin/anduinos-system-updater",
            runner=lambda cmd, _t: subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"ok": True, "unattended_enabled": False}), stderr=""
            ),
        )
        self.assertTrue(ok_u)
        self.assertFalse(eff_u)
        self.assertFalse(canc_u)

        ok_c, eff_c, canc_c, _ = set_unattended_updates(
            True,
            which=lambda _c: "/usr/bin/anduinos-system-updater",
            runner=lambda cmd, _t: subprocess.CompletedProcess(
                cmd, 126, stdout=json.dumps({"ok": False, "cancelled": True}), stderr=""
            ),
        )
        self.assertFalse(ok_c)
        self.assertTrue(canc_c)
        self.assertIsNone(eff_c)

        # Reboot happy path & failure
        ok_r, err_r = request_system_reboot(
            which=lambda _c: "/usr/bin/anduinos-system-updater",
            runner=lambda cmd, _t: subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}\n', stderr=""),
        )
        self.assertTrue(ok_r)
        self.assertEqual(err_r, "")

        ok_rf, err_rf = request_system_reboot(
            which=lambda _c: "/usr/bin/anduinos-system-updater",
            runner=lambda cmd, _t: subprocess.CompletedProcess(
                cmd, 1, stdout='{"ok": false, "error": "login1 unavailable"}\n', stderr=""
            ),
        )
        self.assertFalse(ok_rf)
        self.assertIn("login1", err_rf)

    def test_system_upgrade_client_streams_jsonl_and_enforces_cancellable_gate(self):
        # 1. Full streamed upgrade lifecycle (lock_wait -> downloading -> snapshot -> progress -> done)
        script = (
            "import json, sys\n"
            "events = [\n"
            "  {'type': 'lock_wait', 'holder': 'apt-get', 'elapsed': 2, 'cancellable': True},\n"
            "  {'type': 'phase', 'phase': 'downloading', 'percent': 15.0, 'cancellable': True},\n"
            "  {'type': 'snapshot', 'transaction_id': 'tx-1234', 'percent': 34.0, 'cancellable': False},\n"
            "  {'type': 'progress', 'phase': 'upgrading', 'package': 'openssl', 'percent': 72.0, 'cancellable': False},\n"
            "  {'type': 'log', 'line': 'Setting up openssl...'},\n"
            "  {'type': 'done', 'ok': True, 'returncode': 0, 'reboot_required': True, 'snapshot_id': 'tx-1234'}\n"
            "]\n"
            "for ev in events:\n"
            "  print(json.dumps(ev), flush=True)\n"
        )
        seen_modes: list[str] = []
        client = SystemUpgradeClient(
            command_override=lambda mode: (seen_modes.append(mode), [sys.executable, "-c", script])[1]
        )
        received: list[dict[str, object]] = []
        done = client.run_upgrade(on_event=received.append)
        self.assertEqual(seen_modes, ["upgrade"])
        self.assertTrue(done.get("ok"))
        self.assertTrue(done.get("reboot_required"))
        self.assertEqual(done.get("snapshot_id"), "tx-1234")
        self.assertEqual([e["type"] for e in received], ["lock_wait", "phase", "snapshot", "progress", "log"])
        self.assertFalse(client.cancellable)

        # 2. Cancellable phase terminates cleanly on cancel(); non-cancellable refuses cancel()
        cancel_script = (
            "import json, time\n"
            "print(json.dumps({'type': 'phase', 'phase': 'downloading', 'percent': 10.0, 'cancellable': True}), flush=True)\n"
            "time.sleep(10)\n"
        )
        c2 = SystemUpgradeClient(command_override=lambda _m: [sys.executable, "-c", cancel_script])
        saw_dl = threading.Event()

        def _on_ev(ev: dict[str, object]) -> None:
            if ev.get("phase") == "downloading":
                saw_dl.set()
                self.assertTrue(c2.cancel())

        res2 = c2.run_upgrade(on_event=_on_ev)
        self.assertTrue(saw_dl.is_set())
        self.assertFalse(res2.get("ok"))
        self.assertTrue(res2.get("cancelled"))

        # 3. Non-cancellable phase refuses cancel()
        nocancel_script = (
            "import json, time\n"
            "print(json.dumps({'type': 'snapshot', 'transaction_id': 'tx-9', 'cancellable': False}), flush=True)\n"
            "time.sleep(0.15)\n"
            "print(json.dumps({'type': 'done', 'ok': True, 'returncode': 0}), flush=True)\n"
        )
        c3 = SystemUpgradeClient(command_override=lambda _m: [sys.executable, "-c", nocancel_script])
        cancel_attempt: list[bool] = []

        def _on_ev3(ev: dict[str, object]) -> None:
            if ev.get("type") == "snapshot":
                cancel_attempt.append(c3.cancel())

        res3 = c3.run_upgrade(on_event=_on_ev3)
        self.assertEqual(cancel_attempt, [False])
        self.assertTrue(res3.get("ok"))

        # 4. Polkit cancel (exit 126) on admin refresh
        c4 = SystemUpgradeClient(command_override=lambda mode: (seen_modes.append(mode), [sys.executable, "-c", "raise SystemExit(126)"])[1])
        res4 = c4.run_refresh()
        self.assertEqual(seen_modes[-1], "refresh")
        self.assertFalse(res4.get("ok"))
        self.assertTrue(res4.get("cancelled"))


if __name__ == "__main__":
    unittest.main()
