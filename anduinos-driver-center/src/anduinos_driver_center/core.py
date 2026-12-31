"""Hardware and driver state detection, kept independent from GTK."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
import gettext
import os
import re
import subprocess
import sys
from typing import Protocol, Sequence
from .intel_graphics import (
    INTEL_ACCELERATION_PACKAGES,
    IntelSnapshot,
    inspect as inspect_intel,
    supports_acceleration_packages,
)

_ = gettext.gettext

try:
    from anduinos_secureboot import (
        DkmsState,
        SecureBootState,
        inspect_dkms as _inspect_dkms,
        inspect_secure_boot as _inspect_secure_boot,
        normalize_key,
    )
    from anduinos_secureboot.inspect import module_signature
except ModuleNotFoundError:
    _toolkit_src = Path(__file__).resolve().parents[3] / "anduinos-secureboot-toolkit" / "src"
    sys.path.insert(0, str(_toolkit_src))
    from anduinos_secureboot import (
        DkmsState,
        SecureBootState,
        inspect_dkms as _inspect_dkms,
        inspect_secure_boot as _inspect_secure_boot,
        normalize_key,
    )
    from anduinos_secureboot.inspect import module_signature


MOK_PRIVATE_KEY = Path("/var/lib/shim-signed/mok/MOK.priv")
MOK_CERTIFICATE = Path("/var/lib/shim-signed/mok/MOK.der")
SOF_PACKAGE = "firmware-sof-anduinos"
UCM_PACKAGE = "alsa-ucm-conf-anduinos"
PRINTING_CORE_PACKAGES = ("cups", "cups-client")
PRINTING_DRIVERLESS_PACKAGES = (
    "cups-core-drivers",
    "cups-filters",
    "cups-filters-core-drivers",
    "cups-ipp-utils",
)
PRINTING_DISCOVERY_PACKAGES = ("cups-browsed", "avahi-daemon")
PRINTING_OPTIONAL_PACKAGES = (
    "ipp-usb",
    "cups-pk-helper",
    "printer-driver-all",
    "sane-airscan",
)


class Runner(Protocol):
    def run(self, command: Sequence[str], timeout: int = 10) -> subprocess.CompletedProcess[str]: ...


class SubprocessRunner:
    def run(self, command: Sequence[str], timeout: int = 10) -> subprocess.CompletedProcess[str]:
        try:
            environment = os.environ.copy()
            environment["LC_ALL"] = "C"
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env=environment,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as error:
            return subprocess.CompletedProcess(command, 127, "", str(error))


class DeviceKind(str, Enum):
    GRAPHICS = "graphics"
    CAMERA = "camera"
    WIRELESS = "wireless"
    ETHERNET = "ethernet"
    SYSTEM = "system"
    HARDWARE = "hardware"


DEVICE_KIND_ICONS: dict[DeviceKind, str] = {
    DeviceKind.GRAPHICS: "graphics-card-symbolic",
    DeviceKind.CAMERA: "camera-web-symbolic",
    DeviceKind.WIRELESS: "network-wireless-symbolic",
    DeviceKind.ETHERNET: "network-wired-symbolic",
    DeviceKind.SYSTEM: "preferences-system-symbolic",
    DeviceKind.HARDWARE: "preferences-system-symbolic",
}

KNOWN_DRIVER_MODULES: dict[str, tuple[str, ...]] = {
    "intel-ipu6-dkms": ("intel-ipu6", "intel-ipu6-psys"),
    "intel-ipu7-dkms": ("intel-ipu7",),
    "intel-usbio-dkms": ("usbio", "intel-usbio"),
    "intel-vision-dkms": ("intel-cvs",),
    "open-vm-tools-desktop": ("vmwgfx",),
    "virtualbox-guest-x11": ("vboxvideo", "vboxguest", "vboxx11"),
    "bcmwl-kernel-source": ("wl",),
    "broadcom-sta-dkms": ("wl",),
    "rtl8821ce-dkms": ("8821ce", "rtw88-8821ce"),
    "r8168-dkms": ("r8168",),
    "r8125-dkms": ("r8125",),
}

KNOWN_DKMS_VERIFY_MODULE: dict[str, str] = {
    "intel-ipu6-dkms": "intel-ipu6-psys",
    "intel-ipu7-dkms": "intel-ipu7",
    "intel-usbio-dkms": "usbio",
    "intel-vision-dkms": "intel_cvs",
    "bcmwl-kernel-source": "wl",
    "broadcom-sta-dkms": "wl",
    "rtl8821ce-dkms": "8821ce",
    "r8168-dkms": "r8168",
    "r8125-dkms": "r8125",
}

KNOWN_USERSPACE_DRIVERS: frozenset[str] = frozenset({
    "open-vm-tools-desktop",
    "virtualbox-guest-x11",
    "lenovo-cfgservice",
    "lenovo-fccunlock",
    "hwe-dgx-gb10-meta",
    "hwe-dgx-server-meta",
    "oem-qemu-meta",
})

_PCI_CLASS_PATTERN = re.compile(r"bc([0-9a-fA-F]{2})sc([0-9a-fA-F]{2})")
_DIRECT_PCI_SLOT_PATTERN = re.compile(
    r"(?:^|/)((?:[0-9a-fA-F]{4}:)?[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7])/?$"
)


def classify_device_kind(
    identifier: str,
    modalias: str,
    option_packages: Sequence[str] = (),
) -> DeviceKind:
    """Classify an ubuntu-drivers hardware entry by package family, bus, or PCI class."""
    lower_id = identifier.lower()
    lower_alias = modalias.lower()
    lower_pkgs = tuple(pkg.lower() for pkg in option_packages)

    if any(
        pkg.startswith(("intel-ipu6", "intel-ipu7", "intel-usbio", "intel-vision", "v4l2loopback"))
        for pkg in lower_pkgs
    ):
        return DeviceKind.CAMERA
    if any(
        pkg.startswith(("bcmwl", "broadcom-sta", "rtl88", "rtw8", "backport-iwlwifi"))
        for pkg in lower_pkgs
    ):
        return DeviceKind.WIRELESS
    if any(pkg.startswith(("r8168", "r8125")) for pkg in lower_pkgs):
        return DeviceKind.ETHERNET
    if any(
        pkg.startswith(("nvidia-driver-", "xserver-xorg-video-", "open-vm-tools", "virtualbox-guest"))
        for pkg in lower_pkgs
    ):
        return DeviceKind.GRAPHICS
    if lower_alias.startswith("dmi:") or lower_id.startswith("/sys/devices/virtual/dmi"):
        return DeviceKind.SYSTEM
    if any(pkg.startswith(("lenovo-", "oem-", "hwe-")) for pkg in lower_pkgs):
        return DeviceKind.SYSTEM

    if lower_alias.startswith("pci:"):
        match = _PCI_CLASS_PATTERN.search(lower_alias)
        if match:
            base_class, sub_class = match.group(1), match.group(2)
            if base_class == "03":
                return DeviceKind.GRAPHICS
            if base_class == "02":
                return DeviceKind.WIRELESS if sub_class == "80" else DeviceKind.ETHERNET
            if base_class == "04" and sub_class == "80":
                return DeviceKind.CAMERA
            return DeviceKind.HARDWARE

    if lower_alias.startswith(("usb:", "acpi:")):
        return DeviceKind.HARDWARE

    return DeviceKind.GRAPHICS


@dataclass(frozen=True)
class DriverOption:
    package: str
    description: str
    recommended: bool = False
    free: bool = False
    builtin: bool = False
    installed: bool = False
    installed_version: str | None = None
    candidate_version: str | None = None
    update_available: bool = False
    active: bool = False
    requires_secure_boot: bool = True


@dataclass(frozen=True)
class HardwareDevice:
    identifier: str
    vendor: str
    model: str
    modalias: str = ""
    active_driver: str | None = None
    driver_state_known: bool = False
    active_driver_healthy: bool | None = None
    active_driver_version: str | None = None
    active_driver_error: str | None = None
    restart_required: bool = False
    nvidia_module_available: bool | None = None
    nvidia_load_issue: str | None = None
    options: tuple[DriverOption, ...] = field(default_factory=tuple)
    kind: DeviceKind | None = None
    missing_module: str | None = None

    @property
    def device_kind(self) -> DeviceKind:
        if self.kind is not None:
            return self.kind
        return classify_device_kind(
            self.identifier,
            self.modalias,
            tuple(option.package for option in self.options),
        )

    @property
    def icon_name(self) -> str:
        return DEVICE_KIND_ICONS[self.device_kind]

    @property
    def is_nvidia(self) -> bool:
        return any(
            option.package.startswith("nvidia-driver-")
            for option in self.options
        ) or (
            self.device_kind is DeviceKind.GRAPHICS
            and "nvidia" in self.vendor.lower()
        )

    @property
    def title(self) -> str:
        model = self.model.strip()
        vendor = self.vendor.replace(" Corporation", "").strip()
        bracketed = re.findall(r"\[([^]]+)]", model)
        if bracketed:
            model = bracketed[-1].strip()
        if vendor and model and not model.lower().startswith(vendor.lower()):
            return f"{vendor} {model}"
        if model:
            return model
        kind = self.device_kind
        if kind is DeviceKind.GRAPHICS:
            return vendor or _("Graphics device")
        if kind is DeviceKind.CAMERA:
            packages = tuple(option.package.lower() for option in self.options)
            suffix = (
                " (IPU6)"
                if any(pkg.startswith("intel-ipu6") for pkg in packages)
                else " (IPU7)"
                if any(pkg.startswith("intel-ipu7") for pkg in packages)
                else " (USBIO)"
                if any(pkg.startswith("intel-usbio") for pkg in packages)
                else " (Vision)"
                if any(pkg.startswith("intel-vision") for pkg in packages)
                else ""
            )
            label = _("Camera")
            return f"{vendor} {label}{suffix}" if vendor else f"{label}{suffix}"
        labels = {
            DeviceKind.WIRELESS: _("Wireless adapter"),
            DeviceKind.ETHERNET: _("Ethernet adapter"),
            DeviceKind.SYSTEM: _("System support"),
            DeviceKind.HARDWARE: _("Hardware device"),
        }
        label = labels[kind]
        return f"{vendor} {label}" if vendor else label


@dataclass(frozen=True)
class SoftwareRenderingState:
    """High-confidence detection of bare-metal GPU llvmpipe software rendering."""

    active: bool = False
    renderer: str | None = None
    virtualized: bool = False
    virtualization: str | None = None


@dataclass(frozen=True)
class GraphicsScan:
    devices: tuple[HardwareDevice, ...] = field(default_factory=tuple)
    error: str | None = None
    intel: IntelSnapshot | None = None
    intel_acceleration_packages: tuple[PackageState, ...] = ()
    software_rendering: SoftwareRenderingState = field(default_factory=SoftwareRenderingState)

    @property
    def successful(self) -> bool:
        return self.error is None


class XboxStatus(str, Enum):
    NOT_INSTALLED = "not-installed"
    MODULE_MISSING = "module-missing"
    SECURE_BOOT_UNKNOWN = "secure-boot-unknown"
    ENROLLMENT_PENDING = "enrollment-pending"
    TRUST_SETUP_REQUIRED = "trust-setup-required"
    SIGNATURE_MISMATCH = "signature-mismatch"
    LOAD_STATE_UNKNOWN = "load-state-unknown"
    LOADED = "loaded"
    READY = "ready"


@dataclass(frozen=True)
class XboxState:
    status: XboxStatus
    installed: bool
    module_available: bool
    module_loaded: bool
    signature_key: str | None
    signature_matches: bool
    controller_rules_installed: bool = False


@dataclass(frozen=True)
class PackageState:
    name: str
    installed: bool
    version: str | None


@dataclass(frozen=True)
class AudioState:
    sof_package: PackageState
    ucm_package: PackageState
    firmware_present: bool
    ucm_profiles_present: bool
    sof_modules: tuple[str, ...]
    active_drivers: tuple[str, ...]

    @property
    def packages_installed(self) -> bool:
        return self.sof_package.installed and self.ucm_package.installed

    @property
    def ready(self) -> bool:
        return (
            self.packages_installed
            and self.firmware_present
            and self.ucm_profiles_present
        )


@dataclass(frozen=True)
class PrintingState:
    service_running: bool
    startup_enabled: bool
    printers: tuple[str, ...]
    disabled_printers: tuple[str, ...]
    default_printer: str | None
    core_packages: tuple[PackageState, ...]
    driverless_packages: tuple[PackageState, ...]
    discovery_packages: tuple[PackageState, ...]
    optional_packages: tuple[PackageState, ...]

    @property
    def core_ready(self) -> bool:
        return self.service_running and all(
            package.installed for package in self.core_packages
        )

    @property
    def queues_ready(self) -> bool:
        return self.service_running and not self.disabled_printers

    @property
    def packages(self) -> tuple[PackageState, ...]:
        return (
            self.core_packages
            + self.driverless_packages
            + self.discovery_packages
            + self.optional_packages
        )

    @property
    def missing_packages(self) -> tuple[PackageState, ...]:
        return tuple(package for package in self.packages if not package.installed)

    @property
    def missing_required_packages(self) -> tuple[PackageState, ...]:
        return tuple(
            package
            for package in self.core_packages + self.driverless_packages
            if not package.installed
        )


def nvidia_restart_required(driver, installed_module_version, runner) -> bool:
    if driver != "nvidia" or not installed_module_version:
        return False
    loaded = runner.run(["cat", "/sys/module/nvidia/version"])
    return bool(loaded.returncode == 0 and loaded.stdout.strip()
                and loaded.stdout.strip() != installed_module_version)


def package_is_installed(package: str, runner: Runner) -> bool:
    result = runner.run(["dpkg-query", "-W", "-f=${db:Status-Abbrev}", package])
    return result.returncode == 0 and result.stdout.startswith(("ii ", "hi "))


def package_state(package: str, runner: Runner) -> PackageState:
    installed = package_is_installed(package, runner)
    if not installed:
        return PackageState(package, False, None)
    result = runner.run(["dpkg-query", "-W", "-f=${Version}", package])
    version = result.stdout.strip() if result.returncode == 0 else None
    return PackageState(package, True, version or None)


def package_candidate_version(package: str, runner: Runner) -> str | None:
    result = runner.run(["apt-cache", "policy", package])
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        label, separator, value = line.strip().partition(":")
        if separator and label == "Candidate":
            candidate = value.strip()
            return None if candidate == "(none)" else candidate or None
    return None


def package_update_available(
    installed: str | None,
    candidate: str | None,
    runner: Runner,
) -> bool:
    if not installed or not candidate or installed == candidate:
        return False
    result = runner.run(
        ["dpkg", "--compare-versions", installed, "lt", candidate]
    )
    return result.returncode == 0


def _directory_contains_files(directory: Path, suffix: str | None = None) -> bool:
    if not directory.is_dir():
        return False
    try:
        return any(
            path.is_file() and (suffix is None or path.name.endswith(suffix))
            for path in directory.rglob("*")
        )
    except OSError:
        return False


def _active_audio_drivers(output: str) -> tuple[str, ...]:
    drivers: set[str] = set()
    audio_device = False
    for line in output.splitlines():
        if line and not line[0].isspace():
            lowered = line.lower()
            audio_device = "audio device" in lowered or "multimedia audio controller" in lowered
            continue
        if audio_device and "Kernel driver in use:" in line:
            driver = line.split(":", 1)[1].strip()
            if driver:
                drivers.add(driver)
    return tuple(sorted(drivers))


def audio_state(
    runner: Runner | None = None,
    firmware_directories: Sequence[Path] | None = None,
    ucm_directory: Path = Path("/usr/share/alsa/ucm2"),
) -> AudioState:
    runner = runner or SubprocessRunner()
    firmware_directories = firmware_directories or (
        Path("/lib/firmware/intel/sof"),
        Path("/lib/firmware/intel/sof-ipc4"),
    )
    modules = runner.run(["lsmod"])
    sof_modules = tuple(
        sorted(
            {
                line.split(maxsplit=1)[0]
                for line in modules.stdout.splitlines()
                if line.strip() and line.split(maxsplit=1)[0].startswith("snd_sof")
            }
        )
    ) if modules.returncode == 0 else ()
    pci = runner.run(["lspci", "-nnk"])
    active_drivers = _active_audio_drivers(pci.stdout) if pci.returncode == 0 else ()
    return AudioState(
        sof_package=package_state(SOF_PACKAGE, runner),
        ucm_package=package_state(UCM_PACKAGE, runner),
        firmware_present=any(
            _directory_contains_files(directory) for directory in firmware_directories
        ),
        ucm_profiles_present=_directory_contains_files(ucm_directory, ".conf"),
        sof_modules=sof_modules,
        active_drivers=active_drivers,
    )


def _printer_queues(output: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    printers: list[str] = []
    disabled: list[str] = []
    for line in output.splitlines():
        match = re.match(r"^printer\s+(\S+)\s+(.+)$", line.strip())
        if not match:
            continue
        name, status = match.groups()
        printers.append(name)
        if " disabled " in f" {status.lower()} ":
            disabled.append(name)
    return tuple(printers), tuple(disabled)


def printing_state(runner: Runner | None = None) -> PrintingState:
    runner = runner or SubprocessRunner()
    service = runner.run(["systemctl", "is-active", "cups.service"])
    socket = runner.run(["systemctl", "is-active", "cups.socket"])
    service_running = (
        service.returncode == 0 and service.stdout.strip() == "active"
    ) or (socket.returncode == 0 and socket.stdout.strip() == "active")

    service_enabled = runner.run(["systemctl", "is-enabled", "cups.service"])
    socket_enabled = runner.run(["systemctl", "is-enabled", "cups.socket"])
    enabled_states = {"enabled", "static", "indirect"}
    startup_enabled = (
        service_enabled.returncode == 0
        and service_enabled.stdout.strip() in enabled_states
    ) or (
        socket_enabled.returncode == 0
        and socket_enabled.stdout.strip() in enabled_states
    )

    queues = runner.run(["lpstat", "-p"])
    printers, disabled = (
        _printer_queues(queues.stdout) if queues.returncode == 0 else ((), ())
    )
    default_result = runner.run(["lpstat", "-d"])
    default_printer = None
    if default_result.returncode == 0 and ":" in default_result.stdout:
        candidate = default_result.stdout.split(":", 1)[1].strip()
        default_printer = candidate or None

    def states(packages: Sequence[str]) -> tuple[PackageState, ...]:
        return tuple(package_state(package, runner) for package in packages)

    return PrintingState(
        service_running=service_running,
        startup_enabled=startup_enabled,
        printers=printers,
        disabled_printers=disabled,
        default_printer=default_printer,
        core_packages=states(PRINTING_CORE_PACKAGES),
        driverless_packages=states(PRINTING_DRIVERLESS_PACKAGES),
        discovery_packages=states(PRINTING_DISCOVERY_PACKAGES),
        optional_packages=states(PRINTING_OPTIONAL_PACKAGES),
    )


def secure_boot_state(
    runner: Runner | None = None,
    private_key: Path = MOK_PRIVATE_KEY,
    certificate: Path = MOK_CERTIFICATE,
    configuration: Path = Path("/etc/dkms/framework.conf.d/anduinos-sb-sign.conf"),
    efi_firmware: Path = Path("/sys/firmware/efi"),
) -> SecureBootState:
    return _inspect_secure_boot(
        runner,
        private_key,
        certificate,
        configuration=configuration,
        efi_firmware=efi_firmware,
    )


def _package_apt_metadata(
    package: str, runner: Runner
) -> tuple[bool | None, str | None]:
    """Return (uses_dkms, modaliases_module) from apt-cache show when available."""
    result = runner.run(["apt-cache", "show", package])
    if result.returncode != 0 or not result.stdout.strip():
        return None, None
    uses_dkms = False
    module_name: str | None = None
    for line in result.stdout.splitlines():
        if line == "":
            break
        if line.startswith(("Depends:", "Pre-Depends:")):
            deps = line.split(":", 1)[1]
            for token in deps.replace("|", ",").split(","):
                name = token.strip().split(" ", 1)[0].split(":", 1)[0]
                if name == "dkms":
                    uses_dkms = True
        elif line.startswith("Modaliases:"):
            raw = line.split(":", 1)[1].strip()
            prefix, sep, _rest = raw.partition("(")
            if sep and prefix.strip():
                module_name = prefix.strip()
    return uses_dkms, module_name


def _option_requires_secure_boot(
    package: str, free: bool, builtin: bool, runner: Runner
) -> bool:
    if free and builtin:
        return False
    if package.startswith("nvidia-driver-"):
        return True
    if package in KNOWN_USERSPACE_DRIVERS or package.startswith(("oem-", "hwe-", "lenovo-")):
        return False
    if package.endswith("-dkms") or package in KNOWN_DKMS_VERIFY_MODULE:
        return True
    uses_dkms, _module = _package_apt_metadata(package, runner)
    return True if uses_dkms is None else uses_dkms


def _parse_driver_line(line: str, runner: Runner) -> DriverOption | None:
    # ubuntu-drivers emits: "driver : PACKAGE - distro non-free recommended"
    if not line.strip().startswith("driver") or ":" not in line:
        return None
    value = line.split(":", 1)[1].strip()
    package, separator, flags = value.partition(" - ")
    if not separator or not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", package):
        return None
    words = set(flags.lower().split())
    recommended = "recommended" in words
    free = "free" in words and "non-free" not in words
    builtin = "builtin" in words
    installed = package_state(package, runner)
    candidate = (
        package_candidate_version(package, runner)
        if recommended or installed.installed
        else None
    )
    return DriverOption(
        package=package,
        description=flags,
        recommended=recommended,
        free=free,
        builtin=builtin,
        installed=installed.installed,
        installed_version=installed.version,
        candidate_version=candidate,
        update_available=package_update_available(
            installed.version, candidate, runner
        ),
        requires_secure_boot=_option_requires_secure_boot(
            package, free, builtin, runner
        ),
    )


def _sysfs_bound_driver(
    identifier: str, sysfs_root: Path
) -> tuple[bool, str | None]:
    if not identifier.startswith("/sys/"):
        return False, None
    device_path = sysfs_root / identifier.lstrip("/")
    if not device_path.exists():
        return False, None
    driver_link = device_path / "driver"
    if driver_link.is_symlink():
        try:
            return True, driver_link.resolve().name or None
        except OSError:
            return False, None
    return True, None


def _active_graphics_driver(
    identifier: str,
    runner: Runner,
    *,
    kind: DeviceKind = DeviceKind.GRAPHICS,
    modalias: str = "",
    sysfs_root: Path | None = None,
) -> tuple[bool, str | None]:
    """Return the kernel driver bound to an ubuntu-drivers hardware path."""
    if (
        kind is DeviceKind.SYSTEM
        or modalias.lower().startswith("dmi:")
        or identifier.startswith("/sys/devices/virtual/dmi")
    ):
        return True, None

    match = _DIRECT_PCI_SLOT_PATTERN.search(identifier)
    if match:
        slot = match.group(1)
        result = runner.run(["lspci", "-k", "-s", slot])
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                if "Kernel driver in use:" in line:
                    driver = line.split(":", 1)[1].strip()
                    return True, driver or None
            return True, None
        root = sysfs_root if sysfs_root is not None else (
            Path("/") if isinstance(runner, SubprocessRunner) else None
        )
        if root is not None:
            return _sysfs_bound_driver(identifier, root)
        return False, None

    # Non-PCI paths (USB interfaces, ACPI devices): inspect only the device's
    # own sysfs driver symlink; never fall back to an ancestor PCI controller.
    root = sysfs_root if sysfs_root is not None else (
        Path("/") if isinstance(runner, SubprocessRunner) else None
    )
    if root is not None:
        return _sysfs_bound_driver(identifier, root)
    return False, None


def _has_installed_nvidia_driver(
    options: Sequence[DriverOption], runner: Runner
) -> bool:
    if any(
        option.installed and option.package.startswith("nvidia-driver-")
        for option in options
    ):
        return True
    if not any(option.package.startswith("nvidia-driver-") for option in options):
        return False
    result = runner.run(
        [
            "dpkg-query",
            "-W",
            "-f=${binary:Package}\t${db:Status-Abbrev}\n",
            "nvidia-driver-*",
        ]
    )
    if result.returncode != 0:
        return False
    for line in result.stdout.splitlines():
        fields = line.split("\t", 1)
        if (
            len(fields) == 2
            and fields[0].startswith("nvidia-driver-")
            and fields[1].startswith("ii ")
        ):
            return True
    return False


def _nvidia_module_version(runner: Runner) -> tuple[str | None, str | None]:
    module = runner.run(["modinfo", "-F", "version", "nvidia"])
    module_version = module.stdout.strip().splitlines()[0] if (
        module.returncode == 0 and module.stdout.strip()
    ) else None
    if module_version:
        return module_version, None
    detail = (module.stderr or module.stdout).strip()
    return None, detail or None


def _active_driver_health(
    active_driver: str | None,
    driver_state_known: bool,
    runner: Runner,
    *,
    has_installed_nvidia: bool = False,
    kind: DeviceKind = DeviceKind.GRAPHICS,
) -> tuple[bool | None, str | None, str | None, bool | None]:
    """Verify the bound hardware driver without loading or switching modules."""
    if kind is DeviceKind.SYSTEM:
        return True, None, None, None
    if not driver_state_known:
        return None, None, "Kernel driver binding could not be determined", None
    if not active_driver:
        if has_installed_nvidia:
            module_version, _detail = _nvidia_module_version(runner)
            if not module_version:
                return (
                    False,
                    None,
                    "NVIDIA kernel module is missing for the running kernel",
                    False,
                )
            return False, None, "No kernel driver is bound to this device", True
        return False, None, "No kernel driver is bound to this device", None
    if not active_driver.lower().replace("_", "-").startswith("nvidia"):
        if has_installed_nvidia:
            module_version, _detail = _nvidia_module_version(runner)
            return True, None, None, module_version is not None
        return True, None, None, None

    if not has_installed_nvidia:
        # Proprietary NVIDIA packages were removed (for example after switching
        # back to the built-in open-source driver), while the old kernel module
        # remains bound in RAM until the computer restarts.
        module_version, _detail = _nvidia_module_version(runner)
        return True, None, None, module_version is not None

    module_version, detail = _nvidia_module_version(runner)
    if not module_version:
        return False, None, detail or "NVIDIA kernel module metadata is unavailable", False

    userspace = runner.run(
        [
            "nvidia-smi",
            "--query-gpu=driver_version",
            "--format=csv,noheader",
        ],
        timeout=10,
    )
    userspace_version = userspace.stdout.strip().splitlines()[0] if (
        userspace.returncode == 0 and userspace.stdout.strip()
    ) else None
    if not userspace_version:
        detail = (userspace.stderr or userspace.stdout).strip()
        return False, module_version, detail or "nvidia-smi could not communicate with the driver", True
    if userspace_version != module_version:
        return (
            False,
            module_version,
            f"NVIDIA version mismatch: kernel {module_version}, userspace {userspace_version}",
            True,
        )
    return True, module_version, None, True


def _non_nvidia_dkms_status(
    options: Sequence[DriverOption], runner: Runner
) -> tuple[dict[str, bool], str | None]:
    """Verify installed non-NVIDIA DKMS packages have built modules for the running kernel."""
    present: dict[str, bool] = {}
    missing_module: str | None = None
    for option in options:
        if not option.installed or option.package.startswith("nvidia-driver-"):
            continue
        verify_module = KNOWN_DKMS_VERIFY_MODULE.get(option.package)
        if not verify_module:
            continue
        result = runner.run(["modinfo", "-F", "filename", verify_module])
        ok = result.returncode == 0 and bool(result.stdout.strip())
        present[option.package] = ok
        if not ok and missing_module is None:
            missing_module = verify_module
    return present, missing_module


def _options_with_active_driver(
    options: list[DriverOption],
    active_driver: str | None,
    active_driver_version: str | None = None,
    *,
    kind: DeviceKind = DeviceKind.GRAPHICS,
    runner: Runner | None = None,
    dkms_module_present: dict[str, bool] | None = None,
) -> tuple[DriverOption, ...]:
    """Map a bound kernel driver (or DMI userspace OEM package) to one installed package."""
    if kind is DeviceKind.SYSTEM:
        # DMI OEM userspace packages (e.g. lenovo-cfgservice + lenovo-fccunlock)
        # are independent support packages rather than mutually exclusive drivers.
        return tuple(
            replace(option, active=option.installed)
            for option in options
        )

    if not active_driver:
        return tuple(options)

    normalized = active_driver.lower().replace("_", "-")
    if normalized.startswith("nvidia"):
        candidates = [
            option
            for option in options
            if option.installed and option.package.startswith("nvidia-driver-")
        ]
        if active_driver_version:
            series = active_driver_version.split(".", 1)[0]
            matching_series = [
                option
                for option in candidates
                if option.package.startswith(f"nvidia-driver-{series}-")
                or option.package == f"nvidia-driver-{series}"
            ]
            if matching_series:
                candidates = matching_series
    else:
        package = f"xserver-xorg-video-{normalized}"
        candidates = [option for option in options if option.package == package]
        if not candidates:
            for option in options:
                if not option.installed or option.package.startswith("nvidia-driver-"):
                    continue
                if dkms_module_present and dkms_module_present.get(option.package) is False:
                    continue
                known = KNOWN_DRIVER_MODULES.get(option.package, ())
                matches = normalized in known
                if not matches and runner is not None:
                    _uses_dkms, mod = _package_apt_metadata(option.package, runner)
                    if mod:
                        mod_norm = mod.lower().replace("_", "-")
                        matches = normalized == mod_norm or mod_norm.startswith(f"{normalized}-")
                if matches:
                    candidates.append(option)

    # Package presence cannot distinguish two co-installed NVIDIA variants.
    # Refuse to guess which metapackage owns the running module.
    if len(candidates) != 1:
        return tuple(options)
    active_package = candidates[0].package
    return tuple(
        replace(option, active=option.package == active_package)
        for option in options
    )


def parse_ubuntu_driver_devices(
    output: str,
    runner: Runner,
    *,
    sysfs_root: Path | None = None,
) -> list[HardwareDevice]:
    devices: list[HardwareDevice] = []
    block: dict[str, str] = {}
    options: list[DriverOption] = []

    def finish() -> None:
        nonlocal block, options
        if block or options:
            identifier = block.get("path") or block.get("modalias") or f"device-{len(devices)}"
            modalias = block.get("modalias", "")
            kind = classify_device_kind(
                identifier, modalias, tuple(option.package for option in options)
            )
            driver_state_known, active_driver = _active_graphics_driver(
                identifier,
                runner,
                kind=kind,
                modalias=modalias,
                sysfs_root=sysfs_root,
            )
            has_installed_nvidia = _has_installed_nvidia_driver(options, runner)
            driver_healthy, driver_version, driver_error, nvidia_module_available = _active_driver_health(
                active_driver,
                driver_state_known,
                runner,
                has_installed_nvidia=has_installed_nvidia,
                kind=kind,
            )
            dkms_present, missing_module = _non_nvidia_dkms_status(options, runner)
            if missing_module:
                driver_healthy = False
                driver_error = f"{missing_module} kernel module is missing for the running kernel"
            devices.append(
                HardwareDevice(
                    identifier=identifier,
                    vendor=block.get("vendor", ""),
                    model=block.get("model", ""),
                    modalias=modalias,
                    active_driver=active_driver,
                    driver_state_known=driver_state_known,
                    active_driver_healthy=driver_healthy,
                    active_driver_version=driver_version,
                    active_driver_error=driver_error,
                    restart_required=(
                        nvidia_restart_required(active_driver, driver_version, runner)
                        or (
                            bool(
                                active_driver
                                and active_driver.lower().replace("_", "-").startswith("nvidia")
                            )
                            and not has_installed_nvidia
                        )
                    ),
                    nvidia_module_available=nvidia_module_available,
                    options=_options_with_active_driver(
                        options,
                        active_driver,
                        driver_version,
                        kind=kind,
                        runner=runner,
                        dkms_module_present=dkms_present,
                    ),
                    kind=kind,
                    missing_module=missing_module,
                )
            )
        block = {}
        options = []

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if line.startswith("==") and line.endswith("=="):
            finish()
            block["path"] = line.strip("= ")
            continue
        option = _parse_driver_line(line, runner)
        if option:
            options.append(option)
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            if key.strip() in {"vendor", "model", "modalias"}:
                block[key.strip()] = value.strip()
    finish()
    return [device for device in devices if device.options]


def graphics_scan(runner: Runner | None = None) -> GraphicsScan:
    runner = runner or SubprocessRunner()
    result = runner.run(["ubuntu-drivers", "devices"], timeout=30)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        return GraphicsScan(
            error=detail or "ubuntu-drivers could not inspect this hardware"
        )
    return GraphicsScan(
        devices=tuple(parse_ubuntu_driver_devices(result.stdout, runner))
    )


def graphics_devices(runner: Runner | None = None) -> list[HardwareDevice]:
    """Compatibility wrapper for callers that only need successfully found devices."""
    return list(graphics_scan(runner).devices)


def xbox_state(
    secure_boot: SecureBootState,
    runner: Runner | None = None,
) -> XboxState:
    runner = runner or SubprocessRunner()
    installed = package_is_installed("anduinos-xbox-controller-driver", runner)
    controller_rules_installed = (
        package_is_installed("steam-devices", runner)
        or package_is_installed("steam-launcher", runner)
    )
    module = runner.run(["modinfo", "-F", "filename", "hid-xpadneo"])
    module_available = bool(
        installed and module.returncode == 0 and module.stdout.strip()
    )
    signature = (
        module_signature("hid-xpadneo", runner) if module_available else None
    )
    modules = runner.run(["lsmod"])
    load_state_known = modules.returncode == 0
    loaded = load_state_known and any(
        line.split(maxsplit=1)[0] in {"hid_xpadneo", "xpadneo"}
        for line in modules.stdout.splitlines()
        if line.strip()
    )
    matches = bool(
        signature and secure_boot.certificate_serial
        and signature == secure_boot.certificate_serial
    )
    trusted = bool(signature and (
        (matches and secure_boot.enrolled)
        or signature in secure_boot.enrolled_certificate_serials
    ))
    if not installed:
        status = XboxStatus.NOT_INSTALLED
    elif not module_available:
        status = XboxStatus.MODULE_MISSING
    elif not secure_boot.state_known:
        status = XboxStatus.SECURE_BOOT_UNKNOWN
    elif secure_boot.enabled and not trusted and secure_boot.enrollment_pending:
        status = XboxStatus.ENROLLMENT_PENDING
    elif secure_boot.enabled and not trusted and not secure_boot.enrolled:
        status = XboxStatus.TRUST_SETUP_REQUIRED
    elif secure_boot.enabled and not trusted:
        status = XboxStatus.SIGNATURE_MISMATCH
    elif not load_state_known:
        status = XboxStatus.LOAD_STATE_UNKNOWN
    elif loaded:
        status = XboxStatus.LOADED
    else:
        status = XboxStatus.READY
    return XboxState(
        status,
        installed,
        module_available,
        loaded,
        signature,
        matches,
        controller_rules_installed=controller_rules_installed,
    )


def dkms_state(
    secure_boot: SecureBootState,
    runner: Runner | None = None,
    module_directory: Path | None = None,
) -> DkmsState:
    return _inspect_dkms(secure_boot, runner, module_directory)


def _nvidia_dkms_secure_boot_issue(
    secure_boot: SecureBootState | None,
    dkms: DkmsState | None,
    runner: Runner,
) -> str | None:
    """Identify Secure Boot signature rejection on DKMS-built NVIDIA modules only.

    Canonical prebuilt linux-modules-nvidia-* modules live under /kernel/ and
    are signed with Canonical's built-in kernel key, not the user's MOK.
    """
    if (
        secure_boot is None
        or not secure_boot.state_known
        or not secure_boot.enabled
    ):
        return None
    if dkms is not None:
        nvidia_dkms = [
            item
            for item in dkms.details
            if item.name.startswith(("nvidia.", "nvidia-", "nvidia_"))
        ]
        if nvidia_dkms:
            if any(not item.trusted for item in nvidia_dkms):
                return (
                    "secure-boot-pending"
                    if secure_boot.enrollment_pending
                    else "secure-boot-blocked"
                )
            return None
    filename = runner.run(["modinfo", "-F", "filename", "nvidia"])
    path = filename.stdout.strip().splitlines()[0] if (
        filename.returncode == 0 and filename.stdout.strip()
    ) else ""
    if "/updates/dkms/" not in path:
        return None
    signature = module_signature("nvidia", runner)
    matches = bool(
        signature
        and secure_boot.certificate_serial
        and signature == secure_boot.certificate_serial
    )
    trusted = bool(
        signature
        and (
            (matches and secure_boot.enrolled)
            or signature in secure_boot.enrolled_certificate_serials
        )
    )
    if trusted:
        return None
    return (
        "secure-boot-pending"
        if secure_boot.enrollment_pending
        else "secure-boot-blocked"
    )


def enrich_graphics_diagnostics(
    graphics: GraphicsScan,
    secure_boot: SecureBootState,
    dkms: DkmsState,
    runner: Runner,
) -> GraphicsScan:
    """Classify unbound NVIDIA driver failures with unprivileged diagnostics."""
    if not graphics.devices:
        return graphics
    updated: list[HardwareDevice] = []
    sb_issue_checked = False
    sb_issue: str | None = None
    for device in graphics.devices:
        if (
            device.driver_state_known
            and device.active_driver is None
            and device.nvidia_module_available is not None
        ):
            if device.nvidia_module_available is False:
                updated.append(replace(device, nvidia_load_issue="module-missing"))
                continue
            if not sb_issue_checked:
                sb_issue = _nvidia_dkms_secure_boot_issue(secure_boot, dkms, runner)
                sb_issue_checked = True
            if sb_issue == "secure-boot-pending":
                updated.append(
                    replace(
                        device,
                        nvidia_load_issue="secure-boot-pending",
                        active_driver_error=(
                            "NVIDIA kernel module is waiting for Secure Boot key enrollment"
                        ),
                    )
                )
                continue
            if sb_issue == "secure-boot-blocked":
                updated.append(
                    replace(
                        device,
                        nvidia_load_issue="secure-boot-blocked",
                        active_driver_error=(
                            "NVIDIA kernel module is blocked by Secure Boot"
                        ),
                    )
                )
                continue
            updated.append(
                replace(
                    device,
                    nvidia_load_issue="unbound-driver",
                    active_driver_error=(
                        "NVIDIA driver is installed, but no kernel driver is bound to this device"
                    ),
                )
            )
            continue
        updated.append(device)
    return replace(graphics, devices=tuple(updated))


_GL_RENDERER_LINE_RE = re.compile(
    r"^\s*OpenGL(?: (?:core|ES) profile)? renderer(?: string)?\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
_LLVMPIPE_RE = re.compile(r"\bllvmpipe\b", re.IGNORECASE)

_EGL_RENDERER_PROBE_SCRIPT = (
    "import ctypes, ctypes.util, sys\n"
    "try:\n"
    "    egl = ctypes.CDLL(ctypes.util.find_library('EGL') or 'libEGL.so.1')\n"
    "    gles = ctypes.CDLL(ctypes.util.find_library('GLESv2') or 'libGLESv2.so.2')\n"
    "    egl.eglGetDisplay.restype = ctypes.c_void_p\n"
    "    egl.eglGetDisplay.argtypes = [ctypes.c_void_p]\n"
    "    egl.eglInitialize.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]\n"
    "    egl.eglChooseConfig.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_void_p), ctypes.c_int, ctypes.POINTER(ctypes.c_int)]\n"
    "    egl.eglBindAPI.argtypes = [ctypes.c_uint]\n"
    "    egl.eglCreatePbufferSurface.restype = ctypes.c_void_p\n"
    "    egl.eglCreatePbufferSurface.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]\n"
    "    egl.eglCreateContext.restype = ctypes.c_void_p\n"
    "    egl.eglCreateContext.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]\n"
    "    egl.eglMakeCurrent.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]\n"
    "    egl.eglTerminate.argtypes = [ctypes.c_void_p]\n"
    "    gles.glGetString.restype = ctypes.c_char_p\n"
    "    gles.glGetString.argtypes = [ctypes.c_uint]\n"
    "    dpy = egl.eglGetDisplay(None)\n"
    "    if not dpy:\n"
    "        sys.exit(1)\n"
    "    maj, minv = ctypes.c_int(), ctypes.c_int()\n"
    "    if not egl.eglInitialize(dpy, ctypes.byref(maj), ctypes.byref(minv)):\n"
    "        sys.exit(1)\n"
    "    try:\n"
    "        egl.eglBindAPI(0x30A0)\n"
    "        attrs = (ctypes.c_int * 5)(0x3033, 0x0001, 0x3040, 0x0004, 0x3038)\n"
    "        cfg, n = ctypes.c_void_p(), ctypes.c_int()\n"
    "        if not egl.eglChooseConfig(dpy, attrs, ctypes.byref(cfg), 1, ctypes.byref(n)) or n.value < 1:\n"
    "            sys.exit(1)\n"
    "        pbuf = egl.eglCreatePbufferSurface(dpy, cfg, (ctypes.c_int * 5)(0x3057, 1, 0x3056, 1, 0x3038))\n"
    "        ctx = egl.eglCreateContext(dpy, cfg, None, (ctypes.c_int * 3)(0x3098, 2, 0x3038))\n"
    "        if not ctx or not egl.eglMakeCurrent(dpy, pbuf, pbuf, ctx):\n"
    "            sys.exit(1)\n"
    "        raw = gles.glGetString(0x1F01)\n"
    "        if not raw:\n"
    "            sys.exit(1)\n"
    "        print(raw.decode('utf-8', errors='replace').strip())\n"
    "    finally:\n"
    "        egl.eglTerminate(dpy)\n"
    "except Exception:\n"
    "    sys.exit(1)\n"
)


def parse_gl_renderer(output: str) -> str | None:
    """Extract the OpenGL renderer string from `glxinfo -B` / `eglinfo -B` output."""
    for line in output.splitlines():
        match = _GL_RENDERER_LINE_RE.match(line)
        if match:
            value = match.group(1).strip()
            if value:
                return value
    return None


def is_llvmpipe_renderer(renderer: str | None) -> bool:
    """Return True iff `renderer` identifies Mesa's llvmpipe software rasterizer."""
    return bool(renderer and _LLVMPIPE_RE.search(renderer))


