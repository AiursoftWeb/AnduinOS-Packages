"""Privileged Polkit helper for `anduinos-apt-apps-manager` (ZERO GTK4 import).

Fixed, allowlisted root entry point invoked exclusively via `pkexec`:
- Enforces `euid == 0` and sanitizes all inherited environment variables.
- Strictly validates Debian package names and refuses to remove Essential, Important,
  or core AnduinOS / GNOME desktop packages (including transitive reverse-dependencies).
- Queues gracefully on POSIX dpkg/APT locks while streaming structured JSON progress
  events (`phase`, `lock_wait`, `snapshot`, `progress`, `log`, `done`) over stdout.
- Executes native `/usr/bin/apt-get remove -- <pkg>` with host `/etc/apt/apt.conf.d/`
  hooks intact so `anduinos-btrfs-snapshots-manager` saves pre/post Btrfs snapshots.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import pathlib
import re
import selectors
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from typing import Any

_PKG_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
_SNAPSHOT_RE = re.compile(
    r"Disk Snapshots Manager package hook pre:\s+transaction\s+([0-9a-fA-F-]+)\s+is Complete"
)

_LOCK_PATHS: tuple[str, ...] = (
    "/var/lib/dpkg/lock-frontend",
    "/var/lib/dpkg/lock",
    "/var/lib/apt/lists/lock",
    "/var/cache/apt/archives/lock",
)

_SNAPSHOT_HISTORY_DIR = pathlib.Path("/.snapshots/anduinos-btrfs-snapshots-manager/transactions/package-history")
BTRFS_APT_HOOK_PATH = pathlib.Path("/usr/libexec/anduinos-btrfs-snapshots-manager-apt-hook")
BTRFS_APT_CONF_PATH = pathlib.Path("/etc/apt/apt.conf.d/90-anduinos-btrfs-snapshots-manager")
BTRFS_APT_POLICY_PATH = pathlib.Path("/etc/anduinos-btrfs-snapshots-manager/apt-snapshots.toml")
PROC_MOUNTS_PATH = pathlib.Path("/proc/mounts")


def is_btrfs_snapshots_active(
    *,
    hook_path: pathlib.Path = BTRFS_APT_HOOK_PATH,
    apt_conf_path: pathlib.Path = BTRFS_APT_CONF_PATH,
    policy_path: pathlib.Path = BTRFS_APT_POLICY_PATH,
    proc_mounts_path: pathlib.Path = PROC_MOUNTS_PATH,
) -> bool:
    """Return True when Btrfs pre-APT snapshots are installed, configured, enabled, and `/` is Btrfs."""
    if not (hook_path.is_file() and os.access(hook_path, os.X_OK)):
        return False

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

PROTECTED_CORE_PACKAGES: frozenset[str] = frozenset(
    {
        # Low-level Debian/Ubuntu system essentials
        "apt",
        "base-files",
        "bash",
        "coreutils",
        "dpkg",
        "libc6",
        "systemd",
        "systemd-sysv",
        "ubuntu-desktop",
        "ubuntu-desktop-minimal",
        "ubuntu-minimal",
        # Core GNOME desktop shell, login, file manager, and settings
        "gdm3",
        "gnome-control-center",
        "gnome-session",
        "gnome-shell",
        "nautilus",
        # Core AnduinOS desktop, system management, and App Center ecosystem
        "anduinos-about",
        "anduinos-appearance",
        "anduinos-appstore",
        "anduinos-apt-apps-manager",
        "anduinos-btrfs-snapshots-manager",
        "anduinos-core-system",
        "anduinos-deb-installer",
        "anduinos-desktop",
        "anduinos-desktop-core",
        "anduinos-driver-center",
        "anduinos-offline-updater",
        "anduinos-session",
        "anduinos-app-center",
        "anduinos-system-updater",
    }
)

_CANCELLED = False


def _on_cancel_signal(_signum: int, _frame: Any) -> None:
    global _CANCELLED
    _CANCELLED = True


def _emit(event: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def sanitize_environment() -> None:
    """Reset inherited caller environment to a minimal root-safe baseline."""
    os.environ.clear()
    os.environ.update(
        {
            "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
            "HOME": "/root",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "DEBIAN_FRONTEND": "noninteractive",
            "APT_LISTCHANGES_FRONTEND": "none",
            "NEEDRESTART_MODE": "a",
        }
    )
    os.umask(0o022)


def validate_package_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not _PKG_NAME_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid Debian package name: {name!r}")
    return cleaned


def _find_lock_holder(lock_path: str) -> str:
    """Best-effort identification of the process currently holding a lock file."""
    fuser = shutil.which("fuser")
    if fuser:
        try:
            proc = subprocess.run([fuser, lock_path], capture_output=True, text=True, timeout=2, check=False)
            pids = [tok.strip() for tok in proc.stdout.split() if tok.strip().isdigit()]
            for pid in pids:
                if int(pid) == os.getpid():
                    continue
                comm = pathlib.Path(f"/proc/{pid}/comm")
                if comm.is_file():
                    name = comm.read_text(encoding="utf-8", errors="replace").strip()
                    if name:
                        return f"{name} (PID {pid})"
                return f"PID {pid}"
        except Exception:
            pass
    return ""


def probe_locked_path(lock_paths: tuple[str, ...] = _LOCK_PATHS) -> tuple[str, str]:
    """Return `(locked_path, holder_desc)` if any APT/dpkg POSIX lock is currently held."""
    for raw_path in lock_paths:
        p = pathlib.Path(raw_path)
        if not p.exists():
            continue
        try:
            fd = os.open(str(p), os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
        except OSError:
            continue
        try:
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return raw_path, _find_lock_holder(raw_path)
            else:
                fcntl.lockf(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    return "", ""


def wait_for_package_locks(
    *,
    timeout_seconds: int = 600,
    poll_interval: float = 0.5,
    lock_paths: tuple[str, ...] = _LOCK_PATHS,
    emit_fn: Any = _emit,
) -> bool:
    """Queue gracefully until all dpkg/APT locks are released."""
    started = time.monotonic()
    last_emit = -1.0
    while True:
        if _CANCELLED:
            return False
        locked, holder = probe_locked_path(lock_paths)
        if not locked:
            return True
        elapsed = int(time.monotonic() - started)
        if elapsed >= timeout_seconds:
            detail = f" ({holder})" if holder else ""
            raise TimeoutError(f"Timed out waiting for another package manager{detail} to finish.")
        now = time.monotonic()
        if last_emit < 0 or (now - last_emit) >= 1.0:
            emit_fn(
                {
                    "type": "lock_wait",
                    "lock_path": locked,
                    "holder": holder,
                    "elapsed": elapsed,
                    "cancellable": True,
                }
            )
            last_emit = now
        time.sleep(poll_interval)


def parse_apt_status_line(line: str) -> dict[str, Any] | None:
    """Parse one `APT::Status-Fd` record (`pmstatus:`, `pmerror:`)."""
    parts = line.rstrip("\r\n").split(":", 3)
    if len(parts) < 4:
        return None
    kind, pkg, pct_raw, message = parts[0].strip(), parts[1].strip(), parts[2].strip(), parts[3].strip()
    try:
        raw_pct = float(pct_raw)
    except ValueError:
        raw_pct = 0.0
    clamped = max(0.0, min(100.0, raw_pct))

    if kind == "pmstatus":
        overall = 12.0 + (clamped * 0.86)  # 12% .. 98%
        low = message.lower()
        if "trigger" in low or "configur" in low:
            phase = "configuring"
        else:
            phase = "removing"
        clean_pkg = "" if pkg in ("dpkg-exec", "dpkg") else pkg
        return {
            "type": "progress",
            "phase": phase,
            "package": clean_pkg,
            "percent": round(overall, 1),
            "detail": message,
            "cancellable": False,
        }
    if kind == "pmerror":
        return {
            "type": "pmerror",
            "package": pkg,
            "detail": message,
        }
    return None


def _snapshot_files_set() -> set[pathlib.Path]:
    if not _SNAPSHOT_HISTORY_DIR.is_dir():
        return set()
    try:
        return set(_SNAPSHOT_HISTORY_DIR.glob("*.json"))
    except OSError:
        return set()


def _detect_new_snapshot_id(before: set[pathlib.Path]) -> str:
    after = _snapshot_files_set()
    for p in sorted(after - before, reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            tx_id = str(data.get("id") or data.get("pre_deployment_id") or p.stem)
            if tx_id and not data.get("failure"):
                return tx_id
        except Exception:
            continue
    return ""


def _guard_safe_removal(pkg_name: str) -> None:
    """Refuse to remove Essential, Important, or core AnduinOS/GNOME desktop packages."""
    if pkg_name in PROTECTED_CORE_PACKAGES:
        raise ValueError(f"Refusing to remove protected system package '{pkg_name}'.")

    import apt

    cache = apt.Cache()
    try:
        if pkg_name not in cache or cache[pkg_name].installed is None:
            raise ValueError(f"Package '{pkg_name}' is not currently installed.")
        pkg = cache[pkg_name]
        if pkg.essential or getattr(pkg, "is_important", False):
            raise ValueError(f"Refusing to remove essential system package '{pkg_name}'.")

        sim = subprocess.run(
            ["/usr/bin/apt-get", "-s", "remove", "--", pkg_name],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if sim.returncode != 0:
            err_lines = [ln.strip() for ln in (sim.stderr or sim.stdout).splitlines() if ln.strip().startswith("E:")]
            raise ValueError(" ".join(err_lines[:3]) or f"APT refused to remove '{pkg_name}'.")

        for line in sim.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "Remv":
                raw_name = parts[1]
                rem_name = raw_name.split(":", 1)[0]
                is_core = rem_name in PROTECTED_CORE_PACKAGES
                if not is_core:
                    for key in (raw_name, rem_name):
                        if key in cache and (cache[key].essential or getattr(cache[key], "is_important", False)):
                            is_core = True
                            break
                if is_core:
                    raise ValueError(
                        f"Cannot remove '{pkg_name}' because it would also remove protected system package '{rem_name}'."
                    )
    finally:
        cache.close()


def _run_apt_streamed(apt_args: list[str], *, snapshot_before: set[pathlib.Path]) -> tuple[int, str, str]:
    """Execute `/usr/bin/apt-get` while multiplexing `APT::Status-Fd` and stdout/stderr."""
    status_r, status_w = os.pipe()
    os.set_inheritable(status_w, True)
    cmd = [
        "/usr/bin/apt-get",
        "-y",
        "-o",
        "DPkg::Lock::Timeout=120",
        "-o",
        "DPkg::Options::=--force-confdef",
        "-o",
        "DPkg::Options::=--force-confold",
        "-o",
        f"APT::Status-Fd={status_w}",
        *apt_args,
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        pass_fds=(status_w,),
        close_fds=True,
    )
    os.close(status_w)

    os.set_blocking(status_r, False)
    assert proc.stdout is not None
    out_fd = proc.stdout.fileno()
    os.set_blocking(out_fd, False)

    sel = selectors.DefaultSelector()
    sel.register(status_r, selectors.EVENT_READ, data="status")
    sel.register(out_fd, selectors.EVENT_READ, data="out")

    buffers: dict[str, bytes] = {"status": b"", "out": b""}
    snapshot_id = ""
    error_lines: list[str] = []
    pm_errors: list[str] = []
    dpkg_started = False

    try:
        while sel.get_map():
            if _CANCELLED and not dpkg_started and proc.poll() is None:
                proc.terminate()
            events = sel.select(timeout=0.25)
            for key, _mask in events:
                tag = str(key.data)
                try:
                    chunk = os.read(key.fd, 4096)
                except BlockingIOError:
                    continue
                if not chunk:
                    sel.unregister(key.fd)
                    continue
                buffers[tag] += chunk
                while b"\n" in buffers[tag]:
                    raw_line, buffers[tag] = buffers[tag].split(b"\n", 1)
                    if b"\r" in raw_line:
                        raw_line = raw_line.rsplit(b"\r", 1)[-1]
                    text = raw_line.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    if tag == "status":
                        parsed = parse_apt_status_line(text)
                        if parsed is None:
                            continue
                        if parsed["type"] == "pmerror":
                            pm_errors.append(parsed["detail"])
                        else:
                            if not parsed.get("cancellable", True):
                                dpkg_started = True
                            _emit(parsed)
                    else:
                        _emit({"type": "log", "line": text})
                        m_snap = _SNAPSHOT_RE.search(text)
                        if m_snap:
                            snapshot_id = m_snap.group(1)
                            _emit(
                                {
                                    "type": "snapshot",
                                    "transaction_id": snapshot_id,
                                    "percent": 15.0,
                                    "cancellable": False,
                                }
                            )
                        elif text.startswith("E:"):
                            error_lines.append(text[2:].strip())
        for tag, rem in buffers.items():
            text = rem.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            if tag == "status":
                parsed = parse_apt_status_line(text)
                if parsed and parsed["type"] != "pmerror":
                    _emit(parsed)
            else:
                _emit({"type": "log", "line": text})
                if text.startswith("E:"):
                    error_lines.append(text[2:].strip())
    finally:
        sel.close()
        os.close(status_r)
        proc.stdout.close()

    rc = proc.wait()
    if not snapshot_id:
        snapshot_id = _detect_new_snapshot_id(snapshot_before)
        if snapshot_id:
            _emit({"type": "snapshot", "transaction_id": snapshot_id, "percent": 98.0, "cancellable": False})

    err_summary = ""
    if rc != 0:
        combined = pm_errors + error_lines
        err_summary = "; ".join(dict.fromkeys(e for e in combined if e))[:500]
        if not err_summary:
            err_summary = f"APT exited with status {rc}."
    return rc, snapshot_id, err_summary


def main(argv: list[str] | None = None) -> int:
    global _CANCELLED
    _CANCELLED = False
    signal.signal(signal.SIGTERM, _on_cancel_signal)
    signal.signal(signal.SIGINT, _on_cancel_signal)

    parser = argparse.ArgumentParser(prog="anduinos-apt-apps-manager-helper")
    sub = parser.add_subparsers(dest="action", required=True)

    p_rem = sub.add_parser("remove")
    p_rem.add_argument("package_name")
    p_rem.add_argument("--lock-timeout", type=int, default=600)

    args = parser.parse_args(argv)

    if os.geteuid() != 0:
        _emit({"type": "done", "ok": False, "returncode": 1, "error": "Administrator authorization is required."})
        return 1

    sanitize_environment()

    try:
        pkg_name = validate_package_name(args.package_name)
        _emit({"type": "phase", "phase": "verifying", "percent": 4.0, "cancellable": True})
        _guard_safe_removal(pkg_name)

        if not wait_for_package_locks(timeout_seconds=max(10, args.lock_timeout)):
            _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
            return 130

        snap_before = _snapshot_files_set()
        rc, snapshot_id, err_summary = _run_apt_streamed(["remove", "--", pkg_name], snapshot_before=snap_before)
        if _CANCELLED and rc != 0:
            _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
            return 130

        _emit(
            {
                "type": "done",
                "ok": rc == 0,
                "returncode": rc,
                "package": pkg_name,
                "snapshot_id": snapshot_id,
                "error": err_summary,
            }
        )
        return 0 if rc == 0 else 1
    except Exception as exc:
        _emit({"type": "done", "ok": False, "returncode": 1, "error": str(exc)})
        return 1
