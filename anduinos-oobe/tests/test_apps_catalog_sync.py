"""Unit tests for the OOBE Flathub AppStream refresh helper."""

import importlib.machinery
import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "assets" / "anduinos-oobe"
_loader = importlib.machinery.SourceFileLoader("oobe_apps_catalog_unit", str(SCRIPT))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
oobe = importlib.util.module_from_spec(_spec)
_loader.exec_module(oobe)


class RefreshFlathubAppstreamTests(unittest.TestCase):
    def test_invokes_noninteractive_system_flathub_appstream_update(self):
        completed = subprocess.CompletedProcess(
            args=["flatpak"], returncode=0, stdout="", stderr=""
        )
        with mock.patch.object(oobe.subprocess, "run", return_value=completed) as run:
            ok, detail = oobe._refresh_flathub_appstream(timeout=45)

        self.assertTrue(ok)
        self.assertEqual(detail, "")
        run.assert_called_once_with(
            [
                "flatpak",
                "--system",
                "update",
                "--appstream",
                "--noninteractive",
                "flathub",
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )

    def test_nonzero_exit_returns_stderr_detail(self):
        completed = subprocess.CompletedProcess(
            args=["flatpak"],
            returncode=1,
            stdout="",
            stderr="error: Unable to load summary from remote flathub\n",
        )
        with mock.patch.object(oobe.subprocess, "run", return_value=completed):
            ok, detail = oobe._refresh_flathub_appstream()

        self.assertFalse(ok)
        self.assertIn("Unable to load summary", detail)

    def test_timeout_and_oserror_are_caught_cleanly(self):
        with mock.patch.object(
            oobe.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd="flatpak", timeout=60),
        ):
            ok, detail = oobe._refresh_flathub_appstream()
        self.assertFalse(ok)
        self.assertIn("Timed out", detail)

        with mock.patch.object(
            oobe.subprocess,
            "run",
            side_effect=FileNotFoundError("flatpak not found"),
        ):
            ok, detail = oobe._refresh_flathub_appstream()
        self.assertFalse(ok)
        self.assertIn("flatpak not found", detail)


class StoreLaunchTests(unittest.TestCase):
    def test_store_command_prefers_gnome_software_and_falls_back_to_anduinos_store(self):
        cases = [
            ({"gnome-software"}, None, ["gnome-software"]),
            ({"gnome-software", "anduinos-store"}, None, ["gnome-software"]),
            ({"anduinos-store"}, None, ["anduinos-store"]),
            (set(), None, ["gnome-software"]),
            ({"gnome-software"}, "org.blender.Blender", ["gnome-software", "--details=org.blender.Blender"]),
            ({"anduinos-store"}, "org.blender.Blender", ["anduinos-store", "--details=org.blender.Blender"]),
            (set(), "org.blender.Blender", ["gnome-software", "--details=org.blender.Blender"]),
        ]
        for available, app_id, expected in cases:
            with self.subTest(available=sorted(available), app_id=app_id):
                which = lambda cmd, av=available: f"/usr/bin/{cmd}" if cmd in av else None
                self.assertEqual(oobe._store_command(app_id, which=which), expected)

    def test_open_software_center_invokes_resolved_store_and_catches_errors(self):
        with (
            mock.patch.object(
                oobe.shutil,
                "which",
                side_effect=lambda cmd: "/usr/bin/anduinos-store" if cmd == "anduinos-store" else None,
            ),
            mock.patch.object(oobe.subprocess, "Popen") as popen,
        ):
            oobe._open_software_center()
            oobe._open_software_center("com.obsproject.Studio")
        self.assertEqual(
            [c.args[0] for c in popen.call_args_list],
            [
                ["anduinos-store"],
                ["anduinos-store", "--details=com.obsproject.Studio"],
            ],
        )

        with (
            mock.patch.object(oobe.shutil, "which", return_value=None),
            mock.patch.object(oobe.subprocess, "Popen", side_effect=OSError("missing")),
        ):
            # Must not raise even when neither store executable is present.
            oobe._open_software_center("com.obsproject.Studio")


if __name__ == "__main__":
    unittest.main()
