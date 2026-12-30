"""System inspection, ESP grubenv, non-sudo accounts, avatars, and browser/app discovery."""

from __future__ import annotations

from dataclasses import dataclass
import grp
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import subprocess

from .config import KioskConfig

PRIVILEGED_GROUPS = frozenset({"sudo", "wheel", "admin", "adm", "root"})
USERNAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,30}$")
AVATAR_DIRS = (
    Path("/usr/share/pixmaps/faces"),
    Path("/usr/share/accountsservice/icons"),
)
APP_DESKTOP_DIRS = (
    Path("/usr/share/applications"),
    Path("/var/lib/flatpak/exports/share/applications"),
)


@dataclass(frozen=True)
class LocalUser:
    username: str
    display_name: str
    uid: int
    home: str
    icon_path: str | None


@dataclass(frozen=True)
class InstalledApp:
    desktop_id: str
    name: str
    exec_argv: tuple[str, ...]
    icon: str
    is_steam: bool = False


def find_kiosk_grubenv(
    *,
    efi_root: Path = Path("/boot/efi/EFI"),
    bios_fallback: Path = Path("/boot/grub/kiosk-grubenv"),
) -> Path:
    """Resolve the writable ESP kiosk-grubenv case-insensitively (FAT32 safe)."""
    if efi_root.is_dir():
        try:
            for entry in sorted(efi_root.iterdir(), key=lambda p: p.name.lower()):
                if entry.is_dir() and entry.name.lower() == "anduinos":
                    return entry / "kiosk-grubenv"
        except OSError:
            pass
    return bios_fallback


