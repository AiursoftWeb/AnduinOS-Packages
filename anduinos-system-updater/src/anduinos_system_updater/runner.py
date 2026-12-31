"""Zero-GTK transaction runner invoking `pkexec` + `anduinos-system-updater-helper`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
import os
import pathlib
import shutil
import subprocess
import threading
from typing import Any

HELPER_PATH = "/usr/libexec/anduinos-system-updater-helper"
REFRESH_HELPER_PATH = "/usr/libexec/anduinos-system-updater-refresh-helper"


@dataclass(frozen=True)
class UpdaterEvent:
    """Single real-time progress/log/lock/snapshot event emitted by the privileged helper."""

    kind: str  # "phase", "lock_wait", "snapshot", "progress", "log", "done"
    phase: str = ""
    package: str = ""
    percent: float = 0.0
    detail: str = ""
    holder: str = ""
    elapsed: int = 0
    snapshot_id: str = ""
    cancellable: bool = True


@dataclass(frozen=True)
class UpdaterResult:
    """Final outcome of an online upgrade, admin refresh, or unattended toggle transaction."""

    ok: bool
    action: str
    cancelled: bool = False
    auth_failed: bool = False
    returncode: int = 0
    snapshot_id: str = ""
    reboot_required: bool = False
    reboot_packages: tuple[str, ...] = ()
    remaining_updates: int = 0
    update_count: int = 0
    security_count: int = 0
    unattended_enabled: bool | None = None
    config_path: str = ""
    error_message: str = ""
    log_lines: tuple[str, ...] = ()

    def to_done_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": "done",
            "action": self.action,
            "ok": self.ok,
            "cancelled": self.cancelled,
            "auth_failed": self.auth_failed,
            "returncode": self.returncode,
            "error": self.error_message,
        }
        if self.action == "upgrade":
            payload.update(
                {
                    "snapshot_id": self.snapshot_id,
                    "reboot_required": self.reboot_required,
                    "reboot_packages": list(self.reboot_packages),
                    "remaining_updates": self.remaining_updates,
                }
            )
        elif self.action == "refresh":
            payload.update(
                {
                    "update_count": self.update_count,
                    "security_count": self.security_count,
                    "reboot_required": self.reboot_required,
                    "reboot_packages": list(self.reboot_packages),
                }
            )
        elif self.action == "set-unattended":
            payload.update(
                {
                    "unattended_enabled": self.unattended_enabled,
                    "config_path": self.config_path,
                }
            )
        return payload


def is_helper_available(helper_path: str = HELPER_PATH) -> bool:
    return pathlib.Path(helper_path).is_file() and os.access(helper_path, os.X_OK)


def build_helper_command(
    action: str,
    extra_args: list[str] | None = None,
    *,
    helper_path: str = HELPER_PATH,
    refresh_helper_path: str = REFRESH_HELPER_PATH,
    use_pkexec: bool | None = None,
) -> list[str]:
    """Construct the exact allowlisted command for invoking the privileged helper."""
    if action not in ("upgrade", "refresh", "set-unattended"):
        raise ValueError(f"Unsupported helper action: {action!r}")
    need_pkexec = (os.geteuid() != 0) if use_pkexec is None else use_pkexec
    cmd: list[str] = []
    if need_pkexec:
        pkexec_bin = shutil.which("pkexec") or "/usr/bin/pkexec"
        cmd.append(pkexec_bin)
    if action == "refresh":
        if extra_args:
            raise ValueError("refresh action does not accept extra arguments.")
        cmd.append(refresh_helper_path)
        return cmd
    cmd.extend([helper_path, action])
    if extra_args:
        cmd.extend(extra_args)
    return cmd


class SystemUpdaterRunner:
    """Streams live JSONL progress from `pkexec` + `anduinos-system-updater-helper`."""

    def __init__(
        self,
        *,
        helper_path: str = HELPER_PATH,
        refresh_helper_path: str = REFRESH_HELPER_PATH,
        command_override: Callable[[str, list[str]], list[str]] | None = None,
    ) -> None:
        self._helper_path = helper_path
        self._refresh_helper_path = refresh_helper_path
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
        """Cancel the running transaction ONLY while still in a safe cancellable phase."""
        with self._lock:
            if not self._cancellable or self._proc is None or self._proc.poll() is not None:
                return False
            self._user_cancelled = True
            try:
                self._proc.terminate()
                return True
            except OSError:
                return False

    def run_action(
        self,
        action: str,
        extra_args: list[str] | None = None,
        *,
        on_event: Callable[[UpdaterEvent], None] | None = None,
        on_raw_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> UpdaterResult:
        """Execute an allowlisted helper action synchronously (intended for a worker thread or CLI)."""
        args = list(extra_args or [])
        with self._lock:
            self._cancellable = True
            self._user_cancelled = False

        if self._command_override is not None:
            cmd = self._command_override(action, args)
        else:
            cmd = build_helper_command(
                action,
                args,
                helper_path=self._helper_path,
                refresh_helper_path=self._refresh_helper_path,
            )

        log_lines: list[str] = []
        stderr_lines: list[str] = []
        done_payload: dict[str, Any] | None = None
        snapshot_id = ""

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
            return UpdaterResult(
                ok=False,
                action=action,
                returncode=127,
                error_message=str(exc),
            )

        with self._lock:
            self._proc = proc

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            for raw in proc.stderr:
                line = raw.rstrip("\r\n")
                if line:
                    stderr_lines.append(line)

        err_thread = threading.Thread(target=_drain_stderr, daemon=True, name="sys-updater-stderr")
        err_thread.start()

        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    log_lines.append(line)
                    if on_event:
                        on_event(UpdaterEvent(kind="log", detail=line, cancellable=self.cancellable))
                    continue

                if not isinstance(data, dict):
                    continue
                kind = str(data.get("type", ""))
                if "cancellable" in data:
                    with self._lock:
                        self._cancellable = bool(data["cancellable"])

                if on_raw_event and kind != "done":
                    on_raw_event(data)

                if kind == "log":
                    text = str(data.get("line", ""))
                    if text:
                        log_lines.append(text)
                        if on_event:
                            on_event(UpdaterEvent(kind="log", detail=text, cancellable=self.cancellable))
                elif kind == "snapshot":
                    snapshot_id = str(data.get("transaction_id", "")) or snapshot_id
                    if on_event:
                        on_event(
                            UpdaterEvent(
                                kind="snapshot",
                                phase="snapshot",
                                percent=float(data.get("percent", 34.0)),
                                snapshot_id=snapshot_id,
                                cancellable=False,
                            )
                        )
                elif kind == "lock_wait":
                    if on_event:
                        on_event(
                            UpdaterEvent(
                                kind="lock_wait",
                                phase="lock_wait",
                                holder=str(data.get("holder", "")),
                                elapsed=int(data.get("elapsed", 0)),
                                cancellable=True,
                            )
                        )
                elif kind in ("phase", "progress"):
                    if on_event:
                        on_event(
                            UpdaterEvent(
                                kind=kind,
                                phase=str(data.get("phase", "")),
                                package=str(data.get("package", "")),
                                percent=float(data.get("percent", 0.0)),
                                detail=str(data.get("detail", "")),
                                cancellable=self.cancellable,
                            )
                        )
                elif kind == "done":
                    done_payload = data
                    if data.get("snapshot_id"):
                        snapshot_id = str(data["snapshot_id"])
        finally:
            rc = proc.wait()
            err_thread.join(timeout=2.0)
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
            with self._lock:
                self._proc = None

        with self._lock:
            was_user_cancelled = self._user_cancelled

        if rc == 126 or was_user_cancelled or (done_payload and done_payload.get("cancelled")):
            return UpdaterResult(
                ok=False,
                action=action,
                cancelled=True,
                returncode=rc,
                snapshot_id=snapshot_id,
                log_lines=tuple(log_lines[-300:]),
            )

        if done_payload is not None:
            ok = bool(done_payload.get("ok")) and rc == 0
            raw_pkgs = done_payload.get("reboot_packages") or []
            reboot_pkgs = tuple(str(p) for p in raw_pkgs if p)
            unatt = done_payload.get("unattended_enabled")
            return UpdaterResult(
                ok=ok,
                action=action,
                returncode=rc,
                snapshot_id=snapshot_id,
                reboot_required=bool(done_payload.get("reboot_required", False)),
                reboot_packages=reboot_pkgs,
                remaining_updates=int(done_payload.get("remaining_updates", 0)),
                update_count=int(done_payload.get("update_count", 0)),
                security_count=int(done_payload.get("security_count", 0)),
                unattended_enabled=bool(unatt) if isinstance(unatt, bool) else None,
                config_path=str(done_payload.get("config_path") or ""),
                error_message=str(done_payload.get("error") or ""),
                log_lines=tuple((log_lines + stderr_lines)[-300:]),
            )

        auth_failed = rc == 127
        err_text = "; ".join(stderr_lines[:3]).strip()
        return UpdaterResult(
            ok=False,
            action=action,
            auth_failed=auth_failed,
            returncode=rc,
            snapshot_id=snapshot_id,
            error_message=err_text or f"Helper exited with status {rc}.",
            log_lines=tuple((log_lines + stderr_lines)[-300:]),
        )

    def upgrade(
        self,
        *,
        refresh: bool = False,
        on_event: Callable[[UpdaterEvent], None] | None = None,
        on_raw_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> UpdaterResult:
        extra = ["--refresh"] if refresh else []
        return self.run_action("upgrade", extra, on_event=on_event, on_raw_event=on_raw_event)

    def refresh(
        self,
        *,
        on_event: Callable[[UpdaterEvent], None] | None = None,
        on_raw_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> UpdaterResult:
        return self.run_action("refresh", [], on_event=on_event, on_raw_event=on_raw_event)

    def set_unattended(self, enabled: bool) -> UpdaterResult:
        return self.run_action("set-unattended", ["on" if enabled else "off"])
