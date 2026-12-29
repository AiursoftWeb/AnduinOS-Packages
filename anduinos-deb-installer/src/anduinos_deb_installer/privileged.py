"""Privileged Polkit helper for `anduinos-deb-installer` (ZERO GTK4 import).

Fixed, allowlisted root entry point invoked exclusively via `pkexec`:
- Enforces `euid == 0` and sanitizes all inherited environment variables.
- Verifies `.deb` SHA-256 while streaming into a root-owned `_apt`-readable staging dir
  (eliminating TOCTOU file swaps and `0700` home-directory permission warnings).
- Queues gracefully on POSIX dpkg/APT locks while streaming structured JSON progress
  events (`lock_wait`, `phase`, `snapshot`, `progress`, `log`, `done`) over stdout.
- Executes native `/usr/bin/apt-get` with host `/etc/apt/apt.conf.d/` hooks intact so
  `anduinos-btrfs-snapshots-manager` automatically saves pre/post Btrfs snapshots.
- Enforces anti-self-destruct Essential/Protected guards on package removal.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import hmac
import json
import os
import pathlib
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any

_PKG_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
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

PROTECTED_CORE_PACKAGES: frozenset[str] = frozenset(
    {
        "apt",
        "base-files",
        "bash",
        "coreutils",
        "dpkg",
        "libc6",
        "systemd",
        "systemd-sysv",
        "anduinos-appstore",
        "anduinos-btrfs-snapshots-manager",
        "anduinos-control-panel",
        "anduinos-core-system",
        "anduinos-deb-installer",
        "anduinos-desktop",
        "anduinos-desktop-core",
        "anduinos-oobe",
        "anduinos-session",
        "anduinos-store",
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


def validate_sha256(digest: str) -> str:
    cleaned = (digest or "").strip().lower()
    if not _SHA256_RE.fullmatch(cleaned):
        raise ValueError("Expected SHA-256 digest must be 64 hexadecimal characters.")
    return cleaned


def stage_verified_deb(deb_path: pathlib.Path, expected_sha256: str) -> tuple[pathlib.Path, pathlib.Path]:
    """Copy a regular `.deb` file into a root-owned `_apt`-readable dir while verifying SHA-256."""
    expected = validate_sha256(expected_sha256)
    resolved = deb_path.resolve()
    # O_NONBLOCK prevents indefinite hangs if a caller supplies a FIFO/named pipe.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(str(resolved), flags)
    stage_dir: pathlib.Path | None = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Target path is not a regular .deb file.")
        if st.st_size <= 0:
            raise ValueError("Target .deb file is empty.")
        os.set_blocking(fd, True)

        stage_dir = pathlib.Path(tempfile.mkdtemp(prefix="anduinos-deb-installer-"))
        os.chmod(stage_dir, 0o755)
        staged_file = stage_dir / "package.deb"

        hasher = hashlib.sha256()
        with os.fdopen(fd, "rb") as src, staged_file.open("wb") as dst:
            fd = -1  # Ownership transferred to os.fdopen
            while True:
                chunk = src.read(262144)
                if not chunk:
                    break
                hasher.update(chunk)
                dst.write(chunk)

        actual = hasher.hexdigest().lower()
        if not hmac.compare_digest(actual, expected):
            raise ValueError(
                "Package file changed on disk since inspection (SHA-256 mismatch). "
                "Please reopen the .deb file and try again."
            )
        os.chmod(staged_file, 0o644)
        return stage_dir, staged_file
    except Exception:
        if fd >= 0:
            os.close(fd)
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
        raise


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
    """Queue gracefully until all dpkg/APT locks are released.

    Returns `True` when locks are free, or `False` if cancelled via SIGTERM before acquiring.
    Raises `TimeoutError` if locks stay held past `timeout_seconds`.
    """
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
        overall = 5.0 + (clamped * 0.30)  # 5% .. 35%
        return {
            "type": "progress",
            "phase": "downloading",
            "package": pkg,
            "percent": round(overall, 1),
            "detail": message,
            "cancellable": True,
        }
    if kind == "pmstatus":
        overall = 35.0 + (clamped * 0.63)  # 35% .. 98%
        low = message.lower()
        if "remov" in low or "purg" in low:
            phase = "removing"
        elif "configur" in low or "trigger" in low or "setting up" in low:
            phase = "configuring"
        else:
            phase = "installing"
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


def detect_launchable_desktop(package_name: str) -> str:
    """Return the first launchable `.desktop` ID installed by `package_name`, or `""`."""
    try:
        proc = subprocess.run(
            ["/usr/bin/dpkg", "-L", package_name],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError:
        return ""
    if proc.returncode != 0:
        return ""

    candidates: list[pathlib.Path] = []
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        if line.startswith("/usr/share/applications/") and line.endswith(".desktop"):
            p = pathlib.Path(line)
            if p.is_file():
                candidates.append(p)

    for desktop in sorted(candidates):
        try:
            content = desktop.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        in_main = False
        is_app = False
        no_display = False
        hidden = False
        has_exec = False
        for ln in content.splitlines():
            s = ln.strip()
            if s.startswith("[") and s.endswith("]"):
                in_main = s == "[Desktop Entry]"
                continue
            if not in_main or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k == "Type" and v == "Application":
                is_app = True
            elif k == "NoDisplay" and v.lower() == "true":
                no_display = True
            elif k == "Hidden" and v.lower() == "true":
                hidden = True
            elif k == "Exec" and v:
                has_exec = True
        if is_app and has_exec and not no_display and not hidden:
            return desktop.name
    return ""


def _guard_safe_removal(pkg_name: str) -> None:
    """Refuse to remove Essential, Protected, or critical AnduinOS desktop packages."""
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
            ["/usr/bin/apt-get", "-s", "remove", pkg_name],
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


def _extract_deb_package_name(deb_file: pathlib.Path) -> str:
    try:
        proc = subprocess.run(
            ["/usr/bin/dpkg-deb", "-f", str(deb_file), "Package"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return proc.stdout.strip()
    except OSError:
        return ""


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
                                    "percent": 34.0,
                                    "cancellable": False,
                                }
                            )
                        elif text.startswith("E:"):
                            error_lines.append(text[2:].strip())
        # Flush trailing partial buffers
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

    parser = argparse.ArgumentParser(prog="anduinos-deb-installer-helper")
    sub = parser.add_subparsers(dest="action", required=True)

    p_inst = sub.add_parser("install")
    p_inst.add_argument("deb_path", type=pathlib.Path)
    p_inst.add_argument("--expected-sha256", required=True)
    p_inst.add_argument("--allow-downgrade", action="store_true")
    p_inst.add_argument("--reinstall", action="store_true")
    p_inst.add_argument("--lock-timeout", type=int, default=600)

    p_rem = sub.add_parser("remove")
    p_rem.add_argument("package_name")
    p_rem.add_argument("--lock-timeout", type=int, default=600)

    args = parser.parse_args(argv)

    if os.geteuid() != 0:
        _emit({"type": "done", "ok": False, "returncode": 1, "error": "Administrator authorization is required."})
        return 1

    sanitize_environment()
    stage_dir: pathlib.Path | None = None

    try:
        if args.action == "install":
            _emit({"type": "phase", "phase": "verifying", "percent": 2.0, "cancellable": True})
            stage_dir, staged_deb = stage_verified_deb(args.deb_path, args.expected_sha256)
            pkg_name = _extract_deb_package_name(staged_deb)

            if not wait_for_package_locks(timeout_seconds=max(10, args.lock_timeout)):
                _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
                return 130

            snap_before = _snapshot_files_set()
            apt_args = ["install"]
            if args.allow_downgrade:
                apt_args.append("--allow-downgrades")
            if args.reinstall:
                apt_args.append("--reinstall")
            apt_args.append(str(staged_deb))

            rc, snapshot_id, err_summary = _run_apt_streamed(apt_args, snapshot_before=snap_before)
            if _CANCELLED and rc != 0:
                _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
                return 130

            launch_desktop = detect_launchable_desktop(pkg_name) if rc == 0 and pkg_name else ""
            _emit(
                {
                    "type": "done",
                    "ok": rc == 0,
                    "returncode": rc,
                    "package": pkg_name,
                    "snapshot_id": snapshot_id,
                    "launch_desktop": launch_desktop,
                    "error": err_summary,
                }
            )
            return 0 if rc == 0 else 1

        # action == "remove"
        pkg_name = validate_package_name(args.package_name)
        _emit({"type": "phase", "phase": "verifying", "percent": 2.0, "cancellable": True})
        _guard_safe_removal(pkg_name)

        if not wait_for_package_locks(timeout_seconds=max(10, args.lock_timeout)):
            _emit({"type": "done", "ok": False, "cancelled": True, "returncode": 130, "error": ""})
            return 130

        snap_before = _snapshot_files_set()
        rc, snapshot_id, err_summary = _run_apt_streamed(["remove", pkg_name], snapshot_before=snap_before)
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
                "launch_desktop": "",
                "error": err_summary,
            }
        )
        return 0 if rc == 0 else 1
    except Exception as exc:
        _emit({"type": "done", "ok": False, "returncode": 1, "error": str(exc)})
        return 1
    finally:
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
