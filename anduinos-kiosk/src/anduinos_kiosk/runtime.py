"""Runtime boot preparation, DCONF_PROFILE RAM overlay, 3-primitive session runner, and evdev hotkeyd.

The runtime has ZERO knowledge of business recipes (web/video/photo/music/app).
It strictly projects and executes the 3 declarative primitives:
  - ``session``: ``"kiosk"`` (gnome-kiosk fullscreen) | ``"desktop"`` (full controlled GNOME desktop)
  - ``launch_mode``: ``"keepalive"`` (supervised restart) | ``"once"`` (run once) | ``"none"`` (desktop only)
  - ``command``: ``list[str]`` argv
"""

from __future__ import annotations

import glob
import json
import os
from pathlib import Path
import pwd
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from .config import (
    CONFIG_PATH,
    PUBLIC_CONFIG_PATH,
    KioskConfig,
    load_config,
    load_public_config,
    verify_exit_password,
)
from .system_ops import write_grubenv

RUNTIME_DIR = Path("/run/anduinos-kiosk")
CONTROL_SOCK = RUNTIME_DIR / "control.sock"
DCONF_PROFILE_PATH = RUNTIME_DIR / "dconf-profile"
DCONF_DB_PATH = RUNTIME_DIR / "dconf-kiosk.db"
DESKTOP_AUTOSTART_FLAG = RUNTIME_DIR / "desktop-autostart"

AUTOSTART_MASK_LIST = (
    "anduinos-oobe.desktop",
    "org.anduinos.BtrfsSnapshotsManager.Notifier.desktop",
    "org.gnome.Evolution-alarm-notify.desktop",
    "org.gnome.SettingsDaemon.DiskUtilityNotify.desktop",
    "user-dirs-update-gtk.desktop",
)

UPDATE_AUTOSTART_MASK_LIST = (
    "org.gnome.Software.desktop",
    "update-notifier.desktop",
)

PAUSED_UPDATE_UNITS = (
    "unattended-upgrades.service",
    "apt-daily.timer",
    "apt-daily.service",
    "apt-daily-upgrade.timer",
    "apt-daily-upgrade.service",
    "fwupd-refresh.timer",
    "fwupd-refresh.service",
    "packagekit.service",
    "anduinos-system-updater-refresh.timer",
    "anduinos-system-updater-refresh.service",
)

PAUSED_USER_UPDATE_UNITS = (
    "anduinos-system-updater-notify.timer",
    "anduinos-system-updater-notify.service",
)

FIREFOX_POLICIES_DIR = Path("/etc/firefox/policies")

KIOSK_FIREFOX_POLICIES: dict[str, object] = {
    "OverrideFirstRunPage": "",
    "OverridePostUpdatePage": "",
    "SkipTermsOfUse": True,
    "DontCheckDefaultBrowser": True,
    "DisableTelemetry": True,
    "NoDefaultBookmarks": True,
    "DisableAppUpdate": True,
    "DisablePocket": True,
    "Autoplay": {"Default": "allow-audio-video", "Locked": True},
    "PictureInPicture": {"Enabled": False, "Locked": True},
    "UserMessaging": {
        "WhatsNew": False,
        "ExtensionRecommendations": False,
        "FeatureRecommendations": False,
        "UrlbarInterventions": False,
        "SkipOnboarding": True,
        "MoreFromMozilla": False,
        "FirefoxLabs": False,
    },
    "Preferences": {
        "termsofuse.bypassNotification": {"Value": True, "Status": "locked"},
        "browser.aboutwelcome.enabled": {"Value": False, "Status": "locked"},
        "browser.shell.checkDefaultBrowser": {"Value": False, "Status": "locked"},
        "datareporting.policy.firstRunURL": {"Value": "", "Status": "locked"},
        "media.autoplay.default": {"Value": 0, "Status": "locked"},
        "media.autoplay.blocking_policy": {"Value": 0, "Status": "locked"},
        "media.videocontrols.picture-in-picture.video-toggle.enabled": {"Value": False, "Status": "locked"},
        "toolkit.legacyUserProfileCustomizations.stylesheets": {"Value": True, "Status": "locked"},
    },
}


