"""Optional runtime companion probes (zero hard dependencies on companion packages)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import shutil
import subprocess
import threading
from typing import Any, Callable

from .models import ExerunnerMatch, SystemAppItem, SystemUpdatePackage, SystemUpdateSnapshot

WhichFn = Callable[[str], str | None]
RunFn = Callable[[list[str], float], subprocess.CompletedProcess[str]]
SpawnFn = Callable[[list[str]], Any]


def _default_run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _default_spawn(cmd: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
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


def query_system_apps(
    *,
    timeout: float = 10.0,
    which: WhichFn | None = None,
    runner: RunFn | None = None,
) -> tuple[list[SystemAppItem], bool]:
    """Query `anduinos-apt-apps-manager --list-json` (zero APT imports inside App Center)."""
    resolve = shutil.which if which is None else which
    apt_bin = resolve("anduinos-apt-apps-manager")
    if not apt_bin:
        return [], False

    run_fn = _default_run if runner is None else runner
    try:
        proc = run_fn([apt_bin, "--list-json"], timeout)
    except Exception:
        return [], False
    if proc.returncode != 0 or not proc.stdout.strip():
        return [], False

    try:
        payload = json.loads(proc.stdout)
    except (ValueError, TypeError):
        return [], False
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return [], False

    raw_apps = payload.get("apps")
    if not isinstance(raw_apps, list):
        return [], False

    items: list[SystemAppItem] = []
    for raw in raw_apps:
        if not isinstance(raw, dict):
            continue
        desktop_id = str(raw.get("desktop_id") or "").strip()
        package_name = str(raw.get("package_name") or "").strip()
        name = str(raw.get("name") or "").strip()
        if not desktop_id or not name:
            continue
        try:
            size_bytes = max(0, int(raw.get("installed_size_bytes") or 0))
        except (ValueError, TypeError):
            size_bytes = 0
        items.append(
            SystemAppItem(
                desktop_id=desktop_id,
                package_name=package_name,
                name=name,
                summary=str(raw.get("summary") or "").strip(),
                icon_name=str(raw.get("icon_name") or "").strip(),
                version=str(raw.get("version") or "").strip(),
                installed_size_bytes=size_bytes,
                is_protected=bool(raw.get("is_protected", False)),
                protection_reason=str(raw.get("protection_reason") or "").strip(),
                origin=str(raw.get("origin") or "").strip(),
                section=str(raw.get("section") or "").strip(),
                launchable=bool(raw.get("launchable", True)),
            )
        )
    return items, True


def launch_system_apps_manager(
    *,
    desktop_id: str | None = None,
    which: WhichFn | None = None,
    spawn: SpawnFn | None = None,
) -> tuple[bool, str]:
    """Launch `anduinos-apt-apps-manager` detached (optionally focused on one desktop ID)."""
    resolve = shutil.which if which is None else which
    apt_bin = resolve("anduinos-apt-apps-manager")
    if not apt_bin:
        return False, "System Apps Manager is not installed"

    cmd = [apt_bin]
    clean_id = (desktop_id or "").strip()
    if clean_id:
        # Use `--desktop-id=VALUE` so leading-dash desktop IDs can never be misparsed as flags.
        cmd.append(f"--desktop-id={clean_id}")

    spawn_fn = _default_spawn if spawn is None else spawn
    try:
        spawn_fn(cmd)
        return True, ""
    except OSError as exc:
        return False, str(exc)


def parse_system_update_snapshot(payload: dict[str, Any]) -> SystemUpdateSnapshot | None:
    """Validate and deserialize a schema-v1 `anduinos-system-updater --status-json` dict."""
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return None
    raw_pkgs = payload.get("upgradable")
    if not isinstance(raw_pkgs, list):
        raw_pkgs = []
    pkgs: list[SystemUpdatePackage] = []
    for raw in raw_pkgs:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        try:
            dl = max(0, int(raw.get("download_bytes") or 0))
        except (ValueError, TypeError):
            dl = 0
        pkgs.append(
            SystemUpdatePackage(
                name=name,
                current_version=str(raw.get("current_version") or "").strip(),
                candidate_version=str(raw.get("candidate_version") or "").strip(),
                download_bytes=dl,
                is_security=bool(raw.get("is_security", False)),
                summary=str(raw.get("summary") or "").strip(),
                origin=str(raw.get("origin") or "").strip(),
                section=str(raw.get("section") or "").strip(),
            )
        )
    raw_kept = payload.get("kept_back")
    kept = tuple(str(x).strip() for x in raw_kept if str(x).strip()) if isinstance(raw_kept, list) else ()
    raw_reb = payload.get("reboot_packages")
    reb_pkgs = tuple(str(x).strip() for x in raw_reb if str(x).strip()) if isinstance(raw_reb, list) else ()
    batt_raw = payload.get("battery_percent")
    batt_pct = int(batt_raw) if isinstance(batt_raw, int) and not isinstance(batt_raw, bool) else None

    return SystemUpdateSnapshot(
        checked_at=int(payload.get("checked_at") or 0),
        update_count=len(pkgs),
        security_count=sum(1 for p in pkgs if p.is_security),
        total_download_bytes=sum(p.download_bytes for p in pkgs),
        upgradable=tuple(pkgs),
        kept_back=kept,
        reboot_required=bool(payload.get("reboot_required", False)),
        reboot_packages=reb_pkgs,
        btrfs_snapshots_active=bool(payload.get("btrfs_snapshots_active", False)),
        unattended_enabled=bool(payload.get("unattended_enabled", False)),
        apt_busy=bool(payload.get("apt_busy", False)),
        last_refresh_timestamp=int(payload.get("last_refresh_timestamp") or 0),
        on_metered_network=bool(payload.get("on_metered_network", False)),
        low_battery=bool(payload.get("low_battery", False)),
        battery_percent=batt_pct,
    )


def query_system_updates(
    *,
    timeout: float = 15.0,
    which: WhichFn | None = None,
    runner: RunFn | None = None,
) -> tuple[SystemUpdateSnapshot | None, bool]:
    """Query `anduinos-system-updater --status-json` (zero APT imports inside App Center)."""
    resolve = shutil.which if which is None else which
    upd_bin = resolve("anduinos-system-updater")
    if not upd_bin:
        return None, False

    run_fn = _default_run if runner is None else runner
    try:
        proc = run_fn([upd_bin, "--status-json"], timeout)
    except Exception:
        return None, False
    if proc.returncode != 0 or not proc.stdout.strip():
        return None, False

    try:
        payload = json.loads(proc.stdout)
    except (ValueError, TypeError):
        return None, False
    snap = parse_system_update_snapshot(payload)
    return (snap, True) if snap is not None else (None, False)


def set_unattended_updates(
    enabled: bool,
    *,
    timeout: float = 120.0,
    which: WhichFn | None = None,
    runner: RunFn | None = None,
) -> tuple[bool, bool | None, bool, str]:
    """Toggle automatic security updates via `anduinos-system-updater --set-unattended {on|off} --json`.

    Returns `(ok, effective_enabled, cancelled, error_message)`.
    """
    resolve = shutil.which if which is None else which
    upd_bin = resolve("anduinos-system-updater")
    if not upd_bin:
        return False, None, False, "System Updater is not installed"

    state = "on" if enabled else "off"
    run_fn = _default_run if runner is None else runner
    try:
        proc = run_fn([upd_bin, "--set-unattended", state, "--json"], timeout)
    except Exception as exc:
        return False, None, False, str(exc)

    payload: dict[str, Any] = {}
    for line in reversed((proc.stdout or "").splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                payload = obj
                break
        except (ValueError, TypeError):
            continue

    cancelled = bool(payload.get("cancelled")) or proc.returncode in (126, 130)
    ok = bool(payload.get("ok")) and proc.returncode == 0
    eff = payload.get("unattended_enabled")
    eff_bool = bool(eff) if isinstance(eff, bool) else (enabled if ok else None)
    err = str(payload.get("error") or (proc.stderr or "").strip() or "")
    return ok, eff_bool, cancelled, err


def request_system_reboot(
    *,
    timeout: float = 10.0,
    which: WhichFn | None = None,
    runner: RunFn | None = None,
) -> tuple[bool, str]:
    """Request a clean restart via `anduinos-system-updater --reboot --json` (`login1`)."""
    resolve = shutil.which if which is None else which
    upd_bin = resolve("anduinos-system-updater")
    if not upd_bin:
        return False, "System Updater is not installed"

    run_fn = _default_run if runner is None else runner
    try:
        proc = run_fn([upd_bin, "--reboot", "--json"], timeout)
    except Exception as exc:
        return False, str(exc)

    try:
        payload = json.loads((proc.stdout or "").strip() or "{}")
    except (ValueError, TypeError):
        payload = {}
    if proc.returncode == 0 and payload.get("ok", True):
        return True, ""
    err = str(payload.get("error") or (proc.stderr or "").strip() or f"exit {proc.returncode}")
    return False, err


def withdraw_system_update_notification() -> bool:
    """Clear our persistent GNOME notification (`org.gtk.Notifications`) once updates finish."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(
            "org.gtk.Notifications",
            "/org/gtk/Notifications",
            "org.gtk.Notifications",
            "RemoveNotification",
            GLib.Variant("(ss)", ("com.anduinos.AppCenter", "system-updates-available")),
            None,
            Gio.DBusCallFlags.NONE,
            1500,
            None,
        )
        return True
    except Exception:
        return False


