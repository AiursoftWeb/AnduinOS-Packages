"""Asynchronous serial Flatpak transaction queue, progress parser, and URI target parser.

Zero GTK dependency so every queue invariant (serialization, re-entrancy guard,
multi-step progress math, cancellation, and URI/file parsing) is unit-testable headless.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
import configparser
from dataclasses import dataclass
import errno
import fcntl
import os
import pathlib
import pty
import re
import signal
import struct
import subprocess
import termios
import threading
import time
import urllib.parse
from typing import Any

from .i18n import _
from .models import AppEntry

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
_PCT_RE = re.compile(r"(\d{1,3})\s*%")
# Flatpak 1.16 prints e.g. "Installing 1/2… ████ 50%  12.4 MB/s  00:08"
_STEP_RE = re.compile(r"(?:^|\s)(\d{1,2})\s*/\s*(\d{1,2})(?=\s|[….\-:\?]|$)")
_SPEED_RE = re.compile(
    r"(\d+(?:[.,]\d+)?[\s\u00a0]*(?:B|kB|KB|MB|GB|KiB|MiB|GiB)/s)\b",
    re.IGNORECASE,
)
_TRANSFERRED_RE = re.compile(
    r"(\d+(?:[.,]\d+)?[\s\u00a0]*(?:B|kB|KB|MB|GB|KiB|MiB|GiB)\s*/\s*"
    r"\d+(?:[.,]\d+)?[\s\u00a0]*(?:B|kB|KB|MB|GB|KiB|MiB|GiB))\b",
    re.IGNORECASE,
)
_ETA_RE = re.compile(r"(?<!\d)(?:(\d{1,2}):)?(\d{2}):(\d{2})(?!\d)")
_ERROR_RE = re.compile(r"\berror:\s*(.+)$", re.IGNORECASE)
_FAILED_PREFIX_RE = re.compile(r"^Failed to (?:install|uninstall|update)\s+\S+:\s*", re.IGNORECASE)

ProcessFactory = Callable[[list[str], dict[str, str], int | None], subprocess.Popen[bytes]]
LaunchRunner = Callable[[list[str]], Any]


@dataclass(frozen=True)
class IncomingTarget:
    """Normalized launch target parsed from CLI flags, URIs, or local Flatpak files."""

    kind: str  # "app_id", "flatpakref", "flatpak_bundle", "flatpakref_url"
    app_id: str = ""
    file_path: str = ""
    uri: str = ""
    title: str = ""


def parse_incoming_target(raw: str) -> IncomingTarget | None:
    """Parse `--details`, `appstream://`, `flatpak+https://`, `.flatpakref`, or `.flatpak`."""
    text = (raw or "").strip()
    if not text:
        return None

    low = text.lower()

    # 1. appstream://org.kde.krita or appstream:org.kde.krita.desktop
    if low.startswith("appstream:"):
        rest = text[len("appstream:") :]
        if rest.startswith("//"):
            rest = rest[2:]
        rest = urllib.parse.unquote(rest).strip().strip("/")
        rest = rest.split("?", 1)[0].split("#", 1)[0]
        if rest.endswith(".desktop"):
            rest = rest[:-8]
        return IncomingTarget(kind="app_id", app_id=rest, uri=text) if rest else None

    # 2. flatpak+https://... (e.g. Flathub install button URI)
    if low.startswith("flatpak+https://") or low.startswith("flatpak+http://"):
        http_uri = text[len("flatpak+") :]
        parsed = urllib.parse.urlparse(http_uri)
        basename = pathlib.Path(urllib.parse.unquote(parsed.path)).name
        app_id = ""
        if basename.lower().endswith(".flatpakref"):
            stem = basename[:-11]
            if "." in stem:
                app_id = stem
        return IncomingTarget(
            kind="flatpakref_url",
            app_id=app_id,
            uri=http_uri,
            title=app_id or basename or http_uri,
        )

    # 3. file:// URI -> convert to local path
    local_candidate = text
    if low.startswith("file://"):
        parsed = urllib.parse.urlparse(text)
        local_candidate = urllib.parse.unquote(parsed.path)

    # 4. Local .flatpakref file -> extract [Flatpak Ref] Name= and Title=
    if local_candidate.lower().endswith(".flatpakref"):
        p = pathlib.Path(local_candidate)
        app_id = ""
        title = p.stem
        if p.is_file():
            cp = configparser.ConfigParser(interpolation=None)
            try:
                cp.read(str(p), encoding="utf-8")
                if cp.has_section("Flatpak Ref"):
                    app_id = (cp.get("Flatpak Ref", "Name", fallback="") or "").strip()
                    title = (cp.get("Flatpak Ref", "Title", fallback="") or "").strip() or app_id or p.stem
            except Exception:
                pass
        if not app_id and "." in p.stem:
            app_id = p.stem
        return IncomingTarget(
            kind="flatpakref",
            app_id=app_id,
            file_path=str(p),
            title=title,
        )

    # 5. Local .flatpak bundle
    if local_candidate.lower().endswith(".flatpak"):
        p = pathlib.Path(local_candidate)
        return IncomingTarget(
            kind="flatpak_bundle",
            file_path=str(p),
            title=p.stem,
        )

    # 6. Plain app ID or desktop ID (e.g. org.kde.krita or org.kde.krita.desktop)
    cleaned = text[:-8] if text.endswith(".desktop") else text
    if cleaned and not cleaned.startswith("-"):
        return IncomingTarget(kind="app_id", app_id=cleaned)
    return None


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def format_eta(seconds: int | None) -> str:
    """Format remaining seconds cleanly for transfer queue UI."""
    if seconds is None or seconds <= 0:
        return ""
    secs = int(seconds)
    if secs < 60:
        return _("%ds left") % secs
    mins, rem_s = divmod(secs, 60)
    if mins < 60:
        if rem_s == 0 or mins >= 10:
            return _("%dm left") % mins
        return _("%(min)dm %(sec)ds left") % {"min": mins, "sec": rem_s}
    hrs, rem_m = divmod(mins, 60)
    return _("%(hr)dh %(min)dm left") % {"hr": hrs, "min": rem_m}


def parse_flatpak_metrics(
    raw_line: str,
    prev_step: tuple[int, int] | None = None,
) -> tuple[int | None, tuple[int, int] | None, str, int | None, str]:
    """Extract `(overall_pct, step, speed_text, eta_seconds, transferred_text)` from Flatpak PTY output."""
    clean = strip_ansi(raw_line).strip()
    if not clean:
        return None, prev_step, "", None, ""

    step = prev_step
    sm = _STEP_RE.search(clean)
    if sm:
        cur_i, tot_i = int(sm.group(1)), int(sm.group(2))
        if 1 <= cur_i <= tot_i <= 64:
            step = (cur_i, tot_i)

    speed_text = ""
    spm = _SPEED_RE.search(clean)
    if spm:
        speed_text = re.sub(r"[\s\u00a0]+", " ", spm.group(1)).strip()

    transferred_text = ""
    trm = _TRANSFERRED_RE.search(clean)
    if trm:
        transferred_text = re.sub(r"[\s\u00a0]+", " ", trm.group(1)).strip()

    eta_seconds: int | None = None
    etm = _ETA_RE.search(clean)
    if etm:
        hrs = int(etm.group(1) or 0)
        mins = int(etm.group(2))
        secs = int(etm.group(3))
        total_s = hrs * 3600 + mins * 60 + secs
        if total_s > 0:
            eta_seconds = total_s

    pm = _PCT_RE.search(clean)
    if not pm:
        return None, step, speed_text, eta_seconds, transferred_text

    pct = max(0, min(100, int(pm.group(1))))
    if step is not None and step[1] > 1:
        cur_i, tot_i = step
        overall = int(((cur_i - 1) * 100 + pct) / tot_i)
        return max(0, min(100, overall)), step, speed_text, eta_seconds, transferred_text
    return pct, step, speed_text, eta_seconds, transferred_text


def parse_flatpak_progress(
    raw_line: str,
    prev_step: tuple[int, int] | None = None,
) -> tuple[int | None, tuple[int, int] | None]:
    """Extract smooth overall 0..100 progress from a Flatpak stdout/stderr progress chunk."""
    pct, step, _speed, _eta, _transferred = parse_flatpak_metrics(raw_line, prev_step)
    return pct, step


@dataclass
class FlatpakTask:
    """Single queued or running Flatpak CLI transaction."""

    task_id: int
    kind: str  # "install", "uninstall", "update", "update_all", "install_file"
    app_id: str
    app_name: str
    remote_name: str = "flathub"
    scope: str = "system"
    file_path: str = ""
    include_user: bool = False
    status: str = "queued"  # "queued", "running", "succeeded", "failed", "cancelled"
    progress: int = 0
    status_line: str = ""
    error: str = ""
    speed_text: str = ""
    eta_seconds: int | None = None
    transferred_text: str = ""
    step_current: int = 0
    step_total: int = 0
    started_at: float = 0.0
    finished_at: float = 0.0

    def format_live_metrics(self) -> str:
        """Concise live transfer telemetry string (e.g. '86% · 12.4 MB/s · 8s left')."""
        parts = [f"{self.progress}%"]
        if self.speed_text:
            parts.append(self.speed_text)
        eta_lbl = format_eta(self.eta_seconds)
        if eta_lbl:
            parts.append(eta_lbl)
        elif self.progress >= 95:
            parts.append(_("Finishing..."))
        return " · ".join(parts)

    @property
    def key(self) -> str:
        if self.kind == "update_all":
            return "__update_all__"
        if self.kind == "install_file":
            return self.app_id or self.file_path
        return self.app_id

    def build_commands(self) -> list[list[str]]:
        """Build exact Flatpak CLI command sequence for this task.

        Note: Uses `-y` (auto-confirm CLI prompts) WITHOUT `--noninteractive` so Flatpak
        streams progress percentages AND allows desktop Polkit auth for non-admin users.
        """
        if self.kind == "install":
            remote = self.remote_name or "flathub"
            return [["flatpak", "install", "--system", "-y", "--or-update", remote, self.app_id]]
        if self.kind == "install_file":
            if self.file_path.lower().startswith(("http://", "https://")) and not self.file_path.lower().endswith(
                ".flatpakref"
            ):
                return [["flatpak", "install", "--system", "-y", "--or-update", "--from", self.file_path]]
            return [["flatpak", "install", "--system", "-y", "--or-update", self.file_path]]
        if self.kind == "uninstall":
            scope_flag = "--user" if self.scope == "user" else "--system"
            return [["flatpak", "uninstall", scope_flag, "-y", self.app_id]]
        if self.kind == "update":
            scope_flag = "--user" if self.scope == "user" else "--system"
            return [["flatpak", "update", scope_flag, "-y", self.app_id]]
        if self.kind == "update_all":
            cmds = [["flatpak", "update", "--system", "-y"]]
            if self.include_user:
                cmds.append(["flatpak", "update", "--user", "-y"])
            return cmds
        raise ValueError(f"Unsupported Flatpak task kind: {self.kind!r}")

    def describe_action(self) -> str:
        if self.kind in ("install", "install_file"):
            return _("Installing %s") % self.app_name
        if self.kind == "uninstall":
            return _("Uninstalling %s") % self.app_name
        if self.kind == "update":
            return _("Updating %s") % self.app_name
        if self.kind == "update_all":
            return _("Updating Flatpak apps")
        return self.app_name


def _default_spawn(
    cmd: list[str],
    env: dict[str, str],
    slave_fd: int | None,
) -> subprocess.Popen[bytes]:
    if slave_fd is not None:
        return subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=slave_fd,
            stderr=slave_fd,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True,
        close_fds=True,
    )


def _default_launch(cmd: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def extract_flatpak_error(lines: deque[str] | list[str]) -> str:
    """Extract a clean, human-readable error message from Flatpak's trailing PTY output."""
    raw = ""
    for line in reversed(lines):
        if not line:
            continue
        m = _ERROR_RE.search(line)
        if m:
            msg = m.group(1).strip()
            if msg:
                raw = msg
                break
    if not raw:
        for line in reversed(lines):
            if line and not _PCT_RE.fullmatch(line):
                raw = line
                break
    if not raw:
        return ""

    raw = _FAILED_PREFIX_RE.sub("", raw).strip() or raw
    low = raw.lower()
    if (
        "not allowed for user" in low
        or "not authorized" in low
        or "authentication" in low
        or "permission denied" in low
    ):
        return _("Administrator permission is required")
    if (
        "could not resolve" in low
        or "unable to load summary" in low
        or "network is unreachable" in low
        or "temporary failure in name resolution" in low
        or "failed to download" in low
    ):
        return _("Could not reach Flathub — check your network")
    return raw