def build_firefox_kiosk_policies(existing: dict | None = None) -> dict:
    """Merge Kiosk first-run/Terms-of-Use suppression into Firefox enterprise policies."""
    base_policies: dict[str, object] = {}
    if isinstance(existing, dict) and isinstance(existing.get("policies"), dict):
        base_policies = dict(existing["policies"])

    merged = dict(base_policies)
    for key, val in KIOSK_FIREFOX_POLICIES.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            nested = dict(merged[key])  # type: ignore[arg-type]
            nested.update(val)
            merged[key] = nested
        else:
            merged[key] = dict(val) if isinstance(val, dict) else val
    return {"policies": merged}


def prepare_runtime_firefox_policies(
    runtime_dir: Path = RUNTIME_DIR,
    host_dir: Path = FIREFOX_POLICIES_DIR,
) -> Path | None:
    """Bind-mount a RAM-only Firefox policies dir suppressing first-run & Terms-of-Use modals."""
    try:
        host_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        if not host_dir.is_dir():
            return None

    ram_dir = runtime_dir / "firefox-policies"
    ram_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(ram_dir, 0o755)

    existing_doc: dict | None = None
    existing_json = host_dir / "policies.json"
    if existing_json.is_file():
        try:
            existing_doc = json.loads(existing_json.read_text(encoding="utf-8"))
        except Exception:
            existing_doc = None

    out_path = ram_dir / "policies.json"
    out_path.write_text(
        json.dumps(build_firefox_kiosk_policies(existing_doc), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.chmod(out_path, 0o644)
    _bind_mount(ram_dir, host_dir)
    return out_path


def build_dconf_keyfile_and_locks(cfg: KioskConfig) -> tuple[str, list[str]]:
    """Build declarative dconf keyfile + lock paths strictly from KioskConfig."""
    sections: dict[str, list[str]] = {}
    locks: list[str] = []

    def add(section: str, key: str, value: str) -> None:
        sections.setdefault(section, []).append(f"{key}={value}")
        locks.append(f"/{section}/{key}")

    if cfg.session == "kiosk" and cfg.behavior.hide_window_buttons:
        add("org/gnome/desktop/wm/preferences", "button-layout", "''")

    if cfg.power.inhibit_idle_ac:
        add("org/gnome/desktop/session", "idle-delay", "uint32 0")
        add("org/gnome/settings-daemon/plugins/power", "sleep-inactive-ac-type", "'nothing'")
        add("org/gnome/desktop/screensaver", "lock-enabled", "false")
        add("org/gnome/desktop/screensaver", "idle-activation-enabled", "false")

    if not cfg.power.allow_battery_sleep:
        add("org/gnome/settings-daemon/plugins/power", "sleep-inactive-battery-type", "'nothing'")

    if cfg.behavior.updates_paused:
        add("org/gnome/desktop/notifications", "show-banners", "false")

    if cfg.behavior.block_shortcuts:
        add("org/gnome/desktop/interface", "enable-hot-corners", "false")
        add("org/gnome/mutter", "overlay-key", "''")
        add("org/gnome/settings-daemon/plugins/media-keys", "terminal", "@as []")

    lines: list[str] = []
    for section, pairs in sections.items():
        lines.append(f"[{section}]")
        lines.extend(pairs)
        lines.append("")
    return "\n".join(lines).strip() + "\n", locks


def compile_runtime_dconf_profile(cfg: KioskConfig, runtime_dir: Path = RUNTIME_DIR) -> Path | None:
    """Compile RAM-only dconf overlay DB & profile without writing a single byte to user home."""
    if not shutil.which("dconf"):
        return None
    keyfile_text, locks = build_dconf_keyfile_and_locks(cfg)
    src_dir = runtime_dir / "dconf-keyfiles"
    locks_dir = src_dir / "locks"
    locks_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "00-kiosk").write_text(keyfile_text, encoding="utf-8")
    (locks_dir / "00-kiosk").write_text("\n".join(locks) + "\n", encoding="utf-8")

    db_path = runtime_dir / "dconf-kiosk.db"
    subprocess.run(["dconf", "compile", str(db_path), str(src_dir)], check=True)

    profile_path = runtime_dir / "dconf-profile"
    profile_path.write_text(
        f"user-db:user\nfile-db:{db_path}\n",
        encoding="utf-8",
    )
    os.chmod(runtime_dir, 0o755)
    os.chmod(db_path, 0o644)
    os.chmod(profile_path, 0o644)

    gen_dir = Path("/run/systemd/user-environment-generators")
    gen_dir.mkdir(parents=True, exist_ok=True)
    gen_script = gen_dir / "99-anduinos-kiosk"
    gen_script.write_text(
        "#!/bin/sh\n"
        f"[ -r {profile_path} ] && echo \"DCONF_PROFILE={profile_path}\"\n",
        encoding="utf-8",
    )
    os.chmod(gen_script, 0o755)
    return profile_path


def _bind_mount(src: Path, dst: Path) -> None:
    subprocess.run(["mount", "--bind", str(src), str(dst)], check=True)


def run_boot_prepare() -> int:
    """Execute volatile RAM-only Kiosk projection before GDM starts (anduinos.kiosk=1 only)."""
    cfg = load_config(CONFIG_PATH)
    if cfg is None:
        return 0

    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(RUNTIME_DIR, 0o755)

    # 1. Runtime GDM AutomaticLogin override (in RAM, zero mutation to /etc/gdm3/custom.conf on disk)
    gdm_conf = RUNTIME_DIR / "gdm-custom.conf"
    gdm_conf.write_text(
        "[daemon]\n"
        "AutomaticLoginEnable=true\n"
        f"AutomaticLogin={cfg.user}\n"
        "[security]\n"
        "[debug]\n",
        encoding="utf-8",
    )
    target_gdm = Path("/etc/gdm3/custom.conf")
    if target_gdm.exists():
        _bind_mount(gdm_conf, target_gdm)

    # 2. Runtime AccountsService session override -> anduinos-kiosk (or default GNOME for desktop mode)
    session_name = "anduinos-kiosk" if cfg.session == "kiosk" else "ubuntu"
    acc_dir = Path("/var/lib/AccountsService/users")
    acc_dir.mkdir(parents=True, exist_ok=True)
    acc_target = acc_dir / cfg.user
    existing_lines: list[str] = []
    if acc_target.is_file():
        existing_lines = [
            line
            for line in acc_target.read_text(encoding="utf-8", errors="replace").splitlines()
            if not line.startswith("Session=")
        ]
    else:
        acc_target.touch()
        existing_lines = ["[User]", "SystemAccount=false"]
    if "[User]" not in existing_lines:
        existing_lines.insert(0, "[User]")
    existing_lines.append(f"Session={session_name}")
    acc_runtime = RUNTIME_DIR / "accounts-user"
    acc_runtime.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")
    os.chmod(acc_runtime, 0o600)
    _bind_mount(acc_runtime, acc_target)

    # 2b. Arm RAM desktop-autostart flag when session == "desktop" so XDG autostart records
    #     session env (for Ctrl+Shift+F9) and executes once/keepalive commands cleanly.
    if cfg.session == "desktop":
        DESKTOP_AUTOSTART_FLAG.write_text("1\n", encoding="utf-8")
        os.chmod(DESKTOP_AUTOSTART_FLAG, 0o644)
    else:
        DESKTOP_AUTOSTART_FLAG.unlink(missing_ok=True)

    # 3. Compile RAM DCONF_PROFILE overlay (zero writes to ~/.config/dconf/user)
    compile_runtime_dconf_profile(cfg, RUNTIME_DIR)

    # 4. Mask noisy XDG desktop autostart popups (OOBE, snapshot/disk/alarm notifiers) in RAM
    hidden_desktop = RUNTIME_DIR / "hidden-autostart.desktop"
    hidden_desktop.write_text("[Desktop Entry]\nType=Application\nHidden=true\n", encoding="utf-8")
    autostart_masks = list(AUTOSTART_MASK_LIST)
    if cfg.behavior.updates_paused:
        autostart_masks.extend(UPDATE_AUTOSTART_MASK_LIST)
    for name in autostart_masks:
        dst = Path("/etc/xdg/autostart") / name
        if dst.is_file():
            _bind_mount(hidden_desktop, dst)

    # 4b. Suppress Firefox first-run / Terms-of-Use modals via RAM-only enterprise policy
    prepare_runtime_firefox_policies(RUNTIME_DIR, FIREFOX_POLICIES_DIR)

    # 5. Pause automatic updates in volatile /run/systemd/{system,user} if configured
    if cfg.behavior.updates_paused:
        _pause_update_units()

    return 0


def _pause_update_units(
    *,
    sys_run_dir: Path = Path("/run/systemd/system"),
    user_run_dir: Path = Path("/run/systemd/user"),
    invoke_systemctl: bool = True,
) -> None:
    """Mask system and user update timers/services in volatile /run/systemd."""
    sys_run_dir.mkdir(parents=True, exist_ok=True)
    for unit in PAUSED_UPDATE_UNITS:
        link = sys_run_dir / unit
        if not link.exists() and not link.is_symlink():
            link.symlink_to("/dev/null")

    user_run_dir.mkdir(parents=True, exist_ok=True)
    for unit in PAUSED_USER_UPDATE_UNITS:
        link = user_run_dir / unit
        if not link.exists() and not link.is_symlink():
            link.symlink_to("/dev/null")

    if invoke_systemctl:
        subprocess.run(["systemctl", "daemon-reload"], check=False)
        subprocess.run(["systemctl", "stop", "--no-block", *PAUSED_UPDATE_UNITS], check=False)


def _write_session_env_dump() -> None:
    """Record active Wayland/DBus/DCONF_PROFILE env in /run/user/<uid> for hotkeyd exit-dialog."""
    home = Path.home()
    (home / ".config").mkdir(parents=True, exist_ok=True)
    (home / ".config/gnome-initial-setup-done").touch()

    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env_dump = {
        "WAYLAND_DISPLAY": os.environ.get("WAYLAND_DISPLAY", "wayland-0"),
        "DBUS_SESSION_BUS_ADDRESS": os.environ.get("DBUS_SESSION_BUS_ADDRESS", f"unix:path={xdg}/bus"),
        "XDG_RUNTIME_DIR": xdg,
        "DISPLAY": os.environ.get("DISPLAY", ""),
    }
    if DCONF_PROFILE_PATH.is_file():
        env_dump["DCONF_PROFILE"] = str(DCONF_PROFILE_PATH)
    Path(f"{xdg}/anduinos-kiosk-env.json").write_text(json.dumps(env_dump), encoding="utf-8")


def _run_keepalive_loop(argv: list[str], *, run_fn=subprocess.run, sleep_fn=time.sleep) -> int:
    """Run ``argv`` forever with crash-loop backoff (1s normal, 5s after 5 rapid exits in 10s)."""
    crash_times: list[float] = []
    while True:
        started = time.monotonic()
        run_fn(argv, check=False)
        elapsed = time.monotonic() - started
        now = time.monotonic()
        if elapsed < 3.0:
            crash_times = [t for t in crash_times if now - t < 10.0]
            crash_times.append(now)
        else:
            crash_times.clear()

        if len(crash_times) >= 5:
            sleep_fn(5.0)
        else:
            sleep_fn(1.0)


def _hold_kiosk_session() -> int:
    """Keep gnome-kiosk session alive after a ``once`` command finishes so GDM does not relogin-loop."""
    stop_event = threading.Event()

    def _handle_term(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_term)
    signal.signal(signal.SIGINT, _handle_term)
    while not stop_event.is_set():
        stop_event.wait(3600.0)
    return 0


def _command_needs_network(argv: list[str]) -> bool:
    """Return True when the launch command targets an HTTP(S) URL."""
    return any(tok.lower().startswith(("http://", "https://")) for tok in argv)


def wait_for_network_online(
    timeout_seconds: int = 15,
    *,
    which_fn=shutil.which,
    run_fn=subprocess.run,
) -> None:
    """Wait briefly for NetworkManager connectivity before opening web Kiosk targets."""
    if not which_fn("nm-online"):
        return
    try:
        run_fn(["nm-online", "-q", "-t", str(max(1, int(timeout_seconds)))], check=False)
    except OSError:
        pass


def execute_session_primitives(
    cfg: KioskConfig,
    *,
    desktop_autostart: bool = False,
    run_fn=subprocess.run,
    popen_fn=subprocess.Popen,
    hold_fn=_hold_kiosk_session,
    sleep_fn=time.sleep,
    wait_online_fn=wait_for_network_online,
) -> int:
    """Pure 3-primitive execution engine: (session, launch_mode, command)."""
    mode = cfg.launch_mode
    argv = [tok for tok in cfg.command if tok.strip()]

    if mode == "none" or not argv:
        if desktop_autostart or cfg.session == "desktop":
            return 0
        return hold_fn()

    if wait_online_fn is not None and _command_needs_network(argv):
        wait_online_fn()

    if mode == "once":
        if desktop_autostart or cfg.session == "desktop":
            popen_fn(argv)
            return 0
        run_fn(argv, check=False)
        return hold_fn()

    # mode == "keepalive"
    return _run_keepalive_loop(argv, run_fn=run_fn, sleep_fn=sleep_fn)


def run_session(*, desktop_autostart: bool = False) -> int:
    """Entry point invoked by gnome-kiosk session or desktop XDG autostart gate."""
    if desktop_autostart and not DESKTOP_AUTOSTART_FLAG.is_file():
        return 0

    _write_session_env_dump()

    cfg = load_public_config(PUBLIC_CONFIG_PATH)
    if cfg is None:
        return 0 if desktop_autostart else 1
    if desktop_autostart and cfg.session != "desktop":
        return 0

    return execute_session_primitives(cfg, desktop_autostart=desktop_autostart)


def _spawn_exit_dialog() -> None:
    cfg = load_config(CONFIG_PATH)
    if cfg is None:
        return
    pw = pwd.getpwnam(cfg.user)
    env_file = Path(f"/run/user/{pw.pw_uid}/anduinos-kiosk-env.json")
    env = os.environ.copy()
    env.update(
        {
            "HOME": pw.pw_dir,
            "USER": cfg.user,
            "LOGNAME": cfg.user,
            "XDG_RUNTIME_DIR": f"/run/user/{pw.pw_uid}",
            "WAYLAND_DISPLAY": "wayland-0",
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{pw.pw_uid}/bus",
        }
    )
    if env_file.is_file():
        try:
            env.update(json.loads(env_file.read_text(encoding="utf-8")))
        except Exception:
            pass

    def preexec() -> None:
        os.setgid(pw.pw_gid)
        os.setuid(pw.pw_uid)

    subprocess.Popen(
        ["/usr/libexec/anduinos-kiosk/exit-dialog"],
        env=env,
        preexec_fn=preexec,
    )


def _serve_control_socket() -> None:
    CONTROL_SOCK.parent.mkdir(parents=True, exist_ok=True)
    CONTROL_SOCK.unlink(missing_ok=True)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(CONTROL_SOCK))
    os.chmod(CONTROL_SOCK, 0o666)
    srv.listen(5)

    while True:
        conn, _ = srv.accept()
        with conn:
            try:
                raw = conn.recv(4096).decode("utf-8", "replace").strip()
                req = json.loads(raw)
                action = req.get("action")
                if action == "exit_reboot":
                    cfg = load_config(CONFIG_PATH)
                    if cfg is None:
                        conn.sendall(json.dumps({"ok": False, "error": "Kiosk config missing"}).encode())
                        continue
                    if verify_exit_password(req.get("password", ""), cfg.exit_password_salt, cfg.exit_password_hash):
                        from .helper import cleanup_kiosk_exit_artifacts

                        write_grubenv({"anduinos_kiosk": "0"})
                        cleanup_kiosk_exit_artifacts(cfg)
                        conn.sendall(json.dumps({"ok": True}).encode())
                        threading.Timer(0.5, lambda: subprocess.run(["systemctl", "reboot"], check=False)).start()
                    else:
                        conn.sendall(
                            json.dumps(
                                {
                                    "ok": False,
                                    "error_code": "INVALID_PASSWORD",
                                    "error": "Incorrect exit password.",
                                }
                            ).encode()
                        )
                else:
                    conn.sendall(json.dumps({"ok": False, "error": "Unknown action"}).encode())
            except Exception as exc:
                conn.sendall(json.dumps({"ok": False, "error": str(exc)}).encode())