def detect_software_rendering(runner: Runner | None = None) -> SoftwareRenderingState:
    """Detect high-confidence bare-metal `llvmpipe` software rendering, skipping VMs/containers.

    Uses `systemd-detect-virt` first so virtual machines and containers are skipped without
    false positives, and only probes the active GL renderer when confirmed bare metal (`none`).
    """
    active_runner = SubprocessRunner() if runner is None else runner
    virt_res = active_runner.run(["systemd-detect-virt"], timeout=3)
    virt_name = (virt_res.stdout or "").strip()
    if virt_res.returncode == 0:
        return SoftwareRenderingState(
            active=False,
            renderer=None,
            virtualized=True,
            virtualization=virt_name or "unknown",
        )
    if virt_res.returncode != 1 or virt_name.lower() != "none":
        # Fail closed when virtualization status cannot be confirmed
        return SoftwareRenderingState(
            active=False,
            renderer=None,
            virtualized=False,
            virtualization=None,
        )

    renderer: str | None = None
    for cmd in (["glxinfo", "-B"], ["eglinfo", "-B"]):
        res = active_runner.run(cmd, timeout=3)
        if res.returncode == 0 and res.stdout:
            parsed = parse_gl_renderer(res.stdout)
            if parsed:
                renderer = parsed
                break

    if renderer is None:
        egl_res = active_runner.run([sys.executable, "-c", _EGL_RENDERER_PROBE_SCRIPT], timeout=3)
        if egl_res.returncode == 0 and egl_res.stdout:
            lines = [ln.strip() for ln in egl_res.stdout.splitlines() if ln.strip()]
            if lines:
                renderer = lines[-1]

    return SoftwareRenderingState(
        active=is_llvmpipe_renderer(renderer),
        renderer=renderer,
        virtualized=False,
        virtualization=None,
    )


