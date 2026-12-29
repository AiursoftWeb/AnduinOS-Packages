"""Periodic root APT index refresh runner (`anduinos-system-updater --refresh-cache`)."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import tempfile
from typing import Any, Callable

from .apt_probe import collect_system_update_status
from .environment import collect_environment_status, now_unix
from .models import EnvironmentStatus, SystemUpdateStatus

STATUS_CACHE_PATH = pathlib.Path("/var/lib/anduinos-system-updater/status.json")
DEFAULT_FRESHNESS_SECONDS = 4 * 3600

RunFn = Callable[[list[str], dict[str, str], float], subprocess.CompletedProcess[str]]


def _default_run(cmd: list[str], env: dict[str, str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
        check=False,
    )


def _sanitized_apt_env() -> dict[str, str]:
    return {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": "/root",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "DEBIAN_FRONTEND": "noninteractive",
    }


def write_status_cache(status: SystemUpdateStatus, *, cache_path: pathlib.Path = STATUS_CACHE_PATH) -> None:
    """Atomically write world-readable `0644` cached update status JSON."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(status.to_dict(), ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".status-", suffix=".tmp", dir=str(cache_path.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, cache_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def run_refresh_cache(
    *,
    force: bool = False,
    freshness_seconds: int = DEFAULT_FRESHNESS_SECONDS,
    euid: int | None = None,
    env_probe: Callable[[], EnvironmentStatus] | None = None,
    status_collector: Callable[[EnvironmentStatus], SystemUpdateStatus] | None = None,
    runner: RunFn | None = None,
    cache_path: pathlib.Path = STATUS_CACHE_PATH,
    now_fn: Callable[[], int] = now_unix,
) -> dict[str, Any]:
    """Execute guarded APT index refresh (respects root, metered network, low battery, freshness, locks)."""
    uid = os.geteuid() if euid is None else euid
    if uid != 0:
        return {"action": "error", "reason": "root_required", "returncode": 1}

    env = collect_environment_status() if env_probe is None else env_probe()
    now_ts = now_fn()

    if not force:
        if env.on_metered_network:
            return {"action": "skipped", "reason": "metered_network", "returncode": 0}
        if env.low_battery:
            return {"action": "skipped", "reason": "low_battery", "returncode": 0}
        if env.last_refresh_timestamp > 0 and (now_ts - env.last_refresh_timestamp) < freshness_seconds:
            return {
                "action": "skipped",
                "reason": "fresh_cache",
                "age_seconds": now_ts - env.last_refresh_timestamp,
                "returncode": 0,
            }

    if env.apt_busy:
        return {"action": "skipped", "reason": "apt_busy", "returncode": 0}

    run_fn = _default_run if runner is None else runner
    cmd = [
        "/usr/bin/apt-get",
        "update",
        "-o",
        "Acquire::http::Timeout=15",
        "-o",
        "Acquire::https::Timeout=15",
        "-o",
        "Acquire::Retries=1",
    ]
    try:
        proc = run_fn(cmd, _sanitized_apt_env(), 120.0)
    except Exception as exc:
        return {"action": "error", "reason": f"apt_update_failed: {exc}", "returncode": 1}

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        msg = detail[-1] if detail else f"exit {proc.returncode}"
        return {"action": "error", "reason": msg, "returncode": proc.returncode}

    # Refresh read-only status snapshot after successful update
    collector = (
        (lambda e: collect_system_update_status(env_status=e))
        if status_collector is None
        else status_collector
    )
    post_env = collect_environment_status() if env_probe is None else env_probe()
    status = collector(post_env)
    try:
        write_status_cache(status, cache_path=cache_path)
    except OSError:
        pass

    return {
        "action": "refreshed",
        "reason": "ok",
        "update_count": status.update_count,
        "security_count": status.security_count,
        "reboot_required": status.environment.reboot_required,
        "returncode": 0,
    }
