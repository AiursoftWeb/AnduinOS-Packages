"""Unit and live D-Bus session tests for App Center's GNOME Shell SearchProvider2."""

from __future__ import annotations

import gzip
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio

from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.search_provider import (
    AppCenterSearchProvider,
    BUS_NAME,
    FALLBACK_ICON,
    OBJECT_PATH,
    activation_arguments,
    is_valid_app_id,
    launch_search_arguments,
    scan_installed_flatpak_ids,
)

SAMPLE_APPSTREAM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<components version="0.12" origin="flathub">
  <component type="desktop-application">
    <id>org.gnome.Boxes</id>
    <name>GNOME Boxes</name>
    <name xml:lang="zh_CN">盒子</name>
    <summary>Virtualization made simple</summary>
    <summary xml:lang="zh_CN">简洁易用的虚拟机工具</summary>
    <icon type="cached" width="128" height="128">org.gnome.Boxes.png</icon>
    <developer><name>The GNOME Project</name></developer>
    <keywords><keyword>vm</keyword><keyword>virtual machine</keyword><keyword>boxes</keyword></keywords>
    <custom><value key="flathub::verification::verified">true</value></custom>
  </component>
  <component type="desktop-application">
    <id>org.example.BoxHelper</id>
    <name>Archive Utility</name>
    <summary>Organizes boxes and packages locally</summary>
    <developer><name>Example Dev</name></developer>
  </component>
  <component type="desktop-application">
    <id>org.inkscape.Inkscape</id>
    <name>Inkscape</name>
    <summary>Create and edit Scalable Vector Graphics images</summary>
    <developer><name>Inkscape Developers</name></developer>
    <custom><value key="flathub::verification::verified">true</value></custom>
  </component>
  <component type="desktop-application">
    <id>org.videolan.VLC</id>
    <name>VLC</name>
    <summary>VLC media player, the open-source multimedia player</summary>
    <developer><name>VideoLAN</name></developer>
  </component>
  <component type="desktop-application">
    <id>org.mozilla.firefox</id>
    <name>Firefox</name>
    <summary>Fast, Private &amp; Safe Web Browser</summary>
    <developer><name>Mozilla</name></developer>
  </component>
