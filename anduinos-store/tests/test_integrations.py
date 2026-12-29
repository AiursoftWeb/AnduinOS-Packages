"""Unit tests for optional companion probes, exe-runner --search-json integration, and StoreEngine."""

from __future__ import annotations

import gzip
import json
import pathlib
import subprocess
import tempfile
import unittest

from anduinos_store.engine import StoreEngine
from anduinos_store.flathub_api import FlathubApiClient
from anduinos_store.flatpak_env import FlatpakEnvironment
from anduinos_store.integrations import (
    launch_system_apps_manager,
    probe_companions,
    query_exe_runner,
    query_system_apps,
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


if __name__ == "__main__":
    unittest.main()
