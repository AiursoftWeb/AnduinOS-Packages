"""Read-only Pro feature entitlement detection and allowlisted package install."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import threading
from typing import Callable, Sequence

from .protocol import PRO_PACKAGE_INSTALL_HELPER, SYSTEM_ETC_DIR
from .state import read_system_license

PRO_INSTALLABLE_PACKAGES: frozenset[str] = frozenset({
    "anduinos-wallpapers-pro",
    "anduinos-offline-updater",
    "anduinos-kiosk",
})

WALLPAPER_SYNC_HELPER = Path("/usr/libexec/anduinos-wallpapers-pro/sync-wallpapers")
WALLPAPERS_XML_PATH = Path("/usr/share/gnome-background-properties/anduinos-pro.xml")
WALLPAPERS_DIR = Path("/usr/share/backgrounds/anduinos-pro")
OFFLINE_UPDATER_BIN = Path("/usr/bin/anduinos-offline-updater")
KIOSK_BIN = Path("/usr/bin/anduinos-kiosk")

# Generous timeouts so slow international connections downloading the ~40 MB
# Pro wallpaper package are never killed prematurely mid-transfer.
INSTALL_UPDATE_TIMEOUT_SECONDS = 180
INSTALL_APT_TIMEOUT_SECONDS = 1800
INSTALL_PRIVILEGED_TIMEOUT_SECONDS = 2100

_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".jxl", ".avif"})

CommandRunner = Callable[[Sequence[str], int], subprocess.CompletedProcess[str]]
LineCallback = Callable[[str], None]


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
    """Local read-only status of the user-facing AnduinOS 2 Pro capabilities."""

    wallpapers_ready: bool = False
    offline_updater_installed: bool = False
    recovery_ready: bool = False
    disk_encrypted: bool = False
    kiosk_installed: bool = False


@dataclass(frozen=True)
class PackageInstallResult:
    """Structured result of an allowlisted Pro package installation."""

    ok: bool
    package: str
    cancelled: bool = False
    error: str = ""


@dataclass(frozen=True)
class InstallProgressEvent:
    """Single streaming progress or log event during Pro package install."""

    phase: str = ""  # "update" | "download" | "install" | "sync" | ""
    fraction: float | None = None
    status: str = ""
    log_line: str = ""


ProgressCallback = Callable[[InstallProgressEvent], None]


def parse_install_stream_line(raw_line: str) -> InstallProgressEvent | None:
    """Parse one stderr stream line from ``license-helper install-pro-package``."""
    line = raw_line.strip()
    if not line:
        return None

    if line == "@@PHASE:update":
        return InstallProgressEvent(phase="update", fraction=None)
    if line == "@@PHASE:install":
        return InstallProgressEvent(phase="install", fraction=0.06)
    if line == "@@PHASE:sync":
        return InstallProgressEvent(phase="sync", fraction=0.96)

    if line.startswith("dlstatus:"):
        parts = line.split(":", 3)
        if len(parts) >= 4:
            try:
                pct = max(0.0, min(100.0, float(parts[2])))
            except ValueError:
                pct = 0.0
            fraction = round(0.08 + 0.72 * (pct / 100.0), 4)
            return InstallProgressEvent(
                phase="download",
                fraction=fraction,
                status=parts[3].strip(),
            )
        return None

    if line.startswith("pmstatus:"):
        parts = line.split(":", 3)
        if len(parts) >= 4:
            try:
                pct = max(0.0, min(100.0, float(parts[2])))
            except ValueError:
                pct = 0.0
            fraction = round(0.80 + 0.15 * (pct / 100.0), 4)
            return InstallProgressEvent(
                phase="install",
                fraction=fraction,
                status=parts[3].strip(),
            )
        return None

    if line.startswith(("pmerror:", "pmconffile:")):
        parts = line.split(":", 3)
        msg = parts[3].strip() if len(parts) >= 4 else line
        return InstallProgressEvent(log_line=msg)

    return InstallProgressEvent(log_line=line)


def _run_streaming(
    argv: Sequence[str],
    timeout: int,
    on_line: LineCallback | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess streaming merged stdout/stderr lines while enforcing timeout."""
    try:
        proc = subprocess.Popen(
            list(argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
        )
    except OSError as exc:
        if on_line is not None:
            on_line(str(exc))
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))

    timed_out = False

    def _kill_on_timeout() -> None:
        nonlocal timed_out
        timed_out = True
        try:
            proc.kill()
        except OSError:
            pass

    timer = threading.Timer(timeout, _kill_on_timeout)
    timer.daemon = True
    timer.start()

    collected: list[str] = []
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            if line:
                collected.append(line)
                if on_line is not None:
                    on_line(line)
        proc.wait()
    finally:
        timer.cancel()
        if proc.stdout is not None:
            proc.stdout.close()

    if timed_out:
        msg = f"Command timed out after {timeout}s"
        if on_line is not None:
            on_line(msg)
        return subprocess.CompletedProcess(list(argv), 124, "\n".join(collected), msg)

    output = "\n".join(collected)
    return subprocess.CompletedProcess(list(argv), proc.returncode, output, "")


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
    kiosk_bin: Path = KIOSK_BIN,
) -> ProEntitlements:
    """Detect local Pro feature availability with zero network or Polkit calls."""
    run = runner or _default_run
    wallpapers_ready = _wallpapers_published(wallpapers_xml, wallpapers_dir)
    offline_updater_installed = (
        offline_updater_bin.is_file()
        or _dpkg_installed("anduinos-offline-updater", run)
    )
    kiosk_installed = (
        kiosk_bin.is_file()
        or _dpkg_installed("anduinos-kiosk", run)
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
        kiosk_installed=kiosk_installed,
    )


