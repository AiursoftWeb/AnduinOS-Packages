"""Read-only Pro feature entitlement detection and allowlisted package install."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
from typing import Callable, Sequence

from .protocol import LICENSE_INSTALL_HELPER, SYSTEM_ETC_DIR
from .state import read_system_license

PRO_INSTALLABLE_PACKAGES: frozenset[str] = frozenset({
    "anduinos-wallpapers-pro",
    "anduinos-offline-updater",
})

WALLPAPER_SYNC_HELPER = Path("/usr/libexec/anduinos-wallpapers-pro/sync-wallpapers")
WALLPAPERS_XML_PATH = Path("/usr/share/gnome-background-properties/anduinos-pro.xml")
WALLPAPERS_DIR = Path("/usr/share/backgrounds/anduinos-pro")
OFFLINE_UPDATER_BIN = Path("/usr/bin/anduinos-offline-updater")

_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".jxl", ".avif"})

CommandRunner = Callable[[Sequence[str], int], subprocess.CompletedProcess[str]]


def _default_run(argv: Sequence[str], timeout: int = 10) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


@dataclass(frozen=True)
class ProEntitlements:
    """Local read-only status of the 4 user-facing AnduinOS 2 Pro capabilities."""

    wallpapers_ready: bool = False
    offline_updater_installed: bool = False
    recovery_ready: bool = False
    disk_encrypted: bool = False


@dataclass(frozen=True)
class PackageInstallResult:
    """Structured result of an allowlisted Pro package installation."""

    ok: bool
    package: str
    cancelled: bool = False
    error: str = ""


def _dpkg_installed(package: str, runner: CommandRunner) -> bool:
    proc = runner(["dpkg-query", "-W", "-f=${db:Status-Abbrev}", package], 5)
    if proc.returncode != 0:
        return False
    status = (proc.stdout or "").strip()
    return status.startswith("ii") or status.startswith("hi")


def _load_lsblk_blocks(runner: CommandRunner) -> list[dict]:
    proc = runner(
        [
            "lsblk",
            "--json",
            "--paths",
            "--list",
            "--output",
            "NAME,TYPE,FSTYPE,LABEL,UUID,PKNAME",
        ],
        5,
    )
    if proc.returncode != 0:
        return []
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        return []
    blocks = data.get("blockdevices")
    if not isinstance(blocks, list):
        return []
    return [b for b in blocks if isinstance(b, dict)]


def _is_root_encrypted(blocks: list[dict], runner: CommandRunner) -> bool:
    """Return True if the mounted ``/`` filesystem sits on a dm-crypt device."""
    proc = runner(
        ["findmnt", "--json", "--output", "SOURCE,FSTYPE,UUID", "--target", "/"],
        5,
    )
    if proc.returncode != 0 or not blocks:
        return False
    try:
        filesystems = json.loads(proc.stdout or "{}").get("filesystems") or []
    except ValueError:
        return False
    if len(filesystems) != 1 or not isinstance(filesystems[0], dict):
        return False
    mount = filesystems[0]
    fstype = mount.get("fstype") or ""
    fs_uuid = mount.get("uuid") or ""
    source = (mount.get("source") or "").split("[", 1)[0]

    candidates: list[dict] = []
    if fs_uuid and fstype:
        candidates = [
            b for b in blocks
            if b.get("uuid") == fs_uuid and b.get("fstype") == fstype
        ]
    if not candidates and source:
        real_source = os.path.realpath(source)
        candidates = [
            b for b in blocks
            if b.get("name") and os.path.realpath(str(b["name"])) == real_source
        ]
    if len(candidates) != 1:
        return False

    current: dict | None = candidates[0]
    seen: set[str] = set()
    while current is not None:
        name = os.path.realpath(str(current.get("name") or ""))
        if not name or name in seen:
            return False
        seen.add(name)
        if current.get("type") == "crypt":
            return True
        parent = current.get("pkname")
        if not parent:
            return False
        parent_path = str(parent)
        if not parent_path.startswith("/dev/"):
            parent_path = "/dev/" + parent_path
        real_parent = os.path.realpath(parent_path)
        matches = [
            b for b in blocks
            if b.get("name") and os.path.realpath(str(b["name"])) == real_parent
        ]
        if len(matches) != 1:
            return False
        current = matches[0]
    return False


def _has_recovery_partition(blocks: list[dict]) -> bool:
    matches = [
        b for b in blocks
        if b.get("type") == "part"
        and b.get("fstype") == "ext4"
        and b.get("label") == "AOS_RECOVERY"
    ]
    return len(matches) == 1


def _wallpapers_published(xml_path: Path, wallpapers_dir: Path) -> bool:
    if not xml_path.is_file() or not wallpapers_dir.is_dir():
        return False
    try:
        for entry in wallpapers_dir.iterdir():
            if entry.is_file() and entry.suffix.lower() in _IMAGE_EXTENSIONS:
                return True
    except OSError:
        return False
    return False


def detect_pro_entitlements(
    *,
    runner: CommandRunner | None = None,
    wallpapers_xml: Path = WALLPAPERS_XML_PATH,
    wallpapers_dir: Path = WALLPAPERS_DIR,
    offline_updater_bin: Path = OFFLINE_UPDATER_BIN,
) -> ProEntitlements:
    """Detect local Pro feature availability with zero network or Polkit calls."""
    run = runner or _default_run
    wallpapers_ready = _wallpapers_published(wallpapers_xml, wallpapers_dir)
    offline_updater_installed = (
        offline_updater_bin.is_file()
        or _dpkg_installed("anduinos-offline-updater", run)
    )
    blocks = _load_lsblk_blocks(run)
    recovery_ready = (
        _dpkg_installed("anduinos-recovery-env", run)
        and _has_recovery_partition(blocks)
    )
    disk_encrypted = _is_root_encrypted(blocks, run)
    return ProEntitlements(
        wallpapers_ready=wallpapers_ready,
        offline_updater_installed=offline_updater_installed,
        recovery_ready=recovery_ready,
        disk_encrypted=disk_encrypted,
    )


def trigger_wallpaper_sync(
    *,
    sync_helper: Path = WALLPAPER_SYNC_HELPER,
    runner: CommandRunner | None = None,
) -> bool:
    """Run ``anduinos-wallpapers-pro`` sync helper if installed (non-fatal)."""
    if not sync_helper.is_file() or not os.access(sync_helper, os.X_OK):
        return False
    run = runner or _default_run
    proc = run([str(sync_helper)], 60)
    return proc.returncode == 0


def install_pro_package_as_root(
    package: str,
    *,
    etc_dir: Path = SYSTEM_ETC_DIR,
    sync_helper: Path = WALLPAPER_SYNC_HELPER,
    runner: CommandRunner | None = None,
    license_checker: Callable[[Path], bool] | None = None,
) -> PackageInstallResult:
    """Install an allowlisted Pro package as root after verifying local license."""
    if package not in PRO_INSTALLABLE_PACKAGES:
        return PackageInstallResult(
            ok=False,
            package=package,
            error="PACKAGE_NOT_ALLOWED",
        )

    licensed = (
        license_checker(etc_dir)
        if license_checker is not None
        else read_system_license(etc_dir, require_exact_hardware=True).licensed
    )
    if not licensed:
        return PackageInstallResult(
            ok=False,
            package=package,
            error="NOT_ACTIVATED",
        )

    run = runner or _default_run
    # Refresh package index (tolerate failure only if install succeeds from cache).
    run(["apt-get", "update", "-q"], 120)

    install_env_cmd = [
        "env",
        "DEBIAN_FRONTEND=noninteractive",
        "apt-get",
        "install",
        "-y",
        "--no-install-recommends",
        package,
    ]
    proc = run(install_env_cmd, 300)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "APT installation failed").strip()
        return PackageInstallResult(
            ok=False,
            package=package,
            error=detail[:400],
        )

    if package == "anduinos-wallpapers-pro":
        trigger_wallpaper_sync(sync_helper=sync_helper, runner=run)

    return PackageInstallResult(ok=True, package=package)


def install_pro_package_privileged(
    package: str,
    *,
    helper_path: str = LICENSE_INSTALL_HELPER,
    etc_dir: Path = SYSTEM_ETC_DIR,
) -> PackageInstallResult:
    """Install an allowlisted Pro package via Polkit ``license-helper``."""
    if package not in PRO_INSTALLABLE_PACKAGES:
        return PackageInstallResult(
            ok=False,
            package=package,
            error="PACKAGE_NOT_ALLOWED",
        )

    if os.geteuid() == 0:
        return install_pro_package_as_root(package, etc_dir=etc_dir)

    try:
        proc = subprocess.run(
            ["pkexec", helper_path, "install-pro-package", package],
            capture_output=True,
            text=True,
            timeout=360,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return PackageInstallResult(ok=False, package=package, error=str(exc))

    if proc.returncode in (126, 127):
        return PackageInstallResult(
            ok=False,
            package=package,
            cancelled=True,
            error="CANCELLED",
        )

    stdout = (proc.stdout or "").strip()
    if stdout:
        try:
            data = json.loads(stdout)
            if isinstance(data, dict) and "ok" in data:
                return PackageInstallResult(
                    ok=bool(data.get("ok")),
                    package=str(data.get("package") or package),
                    error=str(data.get("error") or ""),
                )
        except ValueError:
            pass

    if proc.returncode == 0:
        return PackageInstallResult(ok=True, package=package)
    detail = (proc.stderr or stdout or "Installation failed").strip()
    return PackageInstallResult(ok=False, package=package, error=detail[:400])