def scan_system(
    runner: Runner | None = None,
) -> tuple[
    GraphicsScan,
    SecureBootState,
    XboxState,
    DkmsState,
    AudioState,
    PrintingState,
]:
    if runner is None:
        default_runner = SubprocessRunner()
        with ThreadPoolExecutor(max_workers=6) as pool:
            f_sb = pool.submit(secure_boot_state, default_runner)
            f_gfx = pool.submit(graphics_scan, default_runner)
            f_intel = pool.submit(inspect_intel, runner=default_runner.run)
            f_sw = pool.submit(detect_software_rendering, default_runner)
            f_audio = pool.submit(audio_state, default_runner)
            f_print = pool.submit(printing_state, default_runner)
            secure_boot = f_sb.result()
            graphics = f_gfx.result()
            intel = f_intel.result()
            software_rendering = f_sw.result()
            audio = f_audio.result()
            printing = f_print.result()
        intel_packages = ()
        if supports_acceleration_packages(intel.devices):
            intel_packages = tuple(
                package_state(f"{package}:amd64", default_runner)
                for package in INTEL_ACCELERATION_PACKAGES
            )
        dkms = dkms_state(secure_boot, default_runner)
        graphics = enrich_graphics_diagnostics(
            replace(
                graphics,
                intel=intel,
                intel_acceleration_packages=intel_packages,
                software_rendering=software_rendering,
            ),
            secure_boot,
            dkms,
            default_runner,
        )
        return (
            graphics,
            secure_boot,
            xbox_state(secure_boot, default_runner),
            dkms,
            audio,
            printing,
        )

    secure_boot = secure_boot_state(runner)
    graphics = graphics_scan(runner)
    intel = inspect_intel(runner=runner.run)
    software_rendering = detect_software_rendering(runner)
    intel_packages = ()
    if supports_acceleration_packages(intel.devices):
        intel_packages = tuple(
            package_state(f"{package}:amd64", runner)
            for package in INTEL_ACCELERATION_PACKAGES
        )
    dkms = dkms_state(secure_boot, runner)
    graphics = enrich_graphics_diagnostics(
        replace(
            graphics,
            intel=intel,
            intel_acceleration_packages=intel_packages,
            software_rendering=software_rendering,
        ),
        secure_boot,
        dkms,
        runner,
    )
    return (
        graphics,
        secure_boot,
        xbox_state(secure_boot, runner),
        dkms,
        audio_state(runner),
        printing_state(runner),
    )