def trigger_wallpaper_sync(
    *,
    sync_helper: Path = WALLPAPER_SYNC_HELPER,
    runner: CommandRunner | None = None,
    on_line: LineCallback | None = None,
) -> bool:
    """Run ``anduinos-wallpapers-pro`` sync helper if installed (non-fatal)."""
    if not sync_helper.is_file() or not os.access(sync_helper, os.X_OK):
        return False
    if runner is not None:
        proc = runner([str(sync_helper)], 60)
        return proc.returncode == 0
    proc = _run_streaming([str(sync_helper)], 60, on_line=on_line)
    return proc.returncode == 0


def install_pro_package_as_root(
    package: str,
    *,
    etc_dir: Path = SYSTEM_ETC_DIR,
    sync_helper: Path = WALLPAPER_SYNC_HELPER,
    runner: CommandRunner | None = None,
    license_checker: Callable[[Path], bool] | None = None,
    on_line: LineCallback | None = None,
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

    def _exec(argv: Sequence[str], timeout: int) -> subprocess.CompletedProcess[str]:
        if runner is not None:
            return runner(argv, timeout)
        return _run_streaming(argv, timeout, on_line=on_line)

    if on_line is not None:
        on_line("@@PHASE:update")
    # Refresh package index (tolerate failure only if install succeeds from cache).
    _exec(
        ["apt-get", "update", "-q", "-o", "Acquire::Retries=3"],
        INSTALL_UPDATE_TIMEOUT_SECONDS,
    )

    if on_line is not None:
        on_line("@@PHASE:install")
    install_env_cmd = [
        "env",
        "DEBIAN_FRONTEND=noninteractive",
        "apt-get",
        "install",
        "-y",
        "--no-install-recommends",
        "-o",
        "Acquire::Retries=3",
        "-o",
        "Dpkg::Progress-Fancy=0",
        "-o",
        "APT::Status-Fd=2",
        package,
    ]
    proc = _exec(install_env_cmd, INSTALL_APT_TIMEOUT_SECONDS)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "APT installation failed").strip()
        return PackageInstallResult(
            ok=False,
            package=package,
            error=detail[-400:],
        )

    if package == "anduinos-wallpapers-pro":
        if on_line is not None:
            on_line("@@PHASE:sync")
        trigger_wallpaper_sync(
            sync_helper=sync_helper,
            runner=runner,
            on_line=on_line,
        )

    return PackageInstallResult(ok=True, package=package)


def install_pro_package_privileged(
    package: str,
    *,
    helper_path: str = PRO_PACKAGE_INSTALL_HELPER,
    etc_dir: Path = SYSTEM_ETC_DIR,
    on_progress: ProgressCallback | None = None,
) -> PackageInstallResult:
    """Install an allowlisted Pro package via dedicated Polkit ``pro-package-helper``."""
    if package not in PRO_INSTALLABLE_PACKAGES:
        return PackageInstallResult(
            ok=False,
            package=package,
            error="PACKAGE_NOT_ALLOWED",
        )

    def _emit_line(line: str) -> None:
        if on_progress is None:
            return
        event = parse_install_stream_line(line)
        if event is not None:
            on_progress(event)

    if os.geteuid() == 0:
        return install_pro_package_as_root(
            package,
            etc_dir=etc_dir,
            on_line=_emit_line if on_progress is not None else None,
        )

    try:
        proc = subprocess.Popen(
            ["pkexec", helper_path, package],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            bufsize=1,
        )
    except OSError as exc:
        return PackageInstallResult(ok=False, package=package, error=str(exc))

    timed_out = False

    def _kill_on_timeout() -> None:
        nonlocal timed_out
        timed_out = True
        try:
            proc.kill()
        except OSError:
            pass

    timer = threading.Timer(INSTALL_PRIVILEGED_TIMEOUT_SECONDS, _kill_on_timeout)
    timer.daemon = True
    timer.start()

    stdout_chunks: list[str] = []

    def _read_stdout() -> None:
        assert proc.stdout is not None
        stdout_chunks.append(proc.stdout.read())

    stdout_thread = threading.Thread(target=_read_stdout, daemon=True)
    stdout_thread.start()

    stderr_lines: list[str] = []
    try:
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.rstrip("\r\n")
            if line:
                stderr_lines.append(line)
                _emit_line(line)
        proc.wait()
        stdout_thread.join(timeout=5)
    finally:
        timer.cancel()
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()

    if timed_out:
        return PackageInstallResult(
            ok=False,
            package=package,
            error="Installation timed out.",
        )

    if proc.returncode in (126, 127):
        return PackageInstallResult(
            ok=False,
            package=package,
            cancelled=True,
            error="CANCELLED",
        )

    stdout = "".join(stdout_chunks).strip()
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
    detail = ("\n".join(stderr_lines) or stdout or "Installation failed").strip()
    return PackageInstallResult(ok=False, package=package, error=detail[-400:])
