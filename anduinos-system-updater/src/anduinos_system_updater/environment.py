"""Read-only host environment probes (metered network, battery, APT locks, reboot, Btrfs, unattended)."""

from __future__ import annotations

from collections.abc import Sequence
import fcntl
import os
import pathlib
import re
import time
import tomllib
from typing import Any, Callable

from .models import EnvironmentStatus

LOCK_PATHS: tuple[str, ...] = (
    "/var/lib/dpkg/lock-frontend",
    "/var/lib/dpkg/lock",
    "/var/lib/apt/lists/lock",
    "/var/cache/apt/archives/lock",
)

REBOOT_REQUIRED_PATH = pathlib.Path("/var/run/reboot-required")
REBOOT_REQUIRED_PKGS_PATH = pathlib.Path("/var/run/reboot-required.pkgs")
BTRFS_APT_HOOK_PATH = pathlib.Path("/usr/libexec/anduinos-btrfs-snapshots-manager-apt-hook")
BTRFS_APT_CONF_PATH = pathlib.Path("/etc/apt/apt.conf.d/90-anduinos-btrfs-snapshots-manager")
BTRFS_APT_POLICY_PATH = pathlib.Path("/etc/anduinos-btrfs-snapshots-manager/apt-snapshots.toml")
UNATTENDED_OVERRIDE_PATH = pathlib.Path("/etc/apt/apt.conf.d/99anduinos-system-updater-unattended")
APT_UPDATE_STAMP_PATH = pathlib.Path("/var/lib/apt/periodic/update-success-stamp")
APT_LISTS_DIR = pathlib.Path("/var/lib/apt/lists")
POWER_SUPPLY_DIR = pathlib.Path("/sys/class/power_supply")
PROC_LOCKS_PATH = pathlib.Path("/proc/locks")
PROC_MOUNTINFO_PATH = pathlib.Path("/proc/self/mountinfo")
PROC_MOUNTS_PATH = pathlib.Path("/proc/mounts")

_PROC_LOCK_INODE_RE = re.compile(r"^([0-9a-fA-F]+):([0-9a-fA-F]+):(\d+)$")

# NetworkManager NM_METERED enum: 0=UNKNOWN, 1=YES, 2=NO, 3=GUESS_YES, 4=GUESS_NO
_NM_METERED_VALUES: frozenset[int] = frozenset({1, 3})


