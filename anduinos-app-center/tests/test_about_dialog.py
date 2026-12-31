"""Unit tests for App Center dynamic package version resolution (zero GTK)."""

from __future__ import annotations

import subprocess
import unittest

from anduinos_app_center import __version__, resolve_package_version


class AboutDialogVersionTests(unittest.TestCase):
    def test_resolve_package_version_uses_dpkg_query_output(self) -> None:
        seen: list[tuple[list[str], float]] = []

        def fake_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            seen.append((cmd, timeout))
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout="0.8.1-12+resolute\n",
                stderr="",
            )

        version = resolve_package_version(runner=fake_runner)
        self.assertEqual(version, "0.8.1-12+resolute")
        self.assertEqual(
            seen,
            [(["dpkg-query", "-W", "-f=${Version}", "anduinos-app-center"], 2.0)],
        )

    def test_resolve_package_version_falls_back_cleanly_on_errors(self) -> None:
        # Non-zero exit code (e.g. package not installed)
        self.assertEqual(
            resolve_package_version(
                runner=lambda cmd, _t: subprocess.CompletedProcess(cmd, 1, "", "not found")
            ),
            __version__,
        )
        # Empty / whitespace stdout
        self.assertEqual(
            resolve_package_version(
                runner=lambda cmd, _t: subprocess.CompletedProcess(cmd, 0, "   \n", "")
            ),
            __version__,
        )

        # Missing dpkg-query binary
        def raise_oserror(_cmd: list[str], _t: float) -> subprocess.CompletedProcess[str]:
            raise FileNotFoundError("dpkg-query not found")

        self.assertEqual(resolve_package_version(runner=raise_oserror), __version__)

        # Subprocess timeout
        def raise_timeout(cmd: list[str], t: float) -> subprocess.CompletedProcess[str]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=t)

        self.assertEqual(resolve_package_version(runner=raise_timeout), __version__)


if __name__ == "__main__":
    unittest.main()