</components>
"""


def _build_offline_flatpak_fixture(root: pathlib.Path) -> tuple[FlatpakEnvironment, pathlib.Path]:
    sys_root = root / "sys-flatpak"
    usr_root = root / "usr-flatpak"
    active_dir = sys_root / "appstream" / "flathub" / "x86_64" / "active"
    icons_dir = active_dir / "icons" / "128x128"
    icons_dir.mkdir(parents=True, exist_ok=True)

    with gzip.open(active_dir / "appstream.xml.gz", "wb") as gz:
        gz.write(SAMPLE_APPSTREAM_XML.encode("utf-8"))

    boxes_icon = icons_dir / "org.gnome.Boxes.png"
    boxes_icon.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    # Mark VLC as already installed via exported desktop file so provider deduplicates it.
    exported = sys_root / "exports" / "share" / "applications"
    exported.mkdir(parents=True, exist_ok=True)
    (exported / "org.videolan.VLC.desktop").write_text(
        "[Desktop Entry]\nName=VLC\nX-Flatpak=org.videolan.VLC\n",
        encoding="utf-8",
    )

    # Runner fails intentionally so FlatpakEnvironment uses pure offline filesystem discovery.
    env = FlatpakEnvironment(
        system_root=sys_root,
        user_root=usr_root,
        runner=lambda cmd, _t: subprocess.CompletedProcess(cmd, 1, "", "offline"),
    )
    return env, boxes_icon


class SearchProviderUnitTests(unittest.TestCase):
    def test_module_stays_strictly_zero_gtk(self) -> None:
        self.assertNotIn("gi.repository.Gtk", sys.modules)
        self.assertNotIn("gi.repository.Adw", sys.modules)

    def test_offline_search_ranks_gnome_boxes_and_inkscape_and_dedups_installed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fp_env, boxes_icon = _build_offline_flatpak_fixture(root)
            spawned: list[tuple[list[str], int]] = []
            provider = AppCenterSearchProvider(
                lambda: None,
                flatpak_env=fp_env,
                cache_root=root / "cache",
                locale_tag="en_US",
                spawn_fn=lambda argv, ts: spawned.append((argv, ts)),
            )

            self.assertEqual(scan_installed_flatpak_ids(fp_env), {"org.videolan.VLC"})

            # 1-char ASCII query returns [] (prevents noisy flicker while user starts typing)
            self.assertEqual(provider.search_result_ids(["b"]), [])

            # Querying "boxes" returns GNOME Boxes strictly first ahead of summary-only matches
            boxes_hits = provider.search_result_ids(["boxes"])
            self.assertGreaterEqual(len(boxes_hits), 1)
            self.assertEqual(boxes_hits[0], "org.gnome.Boxes")

            # Offline Inkscape search matches AnduinOS-2 shell-store-search contract
            self.assertEqual(provider.search_result_ids(["Inkscape"]), ["org.inkscape.Inkscape"])

            # Already-installed VLC and native APT Firefox are both omitted from store results
            self.assertEqual(provider.search_result_ids(["vlc"]), [])
            self.assertEqual(provider.search_result_ids(["firefox"]), [])

            # Metadata includes deserializable FileIcon for cached PNG and fallback icon when absent
            metas = provider.result_metas(["org.gnome.Boxes", "org.inkscape.Inkscape", "org.unknown.Missing"])
            self.assertEqual(len(metas), 2)
            self.assertEqual(metas[0]["id"].unpack(), "org.gnome.Boxes")
            self.assertEqual(metas[0]["name"].unpack(), "GNOME Boxes")
            self.assertEqual(metas[0]["description"].unpack(), "Virtualization made simple")
            boxes_gicon = Gio.Icon.new_for_string(metas[0]["gicon"].unpack())
            self.assertIsInstance(boxes_gicon, Gio.FileIcon)
            assert isinstance(boxes_gicon, Gio.FileIcon)
            self.assertEqual(boxes_gicon.get_file().get_path(), str(boxes_icon))

            self.assertEqual(metas[1]["id"].unpack(), "org.inkscape.Inkscape")
            self.assertEqual(metas[1]["gicon"].unpack(), FALLBACK_ICON)

            # ActivateResult & LaunchSearch construct safe single-token `=` argv and propagate timestamp
            provider.activate_result("org.gnome.Boxes", ["boxes"], 12345)
            provider.launch_search(["boxes", "vm"], 67890)
            self.assertEqual(
                spawned,
                [
                    (["/usr/bin/anduinos-app-center", "--details-flatpak=org.gnome.Boxes"], 12345),
                    (["/usr/bin/anduinos-app-center", "--search-gui=boxes vm"], 67890),
                ],
            )

    def test_zh_cn_single_cjk_search_and_injection_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fp_env, _icon = _build_offline_flatpak_fixture(root)
            provider = AppCenterSearchProvider(
                lambda: None,
                flatpak_env=fp_env,
                cache_root=root / "cache-zh",
                locale_tag="zh_CN",
                spawn_fn=lambda _argv, _ts: None,
            )
            hits = provider.search_result_ids(["盒"])
            self.assertEqual(hits, ["org.gnome.Boxes"])
            metas = provider.result_metas(hits)
            self.assertEqual(metas[0]["name"].unpack(), "盒子")
            self.assertEqual(metas[0]["description"].unpack(), "简洁易用的虚拟机工具")

        self.assertTrue(is_valid_app_id("org.gnome.Boxes"))
        self.assertFalse(is_valid_app_id("--version"))
        self.assertFalse(is_valid_app_id("../etc/passwd"))
        self.assertFalse(is_valid_app_id(""))
        self.assertIsNone(activation_arguments("--page"))
        self.assertEqual(
            launch_search_arguments(["--help", "boxes"]),
            ["/usr/bin/anduinos-app-center", "--search-gui=--help boxes"],
        )
        self.assertEqual(launch_search_arguments(["  "]), ["/usr/bin/anduinos-app-center"])


class LiveSessionSearchProviderTests(unittest.TestCase):
    def test_real_dbus_session_search_boxes_inkscape_activate_and_auto_exit(self) -> None:
        """Spawn real SearchProvider2 on isolated dbus-run-session, query via gdbus, verify 0-daemon exit."""
        if not shutil.which("dbus-run-session") or not shutil.which("gdbus"):
            self.skipTest("dbus-run-session or gdbus not installed")

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            _build_offline_flatpak_fixture(root)
            log_file = root / "spawned.log"
            pkg_src = str(pathlib.Path(__file__).resolve().parents[1] / "src")

            driver = root / "run_search_provider_dbus.sh"
            driver.write_text(
                f"""#!/usr/bin/env bash