def _query_nm_metered_dbus() -> int | None:
    """Query NetworkManager's `Metered` property over the system D-Bus (zero subprocesses)."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        res = bus.call_sync(
            "org.freedesktop.NetworkManager",
            "/org/freedesktop/NetworkManager",
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", ("org.freedesktop.NetworkManager", "Metered")),
            GLib.VariantType("(v)"),
            Gio.DBusCallFlags.NONE,
            1500,
            None,
        )
        unpacked = res.unpack()
        if unpacked and isinstance(unpacked[0], int):
            return int(unpacked[0])
    except Exception:
        return None
    return None


def is_metered_network(*, nm_metered_probe: Callable[[], int | None] | None = None) -> bool:
    """Return True when NetworkManager reports an explicit or guessed metered connection."""
    probe = _query_nm_metered_dbus if nm_metered_probe is None else nm_metered_probe
    try:
        val = probe()
    except Exception:
        return False
    return val in _NM_METERED_VALUES


def probe_battery_state(
    *,
    power_supply_dir: pathlib.Path = POWER_SUPPLY_DIR,
    low_threshold: int = 20,
) -> tuple[bool, int | None]:
    """Inspect `/sys/class/power_supply` for discharging low battery (returns `(is_low, pct)`)."""
    if not power_supply_dir.is_dir():
        return False, None

    ac_online = False
    discharging_caps: list[int] = []
    all_caps: list[int] = []

    try:
        entries = sorted(power_supply_dir.iterdir())
    except OSError:
        return False, None

    for dev in entries:
        if not dev.is_dir():
            continue
        try:
            ptype = (dev / "type").read_text(encoding="utf-8", errors="ignore").strip().lower()
        except OSError:
            continue

        if ptype == "mains":
            try:
                if (dev / "online").read_text(encoding="utf-8", errors="ignore").strip() == "1":
                    ac_online = True
            except OSError:
                pass
        elif ptype == "battery":
            try:
                status = (dev / "status").read_text(encoding="utf-8", errors="ignore").strip().lower()
                cap_raw = (dev / "capacity").read_text(encoding="utf-8", errors="ignore").strip()
                cap = max(0, min(100, int(cap_raw)))
            except (OSError, ValueError):
                continue
            all_caps.append(cap)
            if status == "discharging":
                discharging_caps.append(cap)

    if not all_caps:
        return False, None
    avg_pct = round(sum(all_caps) / len(all_caps))
    if ac_online or not discharging_caps:
        return False, avg_pct
    lowest = min(discharging_caps)
    return (lowest <= low_threshold), lowest


def _parse_proc_locks_inodes(proc_locks_path: pathlib.Path) -> set[tuple[int, int, int]]:
    """Parse `(major, minor, inode)` tuples currently holding locks in `/proc/locks`."""
    held: set[tuple[int, int, int]] = set()
    try:
        content = proc_locks_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return held
    for line in content.splitlines():
        for token in line.split():
            m = _PROC_LOCK_INODE_RE.match(token)
            if m:
                held.add((int(m.group(1), 16), int(m.group(2), 16), int(m.group(3))))
                break
    return held


def _parse_mountinfo_superblocks(mountinfo_path: pathlib.Path) -> list[tuple[str, tuple[int, int]]]:
    """Return `(mount_point, (sb_major, sb_minor))` from `/proc/self/mountinfo`, longest-first.

    On Btrfs subvolumes, `os.stat().st_dev` reports the subvolume's anonymous device (e.g. `0:37`)
    whereas `/proc/locks` records `inode->i_sb->s_dev` (e.g. `0:35`), which matches field 3 of
    `/proc/self/mountinfo`.
    """
    entries: list[tuple[str, tuple[int, int]]] = []
    try:
        content = mountinfo_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return entries
    for line in content.splitlines():
        parts = line.split()
        if len(parts) < 5 or ":" not in parts[2]:
            continue
        maj_s, min_s = parts[2].split(":", 1)
        try:
            dev = (int(maj_s), int(min_s))
        except ValueError:
            continue
        mount_point = parts[4].replace("\\040", " ")
        entries.append((mount_point, dev))
    entries.sort(key=lambda item: len(item[0]), reverse=True)
    return entries


def _mount_superblock_for_path(
    real_path: str,
    mount_superblocks: Sequence[tuple[str, tuple[int, int]]],
) -> tuple[int, int] | None:
    for mount_point, dev in mount_superblocks:
        if mount_point == "/" or real_path == mount_point or real_path.startswith(mount_point + "/"):
            return dev
    return None


def is_apt_busy(
    *,
    lock_paths: Sequence[str] = LOCK_PATHS,
    proc_locks_path: pathlib.Path = PROC_LOCKS_PATH,
    proc_mountinfo_path: pathlib.Path = PROC_MOUNTINFO_PATH,
) -> bool:
    """Detect active dpkg/APT locks without blocking (works cleanly for both root and non-root)."""
    # 1. Fast non-root-safe `/proc/locks` inode match (dpkg lock files are 0640 root:root)
    mount_superblocks = _parse_mountinfo_superblocks(proc_mountinfo_path)
    target_inodes: set[tuple[int, int, int]] = set()
    for raw_path in lock_paths:
        try:
            st = os.stat(raw_path)
            target_inodes.add((os.major(st.st_dev), os.minor(st.st_dev), st.st_ino))
            sb_dev = _mount_superblock_for_path(os.path.realpath(raw_path), mount_superblocks)
            if sb_dev is not None:
                target_inodes.add((sb_dev[0], sb_dev[1], st.st_ino))
        except OSError:
            continue

    if target_inodes and proc_locks_path.is_file():
        if target_inodes & _parse_proc_locks_inodes(proc_locks_path):
            return True

    # 2. If running with write access (e.g. root or unit-test tempdir), confirm via non-blocking fcntl
    for raw_path in lock_paths:
        if not os.path.exists(raw_path):
            continue
        fd = -1
        try:
            fd = os.open(raw_path, os.O_RDWR)
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            finally:
                try:
                    fcntl.lockf(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        except PermissionError:
            continue
        except OSError:
            continue
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
    return False


def get_reboot_status(
    *,
    flag_path: pathlib.Path = REBOOT_REQUIRED_PATH,
    pkgs_path: pathlib.Path = REBOOT_REQUIRED_PKGS_PATH,
) -> tuple[bool, tuple[str, ...]]:
    """Read `/var/run/reboot-required` and deduplicated `/var/run/reboot-required.pkgs`."""
    if not flag_path.exists():
        return False, ()
    pkgs: list[str] = []
    seen: set[str] = set()
    if pkgs_path.is_file():
        try:
            for line in pkgs_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                name = line.strip()
                if name and name not in seen:
                    seen.add(name)
                    pkgs.append(name)
        except OSError:
            pass
    return True, tuple(sorted(pkgs))


def is_btrfs_snapshots_active(
    *,
    hook_path: pathlib.Path = BTRFS_APT_HOOK_PATH,
    apt_conf_path: pathlib.Path = BTRFS_APT_CONF_PATH,
    policy_path: pathlib.Path = BTRFS_APT_POLICY_PATH,
    proc_mounts_path: pathlib.Path = PROC_MOUNTS_PATH,
) -> bool:
    """Return True when Btrfs pre-upgrade APT snapshots are installed, configured, enabled, and `/` is Btrfs."""
    if not (hook_path.is_file() and os.access(hook_path, os.X_OK)):
        return False

    # Verify APT hook configuration is present and has an active Pre-Invoke entry.
    if not apt_conf_path.is_file():
        return False
    try:
        conf_lines = apt_conf_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return False
    has_active_pre_invoke = any(
        "Pre-Invoke" in line and "anduinos-btrfs-snapshots-manager-apt-hook" in line
        for raw in conf_lines
        for line in (raw.strip(),)
        if line and not line.startswith(("//", "#"))
    )
    if not has_active_pre_invoke:
        return False

    # Respect user's explicit snapshot_before toggle in apt-snapshots.toml.
    if policy_path.is_file():
        try:
            data = tomllib.loads(policy_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        apt_table = data.get("apt")
        if not isinstance(apt_table, dict):
            return False
        snapshot_before = apt_table.get("snapshot_before", True)
        if not isinstance(snapshot_before, bool) or not snapshot_before:
            return False

    try:
        mounts = proc_mounts_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    last_root_fs: str | None = None
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "/":
            last_root_fs = parts[2].lower()
    return last_root_fs == "btrfs"


def get_unattended_upgrades_enabled(
    *,
    apt_conf_dir: pathlib.Path | None = None,
    apt_conf_file: pathlib.Path | None = None,
) -> bool:
    """Evaluate effective `APT::Periodic::Unattended-Upgrade` across `/etc/apt/apt.conf.d/`."""
    try:
        import apt_pkg

        cfg = apt_pkg.Configuration()
        conf_file = pathlib.Path("/etc/apt/apt.conf") if (apt_conf_dir is None and apt_conf_file is None) else apt_conf_file
        if conf_file is not None and conf_file.is_file():
            try:
                apt_pkg.read_config_file(cfg, str(conf_file))
            except Exception:
                pass
        conf_dir = pathlib.Path("/etc/apt/apt.conf.d") if apt_conf_dir is None else apt_conf_dir
        if conf_dir.is_dir():
            apt_pkg.read_config_dir(cfg, str(conf_dir))
        return cfg.find_i("APT::Periodic::Unattended-Upgrade", 0) > 0
    except Exception:
        return False


def get_last_refresh_timestamp(
    *,
    stamp_path: pathlib.Path = APT_UPDATE_STAMP_PATH,
    lists_dir: pathlib.Path = APT_LISTS_DIR,
) -> int:
    """Return the newest Unix timestamp of APT package-list refresh (0 if unknown)."""
    newest = 0
    try:
        if stamp_path.is_file():
            newest = max(newest, int(stamp_path.stat().st_mtime))
    except OSError:
        pass
    try:
        if lists_dir.is_dir():
            for entry in lists_dir.iterdir():
                if entry.name in ("lock", "partial", "auxfiles"):
                    continue
                try:
                    if entry.is_file():
                        newest = max(newest, int(entry.stat().st_mtime))
                except OSError:
                    continue
    except OSError:
        pass
    return newest


def collect_environment_status(
    *,
    nm_metered_probe: Callable[[], int | None] | None = None,
    power_supply_dir: pathlib.Path = POWER_SUPPLY_DIR,
    lock_paths: Sequence[str] = LOCK_PATHS,
    proc_locks_path: pathlib.Path = PROC_LOCKS_PATH,
    reboot_flag_path: pathlib.Path = REBOOT_REQUIRED_PATH,
    reboot_pkgs_path: pathlib.Path = REBOOT_REQUIRED_PKGS_PATH,
    btrfs_hook_path: pathlib.Path = BTRFS_APT_HOOK_PATH,
    btrfs_apt_conf_path: pathlib.Path | None = None,
    btrfs_policy_path: pathlib.Path = BTRFS_APT_POLICY_PATH,
    proc_mounts_path: pathlib.Path = PROC_MOUNTS_PATH,
    apt_conf_dir: pathlib.Path | None = None,
    stamp_path: pathlib.Path = APT_UPDATE_STAMP_PATH,
    lists_dir: pathlib.Path = APT_LISTS_DIR,
) -> EnvironmentStatus:
    """Collect all read-only host environment guards in one snapshot."""
    low_batt, batt_pct = probe_battery_state(power_supply_dir=power_supply_dir)
    reboot_req, reboot_pkgs = get_reboot_status(flag_path=reboot_flag_path, pkgs_path=reboot_pkgs_path)
    effective_btrfs_apt_conf = (
        btrfs_apt_conf_path
        if btrfs_apt_conf_path is not None
        else (
            apt_conf_dir / BTRFS_APT_CONF_PATH.name
            if apt_conf_dir is not None
            else BTRFS_APT_CONF_PATH
        )
    )
    return EnvironmentStatus(
        on_metered_network=is_metered_network(nm_metered_probe=nm_metered_probe),
        low_battery=low_batt,
        battery_percent=batt_pct,
        apt_busy=is_apt_busy(lock_paths=lock_paths, proc_locks_path=proc_locks_path),
        reboot_required=reboot_req,
        reboot_packages=reboot_pkgs,
        btrfs_snapshots_active=is_btrfs_snapshots_active(
            hook_path=btrfs_hook_path,
            apt_conf_path=effective_btrfs_apt_conf,
            policy_path=btrfs_policy_path,
            proc_mounts_path=proc_mounts_path,
        ),
        unattended_enabled=get_unattended_upgrades_enabled(apt_conf_dir=apt_conf_dir),
        last_refresh_timestamp=get_last_refresh_timestamp(stamp_path=stamp_path, lists_dir=lists_dir),
    )


def now_unix() -> int:
    return int(time.time())
