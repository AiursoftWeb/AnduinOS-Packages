"""Frontend transaction runner invoking the Polkit-authorized helper (ZERO GTK4 import)."""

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

from .models import DebReport

HELPER_PATH = "/usr/libexec/anduinos-deb-installer-helper"


@dataclass(frozen=True)
class TransactionEvent:
    """Single real-time progress/log/lock event emitted by the privileged helper."""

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
class TransactionResult:
    """Final outcome of an install/upgrade/reinstall/downgrade/remove operation."""

    ok: bool
    action: str  # "install", "upgrade", "reinstall", "downgrade", "remove"
    package_name: str
    cancelled: bool = False
    auth_failed: bool = False
    returncode: int = 0
    snapshot_id: str = ""
    launch_desktop: str = ""
    error_message: str = ""
    log_lines: tuple[str, ...] = ()


def is_helper_available(helper_path: str = HELPER_PATH) -> bool:
    return pathlib.Path(helper_path).is_file() and os.access(helper_path, os.X_OK)


def build_install_command(
    report: DebReport,
    *,
    helper_path: str = HELPER_PATH,
    use_pkexec: bool = True,
) -> list[str]:
    """Construct the exact allowlisted command for installing a verified `.deb` report."""
    cmd: list[str] = []
    if use_pkexec:
        pkexec_bin = shutil.which("pkexec") or "/usr/bin/pkexec"
        cmd.append(pkexec_bin)
    cmd.extend(
        [
            helper_path,
            "install",
            "--expected-sha256",
            report.sha256,
        ]
    )
    if report.status == "downgrade":
        cmd.append("--allow-downgrade")
    if report.status == "reinstall":
        cmd.append("--reinstall")
    cmd.extend(["--", report.file_path])
    return cmd


def build_remove_command(
    package_name: str,
    *,
    helper_path: str = HELPER_PATH,
    use_pkexec: bool = True,
) -> list[str]:
    """Construct the exact allowlisted command for removing an installed package."""
    cmd: list[str] = []
    if use_pkexec:
        pkexec_bin = shutil.which("pkexec") or "/usr/bin/pkexec"
        cmd.append(pkexec_bin)
    cmd.extend([helper_path, "remove", package_name])
    return cmd


class DebTransactionRunner:
    """Streams live JSON progress from `pkexec` + `anduinos-deb-installer-helper`."""

    def __init__(
        self,
        *,
        helper_path: str = HELPER_PATH,
        command_override: Callable[[str, DebReport], list[str]] | None = None,
    ) -> None:
        self._helper_path = helper_path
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

    def execute(
        self,
        action: str,
        report: DebReport,
        *,
        on_event: Callable[[TransactionEvent], None] | None = None,
    ) -> TransactionResult:
        """Run the privileged helper synchronously (intended for a background thread)."""
        with self._lock:
            self._cancellable = True
            self._user_cancelled = False

        if self._command_override is not None:
            cmd = self._command_override(action, report)
        elif action == "remove":
            cmd = build_remove_command(report.package_name, helper_path=self._helper_path)
        else:
            cmd = build_install_command(report, helper_path=self._helper_path)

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
            return TransactionResult(
                ok=False,
                action=action,
                package_name=report.package_name,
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

        err_thread = threading.Thread(target=_drain_stderr, daemon=True, name="deb-helper-stderr")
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
                        on_event(TransactionEvent(kind="log", detail=line, cancellable=self.cancellable))
                    continue

                if not isinstance(data, dict):
                    continue
                kind = str(data.get("type", ""))
                if "cancellable" in data:
                    with self._lock:
                        self._cancellable = bool(data["cancellable"])

                if kind == "log":
                    text = str(data.get("line", ""))
                    if text:
                        log_lines.append(text)
                        if on_event:
                            on_event(TransactionEvent(kind="log", detail=text, cancellable=self.cancellable))
                elif kind == "snapshot":
                    snapshot_id = str(data.get("transaction_id", "")) or snapshot_id
                    if on_event:
                        on_event(
                            TransactionEvent(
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
                            TransactionEvent(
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
                            TransactionEvent(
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

        # Polkit pkexec exit code 126 = user dismissed the auth dialog
        if rc == 126 or was_user_cancelled or (done_payload and done_payload.get("cancelled")):
            return TransactionResult(
                ok=False,
                action=action,
                package_name=report.package_name,
                cancelled=True,
                returncode=rc,
                snapshot_id=snapshot_id,
                log_lines=tuple(log_lines[-300:]),
            )

        if done_payload is not None:
            ok = bool(done_payload.get("ok")) and rc == 0
            return TransactionResult(
                ok=ok,
                action=action,
                package_name=str(done_payload.get("package") or report.package_name),
                returncode=rc,
                snapshot_id=snapshot_id,
                launch_desktop=str(done_payload.get("launch_desktop") or ""),
                error_message=str(done_payload.get("error") or ""),
                log_lines=tuple((log_lines + stderr_lines)[-300:]),
            )

        auth_failed = rc == 127
        err_text = "; ".join(stderr_lines[:3]).strip()
        return TransactionResult(
            ok=False,
            action=action,
            package_name=report.package_name,
            auth_failed=auth_failed,
            returncode=rc,
            snapshot_id=snapshot_id,
            error_message=err_text or f"Helper exited with status {rc}.",
            log_lines=tuple((log_lines + stderr_lines)[-300:]),
        )
