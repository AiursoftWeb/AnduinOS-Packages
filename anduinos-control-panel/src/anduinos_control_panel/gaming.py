"""Gaming readiness inspection, optional tools, and Game Mode Control Panel UI."""

from __future__ import annotations

from dataclasses import dataclass
import gettext
import grp
import os
from pathlib import Path
import platform
import pwd
import re
import shutil
import stat
import subprocess
import threading


LOCALE_DIR = "/usr/share/locale"
TEXT_DOMAIN = "anduinos-control-panel"
gettext.bindtextdomain(TEXT_DOMAIN, LOCALE_DIR)


def _(message: str) -> str:
    return gettext.dgettext(TEXT_DOMAIN, message)


GAMING_HELPER = "/usr/libexec/anduinos-control-panel/gaming-helper"
SPLIT_LOCK_SYSCTL_PATH = Path("/etc/sysctl.d/80-anduinos-gaming.conf")
SPLIT_LOCK_PROC_PATH = Path("/proc/sys/kernel/split_lock_mitigate")
MAX_MAP_COUNT_PROC_PATH = Path("/proc/sys/vm/max_map_count")
NTSYNC_DEVICE_PATH = Path("/dev/ntsync")
PCI_DEVICES_DIR = Path("/sys/bus/pci/devices")

STEAM_FLATPAK_ID = "com.valvesoftware.Steam"
BOTTLES_FLATPAK_ID = "com.usebottles.bottles"
PROTONUP_FLATPAK_ID = "net.davidotek.pupgui2"

GAMEMODE_PACKAGE = "gamemode"
GAMEMODE_DAEMON_PACKAGE = "gamemode-daemon"
CONTROLLER_PACKAGES = ("steam-devices", "steam-launcher")
XBOX_DRIVER_PACKAGE = "anduinos-xbox-controller-driver"
URESOURCED_PACKAGE = "anduinos-uresourced"
URESOURCED_SERVICE = "uresourced.service"

RECOMMENDED_MAX_MAP_COUNT = 1048576
FLATHUB_REMOTE = "flathub"
FLATHUB_REPOSITORY = "https://dl.flathub.org/repo/flathub.flatpakrepo"

_SPLIT_LOCK_LINE_RE = re.compile(
    r"^\s*kernel\.split_lock_mitigate\s*=\s*([0-9]+)\s*$"
)


@dataclass(frozen=True)
class GpuInfo:
    name: str
    default: bool
    discrete: bool


@dataclass(frozen=True)
class GamingState:
    arch: str
    gpus: tuple[GpuInfo, ...]
    nvidia_using_nouveau: bool
    ntsync_available: bool
    ntsync_world_rw: bool
    max_map_count: int | None
    controller_rules_installed: bool
    controller_package: str | None
    xbox_driver_installed: bool
    steam_flatpak_installed: bool
    bottles_flatpak_installed: bool
    protonup_flatpak_installed: bool
    gamemode_installed: bool
    gamemode_in_group: bool
    gamemode_group_active: bool
    gamemode_daemon_state: str  # "active" | "inactive" | "unavailable"
    split_lock_supported: bool
    split_lock_live_mitigate: int | None
    split_lock_override_disabled: bool
    uresourced_installed: bool
    uresourced_active: bool = True

    @property
    def is_x86_64(self) -> bool:
        return self.arch == "amd64"

    @property
    def split_lock_mitigation_disabled(self) -> bool:
        if self.split_lock_live_mitigate is not None:
            return self.split_lock_live_mitigate == 0
        return self.split_lock_override_disabled

    @property
    def kernel_ready(self) -> bool:
        return bool(
            self.ntsync_available
            and self.ntsync_world_rw
            and (
                self.max_map_count is None
                or self.max_map_count >= RECOMMENDED_MAX_MAP_COUNT
            )
        )

    @property
    def readiness_issue(self) -> str | None:
        """Return highest-priority foundational issue, or None when ready."""
        if self.nvidia_using_nouveau:
            return "nvidia-nouveau"
        if not self.controller_rules_installed:
            return "controller-rules"
        return None


def detect_architecture(machine: str | None = None) -> str:
    """Normalize host CPU architecture to Debian-style arch names."""
    raw = (machine if machine is not None else platform.machine()).strip().lower()
    mapping = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }
    return mapping.get(raw, raw or "unknown")


def inspect_ntsync(device_path: Path = NTSYNC_DEVICE_PATH) -> tuple[bool, bool]:
    """Return (exists_as_char_device, world_read_write)."""
    try:
        st = device_path.stat()
    except OSError:
        return False, False
    is_char = stat.S_ISCHR(st.st_mode)
    world_rw = (stat.S_IMODE(st.st_mode) & 0o666) == 0o666
    return is_char, bool(is_char and world_rw)


def read_int_proc(path: Path) -> int | None:
    """Read a single integer sysctl value from /proc/sys."""
    try:
        raw = path.read_text(encoding="utf-8").strip()
        return int(raw)
    except (OSError, ValueError):
        return None


def read_split_lock_override(dropin_path: Path = SPLIT_LOCK_SYSCTL_PATH) -> int | None:
    """Parse kernel.split_lock_mitigate value from our managed sysctl drop-in."""
    try:
        content = dropin_path.read_text(encoding="utf-8")
    except OSError:
        return None
    found: int | None = None
    for raw_line in content.splitlines():
        cleaned = raw_line.split("#", 1)[0].strip()
        if not cleaned:
            continue
        match = _SPLIT_LOCK_LINE_RE.match(cleaned)
        if match:
            found = int(match.group(1))
    return found


