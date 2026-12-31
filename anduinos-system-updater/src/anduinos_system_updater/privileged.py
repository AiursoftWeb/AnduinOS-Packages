"""Privileged Polkit helper for `anduinos-system-updater` (ZERO GTK4 import).

Fixed, allowlisted root entry point invoked exclusively via `pkexec`:
- Enforces `euid == 0` and resets inherited environment variables.
- Allowlists exactly three operations:
  1. `upgrade`: runs `/usr/bin/apt-get -y --with-new-pkgs upgrade` (never removes packages,
     keeps `/etc/apt/apt.conf.d/` intact so `anduinos-btrfs-snapshots-manager` saves pre/post
     Btrfs snapshots automatically), queues safely on APT/dpkg POSIX locks, and streams JSONL
     progress events (`phase`, `lock_wait`, `snapshot`, `progress`, `log`, `done`).
  2. `refresh`: runs `/usr/bin/apt-get update` after queuing on APT/dpkg locks and refreshes
     the world-readable `/var/lib/anduinos-system-updater/status.json` cache.
  3. `set-unattended {on|off}`: atomically writes ONLY
     `/etc/apt/apt.conf.d/99anduinos-system-updater-unattended` without touching conffiles
     owned by `anduinos-apt-config` (`20auto-upgrades`, `52anduinos-unattended-upgrades`).
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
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
import tempfile
import time
from typing import Any

from .apt_probe import collect_system_update_status
from .environment import (
    LOCK_PATHS,
    UNATTENDED_OVERRIDE_PATH,
    get_reboot_status,
    get_unattended_upgrades_enabled,
)
from .refresh import STATUS_CACHE_PATH, write_status_cache

_SNAPSHOT_RE = re.compile(
    r"Disk Snapshots Manager package hook pre:\s+transaction\s+([0-9a-fA-F-]+)\s+is Complete"
)
_SNAPSHOT_HISTORY_DIR = pathlib.Path("/.snapshots/anduinos-btrfs-snapshots-manager/transactions/package-history")

REFRESH_STAMP_PATH = pathlib.Path("/run/anduinos-system-updater/last-refresh.stamp")
REFRESH_LOCK_PATH = pathlib.Path("/run/anduinos-system-updater/refresh.lock")
APT_LISTS_DIR = pathlib.Path("/var/lib/apt/lists")
REFRESH_COOLDOWN_SECONDS = 30
REFRESH_LOCK_TIMEOUT_SECONDS = 60
REFRESH_SUBPROCESS_TIMEOUT_SECONDS = 180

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


def probe_locked_path(lock_paths: tuple[str, ...] = LOCK_PATHS) -> tuple[str, str]:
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
    lock_paths: tuple[str, ...] = LOCK_PATHS,
    emit_fn: Any = _emit,
) -> bool:
    """Queue gracefully until all dpkg/APT locks are released (cancellable)."""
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
    """Parse one `APT::Status-Fd` record (`dlstatus:`, `pmstatus:`, `pmerror:`)."""
    parts = line.rstrip("\r\n").split(":", 3)
    if len(parts) < 4:
        return None
    kind, pkg, pct_raw, message = parts[0].strip(), parts[1].strip(), parts[2].strip(), parts[3].strip()
    try:
        raw_pct = float(pct_raw)
    except ValueError:
        raw_pct = 0.0
    clamped = max(0.0, min(100.0, raw_pct))

    if kind == "dlstatus":
        overall = 10.0 + (clamped * 0.25)  # 10% .. 35% (still cancellable before dpkg!)
        return {
            "type": "progress",
            "phase": "downloading",
            "package": "",
            "percent": round(overall, 1),
            "detail": message,
            "cancellable": True,
        }

    if kind == "pmstatus":
        overall = 35.0 + (clamped * 0.63)  # 35% .. 98% (dpkg committed — non-cancellable)
        low = message.lower()
        if "trigger" in low or "configur" in low or "setting up" in low:
            phase = "configuring"
        else:
            phase = "upgrading"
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


def write_unattended_override(
    enabled: bool,
    *,
    override_path: pathlib.Path = UNATTENDED_OVERRIDE_PATH,
) -> pathlib.Path:
    """Atomically write `99anduinos-system-updater-unattended` (`0644`) without touching other conffiles."""
    if override_path.is_symlink():
        raise ValueError(f"Refusing to write through symlink: {override_path}")
    override_path.parent.mkdir(parents=True, exist_ok=True)
    value = "1" if enabled else "0"
    content = (
        "// Managed by anduinos-system-updater.\n"
        "// Overrides 20auto-upgrades without modifying packaged conffiles.\n"
        f'APT::Periodic::Unattended-Upgrade "{value}";\n'
    )
    fd, tmp_name = tempfile.mkstemp(
        prefix=".99anduinos-unattended-",
        suffix=".tmp",
        dir=str(override_path.parent),
    )
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, override_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return override_path


def _apt_lists_non_empty(lists_dir: pathlib.Path = APT_LISTS_DIR) -> bool:
    """Return True iff `lists_dir` contains at least one non-lock package list file."""
    if not lists_dir.is_dir():
        return False
    try:
        for entry in lists_dir.iterdir():
            if entry.name == "lock" or entry.name.startswith("."):
                continue
            if not entry.is_symlink() and entry.is_file():
                return True
    except OSError:
        return False
    return False


def _is_refresh_cooldown_active(
    *,
    stamp_path: pathlib.Path = REFRESH_STAMP_PATH,
    lists_dir: pathlib.Path = APT_LISTS_DIR,
    cooldown_seconds: int = REFRESH_COOLDOWN_SECONDS,
    now_fn: Any = time.monotonic,
) -> bool:
    """Return True when root monotonic refresh stamp is fresher than `cooldown_seconds` and APT lists exist."""
    if cooldown_seconds <= 0:
        return False
    if stamp_path.is_symlink() or stamp_path.parent.is_symlink():
        return False
    if not stamp_path.is_file():
        return False
    try:
        raw = stamp_path.read_text(encoding="utf-8").strip()
        if not raw:
            return False
        last_ts = float(raw)
    except (OSError, ValueError):
        return False
    elapsed = float(now_fn()) - last_ts
    return 0.0 <= elapsed < float(cooldown_seconds) and _apt_lists_non_empty(lists_dir)


def _write_refresh_stamp(
    stamp_path: pathlib.Path = REFRESH_STAMP_PATH,
    *,
    now_fn: Any = time.monotonic,
) -> pathlib.Path:
    """Atomically persist root anti-spam monotonic refresh timestamp (`0600`) with symlink protection."""
    if stamp_path.is_symlink() or stamp_path.parent.is_symlink():
        raise ValueError(f"Refusing to write refresh stamp through symlink: {stamp_path}")
    stamp_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(stamp_path.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".last-refresh-",
        suffix=".tmp",
        dir=str(stamp_path.parent),
    )
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{float(now_fn()):.3f}\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, stamp_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return stamp_path


@contextmanager
def _acquire_refresh_mutex(
    lock_path: pathlib.Path = REFRESH_LOCK_PATH,
    *,
    timeout_seconds: int = REFRESH_LOCK_TIMEOUT_SECONDS,
    poll_interval: float = 0.2,
) -> Any:
    """Serialize concurrent `main_refresh()` calls via cross-process exclusive `flock` (anti-TOCTOU)."""
    if lock_path.parent.is_symlink() or lock_path.is_symlink():
        raise ValueError(f"Refusing to lock refresh mutex through symlink: {lock_path}")
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(lock_path.parent, 0o700)

    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(lock_path), flags, 0o600)
    locked = False
    try:
        os.fchmod(fd, 0o600)
        started = time.monotonic()
        while True:
            if _CANCELLED:
                yield False
                return
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except BlockingIOError:
                if (time.monotonic() - started) >= max(1, int(timeout_seconds)):
                    raise TimeoutError("Timed out waiting for another update check to finish.")
                time.sleep(poll_interval)
        yield True
    finally:
        if locked:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _run_apt_update_streamed(
    emit_fn: Any = _emit,
    *,
    timeout_seconds: int | None = None,
    lock_timeout_seconds: int = 120,
) -> tuple[int, str]:
    """Run `/usr/bin/apt-get update` in its own session, streaming logs with bounded timeout & killpg cleanup."""
    cmd = [
        "/usr/bin/apt-get",
        "update",
        "-o",
        f"DPkg::Lock::Timeout={max(1, int(lock_timeout_seconds))}",
        "-o",
        "Acquire::http::Timeout=15",
        "-o",
        "Acquire::https::Timeout=15",
        "-o",
        "Acquire::Retries=1",
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    assert proc.stdout is not None
    out_fd = proc.stdout.fileno()
    os.set_blocking(out_fd, False)

    def _signal_pg(sig: int) -> None:
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            try:
                proc.send_signal(sig)
            except ProcessLookupError:
                pass

    sel = selectors.DefaultSelector()
    sel.register(out_fd, selectors.EVENT_READ)

    buf = b""
    error_lines: list[str] = []
    started = time.monotonic()
    timed_out = False
    term_sent = False
    kill_sent = False
    term_at = 0.0

    try:
        while sel.get_map():
            now = time.monotonic()
            if _CANCELLED and not term_sent:
                _signal_pg(signal.SIGTERM)
                term_sent = True
                term_at = now
            if timeout_seconds is not None and not timed_out and (now - started) >= timeout_seconds:
                timed_out = True
                if not term_sent:
                    _signal_pg(signal.SIGTERM)
                    term_sent = True
                    term_at = now
            if term_sent and not kill_sent and (now - term_at) >= 3.0:
                _signal_pg(signal.SIGKILL)
                kill_sent = True
            if term_sent and proc.poll() is not None and (now - term_at) >= 5.0:
                break

            events = sel.select(timeout=0.25)
            for key, _mask in events:
                try:
                    chunk = os.read(key.fd, 4096)
                except BlockingIOError:
                    continue
                if not chunk:
                    sel.unregister(key.fd)
                    continue
                buf += chunk
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    if b"\r" in raw_line:
                        raw_line = raw_line.rsplit(b"\r", 1)[-1]
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    emit_fn({"type": "log", "line": line})
                    if line.startswith("E:"):
                        error_lines.append(line[2:].strip())
        if buf:
            line = buf.decode("utf-8", errors="replace").strip()
            if line:
                emit_fn({"type": "log", "line": line})
                if line.startswith("E:"):
                    error_lines.append(line[2:].strip())
    finally:
        if term_sent:
            _signal_pg(signal.SIGKILL)
        sel.close()
        proc.stdout.close()

    try:
        rc = proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        _signal_pg(signal.SIGKILL)
        rc = proc.wait()

    if timed_out:
        return 124, f"apt-get update timed out after {timeout_seconds}s."
    err = "; ".join(dict.fromkeys(e for e in error_lines if e))[:400]
    if rc != 0 and not err:
        err = f"apt-get update exited with status {rc}."
    return rc, err


def _run_apt_upgrade_streamed(
    *,
    snapshot_before: set[pathlib.Path],
    emit_fn: Any = _emit,
) -> tuple[int, str, str]:
    """Execute `/usr/bin/apt-get -y --with-new-pkgs upgrade` multiplexing `APT::Status-Fd` & output."""
    status_r, status_w = os.pipe()
    os.set_inheritable(status_w, True)
    cmd = [
        "/usr/bin/apt-get",
        "-y",
        "--with-new-pkgs",
        "-o",
        "DPkg::Lock::Timeout=120",
        "-o",
        "DPkg::Options::=--force-confdef",
        "-o",
        "DPkg::Options::=--force-confold",
        "-o",
        f"APT::Status-Fd={status_w}",
        "upgrade",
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
                            emit_fn(parsed)
                    else:
                        emit_fn({"type": "log", "line": text})
                        m_snap = _SNAPSHOT_RE.search(text)
                        if m_snap:
                            snapshot_id = m_snap.group(1)
                            dpkg_started = True
                            emit_fn(
                                {
                                    "type": "snapshot",
                                    "transaction_id": snapshot_id,
                                    "percent": 34.0,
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
                    emit_fn(parsed)
            else:
                emit_fn({"type": "log", "line": text})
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
            emit_fn({"type": "snapshot", "transaction_id": snapshot_id, "percent": 98.0, "cancellable": False})

    err_summary = ""
    if rc != 0:
        combined = pm_errors + error_lines
        err_summary = "; ".join(dict.fromkeys(e for e in combined if e))[:500]
        if not err_summary:
            err_summary = f"APT exited with status {rc}."
    return rc, snapshot_id, err_summary


def _refresh_cached_status() -> tuple[int, int]:
    """Recompute read-only status snapshot and persist atomic `0644` cache file."""
    try:
        status = collect_system_update_status()
        write_status_cache(status, cache_path=STATUS_CACHE_PATH)
        return status.update_count, status.security_count
    except Exception:
        return 0, 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="anduinos-system-updater-helper")
    sub = parser.add_subparsers(dest="action", required=True)

    p_up = sub.add_parser("upgrade", help="Run online `apt-get upgrade -y --with-new-pkgs`.")
    p_up.add_argument("--refresh", action="store_true", help="Run `apt-get update` before upgrading.")
    p_up.add_argument("--lock-timeout", type=int, default=600)

    p_ref = sub.add_parser("refresh", help="Run `apt-get update` and refresh cached status.")
    p_ref.add_argument("--lock-timeout", type=int, default=600)

    p_un = sub.add_parser("set-unattended", help="Toggle automatic system updates override file.")
    p_un.add_argument("state", choices=("on", "off"))
    return parser


def main_refresh(
    argv: list[str] | None = None,
    *,
    stamp_path: pathlib.Path = REFRESH_STAMP_PATH,
    refresh_lock_path: pathlib.Path = REFRESH_LOCK_PATH,
    lists_dir: pathlib.Path = APT_LISTS_DIR,
    cooldown_seconds: int = REFRESH_COOLDOWN_SECONDS,
    lock_timeout_seconds: int = REFRESH_LOCK_TIMEOUT_SECONDS,
    subprocess_timeout_seconds: int = REFRESH_SUBPROCESS_TIMEOUT_SECONDS,
    now_fn: Any = time.monotonic,
) -> int:
    """Zero-argument passwordless Polkit refresh entry point (`com.anduinos.SystemUpdater.refresh`)."""
    global _CANCELLED
    _CANCELLED = False
    sanitize_environment()
    signal.signal(signal.SIGTERM, _on_cancel_signal)
    signal.signal(signal.SIGINT, _on_cancel_signal)

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv:
        _emit(
            {
                "type": "done",
                "ok": False,
                "returncode": 2,
                "error": "anduinos-system-updater-refresh-helper accepts no arguments.",
            }
        )
        return 2

    if os.geteuid() != 0:
        _emit({"type": "done", "ok": False, "returncode": 1, "error": "Administrator authorization is required."})
        return 1

    def _emit_throttled_refresh() -> int:
        _emit({"type": "phase", "phase": "refreshing", "percent": 50.0, "cancellable": True})
        upd_count, sec_count = _refresh_cached_status()
        reboot_req, reboot_pkgs = get_reboot_status()
        _emit(
            {
                "type": "done",
                "ok": True,
                "returncode": 0,
                "update_count": upd_count,
                "security_count": sec_count,
                "reboot_required": reboot_req,
                "reboot_packages": list(reboot_pkgs),
                "throttled": True,
                "error": "",
            }
        )
        return 0

    try:
        with _acquire_refresh_mutex(
            lock_path=refresh_lock_path,
            timeout_seconds=lock_timeout_seconds,
        ) as acquired:
            if not acquired:
                _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
                return 130

            if _is_refresh_cooldown_active(
                stamp_path=stamp_path,
                lists_dir=lists_dir,
                cooldown_seconds=cooldown_seconds,
                now_fn=now_fn,
            ):
                return _emit_throttled_refresh()

            if not wait_for_package_locks(timeout_seconds=max(1, int(lock_timeout_seconds))):
                _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
                return 130

            _emit({"type": "phase", "phase": "refreshing", "percent": 15.0, "cancellable": True})
            rc, err = _run_apt_update_streamed(
                timeout_seconds=subprocess_timeout_seconds,
                lock_timeout_seconds=lock_timeout_seconds,
            )
            if _CANCELLED and rc != 0:
                _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
                return 130
            if rc != 0:
                _emit({"type": "done", "ok": False, "returncode": rc, "error": err})
                return 1

            _write_refresh_stamp(stamp_path, now_fn=now_fn)
            upd_count, sec_count = _refresh_cached_status()
            reboot_req, reboot_pkgs = get_reboot_status()
            _emit(
                {
                    "type": "done",
                    "ok": True,
                    "returncode": 0,
                    "update_count": upd_count,
                    "security_count": sec_count,
                    "reboot_required": reboot_req,
                    "reboot_packages": list(reboot_pkgs),
                    "error": "",
                }
            )
            return 0
    except Exception as exc:
        _emit({"type": "done", "ok": False, "returncode": 1, "error": str(exc)})
        return 1


def main(argv: list[str] | None = None) -> int:
    global _CANCELLED
    _CANCELLED = False
    signal.signal(signal.SIGTERM, _on_cancel_signal)
    signal.signal(signal.SIGINT, _on_cancel_signal)

    args = build_parser().parse_args(argv)

    if os.geteuid() != 0:
        _emit({"type": "done", "ok": False, "returncode": 1, "error": "Administrator authorization is required."})
        return 1

    sanitize_environment()

    try:
        if args.action == "set-unattended":
            desired = args.state == "on"
            path = write_unattended_override(desired)
            effective = get_unattended_upgrades_enabled()
            _emit(
                {
                    "type": "done",
                    "ok": effective == desired,
                    "returncode": 0 if effective == desired else 1,
                    "unattended_enabled": effective,
                    "config_path": str(path),
                    "error": "" if effective == desired else "Unattended-Upgrade override did not take effect.",
                }
            )
            return 0 if effective == desired else 1

        if not wait_for_package_locks(timeout_seconds=max(10, int(args.lock_timeout))):
            _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
            return 130

        if args.action == "refresh":
            _emit({"type": "phase", "phase": "refreshing", "percent": 15.0, "cancellable": True})
            rc, err = _run_apt_update_streamed()
            if _CANCELLED and rc != 0:
                _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
                return 130
            if rc != 0:
                _emit({"type": "done", "ok": False, "returncode": rc, "error": err})
                return 1
            upd_count, sec_count = _refresh_cached_status()
            reboot_req, reboot_pkgs = get_reboot_status()
            _emit(
                {
                    "type": "done",
                    "ok": True,
                    "returncode": 0,
                    "update_count": upd_count,
                    "security_count": sec_count,
                    "reboot_required": reboot_req,
                    "reboot_packages": list(reboot_pkgs),
                    "error": "",
                }
            )
            return 0

        # action == "upgrade"
        if args.refresh:
            _emit({"type": "phase", "phase": "refreshing", "percent": 4.0, "cancellable": True})
            rc_u, err_u = _run_apt_update_streamed()
            if _CANCELLED and rc_u != 0:
                _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
                return 130
            if rc_u != 0:
                _emit({"type": "done", "ok": False, "returncode": rc_u, "error": err_u})
                return 1

        _emit({"type": "phase", "phase": "downloading", "percent": 10.0, "cancellable": True})
        snap_before = _snapshot_files_set()
        rc, snapshot_id, err_summary = _run_apt_upgrade_streamed(snapshot_before=snap_before)
        if _CANCELLED and rc != 0:
            _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
            return 130

        remaining, _sec = _refresh_cached_status()
        reboot_req, reboot_pkgs = get_reboot_status()
        _emit(
            {
                "type": "done",
                "ok": rc == 0,
                "returncode": rc,
                "snapshot_id": snapshot_id,
                "reboot_required": reboot_req,
                "reboot_packages": list(reboot_pkgs),
                "remaining_updates": remaining,
                "error": err_summary,
            }
        )
        return 0 if rc == 0 else 1
    except Exception as exc:
        _emit({"type": "done", "ok": False, "returncode": 1, "error": str(exc)})
        return 1