def read_grubenv(env_path: Path | None = None) -> dict[str, str]:
    path = env_path or find_kiosk_grubenv()
    if not path.is_file():
        return {}
    proc = subprocess.run(
        ["grub-editenv", str(path), "list"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return {}
    result: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            result[k.strip()] = v.strip()
    return result


def write_grubenv(values: dict[str, str], env_path: Path | None = None) -> Path:
    path = env_path or find_kiosk_grubenv()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        subprocess.run(["grub-editenv", str(path), "create"], check=True)
    args = [f"{k}={v}" for k, v in values.items()]
    subprocess.run(["grub-editenv", str(path), "set", *args], check=True)
    subprocess.run(["sync"], check=False)
    return path


def is_kiosk_boot(cmdline_path: Path = Path("/proc/cmdline")) -> bool:
    try:
        tokens = cmdline_path.read_text(encoding="utf-8").split()
    except OSError:
        return False
    return "anduinos.kiosk=1" in tokens or "anduinos.kiosk" in tokens


def is_kiosk_active(
    *,
    cmdline_path: Path = Path("/proc/cmdline"),
    env_path: Path | None = None,
) -> bool:
    if is_kiosk_boot(cmdline_path):
        return True
    return read_grubenv(env_path).get("anduinos_kiosk") == "1"


def is_btrfs_root(mountinfo_path: Path = Path("/proc/self/mountinfo")) -> bool:
    try:
        text = mountinfo_path.read_text(encoding="utf-8")
    except OSError:
        return False
    for line in text.splitlines():
        parts = line.split(" - ")
        if len(parts) != 2:
            continue
        left = parts[0].split()
        right = parts[1].split()
        if len(left) >= 5 and len(right) >= 1:
            mount_point = left[4]
            fstype = right[0]
            if mount_point == "/" and fstype == "btrfs":
                return True
            if mount_point == "/run/anduinos-kiosk/lower" and fstype == "btrfs":
                return True
    return False


def has_separate_home_mount(mountinfo_path: Path = Path("/proc/self/mountinfo")) -> bool:
    """Return True if /home is mounted on its own mountpoint (separate partition or subvolume)."""
    try:
        text = mountinfo_path.read_text(encoding="utf-8")
    except OSError:
        return False
    for line in text.splitlines():
        parts = line.split(" - ")
        if len(parts) != 2:
            continue
        left = parts[0].split()
        if len(left) >= 5 and left[4] == "/home":
            return True
    return False


def _privileged_usernames() -> set[str]:
    priv: set[str] = {"root"}
    for gname in PRIVILEGED_GROUPS:
        try:
            g = grp.getgrnam(gname)
            priv.update(g.gr_mem)
        except KeyError:
            continue
    return priv


def is_user_privileged(username: str) -> bool:
    if not username:
        return True
    if username in _privileged_usernames():
        return True
    try:
        pw = pwd.getpwnam(username)
    except KeyError:
        return False
    if pw.pw_uid == 0:
        return True
    try:
        g = grp.getgrgid(pw.pw_gid)
        if g.gr_name in PRIVILEGED_GROUPS:
            return True
    except KeyError:
        pass
    return False


def validate_new_username(username: str) -> str:
    clean = username.strip()
    if not USERNAME_RE.fullmatch(clean):
        raise ValueError(
            "Username must start with a lowercase letter and use 2-31 lowercase letters, digits, '-' or '_'."
        )
    if clean in ("root", "nobody", "gdm", "anduin"):
        raise ValueError(f"Reserved username cannot be used: {clean}")
    try:
        pwd.getpwnam(clean)
        raise ValueError(f"User '{clean}' already exists.")
    except KeyError:
        pass
    return clean


def list_non_sudo_users() -> list[LocalUser]:
    """Return all standard local human users (UID >= 1000) who are NOT in sudo/privileged groups."""
    priv = _privileged_usernames()
    users: list[LocalUser] = []
    for pw in pwd.getpwall():
        if pw.pw_uid < 1000 or pw.pw_uid >= 60000:
            continue
        if pw.pw_name in priv or pw.pw_name == "nobody":
            continue
        if pw.pw_shell.endswith(("nologin", "false")):
            continue
        display = pw.pw_gecos.split(",")[0].strip() or pw.pw_name
        icon = _resolve_user_icon(pw.pw_name)
        users.append(
            LocalUser(
                username=pw.pw_name,
                display_name=display,
                uid=pw.pw_uid,
                home=pw.pw_dir,
                icon_path=icon,
            )
        )
    users.sort(key=lambda u: (u.username != "kiosk", u.username))
    return users


def _resolve_user_icon(username: str) -> str | None:
    candidate = Path(f"/var/lib/AccountsService/icons/{username}")
    if candidate.is_file():
        return str(candidate)
    return None


def list_system_avatars() -> list[Path]:
    avatars: list[Path] = []
    seen: set[str] = set()
    for base in AVATAR_DIRS:
        if not base.is_dir():
            continue
        for p in sorted(base.iterdir()):
            if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".svg") and p.name not in seen:
                seen.add(p.name)
                avatars.append(p)
    return avatars


def has_system_flatpak(app_id: str) -> bool:
    if not shutil.which("flatpak"):
        return False
    proc = subprocess.run(
        ["flatpak", "info", "--system", app_id],
        capture_output=True,
        check=False,
    )
    return proc.returncode == 0


def detect_browser_installed(browser: str) -> bool:
    if browser == "firefox":
        return bool(shutil.which("firefox"))
    if browser == "chrome":
        return bool(shutil.which("google-chrome") or shutil.which("google-chrome-stable")) or has_system_flatpak("com.google.Chrome")
    if browser == "chromium":
        return bool(shutil.which("chromium") or shutil.which("chromium-browser")) or has_system_flatpak("org.chromium.Chromium")
    return False


def detect_mpv_installed() -> bool:
    return bool(shutil.which("mpv"))


def detect_libreoffice_installed() -> bool:
    return bool(shutil.which("libreoffice") or shutil.which("soffice")) or has_system_flatpak(
        "org.libreoffice.LibreOffice"
    )


def detect_gnome_kiosk_installed() -> bool:
    return bool(shutil.which("gnome-kiosk"))


def has_battery(power_supply_dir: Path = Path("/sys/class/power_supply")) -> bool:
    """Return True if the machine has a system battery (excluding wireless HID peripheral batteries)."""
    if not power_supply_dir.is_dir():
        return False
    try:
        entries = sorted(power_supply_dir.iterdir())
    except OSError:
        return False
    for dev in entries:
        type_file = dev / "type"
        if not type_file.is_file():
            continue
        try:
            dev_type = type_file.read_text(encoding="utf-8", errors="replace").strip().lower()
        except OSError:
            continue
        if dev_type != "battery":
            continue
        scope_file = dev / "scope"
        if scope_file.is_file():
            try:
                scope = scope_file.read_text(encoding="utf-8", errors="replace").strip().lower()
                if scope == "device":
                    continue
            except OSError:
                pass
        return True
    return False


def _strip_field_codes(exec_line: str) -> list[str]:
    try:
        tokens = shlex.split(exec_line)
    except ValueError:
        return []
    return [t for t in tokens if not (t.startswith("%") and len(t) == 2)]


def list_installed_apps(dirs: tuple[Path, ...] = APP_DESKTOP_DIRS) -> list[InstalledApp]:
    apps: dict[str, InstalledApp] = {}
    for base in dirs:
        if not base.is_dir():
            continue
        for desktop_file in sorted(base.glob("*.desktop")):
            if desktop_file.name in apps:
                continue
            try:
                content = desktop_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            in_main = False
            name = ""
            exec_line = ""
            icon = "application-x-executable-symbolic"
            no_display = False
            hidden = False
            app_type = ""
            for raw_line in content.splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("["):
                    in_main = line == "[Desktop Entry]"
                    continue
                if not in_main or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k == "Type":
                    app_type = v
                elif k == "Name" and not name:
                    name = v
                elif k == "Exec" and not exec_line:
                    exec_line = v
                elif k == "Icon":
                    icon = v
                elif k == "NoDisplay" and v.lower() == "true":
                    no_display = True
                elif k == "Hidden" and v.lower() == "true":
                    hidden = True
            if app_type != "Application" or no_display or hidden or not name or not exec_line:
                continue
            if desktop_file.name == "com.anduinos.Kiosk.desktop":
                continue
            argv = _strip_field_codes(exec_line)
            if not argv:
                continue
            is_steam = "steam" in desktop_file.name.lower() or Path(argv[0]).name == "steam"
            apps[desktop_file.name] = InstalledApp(
                desktop_id=desktop_file.name,
                name=name,
                exec_argv=tuple(argv),
                icon=icon,
                is_steam=is_steam,
            )
    return sorted(apps.values(), key=lambda a: (not a.is_steam, a.name.lower()))


def build_target_exec(cfg: KioskConfig) -> list[str]:
    """Return the concrete argv to execute (v2 primitive ``cfg.command`` directly)."""
    return [tok for tok in cfg.command if tok.strip()]