def parse_switcherooctl_gpus(output: str) -> tuple[GpuInfo, ...]:
    """Parse `switcherooctl list` stdout into structured GPU entries."""
    gpus: list[GpuInfo] = []
    name: str | None = None
    default = False
    discrete = False

    def flush() -> None:
        nonlocal name, default, discrete
        if name:
            gpus.append(GpuInfo(name=name, default=default, discrete=discrete))
        name = None
        default = False
        discrete = False

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if line.startswith("Device:"):
            flush()
            continue
        if line.startswith("Name:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("Default:"):
            default = line.split(":", 1)[1].strip().lower() == "yes"
        elif line.startswith("Discrete:"):
            discrete = line.split(":", 1)[1].strip().lower() == "yes"
    flush()
    return tuple(gpus)


def detect_nvidia_on_nouveau(pci_dir: Path = PCI_DEVICES_DIR) -> bool:
    """Return True if an NVIDIA display controller is bound to nouveau."""
    if not pci_dir.is_dir():
        return False
    try:
        devices = sorted(pci_dir.iterdir())
    except OSError:
        return False
    for dev in devices:
        try:
            vendor = (dev / "vendor").read_text(encoding="utf-8").strip().lower()
            dev_class = (dev / "class").read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        # PCI display controller class prefix 0x03xxxx, NVIDIA vendor 0x10de
        if vendor != "0x10de" or not dev_class.startswith("0x03"):
            continue
        driver_link = dev / "driver"
        if not driver_link.is_symlink():
            continue
        try:
            driver_name = Path(os.readlink(driver_link)).name
        except OSError:
            continue
        if driver_name == "nouveau":
            return True
    return False


def inspect_gamemode_group(
    username: str | None = None,
    *,
    group_path: Path | None = None,
    active_gids: set[int] | None = None,
) -> tuple[bool, bool]:
    """Return (user_listed_in_gamemode_group, gamemode_gid_active_in_session)."""
    if username is None:
        try:
            username = pwd.getpwuid(os.getuid()).pw_name
        except KeyError:
            username = os.environ.get("USER", "")
    if not username:
        return False, False

    gid: int | None = None
    members: set[str] = set()
    if group_path is not None:
        try:
            for line in group_path.read_text(encoding="utf-8").splitlines():
                parts = line.split(":")
                if len(parts) >= 4 and parts[0] == "gamemode":
                    gid = int(parts[2])
                    members = {m.strip() for m in parts[3].split(",") if m.strip()}
                    break
        except (OSError, ValueError):
            return False, False
    else:
        try:
            entry = grp.getgrnam("gamemode")
            gid = entry.gr_gid
            members = set(entry.gr_mem)
        except KeyError:
            return False, False

    if gid is None:
        return False, False
    in_etc_group = username in members
    if active_gids is None:
        try:
            active_gids = set(os.getgroups()) | {os.getgid()}
        except OSError:
            active_gids = set()
    return in_etc_group, (gid in active_gids)


def probe_gamemode_daemon_state() -> str:
    """Query `gamemoded -s` without failing if the daemon is absent."""
    gamemoded = shutil.which("gamemoded")
    if not gamemoded:
        return "unavailable"
    try:
        proc = subprocess.run(
            [gamemoded, "-s"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    combined = (proc.stdout + "\n" + proc.stderr).lower()
    if "gamemode is active" in combined:
        return "active"
    if "gamemode is inactive" in combined:
        return "inactive"
    return "inactive" if proc.returncode == 0 else "unavailable"


def probe_uresourced_active() -> bool:
    """Return True when systemd reports uresourced.service as active."""
    systemctl = shutil.which("systemctl")
    if not systemctl:
        return False
    try:
        proc = subprocess.run(
            [systemctl, "is-active", URESOURCED_SERVICE],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "active"


def inspect_gaming(
    *,
    package_installed_fn=None,
    flatpak_installed_fn=None,
    arch: str | None = None,
    ntsync_path: Path = NTSYNC_DEVICE_PATH,
    max_map_path: Path = MAX_MAP_COUNT_PROC_PATH,
    split_lock_proc_path: Path = SPLIT_LOCK_PROC_PATH,
    split_lock_dropin_path: Path = SPLIT_LOCK_SYSCTL_PATH,
    pci_dir: Path = PCI_DEVICES_DIR,
    switcherooctl_output: str | None = None,
    gamemode_group_probe=None,
    gamemode_daemon_probe=None,
    uresourced_active_probe=None,
) -> GamingState:
    """Collect side-effect-free live gaming readiness and Game Mode state."""
    if package_installed_fn is None:
        from .model import package_installed as package_installed_fn
    if flatpak_installed_fn is None:
        from .model import flatpak_installed as flatpak_installed_fn

    resolved_arch = detect_architecture(arch)

    gpus: tuple[GpuInfo, ...] = ()
    if switcherooctl_output is not None:
        gpus = parse_switcherooctl_gpus(switcherooctl_output)
    elif shutil.which("switcherooctl"):
        try:
            proc = subprocess.run(
                ["switcherooctl", "list"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
                env={**os.environ, "LC_ALL": "C"},
            )
            if proc.returncode == 0:
                gpus = parse_switcherooctl_gpus(proc.stdout)
        except (OSError, subprocess.SubprocessError):
            gpus = ()

    nvidia_nouveau = detect_nvidia_on_nouveau(pci_dir)
    ntsync_ok, ntsync_rw = inspect_ntsync(ntsync_path)
    max_map = read_int_proc(max_map_path)

    controller_pkg = next(
        (pkg for pkg in CONTROLLER_PACKAGES if package_installed_fn(pkg)),
        None,
    )
    xbox_installed = bool(package_installed_fn(XBOX_DRIVER_PACKAGE))
    steam_installed = bool(flatpak_installed_fn(STEAM_FLATPAK_ID))
    bottles_installed = bool(flatpak_installed_fn(BOTTLES_FLATPAK_ID))
    protonup_installed = bool(flatpak_installed_fn(PROTONUP_FLATPAK_ID))

    gamemode_installed = bool(
        package_installed_fn(GAMEMODE_PACKAGE)
        and package_installed_fn(GAMEMODE_DAEMON_PACKAGE)
    )
    if gamemode_installed:
        gm_group_fn = gamemode_group_probe or inspect_gamemode_group
        gm_in_group, gm_group_active = gm_group_fn()
        gm_daemon_fn = gamemode_daemon_probe or probe_gamemode_daemon_state
        gm_daemon_state = gm_daemon_fn()
    else:
        gm_in_group, gm_group_active = False, False
        gm_daemon_state = "unavailable"

    split_lock_live = read_int_proc(split_lock_proc_path)
    split_lock_supported = split_lock_live is not None
    split_lock_override = read_split_lock_override(split_lock_dropin_path)
    split_lock_override_disabled = split_lock_override == 0

    uresourced_installed = bool(package_installed_fn(URESOURCED_PACKAGE))
    if uresourced_installed:
        uresourced_fn = uresourced_active_probe or probe_uresourced_active
        uresourced_active = bool(uresourced_fn())
    else:
        uresourced_active = False

    return GamingState(
        arch=resolved_arch,
        gpus=gpus,
        nvidia_using_nouveau=nvidia_nouveau,
        ntsync_available=ntsync_ok,
        ntsync_world_rw=ntsync_rw,
        max_map_count=max_map,
        controller_rules_installed=controller_pkg is not None,
        controller_package=controller_pkg,
        xbox_driver_installed=xbox_installed,
        steam_flatpak_installed=steam_installed,
        bottles_flatpak_installed=bottles_installed,
        protonup_flatpak_installed=protonup_installed,
        gamemode_installed=gamemode_installed,
        gamemode_in_group=gm_in_group,
        gamemode_group_active=gm_group_active,
        gamemode_daemon_state=gm_daemon_state,
        split_lock_supported=split_lock_supported,
        split_lock_live_mitigate=split_lock_live,
        split_lock_override_disabled=split_lock_override_disabled,
        uresourced_installed=uresourced_installed,
        uresourced_active=uresourced_active,
    )


def create_gaming_window(owner):
    """Build and return the 2-page Glass Card GamingWindow (lazy GTK import)."""

    from gi.repository import Adw, GLib, Gtk
    from .glass import apply_glass_window

    def _esc(text: str) -> str:
        return GLib.markup_escape_text(text)

    class GamingWindow(Adw.Window):
        def __init__(self, parent):
            super().__init__(
                transient_for=parent,
                modal=True,
                title=_("Gaming"),
                default_width=680,
                default_height=700,
            )
            self.owner = parent
            self.busy = False
            self._updating = False
            self.state: GamingState | None = None

            apply_glass_window(self)
            toolbar = Adw.ToolbarView()

            self.view_stack = Adw.ViewStack()
            self.view_switcher = Adw.ViewSwitcher(
                stack=self.view_stack,
                policy=Adw.ViewSwitcherPolicy.WIDE,
            )
            header = Adw.HeaderBar()
            header.set_title_widget(self.view_switcher)
            toolbar.add_top_bar(header)
            self.set_content(toolbar)

            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            toolbar.set_content(outer)

            self.view_stack.set_vexpand(True)
            outer.append(self.view_stack)

            # ── Page 1: Readiness & Tools ──────────────────────────────────
            page1_scroll = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                vexpand=True,
            )
            page1_scroll.set_overlay_scrolling(False)
            page1 = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=18,
                margin_top=20,
                margin_bottom=18,
                margin_start=24,
                margin_end=24,
            )
            page1_scroll.set_child(page1)

            # Spotlight card
            self.spotlight_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=14,
                margin_top=0,
            )
            self.spotlight_box.add_css_class("card")
            self.spotlight_box.add_css_class("cp-gaming-spotlight")
            self.spotlight_icon = Gtk.Image(pixel_size=28, valign=Gtk.Align.CENTER)
            self.spotlight_box.append(self.spotlight_icon)

            spot_text = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=3,
                hexpand=True,
                valign=Gtk.Align.CENTER,
            )
            self.spotlight_title = Gtk.Label(xalign=0, wrap=True)
            self.spotlight_title.add_css_class("heading")
            self.spotlight_subtitle = Gtk.Label(xalign=0, wrap=True)
            self.spotlight_subtitle.add_css_class("dim-label")
            spot_text.append(self.spotlight_title)
            spot_text.append(self.spotlight_subtitle)
            self.spotlight_box.append(spot_text)

            self.spotlight_button = Gtk.Button(valign=Gtk.Align.CENTER)
            self.spotlight_button.connect("clicked", self._on_spotlight_clicked)
            self.spotlight_box.append(self.spotlight_button)
            page1.append(self.spotlight_box)

            # System Readiness group
            readiness_group = Adw.PreferencesGroup(
                title=_esc(_("System Readiness")),
                description=_esc(
                    _(
                        "Core graphics, controller permissions, and kernel features for gaming."
                    )
                ),
            )

            self.gpu_row = Adw.ActionRow(
                title=_esc(_("Graphics & GPU")),
                activatable=False,
            )
            self.gpu_row.set_focusable(False)
            self.gpu_row.add_prefix(
                Gtk.Image.new_from_icon_name("video-display-symbolic")
            )
            self.gpu_icon = self._make_status_icon()
            self.gpu_row.add_suffix(self.gpu_icon)
            self.gpu_button = Gtk.Button(
                label=_("Driver Center"), valign=Gtk.Align.CENTER
            )
            self.gpu_button.add_css_class("suggested-action")
            self.gpu_button.connect(
                "clicked",
                lambda _b: self.owner._launch(["anduinos-driver-center"]),
            )
            self.gpu_row.add_suffix(self.gpu_button)
            readiness_group.add(self.gpu_row)

            self.controller_row = Adw.ActionRow(
                title=_esc(_("Universal Controller Permissions")),
                activatable=False,
            )
            self.controller_row.set_focusable(False)
            self.controller_row.add_prefix(
                Gtk.Image.new_from_icon_name("input-gaming-symbolic")
            )
            self.controller_icon = self._make_status_icon()
            self.controller_row.add_suffix(self.controller_icon)
            self.controller_fix_button = Gtk.Button(
                label=_("Install Rules"), valign=Gtk.Align.CENTER
            )
            self.controller_fix_button.add_css_class("suggested-action")
            self.controller_fix_button.connect(
                "clicked", self._install_controller_rules
            )
            self.controller_row.add_suffix(self.controller_fix_button)
            readiness_group.add(self.controller_row)

            self.xbox_row = Adw.ActionRow(
                title=_esc(_("Xbox Wireless Controller Driver")),
                activatable=False,
            )
            self.xbox_row.set_focusable(False)
            self.xbox_row.add_prefix(
                Gtk.Image.new_from_icon_name("input-gaming-symbolic")
            )
            self.xbox_icon = self._make_status_icon()
            self.xbox_row.add_suffix(self.xbox_icon)
            self.xbox_pill = self._make_pill()
            self.xbox_row.add_suffix(self.xbox_pill)
            self.xbox_button = Gtk.Button(
                label=_("Driver Center"), valign=Gtk.Align.CENTER
            )
            self.xbox_button.connect(
                "clicked",
                lambda _b: self.owner._launch(
                    ["anduinos-driver-center", "--page", "xbox"]
                ),
            )
            self.xbox_row.add_suffix(self.xbox_button)
            readiness_group.add(self.xbox_row)

            self.kernel_row = Adw.ActionRow(
                title=_esc(_("Kernel Sync & Memory Limits")),
                activatable=False,
            )
            self.kernel_row.set_focusable(False)
            self.kernel_row.add_prefix(
                Gtk.Image.new_from_icon_name("emblem-system-symbolic")
            )
            self.kernel_icon = self._make_status_icon()
            self.kernel_row.add_suffix(self.kernel_icon)
            self.kernel_pill = self._make_pill()
            self.kernel_row.add_suffix(self.kernel_pill)
            readiness_group.add(self.kernel_row)

            self._readiness_button_size_group = Gtk.SizeGroup(
                mode=Gtk.SizeGroupMode.HORIZONTAL
            )
            for btn in (self.gpu_button, self.controller_fix_button, self.xbox_button):
                self._readiness_button_size_group.add_widget(btn)

            page1.append(readiness_group)

            # Platforms & Tools group (Flatpak, zero host i386 on x86_64)
            self.tools_group = Adw.PreferencesGroup(
                title=_esc(_("Platforms & Tools")),
                description=_esc(
                    _(
                        "Sandboxed Flatpak apps include their own 32-bit graphics libraries without modifying system packages."
                    )
                ),
            )

            self.steam_row = Adw.ActionRow(
                title=_esc(_("Steam")),
                subtitle=_esc(
                    _(
                        "Steam client via Flathub with bundled 32-bit Vulkan and graphics libraries."
                    )
                ),
                activatable=False,
            )
            self.steam_row.set_focusable(False)
            self.steam_row.add_prefix(
                Gtk.Image.new_from_icon_name("applications-games-symbolic")
            )
            self.steam_pill = self._make_pill()
            self.steam_row.add_suffix(self.steam_pill)
            self.steam_button = Gtk.Button(valign=Gtk.Align.CENTER)
            self.steam_button.connect("clicked", self._on_steam_clicked)
            self.steam_row.add_suffix(self.steam_button)
            self.tools_group.add(self.steam_row)

            self.bottles_row = Adw.ActionRow(
                title=_esc(_("Bottles")),
                subtitle=_esc(
                    _(
                        "Run standalone Windows games and launchers in isolated compatibility environments."
                    )
                ),
                activatable=False,
            )
            self.bottles_row.set_focusable(False)
            self.bottles_row.add_prefix(
                Gtk.Image.new_from_icon_name("system-run-symbolic")
            )
            self.bottles_pill = self._make_pill()
            self.bottles_row.add_suffix(self.bottles_pill)
            self.bottles_button = Gtk.Button(valign=Gtk.Align.CENTER)
            self.bottles_button.connect("clicked", self._on_bottles_clicked)
            self.bottles_row.add_suffix(self.bottles_button)
            self.tools_group.add(self.bottles_row)

            self.protonup_row = Adw.ActionRow(
                title=_esc(_("ProtonUp-Qt")),
                subtitle=_esc(
                    _(
                        "Install and manage community GE-Proton and Wine compatibility builds."
                    )
                ),
                activatable=False,
            )
            self.protonup_row.set_focusable(False)
            self.protonup_row.add_prefix(
                Gtk.Image.new_from_icon_name("emblem-system-symbolic")
            )
            self.protonup_pill = self._make_pill()
            self.protonup_row.add_suffix(self.protonup_pill)
            self.protonup_button = Gtk.Button(valign=Gtk.Align.CENTER)
            self.protonup_button.connect("clicked", self._on_protonup_clicked)
            self.protonup_row.add_suffix(self.protonup_button)
            self.tools_group.add(self.protonup_row)

            self._tools_button_size_group = Gtk.SizeGroup(
                mode=Gtk.SizeGroupMode.HORIZONTAL
            )
            for btn in (self.steam_button, self.bottles_button, self.protonup_button):
                self._tools_button_size_group.add_widget(btn)

            page1.append(self.tools_group)

            readiness_page = self.view_stack.add_titled_with_icon(
                page1_scroll,
                "readiness",
                _("Readiness & Tools"),
                "input-gaming-symbolic",
            )
            readiness_page.set_needs_attention(False)

            # ── Page 2: Game Mode ──────────────────────────────────────────
            page2_scroll = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                vexpand=True,
            )
            page2_scroll.set_overlay_scrolling(False)
            page2 = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=18,
                margin_top=20,
                margin_bottom=18,
                margin_start=24,
                margin_end=24,
            )
            page2_scroll.set_child(page2)

            gm_group = Adw.PreferencesGroup(
                title=_esc(_("Game Mode")),
                description=_esc(
                    _(
                        "Feral GameMode applies high-performance CPU scheduling, I/O priority, and screensaver inhibition while a game runs, with zero background overhead when idle."
                    )
                ),
            )

            self.gamemode_row = Adw.ActionRow(
                title=_esc(_("Feral GameMode")),
                activatable=False,
            )
            self.gamemode_row.set_focusable(False)
            self.gamemode_row.add_prefix(
                Gtk.Image.new_from_icon_name("power-profile-performance-symbolic")
            )
            self.gamemode_icon = self._make_status_icon()
            self.gamemode_row.add_suffix(self.gamemode_icon)
            self.gamemode_pill = self._make_pill()
            self.gamemode_row.add_suffix(self.gamemode_pill)
            self.gamemode_primary_button = Gtk.Button(valign=Gtk.Align.CENTER)
            self.gamemode_primary_button.connect(
                "clicked", self._on_gamemode_primary_clicked
            )
            self.gamemode_row.add_suffix(self.gamemode_primary_button)
            gm_group.add(self.gamemode_row)

            self.gm_tip_row = Adw.ActionRow(
                title=_esc(_("How games activate GameMode")),
                subtitle=_esc(
                    _(
                        "In Steam (including Flatpak) and other launchers, set a game's launch options to gamemoderun %command%. Flatpak relays requests through the desktop GameMode portal."
                    )
                ),
                activatable=False,
            )
            self.gm_tip_row.set_focusable(False)
            self.gm_tip_row.add_prefix(
                Gtk.Image.new_from_icon_name("dialog-information-symbolic")
            )
            gm_group.add(self.gm_tip_row)
            page2.append(gm_group)

            self.tuning_group = Adw.PreferencesGroup(
                title=_esc(_("Performance Tuning")),
                description=_esc(
                    _(
                        "Optional system-level optimizations managed via reversible configuration files."
                    )
                ),
            )

            self.split_lock_switch = Adw.SwitchRow(
                title=_esc(_("Disable Intel split-lock throttling (Not recommended)")),
                subtitle=_esc(
                    _(
                        "Benefit: fixes severe stutter in some older Windows and Proton games on Intel CPUs. Cost: removes kernel bus-lock throttling, so a buggy or untrusted app could briefly stall the whole system (kernel.split_lock_mitigate=0)."
                    )
                ),
            )
            self.split_lock_switch.add_prefix(
                Gtk.Image.new_from_icon_name("preferences-system-symbolic")
            )
            self.split_lock_switch.connect(
                "notify::active", self._on_split_lock_toggled
            )
            self.tuning_group.add(self.split_lock_switch)

            self.uresourced_row = Adw.ActionRow(
                title=_esc(_("Foreground Resource Protection")),
                activatable=False,
            )
            self.uresourced_row.set_focusable(False)
            self.uresourced_row.add_prefix(
                Gtk.Image.new_from_icon_name("computer-symbolic")
            )
            self.uresourced_icon = self._make_status_icon()
            self.uresourced_row.add_suffix(self.uresourced_icon)
            self.uresourced_pill = self._make_pill()
            self.uresourced_row.add_suffix(self.uresourced_pill)
            self.uresourced_fix_button = Gtk.Button(
                label=_("Start Service"),
                valign=Gtk.Align.CENTER,
            )
            self.uresourced_fix_button.add_css_class("suggested-action")
            self.uresourced_fix_button.connect(
                "clicked", self._on_uresourced_fix_clicked
            )
            self.uresourced_fix_button.set_visible(False)
            self.uresourced_row.add_suffix(self.uresourced_fix_button)
            self.tuning_group.add(self.uresourced_row)
            page2.append(self.tuning_group)

            self.view_stack.add_titled_with_icon(
                page2_scroll,
                "game-mode",
                _("Game Mode"),
                "power-profile-performance-symbolic",
            )

            # ── Shared bottom status / progress / output / action bar ─────
            outer.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
            footer_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=8,
                margin_top=10,
                margin_bottom=14,
                margin_start=24,
                margin_end=24,
            )
            self.status_label = Gtk.Label(wrap=True, xalign=0)
            self.status_label.set_visible(False)
            footer_box.append(self.status_label)

            self.progress = Gtk.ProgressBar()
            self.progress.set_visible(False)
            footer_box.append(self.progress)

            self.output_expander = Gtk.Expander(label=_("Advanced Output"))
            self.output = Gtk.TextView(
                editable=False,
                cursor_visible=False,
                monospace=True,
                wrap_mode=Gtk.WrapMode.WORD_CHAR,
                top_margin=8,
                bottom_margin=8,
                left_margin=10,
                right_margin=10,
            )
            output_scroll = Gtk.ScrolledWindow(
                min_content_height=130,
                margin_top=8,
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            )
            output_scroll.add_css_class("card")
            output_scroll.set_overflow(Gtk.Overflow.HIDDEN)
            output_scroll.set_child(self.output)
            self.output_expander.set_child(output_scroll)
            self.output_expander.set_visible(False)
            footer_box.append(self.output_expander)

            action_bar = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                margin_top=4,
            )
            self.refresh_button = Gtk.Button(label=_("Refresh"))
            self.refresh_button.connect("clicked", lambda _btn: self.refresh())
            action_bar.append(self.refresh_button)

            action_bar.append(Gtk.Box(hexpand=True))

            self.close_button = Gtk.Button(label=_("Close"))
            self.close_button.connect("clicked", lambda _btn: self.close())
            action_bar.append(self.close_button)
            footer_box.append(action_bar)
            outer.append(footer_box)

            self._spotlight_action = "none"
            self.refresh()

        @staticmethod
        def _make_status_icon() -> Gtk.Image:
            icon = Gtk.Image(pixel_size=18, valign=Gtk.Align.CENTER)
            return icon

        @staticmethod
        def _set_status_icon(icon: Gtk.Image, name: str, css_class: str) -> None:
            for cls in ("success", "warning", "dim-label"):
                icon.remove_css_class(cls)
            icon.set_from_icon_name(name)
            icon.add_css_class(css_class)

        @staticmethod
        def _make_pill() -> Gtk.Label:
            pill = Gtk.Label(valign=Gtk.Align.CENTER)
            pill.add_css_class("cp-pill")
            return pill

        @staticmethod
        def _set_pill(pill: Gtk.Label, text: str, variant: str) -> None:
            for cls in (
                "cp-pill-installed",
                "cp-pill-muted",
                "cp-pill-accent",
                "cp-pill-warning",
            ):
                pill.remove_css_class(cls)
            pill.add_css_class(f"cp-pill-{variant}")
            pill.set_text(text)

        def select_page(self, name: str) -> None:
            if name in ("readiness", "game-mode"):
                self.view_stack.set_visible_child_name(name)

        def _set_status(self, message: str, *, error: bool = False) -> None:
            self.status_label.remove_css_class("error")
            self.status_label.remove_css_class("dim-label")
            self.status_label.add_css_class("error" if error else "dim-label")
            self.status_label.set_text(message)
            self.status_label.set_visible(bool(message))

        def _sync_sensitivity(self) -> None:
            enabled = not self.busy
            state = self.state
            self.refresh_button.set_sensitive(enabled)
            self.close_button.set_sensitive(enabled)
            self.spotlight_button.set_sensitive(enabled)
            self.gpu_button.set_sensitive(enabled)
            self.controller_fix_button.set_sensitive(enabled)
            self.xbox_button.set_sensitive(enabled)
            self.gamemode_primary_button.set_sensitive(enabled)
            self.uresourced_fix_button.set_sensitive(enabled)
            x86_ok = bool(state and state.is_x86_64)
            self.steam_button.set_sensitive(
                enabled and (x86_ok or bool(state and state.steam_flatpak_installed))
            )
            self.bottles_button.set_sensitive(
                enabled and (x86_ok or bool(state and state.bottles_flatpak_installed))
            )
            self.protonup_button.set_sensitive(
                enabled and (x86_ok or bool(state and state.protonup_flatpak_installed))
            )
            self.split_lock_switch.set_sensitive(
                enabled and bool(state and state.split_lock_supported)
            )
            self.set_deletable(enabled)

        def refresh(self) -> None:
            self.state = inspect_gaming()
            state = self.state
            self._updating = True
            try:
                # 1. Spotlight Card
                self.spotlight_box.remove_css_class("cp-gaming-spotlight-ready")
                self.spotlight_box.remove_css_class("cp-gaming-spotlight-attention")
                self.spotlight_button.remove_css_class("suggested-action")
                issue = state.readiness_issue
                if issue == "nvidia-nouveau":
                    self.spotlight_box.add_css_class("cp-gaming-spotlight-attention")
                    self.spotlight_icon.set_from_icon_name("dialog-warning-symbolic")
                    self.spotlight_title.set_text(_("Install NVIDIA Graphics Driver"))
                    self.spotlight_subtitle.set_text(
                        _(
                            "Your NVIDIA GPU is currently using the basic open-source nouveau driver. Install the recommended driver in Driver Center for full gaming performance."
                        )
                    )
                    self.spotlight_button.set_label(_("Open Driver Center"))
                    self.spotlight_button.add_css_class("suggested-action")
                    self.spotlight_button.set_visible(True)
                    self._spotlight_action = "driver-center-gpu"
                elif issue == "controller-rules":
                    self.spotlight_box.add_css_class("cp-gaming-spotlight-attention")
                    self.spotlight_icon.set_from_icon_name("dialog-warning-symbolic")
                    self.spotlight_title.set_text(
                        _("Controller Permissions Missing")
                    )
                    self.spotlight_subtitle.set_text(
                        _(
                            "The steam-devices udev rules package was removed. Reinstall it to restore plug-and-play access for PlayStation, Nintendo, and third-party controllers."
                        )
                    )
                    self.spotlight_button.set_label(_("Install Rules"))
                    self.spotlight_button.add_css_class("suggested-action")
                    self.spotlight_button.set_visible(True)
                    self._spotlight_action = "install-controller-rules"
                else:
                    self.spotlight_box.add_css_class("cp-gaming-spotlight-ready")
                    self.spotlight_icon.set_from_icon_name("object-select-symbolic")
                    if not state.is_x86_64:
                        self.spotlight_title.set_text(_("Ready for Gaming (ARM64)"))
                        if state.kernel_ready:
                            self.spotlight_subtitle.set_text(
                                _(
                                    "Controller support and kernel optimizations are active. Steam, Bottles, and ProtonUp-Qt on Flathub require x86_64."
                                )
                            )
                        else:
                            self.spotlight_subtitle.set_text(
                                _(
                                    "Controller support is active. Steam, Bottles, and ProtonUp-Qt on Flathub require x86_64."
                                )
                            )
                    elif state.kernel_ready:
                        self.spotlight_title.set_text(_("Ready for Gaming"))
                        self.spotlight_subtitle.set_text(
                            _(
                                "Graphics, controller support, and kernel performance optimizations are active."
                            )
                        )
                    else:
                        self.spotlight_title.set_text(_("Ready for Gaming"))
                        self.spotlight_subtitle.set_text(
                            _(
                                "Graphics and controller support are active. Optional kernel sync optimization is not active on this kernel."
                            )
                        )
                    if state.steam_flatpak_installed:
                        self.spotlight_button.set_label(_("Open Steam"))
                        self.spotlight_button.set_visible(True)
                        self._spotlight_action = "open-steam"
                    elif state.is_x86_64:
                        self.spotlight_button.set_label(_("Install Steam"))
                        self.spotlight_button.add_css_class("suggested-action")
                        self.spotlight_button.set_visible(True)
                        self._spotlight_action = "install-steam"
                    else:
                        self.spotlight_button.set_visible(False)
                        self._spotlight_action = "none"

                # 2. System Readiness rows
                if state.nvidia_using_nouveau:
                    self.gpu_row.set_subtitle(
                        _esc(
                            _(
                                "NVIDIA GPU detected on open-source nouveau driver — install recommended driver for full Vulkan performance."
                            )
                        )
                    )
                    self._set_status_icon(
                        self.gpu_icon, "dialog-warning-symbolic", "warning"
                    )
                    self.gpu_icon.set_visible(True)
                    self.gpu_button.add_css_class("suggested-action")
                    self.gpu_button.set_visible(True)
                elif state.gpus:
                    gpu_names = " · ".join(g.name for g in state.gpus)
                    if len(state.gpus) > 1:
                        self.gpu_row.set_subtitle(
                            _esc(_("%s (hybrid GPU switching ready)") % gpu_names)
                        )
                    else:
                        self.gpu_row.set_subtitle(_esc(gpu_names))
                    self._set_status_icon(
                        self.gpu_icon, "object-select-symbolic", "success"
                    )
                    self.gpu_icon.set_visible(True)
                    self.gpu_button.set_visible(False)
                else:
                    self.gpu_row.set_subtitle(
                        _esc(_("Standard display graphics detected."))
                    )
                    self._set_status_icon(
                        self.gpu_icon, "info-outline-symbolic", "dim-label"
                    )
                    self.gpu_icon.set_visible(True)
                    self.gpu_button.remove_css_class("suggested-action")
                    self.gpu_button.set_visible(True)

                if state.controller_rules_installed:
                    self.controller_row.set_subtitle(
                        _esc(
                            _(
                                "PlayStation, Nintendo Switch, 8BitDo, Valve, and VR controllers (%s)."
                            )
                            % (state.controller_package or "steam-devices")
                        )
                    )
                    self._set_status_icon(
                        self.controller_icon, "object-select-symbolic", "success"
                    )
                    self.controller_fix_button.set_visible(False)
                else:
                    self.controller_row.set_subtitle(
                        _esc(
                            _(
                                "steam-devices is not installed. Non-root access to raw HID controllers and /dev/uinput may be unavailable."
                            )
                        )
                    )
                    self._set_status_icon(
                        self.controller_icon, "dialog-warning-symbolic", "warning"
                    )
                    self.controller_fix_button.set_visible(True)

                if state.xbox_driver_installed:
                    self.xbox_row.set_subtitle(
                        _esc(
                            _(
                                "Enhanced Bluetooth and rumble driver (xpadneo) is installed."
                            )
                        )
                    )
                    self._set_status_icon(
                        self.xbox_icon, "object-select-symbolic", "success"
                    )
                    self.xbox_icon.set_visible(True)
                    self.xbox_pill.set_visible(False)
                    self.xbox_button.set_visible(False)
                else:
                    self.xbox_row.set_subtitle(
                        _esc(
                            _(
                                "Optional enhanced Bluetooth and rumble support for Xbox wireless controllers."
                            )
                        )
                    )
                    self.xbox_icon.set_visible(False)
                    self._set_pill(self.xbox_pill, _("Optional"), "muted")
                    self.xbox_pill.set_visible(True)
                    self.xbox_button.set_visible(True)

                kernel_parts: list[str] = []
                if state.ntsync_available and state.ntsync_world_rw:
                    kernel_parts.append(_("ntsync active (/dev/ntsync)"))
                elif state.ntsync_available:
                    kernel_parts.append(_("ntsync present (restricted permissions)"))
                else:
                    kernel_parts.append(_("ntsync unavailable on this kernel"))
                if state.max_map_count is not None:
                    kernel_parts.append(
                        _("vm.max_map_count = %s") % f"{state.max_map_count:,}"
                    )
                self.kernel_row.set_subtitle(_esc(" · ".join(kernel_parts)))
                if state.kernel_ready:
                    self._set_status_icon(
                        self.kernel_icon, "object-select-symbolic", "success"
                    )
                    self.kernel_icon.set_visible(True)
                    self.kernel_pill.set_visible(False)
                else:
                    self.kernel_icon.set_visible(False)
                    self._set_pill(self.kernel_pill, _("Partial"), "muted")
                    self.kernel_pill.set_visible(True)

                # 3. Platforms & Tools (Flatpak)
                if state.is_x86_64:
                    self.tools_group.set_description(
                        _esc(
                            _(
                                "Sandboxed Flatpak apps include their own 32-bit graphics libraries without modifying system packages."
                            )
                        )
                    )
                else:
                    self.tools_group.set_description(
                        _esc(
                            _(
                                "Steam, Bottles, and ProtonUp-Qt are currently published for x86_64 only on Flathub."
                            )
                        )
                    )
                self._refresh_flatpak_row(
                    installed=state.steam_flatpak_installed,
                    supported=state.is_x86_64,
                    pill=self.steam_pill,
                    button=self.steam_button,
                )
                self._refresh_flatpak_row(
                    installed=state.bottles_flatpak_installed,
                    supported=state.is_x86_64,
                    pill=self.bottles_pill,
                    button=self.bottles_button,
                )
                self._refresh_flatpak_row(
                    installed=state.protonup_flatpak_installed,
                    supported=state.is_x86_64,
                    pill=self.protonup_pill,
                    button=self.protonup_button,
                )

                # 4. Page 2: GameMode
                self.gamemode_primary_button.remove_css_class("suggested-action")
                if not state.gamemode_installed:
                    if state.is_x86_64:
                        gamemode_install_subtitle = _(
                            "Installs native 64-bit gamemode (no i386) and adds your account to the gamemode group. Sign out once after installing to activate CPU governor permissions."
                        )
                    else:
                        gamemode_install_subtitle = _(
                            "Installs GameMode and adds your account to the gamemode group. Sign out once after installing to activate CPU governor permissions."
                        )
                    self.gamemode_row.set_subtitle(_esc(gamemode_install_subtitle))
                    self.gamemode_icon.set_visible(False)
                    self._set_pill(self.gamemode_pill, _("Not installed"), "muted")
                    self.gamemode_pill.set_visible(True)
                    self.gamemode_primary_button.set_label(_("Install GameMode"))
                    self.gamemode_primary_button.add_css_class("suggested-action")
                    self.gamemode_primary_button.set_visible(True)
                elif not state.gamemode_in_group:
                    self.gamemode_row.set_subtitle(
                        _esc(
                            _(
                                "Installed, but your user account is not in the gamemode group yet for automatic CPU governor and nice permissions."
                            )
                        )
                    )
                    self._set_status_icon(
                        self.gamemode_icon, "dialog-warning-symbolic", "warning"
                    )
                    self.gamemode_icon.set_visible(True)
                    self.gamemode_pill.set_visible(False)
                    self.gamemode_primary_button.set_label(_("Grant Permissions"))
                    self.gamemode_primary_button.add_css_class("suggested-action")
                    self.gamemode_primary_button.set_visible(True)
                elif not state.gamemode_group_active:
                    self.gamemode_row.set_subtitle(
                        _esc(
                            _(
                                "Installed and added your account to the gamemode group. No reboot needed — sign out and back in once so your session picks up CPU governor and nice permissions."
                            )
                        )
                    )
                    self.gamemode_icon.set_visible(False)
                    self._set_pill(
                        self.gamemode_pill, _("Sign out to finish"), "accent"
                    )
                    self.gamemode_pill.set_visible(True)
                    can_sign_out = bool(shutil.which("gnome-session-quit"))
                    self.gamemode_primary_button.set_label(_("Sign Out…"))
                    if can_sign_out:
                        self.gamemode_primary_button.add_css_class("suggested-action")
                    self.gamemode_primary_button.set_visible(can_sign_out)
                else:
                    if state.gamemode_daemon_state == "active":
                        self.gamemode_row.set_subtitle(
                            _esc(_("Currently boosting an active game session."))
                        )
                        self.gamemode_icon.set_visible(False)
                        self._set_pill(self.gamemode_pill, _("Active"), "accent")
                        self.gamemode_pill.set_visible(True)
                    else:
                        self.gamemode_row.set_subtitle(
                            _esc(_("Ready on demand — zero idle background usage."))
                        )
                        self._set_status_icon(
                            self.gamemode_icon, "object-select-symbolic", "success"
                        )
                        self.gamemode_icon.set_visible(True)
                        self.gamemode_pill.set_visible(False)
                    self.gamemode_primary_button.set_visible(False)

                if state.is_x86_64:
                    self.gm_tip_row.set_subtitle(
                        _esc(
                            _(
                                "In Steam (including Flatpak) and other launchers, set a game's launch options to gamemoderun %command%. Flatpak relays requests through the desktop GameMode portal."
                            )
                        )
                    )
                else:
                    self.gm_tip_row.set_subtitle(
                        _esc(
                            _(
                                "Launch games with gamemoderun <command> or set launcher options to gamemoderun %command%. Flatpak apps relay requests through the desktop GameMode portal."
                            )
                        )
                    )

                # 5. Split-lock & uresourced
                show_split_lock = state.is_x86_64 or state.split_lock_supported
                self.split_lock_switch.set_visible(show_split_lock)
                if show_split_lock:
                    self.tuning_group.set_description(
                        _esc(
                            _(
                                "Optional system-level optimizations managed via reversible configuration files."
                            )
                        )
                    )
                else:
                    self.tuning_group.set_description(
                        _esc(
                            _(
                                "System-level resource prioritization for active games and desktop sessions."
                            )
                        )
                    )
                if state.split_lock_supported:
                    self.split_lock_switch.set_subtitle(
                        _esc(
                            _(
                                "Benefit: fixes severe stutter in some older Windows and Proton games on Intel CPUs. Cost: removes kernel bus-lock throttling, so a buggy or untrusted app could briefly stall the whole system (kernel.split_lock_mitigate=0)."
                            )
                        )
                    )
                    self.split_lock_switch.set_active(
                        state.split_lock_mitigation_disabled
                    )
                else:
                    self.split_lock_switch.set_subtitle(
                        _esc(
                            _(
                                "Not applicable on this processor or kernel (kernel.split_lock_mitigate is unavailable)."
                            )
                        )
                    )
                    self.split_lock_switch.set_active(False)

                if state.uresourced_installed and state.uresourced_active:
                    self.uresourced_row.set_subtitle(
                        _esc(
                            _(
                                "Prioritizes your active desktop and games over background services."
                            )
                        )
                    )
                    self._set_status_icon(
                        self.uresourced_icon, "object-select-symbolic", "success"
                    )
                    self.uresourced_icon.set_visible(True)
                    self.uresourced_pill.set_visible(False)
                    self.uresourced_fix_button.set_visible(False)
                elif state.uresourced_installed:
                    self.uresourced_row.set_subtitle(
                        _esc(
                            _(
                                "anduinos-uresourced is installed, but uresourced.service is not running."
                            )
                        )
                    )
                    self.uresourced_icon.set_visible(False)
                    self._set_pill(self.uresourced_pill, _("Inactive"), "warning")
                    self.uresourced_pill.set_visible(True)
                    self.uresourced_fix_button.set_visible(True)
                else:
                    self.uresourced_row.set_subtitle(
                        _esc(_("anduinos-uresourced is not installed."))
                    )
                    self.uresourced_icon.set_visible(False)
                    self._set_pill(self.uresourced_pill, _("Not installed"), "muted")
                    self.uresourced_pill.set_visible(True)
                    self.uresourced_fix_button.set_visible(False)
            finally:
                self._updating = False
            self._sync_sensitivity()

        def _refresh_flatpak_row(
            self,
            *,
            installed: bool,
            supported: bool,
            pill: Gtk.Label,
            button: Gtk.Button,
        ) -> None:
            button.remove_css_class("suggested-action")
            if installed:
                self._set_pill(pill, _("Installed"), "installed")
                button.set_label(_("Open"))
            elif not supported:
                self._set_pill(pill, _("x86_64 only"), "muted")
                button.set_label(_("Unavailable"))
            else:
                self._set_pill(pill, _("Not installed"), "muted")
                button.set_label(_("Install"))
                button.add_css_class("suggested-action")

        def _start_streaming(
            self,
            commands: list[list[str]],
            status_running: str,
            status_done: str,
            toast_text: str = "",
        ) -> None:
            if self.busy:
                return
            self.busy = True
            self.progress.set_visible(True)
            self.progress.pulse()
            self.output_expander.set_visible(True)
            self.output_expander.set_expanded(True)
            buf = self.output.get_buffer()
            buf.set_text("")
            self._set_status(status_running)
            self._sync_sensitivity()

            def pulse() -> bool:
                if self.progress.get_visible():
                    self.progress.pulse()
                    return GLib.SOURCE_CONTINUE
                return GLib.SOURCE_REMOVE

            GLib.timeout_add(100, pulse)

            def completed() -> None:
                self.busy = False
                self.progress.set_visible(False)
                self.refresh()
                self.owner._rebuild_categories()
                self._set_status(status_done)
                if toast_text:
                    self.owner.toast_overlay.add_toast(Adw.Toast.new(toast_text))

            def failed(reason: str) -> None:
                self.busy = False
                self.progress.set_visible(False)
                self.refresh()
                self._set_status(reason, error=True)

            self.owner._run_streaming_commands(
                commands, buf, self.output, completed, failed
            )

        def _on_uresourced_fix_clicked(self, _button) -> None:
            self._run_quick_helper(
                ["/usr/bin/pkexec", GAMING_HELPER, "start-uresourced"],
                _("Starting Foreground Resource Protection…"),
                _("Foreground Resource Protection is active."),
            )

        def _install_flatpak_app(self, app_id: str, display_name: str) -> None:
            commands = [
                [
                    "/usr/bin/flatpak",
                    "remote-add",
                    "--if-not-exists",
                    "--system",
                    FLATHUB_REMOTE,
                    FLATHUB_REPOSITORY,
                ],
                [
                    "/usr/bin/flatpak",
                    "install",
                    "--system",
                    "--assumeyes",
                    FLATHUB_REMOTE,
                    app_id,
                ],
            ]
            self._start_streaming(
                commands,
                _("Downloading and installing %s from Flathub…") % display_name,
                _("%s is ready.") % display_name,
                _("%s installed") % display_name,
            )

        def _on_spotlight_clicked(self, _button) -> None:
            if self._spotlight_action == "driver-center-gpu":
                self.owner._launch(["anduinos-driver-center"])
            elif self._spotlight_action == "install-controller-rules":
                self._install_controller_rules(_button)
            elif self._spotlight_action == "open-steam":
                self.owner._launch(["flatpak", "run", STEAM_FLATPAK_ID])
            elif self._spotlight_action == "install-steam":
                self._install_flatpak_app(STEAM_FLATPAK_ID, _("Steam"))

        def _on_steam_clicked(self, _button) -> None:
            if self.state and self.state.steam_flatpak_installed:
                self.owner._launch(["flatpak", "run", STEAM_FLATPAK_ID])
            else:
                self._install_flatpak_app(STEAM_FLATPAK_ID, _("Steam"))

        def _on_bottles_clicked(self, _button) -> None:
            if self.state and self.state.bottles_flatpak_installed:
                self.owner._launch(["flatpak", "run", BOTTLES_FLATPAK_ID])
            else:
                self._install_flatpak_app(BOTTLES_FLATPAK_ID, _("Bottles"))

        def _on_protonup_clicked(self, _button) -> None:
            if self.state and self.state.protonup_flatpak_installed:
                self.owner._launch(["flatpak", "run", PROTONUP_FLATPAK_ID])
            else:
                self._install_flatpak_app(PROTONUP_FLATPAK_ID, _("ProtonUp-Qt"))

        def _install_controller_rules(self, _button) -> None:
            self._start_streaming(
                [["/usr/bin/pkexec", GAMING_HELPER, "install-controller-rules"]],
                _("Installing controller permission rules (steam-devices)…"),
                _("Controller permission rules installed."),
                _("Controller permissions restored"),
            )

        def _on_gamemode_primary_clicked(self, _button) -> None:
            if self.state and not self.state.gamemode_installed:
                self._start_streaming(
                    [["/usr/bin/pkexec", GAMING_HELPER, "install-gamemode"]],
                    _("Installing Feral GameMode…"),
                    _(
                        "GameMode installed and your account was added to the gamemode group. No reboot needed — sign out and back in once to activate full permissions."
                    ),
                    _("GameMode installed — sign out to finish"),
                )
            elif self.state and not self.state.gamemode_in_group:
                self._run_quick_helper(
                    ["/usr/bin/pkexec", GAMING_HELPER, "grant-gamemode-group"],
                    _("Updating GameMode group membership…"),
                    _(
                        "Added your account to the gamemode group. No reboot needed — sign out and back in once to activate full permissions."
                    ),
                )
            elif self.state and not self.state.gamemode_group_active:
                self.owner._launch(["gnome-session-quit", "--logout"])

        def _on_split_lock_toggled(self, switch: Adw.SwitchRow, _param) -> None:
            if self._updating or self.busy:
                return
            disable_mitigation = switch.get_active()
            action = "off" if disable_mitigation else "on"
            self._run_quick_helper(
                ["/usr/bin/pkexec", GAMING_HELPER, "set-split-lock", action],
                _("Updating split-lock kernel setting…"),
                (
                    _("Split-lock throttling disabled for gaming.")
                    if disable_mitigation
                    else _("Default kernel split-lock mitigation restored.")
                ),
            )

        def _run_quick_helper(
            self,
            command: list[str],
            running_msg: str,
            done_msg: str,
        ) -> None:
            if self.busy:
                return
            self.busy = True
            self._set_status(running_msg)
            self._sync_sensitivity()

            def worker() -> None:
                try:
                    proc = subprocess.run(
                        command,
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
                    error_text = ""
                    if proc.returncode in (126, 127):
                        error_text = _("Authentication was cancelled.")
                    elif proc.returncode != 0:
                        detail = (proc.stderr or proc.stdout).strip()
                        error_text = detail or _("Could not apply gaming setting.")
                except (OSError, subprocess.SubprocessError) as error:
                    error_text = str(error)
                GLib.idle_add(self._quick_helper_finished, error_text, done_msg)

            threading.Thread(target=worker, daemon=True).start()

        def _quick_helper_finished(self, error_text: str, done_msg: str) -> bool:
            self.busy = False
            self.refresh()
            self.owner._rebuild_categories()
            if error_text:
                self._set_status(error_text, error=True)
            else:
                self._set_status(done_msg)
            return False

    return GamingWindow(owner)