CURSOR_IDLE_TIMEOUT_SEC = 3.0
CURSOR_PARK_DEVICE_NAME = "anduinos-kiosk-cursor-park"
CURSOR_PARK_STEPS = 4
CURSOR_PARK_STEP_DELTA = 2048


class IdleCursorParker:
    """Track pointer inactivity and park the Wayland cursor cleanly once per idle window."""

    def __init__(
        self,
        *,
        enabled: bool,
        park_fn: Callable[[], None],
        timeout_sec: float = CURSOR_IDLE_TIMEOUT_SEC,
        now: float | None = None,
    ) -> None:
        self.enabled = enabled
        self._park_fn = park_fn
        self.timeout_sec = timeout_sec
        self.last_activity = time.monotonic() if now is None else now
        self.parked = False
        self._session_marker: float | None = None
        self._input_dir_mtime_ns: int | None = None

    def note_activity(self, *, now: float | None = None) -> None:
        self.last_activity = time.monotonic() if now is None else now
        self.parked = False

    def note_session_marker(self, marker: float | None, *, now: float | None = None) -> None:
        """Reset idle timer when a new Wayland Kiosk session appears so its boot cursor parks."""
        if marker is None or marker == self._session_marker:
            return
        self._session_marker = marker
        self.last_activity = time.monotonic() if now is None else now
        self.parked = False

    def note_input_topology_change(self, mtime_ns: int | None, *, now: float | None = None) -> bool:
        """Detect /dev/input hot-plug changes and re-arm cursor parking for newly moved mice."""
        if mtime_ns is None:
            return False
        if self._input_dir_mtime_ns is None:
            self._input_dir_mtime_ns = mtime_ns
            return False
        if mtime_ns == self._input_dir_mtime_ns:
            return False
        self._input_dir_mtime_ns = mtime_ns
        self.note_activity(now=now)
        return True

    def maybe_park(self, *, now: float | None = None) -> bool:
        if not self.enabled or self.parked:
            return False
        cur = time.monotonic() if now is None else now
        if cur - self.last_activity < self.timeout_sec:
            return False
        self._park_fn()
        self.parked = True
        return True