class FlatpakTransactionQueue:
    """Thread-safe serial Flatpak transaction executor with progress, dedup, and cancel."""

    def __init__(
        self,
        *,
        on_progress: Callable[[FlatpakTask], None] | None = None,
        on_state_change: Callable[[FlatpakTask], None] | None = None,
        on_queue_change: Callable[[], None] | None = None,
        process_factory: ProcessFactory | None = None,
        launch_runner: LaunchRunner | None = None,
        use_pty: bool = True,
    ) -> None:
        self._on_progress = on_progress
        self._on_state_change = on_state_change
        self._on_queue_change = on_queue_change
        self._spawn = process_factory or _default_spawn
        self._launch = launch_runner or _default_launch
        self._use_pty = use_pty and (process_factory is None)

        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._queue: deque[FlatpakTask] = deque()
        self._history: deque[FlatpakTask] = deque(maxlen=15)
        self._active: FlatpakTask | None = None
        self._active_proc: subprocess.Popen[bytes] | None = None
        self._cancelled_ids: set[int] = set()
        self._next_id: int = 1
        self._shutdown: bool = False
        self._worker: threading.Thread | None = None

    def _ensure_worker_locked(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name="flatpak-tx-queue",
            )
            self._worker.start()

    def _find_pending_locked(self, key: str) -> FlatpakTask | None:
        if self._active is not None and self._active.key == key:
            return self._active
        for t in self._queue:
            if t.key == key:
                return t
        return None

    def _enqueue(self, task: FlatpakTask) -> tuple[FlatpakTask, bool]:
        with self._cond:
            if self._shutdown:
                task.status = "cancelled"
                return task, False
            existing = self._find_pending_locked(task.key)
            if existing is not None:
                return existing, False
            task.task_id = self._next_id
            self._next_id += 1
            self._queue.append(task)
            self._ensure_worker_locked()
            self._cond.notify_all()
        self._emit_state(task)
        return task, True

    def enqueue_install(self, app: AppEntry) -> tuple[FlatpakTask, bool]:
        task = FlatpakTask(
            task_id=0,
            kind="install",
            app_id=app.app_id,
            app_name=app.name or app.app_id,
            remote_name=app.remote_name or "flathub",
            scope="system",
        )
        return self._enqueue(task)

    def enqueue_uninstall(self, app: AppEntry) -> tuple[FlatpakTask, bool]:
        task = FlatpakTask(
            task_id=0,
            kind="uninstall",
            app_id=app.app_id,
            app_name=app.name or app.app_id,
            remote_name=app.remote_name or "flathub",
            scope=app.install_scope or "system",
        )
        return self._enqueue(task)

    def enqueue_update(self, app: AppEntry) -> tuple[FlatpakTask, bool]:
        task = FlatpakTask(
            task_id=0,
            kind="update",
            app_id=app.app_id,
            app_name=app.name or app.app_id,
            remote_name=app.remote_name or "flathub",
            scope=app.install_scope or "system",
        )
        return self._enqueue(task)

    def enqueue_update_all(self, *, include_user: bool = False) -> tuple[FlatpakTask, bool]:
        task = FlatpakTask(
            task_id=0,
            kind="update_all",
            app_id="",
            app_name=_("All Flatpak Apps"),
            scope="system",
            include_user=include_user,
        )
        return self._enqueue(task)

    def enqueue_install_file(
        self,
        file_path: str,
        *,
        display_name: str = "",
        app_id: str = "",
    ) -> tuple[FlatpakTask, bool]:
        name = display_name or pathlib.Path(file_path).stem or file_path
        task = FlatpakTask(
            task_id=0,
            kind="install_file",
            app_id=app_id,
            app_name=name,
            scope="system",
            file_path=file_path,
        )
        return self._enqueue(task)

    def cancel(self, key_or_app_id: str) -> bool:
        """Cancel a queued or currently running task matching `key_or_app_id`."""
        cancelled_queued: FlatpakTask | None = None
        proc_to_kill: subprocess.Popen[bytes] | None = None
        matched_active = False

        with self._cond:
            if self._active is not None and (
                self._active.key == key_or_app_id or self._active.app_id == key_or_app_id
            ):
                self._cancelled_ids.add(self._active.task_id)
                proc_to_kill = self._active_proc
                matched_active = True
            else:
                for idx, item in enumerate(self._queue):
                    if item.key == key_or_app_id or item.app_id == key_or_app_id:
                        del self._queue[idx]
                        item.status = "cancelled"
                        cancelled_queued = item
                        break

        if matched_active:
            if proc_to_kill is not None:
                self._terminate_process(proc_to_kill)
            return True
        if cancelled_queued is not None:
            with self._lock:
                cancelled_queued.finished_at = time.monotonic()
                self._history.appendleft(cancelled_queued)
            self._emit_state(cancelled_queued)
            self._emit_queue_change()
            return True
        return False

    def move_to_front(self, key_or_app_id: str) -> bool:
        """Prioritize a queued task so it runs immediately after the active task finishes."""
        with self._lock:
            items = list(self._queue)
            idx = next((i for i, t in enumerate(items) if t.key == key_or_app_id or t.app_id == key_or_app_id), -1)
            if idx <= 0:
                return False
            task = items.pop(idx)
            items.insert(0, task)
            self._queue = deque(items)
        self._emit_queue_change()
        return True

    def move_task(self, key_or_app_id: str, delta: int) -> bool:
        """Move a queued task up (`delta < 0`) or down (`delta > 0`) in the waiting queue."""
        if delta == 0:
            return False
        with self._lock:
            items = list(self._queue)
            idx = next((i for i, t in enumerate(items) if t.key == key_or_app_id or t.app_id == key_or_app_id), -1)
            if idx < 0:
                return False
            new_idx = max(0, min(len(items) - 1, idx + delta))
            if new_idx == idx:
                return False
            task = items.pop(idx)
            items.insert(new_idx, task)
            self._queue = deque(items)
        self._emit_queue_change()
        return True

    def clear_queued(self) -> int:
        """Remove all waiting tasks from the queue without interrupting the active task."""
        removed: list[FlatpakTask] = []
        now = time.monotonic()
        with self._cond:
            while self._queue:
                t = self._queue.popleft()
                t.status = "cancelled"
                t.finished_at = now
                self._history.appendleft(t)
                removed.append(t)
        for t in removed:
            self._emit_state(t)
        if removed:
            self._emit_queue_change()
        return len(removed)

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()
        self._emit_queue_change()

    def snapshot(self) -> tuple[FlatpakTask | None, list[FlatpakTask], list[FlatpakTask]]:
        """Return thread-safe `(active, queued_list, recent_history)` snapshot for the Queue UI."""
        with self._lock:
            return self._active, list(self._queue), list(self._history)

    def cancel_active(self) -> bool:
        with self._cond:
            if self._active is None:
                return False
            key = self._active.key
        return self.cancel(key)

    def get_task(self, key_or_app_id: str) -> FlatpakTask | None:
        with self._lock:
            return self._find_pending_locked(key_or_app_id)

    def get_progress(self, app_id: str) -> int | None:
        with self._lock:
            t = self._find_pending_locked(app_id)
            return t.progress if t is not None else None

    def get_status(self, app_id: str) -> str | None:
        with self._lock:
            t = self._find_pending_locked(app_id)
            return t.status if t is not None else None

    @property
    def active_task(self) -> FlatpakTask | None:
        with self._lock:
            return self._active

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._queue)

    @property
    def is_update_all_active(self) -> bool:
        with self._lock:
            return self._find_pending_locked("__update_all__") is not None

    def launch_app(self, app_id: str, scope: str = "") -> tuple[bool, str]:
        """Launch an installed Flatpak application detached (non-blocking, zero zombies)."""
        if not app_id:
            return False, _("Missing application ID")
        cmd = ["flatpak", "run"]
        if scope in ("system", "user"):
            cmd.append(f"--{scope}")
        cmd.append(app_id)
        try:
            self._launch(cmd)
            return True, ""
        except Exception as exc:
            return False, str(exc)

    def shutdown(self) -> None:
        """Cancel all queued/running tasks and stop the worker cleanly on app exit."""
        proc_to_kill: subprocess.Popen[bytes] | None = None
        with self._cond:
            self._shutdown = True
            self._queue.clear()
            if self._active is not None:
                self._cancelled_ids.add(self._active.task_id)
                proc_to_kill = self._active_proc
            self._cond.notify_all()
        if proc_to_kill is not None:
            self._terminate_process(proc_to_kill)

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Block until the queue and active task finish (used primarily by unit tests)."""
        import time

        deadline = time.monotonic() + timeout
        with self._cond:
            while (self._active is not None or self._queue) and not self._shutdown:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=remaining)
            return True

    def _emit_progress(self, task: FlatpakTask) -> None:
        if self._on_progress is not None:
            try:
                self._on_progress(task)
            except Exception:
                pass

    def _emit_state(self, task: FlatpakTask) -> None:
        if self._on_state_change is not None:
            try:
                self._on_state_change(task)
            except Exception:
                pass

    def _emit_queue_change(self) -> None:
        if self._on_queue_change is not None:
            try:
                self._on_queue_change()
            except Exception:
                pass

    @staticmethod
    def _terminate_process(proc: subprocess.Popen[bytes]) -> None:
        try:
            if proc.poll() is not None:
                return
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            except OSError:
                proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
        except Exception:
            pass

    def _worker_loop(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._shutdown:
                    self._cond.wait(timeout=0.5)
                if self._shutdown:
                    self._active = None
                    self._active_proc = None
                    self._cond.notify_all()
                    return
                task = self._queue.popleft()
                task.status = "running"
                task.progress = 0
                task.speed_text = ""
                task.eta_seconds = None
                task.transferred_text = ""
                task.step_current = 0
                task.step_total = 0
                task.started_at = time.monotonic()
                self._active = task

            self._emit_state(task)
            self._emit_queue_change()
            self._run_task(task)

            with self._cond:
                task.finished_at = time.monotonic()
                self._history.appendleft(task)
                self._active = None
                self._active_proc = None
                self._cancelled_ids.discard(task.task_id)
                self._cond.notify_all()

            self._emit_state(task)
            self._emit_queue_change()

    def _run_task(self, task: FlatpakTask) -> None:
        commands = task.build_commands()
        total_cmds = max(1, len(commands))
        env = dict(os.environ)
        # Keep Flatpak output parseable English percentages with valid UTF-8 characters (no '???')
        env["LC_ALL"] = "C.UTF-8"
        env["LANGUAGE"] = "C"
        env["TERM"] = "dumb"
        env["COLUMNS"] = "120"

        last_lines: deque[str] = deque(maxlen=6)

        for cmd_idx, cmd in enumerate(commands):
            with self._lock:
                if task.task_id in self._cancelled_ids or self._shutdown:
                    task.status = "cancelled"
                    return

            master_fd: int | None = None
            slave_fd: int | None = None
            proc: subprocess.Popen[bytes] | None = None
            try:
                if self._use_pty:
                    try:
                        master_fd, slave_fd = pty.openpty()
                        # Give Flatpak a wide 120-col PTY so it prints native speed (MB/s) & ETA!
                        try:
                            fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
                        except OSError:
                            pass
                    except OSError:
                        master_fd, slave_fd = None, None

                proc = self._spawn(cmd, env, slave_fd)
                if slave_fd is not None:
                    os.close(slave_fd)
                    slave_fd = None

                with self._lock:
                    self._active_proc = proc
                    cancelled_early = task.task_id in self._cancelled_ids or self._shutdown

                if cancelled_early:
                    self._terminate_process(proc)
                    task.status = "cancelled"
                    return

                self._stream_output(task, proc, master_fd, cmd_idx, total_cmds, last_lines)
                rc = proc.wait()

                with self._lock:
                    was_cancelled = task.task_id in self._cancelled_ids or self._shutdown
                if was_cancelled:
                    task.status = "cancelled"
                    return

                if rc != 0:
                    err_hint = extract_flatpak_error(last_lines)
                    task.status = "failed"
                    task.error = err_hint or _("flatpak exited with status %d") % rc
                    return
            except FileNotFoundError:
                task.status = "failed"
                task.error = _("flatpak command not found")
                return
            except Exception as exc:
                task.status = "failed"
                task.error = str(exc)
                return
            finally:
                if slave_fd is not None:
                    try:
                        os.close(slave_fd)
                    except OSError:
                        pass
                if master_fd is not None:
                    try:
                        os.close(master_fd)
                    except OSError:
                        pass
                if proc is not None and proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except OSError:
                        pass

        task.progress = 100
        self._emit_progress(task)
        task.status = "succeeded"

    def _stream_output(
        self,
        task: FlatpakTask,
        proc: subprocess.Popen[bytes],
        master_fd: int | None,
        cmd_idx: int,
        total_cmds: int,
        last_lines: deque[str],
    ) -> None:
        buf = ""
        step_state: tuple[int, int] | None = None
        last_emitted_pct = task.progress
        last_emit_ts = 0.0

        def _consume_chunk(chunk_bytes: bytes) -> None:
            nonlocal buf, step_state, last_emitted_pct, last_emit_ts
            buf += chunk_bytes.decode("utf-8", errors="replace")
            parts = re.split(r"[\r\n]+", buf)
            buf = parts[-1]
            for seg in parts[:-1]:
                clean = strip_ansi(seg).strip()
                if not clean:
                    continue
                last_lines.append(clean)
                task.status_line = clean[:120]
                pct, step_state, speed_text, native_eta, transferred = parse_flatpak_metrics(clean, step_state)
                if step_state is not None:
                    task.step_current, task.step_total = step_state
                if speed_text:
                    task.speed_text = speed_text
                if transferred:
                    task.transferred_text = transferred

                changed = False
                if pct is not None:
                    scaled = int(((cmd_idx * 100) + pct) / total_cmds)
                    scaled = max(last_emitted_pct, min(99, scaled))
                    if scaled != last_emitted_pct:
                        last_emitted_pct = scaled
                        task.progress = scaled
                        changed = True

                # Prefer Flatpak's native PTY ETA; fall back to honest smoothed elapsed-rate ETA
                if native_eta is not None:
                    if task.eta_seconds != native_eta:
                        task.eta_seconds = native_eta
                        changed = True
                elif task.progress >= 3 and task.progress < 99 and task.started_at > 0:
                    elapsed = time.monotonic() - task.started_at
                    if elapsed >= 2.0:
                        est = max(1, min(7200, int(round(elapsed * (100 - task.progress) / task.progress))))
                        if task.eta_seconds is None or abs(task.eta_seconds - est) >= 2:
                            task.eta_seconds = est
                            changed = True

                now = time.monotonic()
                if changed and (task.progress != last_emitted_pct or (now - last_emit_ts) >= 0.2 or pct is not None):
                    last_emit_ts = now
                    self._emit_progress(task)

        if master_fd is not None:
            while True:
                try:
                    data = os.read(master_fd, 4096)
                except OSError as exc:
                    if exc.errno == errno.EIO:
                        break
                    break
                if not data:
                    break
                _consume_chunk(data)
        elif proc.stdout is not None:
            fd: int | None = None
            try:
                fd = proc.stdout.fileno()
            except Exception:
                fd = None
            while True:
                if fd is not None:
                    try:
                        data = os.read(fd, 4096)
                    except OSError:
                        break
                else:
                    read_fn = getattr(proc.stdout, "read1", proc.stdout.read)
                    data = read_fn(4096)
                if not data:
                    break
                _consume_chunk(data)

        if buf.strip():
            _consume_chunk(b"\n")
