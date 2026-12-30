"""AnduinOS 2 Pro Kiosk Mode — declarative dual-state kiosk platform."""

import subprocess

_FALLBACK_VERSION = "2.2.0"


def get_app_version() -> str:
    try:
        result = subprocess.run(
            ["dpkg-query", "-W", "-f=${Version}", "anduinos-kiosk"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        version = result.stdout.strip()
        if result.returncode == 0 and version:
            return version
    except (OSError, subprocess.SubprocessError):
        pass
    return _FALLBACK_VERSION


__version__ = get_app_version()
APP_ID = "com.anduinos.Kiosk"
GETTEXT_DOMAIN = "anduinos-kiosk"
