"""Optional runtime companion probes (zero hard dependencies on companion packages)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import shutil
import subprocess
from typing import Callable

from .models import ExerunnerMatch

WhichFn = Callable[[str], str | None]
RunFn = Callable[[list[str], float], subprocess.CompletedProcess[str]]


def _default_run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@dataclass(frozen=True)
class CompanionAvailability:
    exe_runner: bool = False
    system_updater: bool = False
    apt_apps_manager: bool = False
    deb_installer: bool = False


def probe_companions(*, which: WhichFn | None = None) -> CompanionAvailability:
    """Detect optional AnduinOS Store companions at runtime without requiring them at install time."""
    resolve = shutil.which if which is None else which
    return CompanionAvailability(
        exe_runner=bool(resolve("anduinos-exe-runner")),
        system_updater=bool(resolve("anduinos-system-updater")),
        apt_apps_manager=bool(resolve("anduinos-apt-apps-manager")),
        deb_installer=bool(resolve("anduinos-deb-installer")),
    )


def query_exe_runner(
    query: str,
    *,
    limit: int = 5,
    alternatives_only: bool = True,
    timeout: float = 1.5,
    which: WhichFn | None = None,
    runner: RunFn | None = None,
) -> list[ExerunnerMatch]:
    """Query `anduinos-exe-runner --search-json` when installed; return [] silently if absent/failed."""
    q = (query or "").strip()
    if len(q) < 2:
        return []

    resolve = shutil.which if which is None else which
    exe_bin = resolve("anduinos-exe-runner")
    if not exe_bin:
        return []

    run_fn = _default_run if runner is None else runner
    # Use `--flag=value` so leading-dash Spotlight queries (e.g. `-test` / `--help`) are never misparsed as flags.
    cmd = [exe_bin, f"--search-json={q}", "--limit", str(max(1, int(limit)))]
    if alternatives_only:
        cmd.append("--alternatives-only")

    try:
        proc = run_fn(cmd, timeout)
    except Exception:
        return []
    if proc.returncode != 0 or not proc.stdout.strip():
        return []

    try:
        payload = json.loads(proc.stdout)
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return []

    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        return []

    matches: list[ExerunnerMatch] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        app_id = str(item.get("app_id") or "").strip()
        app_name = str(item.get("app_name") or "").strip()
        if not app_id or not app_name:
            continue
        matches.append(
            ExerunnerMatch(
                app_id=app_id,
                app_name=app_name,
                target=str(item.get("target") or app_name),
                template=str(item.get("template") or "native_alternative"),
                is_alternative=bool(item.get("is_alternative", True)),
                heading=str(item.get("heading") or ""),
                reason=str(item.get("reason") or ""),
                match_kind=str(item.get("match_kind") or ""),
                score=int(item.get("score") or 0),
            )
        )
    return matches