set -euo pipefail
PYTHONPATH={pkg_src!r} python3 - << 'EOFPY' &
import json, pathlib, subprocess
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.search_provider import run_search_provider

root = pathlib.Path({str(root)!r})
log = pathlib.Path({str(log_file)!r})

def record(argv, ts):
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"argv": argv, "ts": ts}}) + "\\n")

env = FlatpakEnvironment(
    system_root=root / "sys-flatpak",
    user_root=root / "usr-flatpak",
    runner=lambda cmd, _t: subprocess.CompletedProcess(cmd, 1, "", "offline"),
)
raise SystemExit(
    run_search_provider(
        flatpak_env=env,
        cache_root=root / "cache-dbus",
        locale_tag="en_US",
        spawn_fn=record,
        idle_timeout_seconds=1.2,
    )
)
EOFPY
SP_PID=$!

# Wait deterministically for the provider to own its D-Bus name instead of a fixed sleep
# (prevents CI runner load flakes where Python startup takes >300ms).
READY=0
for _ in $(seq 1 100); do
  if ! kill -0 "$SP_PID" 2>/dev/null; then
    echo "SearchProvider2 exited unexpectedly before owning bus name" >&2
    wait "$SP_PID" || true
    exit 1
  fi
  if gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
      --method org.freedesktop.DBus.NameHasOwner "{BUS_NAME}" 2>/dev/null | grep -q "(true,)"; then
    READY=1
    break
  fi
  sleep 0.05
done
if [ "$READY" -ne 1 ]; then
  echo "Timed out waiting for {BUS_NAME} to appear on session bus" >&2
  kill "$SP_PID" 2>/dev/null || true
  exit 1
fi

# 1. Initial query for "boxes" -> GNOME Boxes
gdbus call --session --dest {BUS_NAME} --object-path {OBJECT_PATH} \
  --method org.gnome.Shell.SearchProvider2.GetInitialResultSet "['boxes']"

# 2. Subsearch after empty cold-start previous set -> Inkscape must NOT get trapped in []
gdbus call --session --dest {BUS_NAME} --object-path {OBJECT_PATH} \
  --method org.gnome.Shell.SearchProvider2.GetSubsearchResultSet "@as []" "['inkscape']"

# 3. Result metadata for GNOME Boxes
gdbus call --session --dest {BUS_NAME} --object-path {OBJECT_PATH} \
  --method org.gnome.Shell.SearchProvider2.GetResultMetas "['org.gnome.Boxes']"

# 4. Activate GNOME Boxes -> --details-flatpak=org.gnome.Boxes with timestamp
gdbus call --session --dest {BUS_NAME} --object-path {OBJECT_PATH} \
  --method org.gnome.Shell.SearchProvider2.ActivateResult "org.gnome.Boxes" "['boxes']" 4242

# 5. Launch full search in App Center -> --search-gui=boxes with timestamp
gdbus call --session --dest {BUS_NAME} --object-path {OBJECT_PATH} \
  --method org.gnome.Shell.SearchProvider2.LaunchSearch "['boxes']" 5151

# 6. Provider MUST auto-exit cleanly when idle (0 resident background daemon)
wait $SP_PID
""",
                encoding="utf-8",
            )

            t0 = time.monotonic()
            res = subprocess.run(
                ["dbus-run-session", "--", "bash", str(driver)],
                capture_output=True,
                text=True,
                timeout=15.0,
                check=False,
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(
                res.returncode,
                0,
                f"Live SearchProvider2 D-Bus test failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}",
            )
            self.assertLess(elapsed, 12.0, "SearchProvider2 took too long to auto-exit")
            self.assertIn("'org.gnome.Boxes'", res.stdout)
            self.assertIn("'org.inkscape.Inkscape'", res.stdout)
            self.assertIn("GNOME Boxes", res.stdout)
            self.assertIn("Virtualization made simple", res.stdout)

            events = [
                json.loads(line)
                for line in log_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(
                events,
                [
                    {
                        "argv": ["/usr/bin/anduinos-app-center", "--details-flatpak=org.gnome.Boxes"],
                        "ts": 4242,
                    },
                    {
                        "argv": ["/usr/bin/anduinos-app-center", "--search-gui=boxes"],
                        "ts": 5151,
                    },
                ],
            )


if __name__ == "__main__":
    unittest.main()