def is_physical_pointer_device(name: str, caps: dict[int, Any]) -> bool:
    """Return True if an evdev capability map describes a physical pointer (not our virtual mouse)."""
    if name == CURSOR_PARK_DEVICE_NAME:
        return False
    # EV_REL = 2, REL_X = 0, REL_Y = 1; EV_ABS = 3, ABS_X = 0, ABS_Y = 1
    rel_codes = caps.get(2, [])
    if 0 in rel_codes and 1 in rel_codes:
        return True
    abs_entries = caps.get(3, [])
    abs_codes = {item[0] if isinstance(item, tuple) else item for item in abs_entries}
    if 0 in abs_codes and 1 in abs_codes:
        return True
    return False


def _latest_session_env_mtime() -> float | None:
    best: float | None = None
    for p in glob.glob("/run/user/*/anduinos-kiosk-env.json"):
        try:
            mt = Path(p).stat().st_mtime
            if best is None or mt > best:
                best = mt
        except OSError:
            continue
    return best


def _dev_input_mtime_ns(input_dir: Path = Path("/dev/input")) -> int | None:
    try:
        return input_dir.stat().st_mtime_ns
    except OSError:
        return None


def _create_cursor_park_uinput():
    """Create a virtual relative pointer device for parking the Wayland cursor off-screen."""
    import evdev
    from evdev import ecodes

    if not Path("/dev/uinput").exists():
        subprocess.run(["modprobe", "uinput"], check=False)
    try:
        return evdev.UInput(
            {
                ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y],
                ecodes.EV_KEY: [ecodes.BTN_LEFT],
            },
            name=CURSOR_PARK_DEVICE_NAME,
        )
    except Exception as exc:
        print(f"hotkeyd: unable to initialize uinput cursor parker: {exc}", file=sys.stderr, flush=True)
        return None


