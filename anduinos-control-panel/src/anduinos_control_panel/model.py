"""Small, side-effect-free system probes used by the Control Panel UI."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
import importlib.util
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

try:
    from . import _boot_policy as boot_policy
except ImportError:
    _policy_source = Path(__file__).resolve().parents[3] / "lib/boot_policy.py"
    _policy_spec = importlib.util.spec_from_file_location(
        "_boot_policy", _policy_source
    )
    if _policy_spec is None or _policy_spec.loader is None:
        raise ImportError(f"Cannot load boot policy module from {_policy_source}")
    boot_policy = importlib.util.module_from_spec(_policy_spec)
    sys.modules[_policy_spec.name] = boot_policy
    _policy_spec.loader.exec_module(boot_policy)


Runner = Callable[..., subprocess.CompletedProcess[str]]

BOTTLES_APP_ID = "com.usebottles.bottles"
DEJA_DUP_APP_ID = "org.gnome.DejaDup"
FLATSEAL_APP_ID = "com.github.tchx84.Flatseal"
GNOME_SOFTWARE_EXECUTABLE = "gnome-software"
ANDUINOS_APP_CENTER_EXECUTABLE = "anduinos-app-center"
SNAPSHOT_PACKAGE = "anduinos-btrfs-snapshots-manager"
OFFLINE_UPDATER_PACKAGE = "anduinos-offline-updater"
KIOSK_PACKAGE = "anduinos-kiosk"
VOICE_TYPING_PACKAGE = "anduinos-whisper-gtk"
WHY_AI_PACKAGE = "anduinos-why-ai"
WHY_PLACEHOLDER_PACKAGE = "anduinos-why-placeholder"
DEFAULT_GRUB_TIMEOUT = 10
DEFAULT_GRUB_RECORDFAIL_TIMEOUT = 30
GRUB_DISPLAY_HIGH_RESOLUTION = "high-resolution"
GRUB_DISPLAY_AUTOMATIC = "automatic"
GRUB_DISPLAY_LARGE_TEXT = "large-text"
GRUB_DISPLAY_TEXT_CONSOLE = "text-console"
DEFAULT_GRUB_DISPLAY_MODE = GRUB_DISPLAY_LARGE_TEXT
GRUB_DEFAULTS = Path("/etc/default/grub")
GRUB_DEFAULTS_DIRECTORY = Path("/etc/default/grub.d")
ANDUINOS_BOOT_POLICY_ENGINE_RELATIVE = Path(
    "usr/lib/python3/dist-packages/anduinos_boot_policy.py"
)
GRUB_TIMEOUT_PATTERN = re.compile(
    r"^\s*(?:export\s+)?(?P<name>GRUB_(?:RECORDFAIL_)?TIMEOUT)\s*=\s*"
    r"(?P<quote>['\"]?)(?P<value>[0-9]+)(?P=quote)\s*(?:#.*)?$"
)
GRUB_GFXMODE_PATTERN = re.compile(
    r"^\s*(?:export\s+)?GRUB_GFXMODE\s*=\s*"
    r"(?P<quote>['\"]?)(?P<value>[^'\"\s#]+)(?P=quote)\s*(?:#.*)?$"
)
GRUB_TERMINAL_OUTPUT_PATTERN = re.compile(
    r"^\s*(?:export\s+)?GRUB_TERMINAL(?:_OUTPUT)?\s*=\s*"
    r"(?P<quote>['\"]?)(?P<value>[^'\"#]+?)(?P=quote)\s*(?:#.*)?$"
)
SPECIAL_REBOOT_TARGETS = {
    "firmware-setup": ["/usr/bin/systemctl", "reboot", "--firmware-setup"],
    "boot-loader-menu": ["/usr/bin/systemctl", "reboot", "--boot-loader-menu=30s"],
}
ANDUINOS_BOOTLOADER_PACKAGES = ("anduinos-grub", "anduinos-shim-signed")
BOOTLOADER_UPGRADE_SUPPORTED_ARCHITECTURES = frozenset({"amd64", "arm64"})
BOOTLOADER_UPGRADE_DOCS_URL = (
    "https://docs.anduinos.com/Install/Secure-Boot-Signing-Architecture.html"
)
LIVE_SESSION_MARKERS = (
    Path("/run/anduinos-live/rootfs.squashfs"),
    Path("/run/live/medium"),
    Path("/run/initramfs/live"),
    Path("/cdrom/casper"),
)


@dataclass(frozen=True)
class GrubTimeouts:
    """Effective GRUB menu delays exposed by legacy callers."""

    normal: int
    after_interrupted_boot: int


@dataclass(frozen=True)
class BootPolicyPreview:
    """Preview of effective boot menu behavior for a UI selection."""

    status: str  # "resolved" | "externally_managed" | "unknown"
    effective: boot_policy.EffectiveBootPolicy | None


def _run(arguments: Sequence[str], runner: Runner = subprocess.run) -> subprocess.CompletedProcess[str]:
    return runner(
        list(arguments),
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def command_available(command: str) -> bool:
    """Return whether *command* can be launched from PATH."""

    return shutil.which(command) is not None


def is_x86_64_host(machine: str | None = None) -> bool:
    """Return whether the host architecture supports x86_64-only Flathub apps."""

    raw = (platform.machine() if machine is None else machine).strip().lower()
    return raw in {"x86_64", "amd64"}


def app_center_installed(
    which: Callable[[str], str | None] | None = None,
) -> bool:
    """Return whether the native AnduinOS App Center executable is installed."""

    resolve = shutil.which if which is None else which
    return resolve(ANDUINOS_APP_CENTER_EXECUTABLE) is not None


def app_center_command(
    which: Callable[[str], str | None] | None = None,
) -> list[str]:
    """Return the command to open App Center, falling back to GNOME Software."""

    resolve = shutil.which if which is None else which
    if resolve(ANDUINOS_APP_CENTER_EXECUTABLE):
        return [ANDUINOS_APP_CENTER_EXECUTABLE]
    if resolve(GNOME_SOFTWARE_EXECUTABLE):
        return [GNOME_SOFTWARE_EXECUTABLE]
    return [GNOME_SOFTWARE_EXECUTABLE]


def store_installed_apps_command(
    which: Callable[[str], str | None] | None = None,
) -> list[str]:
    """Return the command to open the installed applications view.

    Prefer GNOME Software when present so existing 2.0/2.1 desktops see zero
    behavior change; seamlessly fall back to anduinos-app-center when installed.
    """

    resolve = shutil.which if which is None else which
    if resolve(GNOME_SOFTWARE_EXECUTABLE):
        return [GNOME_SOFTWARE_EXECUTABLE, "--mode=installed"]
    if resolve(ANDUINOS_APP_CENTER_EXECUTABLE):
        return [ANDUINOS_APP_CENTER_EXECUTABLE, "--page=installed"]
    return [GNOME_SOFTWARE_EXECUTABLE, "--mode=installed"]


def store_details_command(
    software_id: str,
    which: Callable[[str], str | None] | None = None,
) -> list[str]:
    """Return the command to open *software_id* in the active app store."""

    resolve = shutil.which if which is None else which
    if resolve(GNOME_SOFTWARE_EXECUTABLE):
        return [GNOME_SOFTWARE_EXECUTABLE, f"--details={software_id}"]
    if resolve(ANDUINOS_APP_CENTER_EXECUTABLE):
        return [ANDUINOS_APP_CENTER_EXECUTABLE, f"--details={software_id}"]
    return [GNOME_SOFTWARE_EXECUTABLE, f"--details={software_id}"]


def package_installed(package: str, runner: Runner = subprocess.run) -> bool:
    """Return whether dpkg considers *package* fully installed."""

    result = _run(
        ["dpkg-query", "--show", "--showformat=${db:Status-Abbrev}", package],
        runner,
    )
    return result.returncode == 0 and result.stdout.strip().startswith("ii")


def flatpak_installed(app_id: str, runner: Runner = subprocess.run) -> bool:
    """Check both the per-user and system Flatpak installations."""

    for scope in ("--user", "--system"):
        if _run(["flatpak", scope, "info", app_id], runner).returncode == 0:
            return True
    return False


def read_grub_timeouts(
    defaults: Path = GRUB_DEFAULTS,
    defaults_directory: Path = GRUB_DEFAULTS_DIRECTORY,
) -> GrubTimeouts:
    """Read literal timeout assignments without executing shell configuration."""

    values = {
        "GRUB_TIMEOUT": DEFAULT_GRUB_TIMEOUT,
        "GRUB_RECORDFAIL_TIMEOUT": DEFAULT_GRUB_RECORDFAIL_TIMEOUT,
    }
    paths = [defaults]
    try:
        paths.extend(sorted(defaults_directory.glob("*.cfg")))
    except OSError:
        pass

    for path in paths:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            continue
        for line in lines:
            match = GRUB_TIMEOUT_PATTERN.fullmatch(line)
            if match:
                values[match.group("name")] = int(match.group("value"))

    return GrubTimeouts(
        normal=values["GRUB_TIMEOUT"],
        after_interrupted_boot=values["GRUB_RECORDFAIL_TIMEOUT"],
    )


def _read_configured_grub_display_mode(
    defaults: Path = GRUB_DEFAULTS,
    defaults_directory: Path = GRUB_DEFAULTS_DIRECTORY,
) -> str:
    """Map literal /etc/default/grub(.d) graphics settings to a UI choice."""

    gfxmode = ""
    terminal_output = ""
    paths = [defaults]
    try:
        paths.extend(sorted(defaults_directory.glob("*.cfg")))
    except OSError:
        pass

    for path in paths:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            continue
        for line in lines:
            match = GRUB_GFXMODE_PATTERN.fullmatch(line)
            if match:
                gfxmode = match.group("value")
                continue
            terminal_match = GRUB_TERMINAL_OUTPUT_PATTERN.fullmatch(line)
            if terminal_match:
                terminal_output = terminal_match.group("value").strip()

    if terminal_output.casefold() == "console":
        return GRUB_DISPLAY_TEXT_CONSOLE
    if gfxmode.casefold() == "auto":
        return GRUB_DISPLAY_AUTOMATIC
    if re.fullmatch(r"[0-9]+x[0-9]+,auto", gfxmode):
        return GRUB_DISPLAY_HIGH_RESOLUTION
    return DEFAULT_GRUB_DISPLAY_MODE


def read_boot_display_state(
    defaults: Path = GRUB_DEFAULTS,
    defaults_directory: Path = GRUB_DEFAULTS_DIRECTORY,
    esp: Path | None = None,
) -> dict[str, object]:
    """Read boot display state using the shared single-source-of-truth probe.

    Delegates to ``anduinos_secureboot.boot_chain.inspect_boot_display_state``
    so encrypted UEFI systems read text/graphical mode from ESP ``unlock-grubenv``
    and graphical resolution from ``/etc/default/grub(.d)``, while unencrypted
    systems read ``/etc/default/grub(.d)`` alone.
    """
    try:
        from anduinos_secureboot.boot_chain import inspect_boot_display_state
    except ImportError:
        configured = _read_configured_grub_display_mode(defaults, defaults_directory)
        return {
            "configured_mode": configured,
            "effective_mode": configured,
            "effective_unlock_mode": (
                "text" if configured == GRUB_DISPLAY_TEXT_CONSOLE else "graphical"
            ),
            "esp_mode": None,
            "encrypted_unlock": False,
            "legacy_stub": False,
        }
    if esp is None:
        if defaults == GRUB_DEFAULTS and defaults_directory == GRUB_DEFAULTS_DIRECTORY:
            resolved_esp = Path("/boot/efi")
        else:
            resolved_esp = defaults.parent / "__no_esp__"
    else:
        resolved_esp = esp
    return inspect_boot_display_state(defaults, defaults_directory, resolved_esp)


def read_grub_display_mode(
    defaults: Path = GRUB_DEFAULTS,
    defaults_directory: Path = GRUB_DEFAULTS_DIRECTORY,
    esp: Path | None = None,
) -> str:
    """Return the effective GRUB display mode reconciled with ESP unlock state."""

    return str(read_boot_display_state(defaults, defaults_directory, esp)["effective_mode"])


def is_live_session(markers: Sequence[Path] = LIVE_SESSION_MARKERS) -> bool:
    """Return whether the system is running from a Live/installer medium."""

    return any(marker.exists() for marker in markers)


def dpkg_architecture(runner: Runner = subprocess.run) -> str:
    """Return the native dpkg architecture name, or an empty string if unknown."""

    try:
        result = _run(["dpkg", "--print-architecture"], runner)
    except OSError:
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def legacy_bootloader_upgrade_recommended(
    *,
    efi_dir: Path = Path("/sys/firmware/efi"),
    live_markers: Sequence[Path] = LIVE_SESSION_MARKERS,
    runner: Runner = subprocess.run,
) -> bool:
    """Return whether this machine should be prompted to upgrade its bootloader.

    Only installed UEFI systems on supported architectures (amd64, arm64) that
    are missing either ``anduinos-grub`` or ``anduinos-shim-signed`` are
    recommended to migrate via Driver Center. Legacy BIOS systems and Live USB
    sessions are excluded.
    """

    if not efi_dir.exists() or is_live_session(live_markers):
        return False
    if dpkg_architecture(runner) not in BOOTLOADER_UPGRADE_SUPPORTED_ARCHITECTURES:
        return False
    try:
        return not all(
            package_installed(package, runner)
            for package in ANDUINOS_BOOTLOADER_PACKAGES
        )
    except OSError:
        return False


def is_btrfs_root(mounts_path: Path = Path("/proc/mounts")) -> bool:
    """Return True when the root filesystem '/' is mounted as Btrfs."""
    try:
        lines = mounts_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    root_fstype = ""
    for line in lines:
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "/":
            root_fstype = parts[2]
    return root_fstype == "btrfs"


def boot_policy_engine_installed(root: Path = Path("/")) -> bool:
    """Return whether anduinos-grub's mkconfig boot policy engine is installed.

    Control Panel must work cleanly on BOTH anduinos-grub systems AND systems
    using Ubuntu upstream GRUB (legacy upgraded users who kept Ubuntu GRUB, as
    well as the Live/Installer USB which uses Ubuntu's Microsoft-signed GRUB +
    shim for out-of-the-box Secure Boot). Never assume anduinos-grub is present.
    """

    return (root / ANDUINOS_BOOT_POLICY_ENGINE_RELATIVE).is_file()


def inspect_boot_policy(
    root: Path = Path("/"),
    *,
    sysconfdir: Path | None = None,
    grubdir: Path | None = None,
    query_logind: bool = True,
    runner: boot_policy.Runner = boot_policy.default_runner,
) -> dict:
    """Inspect current boot configuration, capabilities, and effective policy."""

    inspection = boot_policy.inspect_system(
        root,
        sysconfdir=sysconfdir,
        grubdir=grubdir,
        query_logind=query_logind,
        runner=runner,
    )
    inspection["policy_engine_installed"] = boot_policy_engine_installed(root)
    return inspection


def _requested_from_dict(raw: dict) -> boot_policy.RequestedBootPolicy:
    try:
        mode = boot_policy.TimeoutMode(raw.get("mode", "automatic"))
    except ValueError:
        mode = boot_policy.TimeoutMode.CUSTOM_UNSUPPORTED
    seconds = raw.get("seconds")
    recordfail = raw.get("recordfail_timeout")
    return boot_policy.RequestedBootPolicy(
        mode=mode,
        seconds=int(seconds) if isinstance(seconds, int) else None,
        explicit_style=(
            raw.get("explicit_style")
            if isinstance(raw.get("explicit_style"), str)
            else None
        ),
        recordfail_timeout=(
            int(recordfail)
            if isinstance(recordfail, int)
            else boot_policy.DEFAULT_RECORDFAIL_TIMEOUT
        ),
        legacy_style=(
            raw.get("legacy_style")
            if isinstance(raw.get("legacy_style"), str)
            else None
        ),
    )


def _capabilities_from_dict(raw: dict) -> boot_policy.BootCapabilities:
    def _cap(name: str) -> boot_policy.Capability:
        try:
            return boot_policy.Capability(raw.get(name, "unknown"))
        except ValueError:
            return boot_policy.Capability.UNKNOWN

    return boot_policy.BootCapabilities(
        persistent_environment=_cap("persistent_environment"),
        boot_failure_detection=_cap("boot_failure_detection"),
        one_shot_boot=_cap("one_shot_boot"),
        reboot_to_firmware=_cap("reboot_to_firmware"),
        reboot_to_boot_menu=_cap("reboot_to_boot_menu"),
    )


def _entries_from_inspection(inspection: dict) -> tuple[boot_policy.BootEntry, ...]:
    entries = []
    for item in inspection.get("entries") or ():
        if not isinstance(item, dict):
            continue
        entries.append(
            boot_policy.BootEntry(
                section=str(item.get("section", "")),
                title=str(item.get("title", "")),
                entry_id=(
                    str(item["entry_id"])
                    if item.get("entry_id") is not None
                    else None
                ),
                classes=tuple(str(c) for c in (item.get("classes") or ())),
                is_foreign_os=bool(item.get("is_foreign_os", False)),
                is_selectable_default=bool(
                    item.get("is_selectable_default", False)
                ),
                index=int(item["index"]) if isinstance(item.get("index"), int) else None,
                conditional=bool(item.get("conditional", False)),
            )
        )
    return tuple(entries)


def _safety_from_dict(raw: dict) -> boot_policy.SafetyConstraints:
    min_timeout = raw.get("min_timeout")
    return boot_policy.SafetyConstraints(
        min_timeout=int(min_timeout) if isinstance(min_timeout, int) else None,
        require_menu=bool(raw.get("require_menu", False)),
        sources=tuple(str(s) for s in (raw.get("sources") or ())),
    )


def requested_policy_for_choice(
    inspection: dict, choice_spec: str
) -> boot_policy.RequestedBootPolicy:
    """Build a ``RequestedBootPolicy`` for a Control Panel combo selection."""

    current_requested = _requested_from_dict(inspection.get("requested") or {})
    recordfail = current_requested.recordfail_timeout
    if choice_spec == "unchanged":
        return current_requested
    if choice_spec == "automatic":
        return boot_policy.RequestedBootPolicy(
            mode=boot_policy.TimeoutMode.AUTOMATIC,
            recordfail_timeout=recordfail,
        )
    if choice_spec == "indefinite":
        return boot_policy.RequestedBootPolicy(
            mode=boot_policy.TimeoutMode.INDEFINITE,
            recordfail_timeout=recordfail,
        )
    seconds = int(choice_spec)
    explicit_style = "menu"
    if (
        current_requested.mode is boot_policy.TimeoutMode.EXPLICIT
        and current_requested.seconds == seconds
        and current_requested.explicit_style in {"menu", "hidden", "countdown"}
    ):
        explicit_style = current_requested.explicit_style
    return boot_policy.RequestedBootPolicy(
        mode=boot_policy.TimeoutMode.EXPLICIT,
        seconds=seconds,
        explicit_style=explicit_style,
        recordfail_timeout=recordfail,
    )


def preview_boot_policy(inspection: dict, choice_spec: str) -> BootPolicyPreview:
    """Resolve effective timeout and menu visibility for *choice_spec*."""

    cfg_status = inspection.get("grub_cfg_status", "unreadable")
    if cfg_status == "unreadable":
        return BootPolicyPreview(status="unknown", effective=None)

    external_sections = bool(inspection.get("external_timeout_sections"))
    config_ext_unsupported = bool(
        inspection.get("config_externally_unsupported", False)
    )
    current_requested = _requested_from_dict(inspection.get("requested") or {})

    # Systems without anduinos-grub's boot policy engine (for example stock
    # Ubuntu GRUB), third-party grub.cfg files, external /etc/grub.d timeout
    # overrides, or non-Control-Panel unsupported config remain externally managed.
    policy_engine_installed = inspection.get("policy_engine_installed", True)
    cfg_structurally_external = (
        cfg_status == "externally_managed"
        and current_requested.mode is not boot_policy.TimeoutMode.CUSTOM_UNSUPPORTED
    )
    if (
        policy_engine_installed is False
        or external_sections
        or config_ext_unsupported
        or cfg_structurally_external
    ):
        return BootPolicyPreview(status="externally_managed", effective=None)

    requested = requested_policy_for_choice(inspection, choice_spec)
    if requested.mode is boot_policy.TimeoutMode.CUSTOM_UNSUPPORTED:
        return BootPolicyPreview(status="externally_managed", effective=None)

    if choice_spec == "unchanged" and cfg_status == "stale":
        return BootPolicyPreview(status="unknown", effective=None)
    if (
        cfg_status == "stale"
        and requested == current_requested
    ):
        return BootPolicyPreview(status="unknown", effective=None)

    capabilities = _capabilities_from_dict(inspection.get("capabilities") or {})
    entries = _entries_from_inspection(inspection)
    safety = _safety_from_dict(inspection.get("safety_constraints") or {})
    try:
        boot_state = boot_policy.BootFailureState(
            inspection.get("boot_state", "unknown")
        )
    except ValueError:
        boot_state = boot_policy.BootFailureState.UNKNOWN

    effective = boot_policy.resolve(
        requested,
        capabilities,
        entries,
        safety,
        boot_state,
    )
    return BootPolicyPreview(status="resolved", effective=effective)


def apply_saved_choice_to_inspection(inspection: dict, choice_spec: str) -> dict:
    """Update cached inspection state after ``set-settings`` succeeds."""

    updated = dict(inspection)
    current_requested = _requested_from_dict(inspection.get("requested") or {})
    requested = requested_policy_for_choice(inspection, choice_spec)
    updated["requested"] = asdict(requested)
    cfg_status = updated.get("grub_cfg_status", "unreadable")
    policy_engine_installed = updated.get("policy_engine_installed", True)
    external_sections = bool(updated.get("external_timeout_sections"))
    config_ext_unsupported = bool(
        updated.get("config_externally_unsupported", False)
    )
    if (
        policy_engine_installed is not False
        and cfg_status == "stale"
        and not external_sections
        and not config_ext_unsupported
    ):
        updated["grub_cfg_status"] = "synced"
    elif (
        policy_engine_installed is not False
        and cfg_status == "externally_managed"
        and current_requested.mode is boot_policy.TimeoutMode.CUSTOM_UNSUPPORTED
        and not external_sections
        and not config_ext_unsupported
        and requested.mode is not boot_policy.TimeoutMode.CUSTOM_UNSUPPORTED
        and bool(updated.get("operating_systems_known", False))
    ):
        updated["grub_cfg_status"] = "synced"
    preview = preview_boot_policy(updated, choice_spec)
    if preview.effective is not None:
        updated["effective"] = asdict(preview.effective)
    return updated


def request_special_reboot(
    target: str, runner: Runner = subprocess.run
) -> subprocess.CompletedProcess[str]:
    """Request a one-time reboot into UEFI firmware setup or bootloader menu."""

    command = SPECIAL_REBOOT_TARGETS.get(target)
    if command is None:
        raise ValueError(f"Unsupported special reboot target: {target}")
    return runner(
        list(command),
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