class SystemUpgradeClient:
    """Zero-GTK subprocess JSONL client for `anduinos-system-updater --upgrade/--admin-refresh`."""

    def __init__(
        self,
        *,
        which: WhichFn | None = None,
        command_override: Callable[[str], list[str]] | None = None,
    ) -> None:
        self._which = which
        self._command_override = command_override
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._cancellable = True
        self._user_cancelled = False

    @property
    def cancellable(self) -> bool:
        with self._lock:
            return self._cancellable

    def cancel(self) -> bool:
        with self._lock:
            if not self._cancellable or self._proc is None or self._proc.poll() is not None:
                return False
            self._user_cancelled = True
            try:
                self._proc.terminate()
                return True
            except OSError:
                return False

    def _run_streamed(
        self,
        mode: str,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._cancellable = True
            self._user_cancelled = False

        if self._command_override is not None:
            cmd = self._command_override(mode)
        else:
            resolve = shutil.which if self._which is None else self._which
            upd_bin = resolve("anduinos-system-updater")
            if not upd_bin:
                return {"type": "done", "ok": False, "returncode": 127, "error": "System Updater is not installed"}
            if mode == "refresh":
                cmd = [upd_bin, "--admin-refresh", "--json"]
            else:
                cmd = [upd_bin, "--upgrade", "--json"]

        done_payload: dict[str, Any] | None = None
        stderr_lines: list[str] = []
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            return {"type": "done", "ok": False, "returncode": 127, "error": str(exc)}

        with self._lock:
            self._proc = proc

        def _drain_err() -> None:
            assert proc.stderr is not None
            for raw in proc.stderr:
                s = raw.strip()
                if s:
                    stderr_lines.append(s)

        err_t = threading.Thread(target=_drain_err, daemon=True, name="store-sysupd-err")
        err_t.start()

        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except (ValueError, TypeError):
                    if on_event:
                        on_event({"type": "log", "line": line})
                    continue
                if not isinstance(ev, dict):
                    continue
                if "cancellable" in ev:
                    with self._lock:
                        self._cancellable = bool(ev["cancellable"])
                if ev.get("type") == "done":
                    done_payload = ev
                elif on_event:
                    on_event(ev)
        finally:
            rc = proc.wait()
            err_t.join(timeout=2.0)
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
            with self._lock:
                self._proc = None

        with self._lock:
            was_cancelled = self._user_cancelled

        if done_payload is not None:
            if was_cancelled and not done_payload.get("ok"):
                done_payload = dict(done_payload, cancelled=True)
            return done_payload

        return {
            "type": "done",
            "ok": False,
            "cancelled": was_cancelled or rc in (126, 130),
            "auth_failed": rc == 127,
            "returncode": rc,
            "error": "; ".join(stderr_lines[:3]) or f"System Updater exited with status {rc}.",
        }

    def run_upgrade(self, *, on_event: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        return self._run_streamed("upgrade", on_event=on_event)

    def run_refresh(self, *, on_event: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        return self._run_streamed("refresh", on_event=on_event)
