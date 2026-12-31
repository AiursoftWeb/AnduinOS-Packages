"""AnduinOS App Center (`anduinos-app-center`) production package."""

from __future__ import annotations

from collections.abc import Callable
import subprocess

from .i18n import N_

APP_ID = "com.anduinos.AppCenter"
APP_NAME = N_("App Center")
__version__ = "0.8.1"


def resolve_package_version(
    package_name: str = "anduinos-app-center",
    *,
    fallback: str = __version__,
    runner: Callable[[list[str], float], subprocess.CompletedProcess[str]] | None = None,
) -> str:
    """Return the installed Debian package version, falling back to ``__version__``."""
    cmd = ["dpkg-query", "-W", "-f=${Version}", package_name]
    try:
        if runner is not None:
            proc = runner(cmd, 2.0)
        else:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
        candidate = (proc.stdout or "").strip()
        if proc.returncode == 0 and candidate:
            return candidate
    except (OSError, subprocess.SubprocessError):
        pass
    return fallback


__all__ = ["APP_ID", "APP_NAME", "__version__", "resolve_package_version"]
