"""Verified foreground installation of authenticated AnduinOS cumulative updates."""

from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET


def _detect_version() -> str:
    """Resolve the running updater's base version dynamically from dpkg or .aosproj."""
    try:
        proc = subprocess.run(
            [
                "dpkg-query",
                "--admindir=/var/lib/dpkg",
                "--show",
                "--showformat=${Version}",
                "anduinos-offline-updater",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        installed = proc.stdout.strip()
        if proc.returncode == 0 and installed:
            return installed.split("+", 1)[0]
    except OSError:
        pass

    aosproj = Path(__file__).resolve().parents[2] / "anduinos-offline-updater.aosproj"
    if aosproj.is_file():
        try:
            ver = (ET.parse(aosproj).findtext(".//PackageVersion") or "").strip()
            if ver:
                return ver.split("+", 1)[0]
        except (ET.ParseError, OSError):
            pass

    return "0.0.0"


VERSION = _detect_version()