def _park_cursor_via_uinput(ui) -> None:
    """Push the pointer smoothly to the bottom-right corner across any monitor resolution."""
    if ui is None:
        return
    from evdev import ecodes

    try:
        for _ in range(CURSOR_PARK_STEPS):
            ui.write(ecodes.EV_REL, ecodes.REL_X, CURSOR_PARK_STEP_DELTA)
            ui.write(ecodes.EV_REL, ecodes.REL_Y, CURSOR_PARK_STEP_DELTA)
            ui.syn()
            time.sleep(0.005)
    except Exception as exc:
        print(f"hotkeyd: cursor park write failed: {exc}", file=sys.stderr, flush=True)


def run_hotkeyd() -> int:
    """Watch evdev keyboards for Ctrl+Shift+F9, serve exit socket, and auto-hide idle cursor."""
    import evdev
    from evdev import ecodes

    threading.Thread(target=_serve_control_socket, daemon=True).start()

    cfg = load_public_config()
    hide_cursor_enabled = bool(cfg and cfg.behavior.hide_cursor)
    park_uinput = _create_cursor_park_uinput() if hide_cursor_enabled else None
    parker = IdleCursorParker(
        enabled=hide_cursor_enabled and park_uinput is not None,
        park_fn=lambda: _park_cursor_via_uinput(park_uinput),
    )
    if parker.enabled:
        print(
            f"Auto-hide mouse cursor enabled ({CURSOR_IDLE_TIMEOUT_SEC:.0f}s idle -> corner park)",
            flush=True,
        )

    sel = selectors.DefaultSelector()
    devices: dict[str, tuple[evdev.InputDevice, bool, bool]] = {}

    def refresh_devices(*, initial: bool = False) -> bool:
        added_pointer = False
        for path in sorted(glob.glob("/dev/input/event*")):
            if path in devices:
                continue
            try:
                dev = evdev.InputDevice(path)
                caps = dev.capabilities()
                is_kbd = ecodes.EV_KEY in caps and ecodes.KEY_F9 in caps[ecodes.EV_KEY]
                is_ptr = parker.enabled and is_physical_pointer_device(dev.name, caps)
                if is_kbd or is_ptr:
                    devices[path] = (dev, is_kbd, is_ptr)
                    sel.register(dev, selectors.EVENT_READ, data=(is_kbd, is_ptr))
                    roles = "+".join(r for r, flag in (("keyboard", is_kbd), ("pointer", is_ptr)) if flag)
                    print(f"Watching {roles}: {path} ({dev.name})", flush=True)
                    if is_ptr and not initial:
                        added_pointer = True
                else:
                    dev.close()
            except Exception:
                continue
        return added_pointer

    refresh_devices(initial=True)
    parker.note_input_topology_change(_dev_input_mtime_ns(), now=time.monotonic())
    pressed: set[int] = set()
    last_trigger = 0.0
    last_refresh = time.monotonic()
    pointer_btn_codes = {ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE}

    try:
        while True:
            events = sel.select(timeout=0.2)
            now = time.monotonic()
            input_changed = parker.note_input_topology_change(_dev_input_mtime_ns(), now=now)
            if parker.enabled:
                parker.note_session_marker(_latest_session_env_mtime(), now=now)
            if input_changed or (now - last_refresh >= 2.0):
                if refresh_devices(initial=False) and parker.enabled:
                    parker.note_activity(now=now)
                last_refresh = now
            for key, _ in events:
                dev = key.fileobj
                is_kbd, is_ptr = key.data
                try:
                    for ev in dev.read():
                        if is_ptr and (
                            ev.type in (ecodes.EV_REL, ecodes.EV_ABS)
                            or (ev.type == ecodes.EV_KEY and ev.code in pointer_btn_codes)
                        ):
                            parker.note_activity(now=now)
                        if is_kbd and ev.type == ecodes.EV_KEY:
                            if ev.value in (1, 2):
                                pressed.add(ev.code)
                            elif ev.value == 0:
                                pressed.discard(ev.code)
                            ctrl = ecodes.KEY_LEFTCTRL in pressed or ecodes.KEY_RIGHTCTRL in pressed
                            shift = ecodes.KEY_LEFTSHIFT in pressed or ecodes.KEY_RIGHTSHIFT in pressed
                            if ctrl and shift and ecodes.KEY_F9 in pressed and (now - last_trigger > 2.0):
                                last_trigger = now
                                print("Ctrl+Shift+F9 triggered — spawning exit dialog", flush=True)
                                _spawn_exit_dialog()
                except OSError:
                    try:
                        sel.unregister(dev)
                    except Exception:
                        pass
                    devices.pop(dev.path, None)
                    try:
                        dev.close()
                    except Exception:
                        pass
            if parker.maybe_park(now=time.monotonic()):
                print("Pointer idle 3s — parked cursor off-screen", flush=True)
    finally:
        if park_uinput is not None:
            try:
                park_uinput.close()
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("Usage: runtime.py <boot-prepare|session-runner|hotkeyd> [--desktop-autostart]", file=sys.stderr)
        return 2
    mode = args[0]
    if mode == "boot-prepare":
        return run_boot_prepare()
    if mode == "session-runner":
        return run_session(desktop_autostart="--desktop-autostart" in args[1:])
    if mode == "hotkeyd":
        return run_hotkeyd()
    print(f"Unknown runtime mode: {mode}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
