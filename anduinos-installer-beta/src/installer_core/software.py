"""Optional package operations performed inside the isolated target."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess

from .command import CommandError, CommandRunner
from .mirrors import advance_mirror
from .steps import (
    FailurePolicy,
    InstallContext,
    StepSkipped,
    StepWarning,
)


MULTIMEDIA_CODECS_PACKAGE = "anduinos-multimedia-codecs"
PRO_EXTRA_PACKAGES: tuple[str, ...] = ("anduinos-wallpapers-pro",)
INTEL_MEDIA_PACKAGES = ("intel-media-va-driver-non-free", "libmfx-gen1.2")


def _target(context: InstallContext) -> Path:
    target = context.values.get("target")
    if not isinstance(target, Path):
        raise RuntimeError("Target filesystem is not mounted")
    if not context.values.get("chroot_environment_ready"):
        raise RuntimeError("Target chroot environment is not ready")
    return target


def _require_target_command(target: Path, relative: str) -> None:
    if not (target / relative).is_file():
        raise RuntimeError(f"Target command is missing: /{relative}")


def refresh_package_indexes(
    context: InstallContext,
    runner: CommandRunner,
) -> None:
    """Refresh target indexes with mirror rollback for package consumers."""

    context.values["package_indexes_refreshed"] = False
    target = _target(context)
    _require_target_command(target, "usr/bin/apt-get")
    command = (
        "chroot",
        str(target),
        "/usr/bin/env",
        "DEBIAN_FRONTEND=noninteractive",
        "apt-get",
        "-o",
        "Acquire::Retries=1",
        "-o",
        "Acquire::http::Timeout=15",
        "-o",
        "Acquire::https::Timeout=15",
        "-o",
        "APT::Update::Error-Mode=any",
        "update",
    )
    # APT otherwise reports success when some indexes failed and old indexes
    # were reused. A mirror is usable only after a complete signed refresh.
    while True:
        try:
            result = runner.run(command, check=False, timeout=180)
            if result.returncode == 0:
                break
        except CommandError as error:
            context.log(str(error))
        if not advance_mirror(context):
            raise CommandError(
                "Could not refresh package indexes; continuing with the "
                "installation media's package set"
            )
    context.values["package_indexes_refreshed"] = True


def _download_with_mirror_fallback(
    context: InstallContext,
    runner: CommandRunner,
    command: tuple[str, ...],
    *,
    timeout: int,
) -> subprocess.CompletedProcess[str]:
    """Consume the existing mirror queue only for attributable fetch failures.

    The caller must use --download-only and LC_ALL=C. No dpkg scripts run in
    this loop; a new mirror must pass a complete signed index refresh first.
    """
    while True:
        result = runner.run(command, check=False, timeout=timeout)
        if result.returncode == 0:
            return result
        selected = context.values.get("apt_mirror_selected")
        output = result.stdout + result.stderr
        mirror_failed = isinstance(selected, str) and any(
            "Failed to fetch " + selected in line for line in output.splitlines()
        )
        # A lock, resolver error or third-party URL is not evidence against
        # the selected Ubuntu mirror. Keep the original failure in those cases.
        if not mirror_failed or not advance_mirror(context):
            return result
        try:
            refresh_package_indexes(context, runner)
        except CommandError as error:
            context.log(str(error))
            return result


def install_target_packages(
    context: InstallContext,
    runner: CommandRunner,
    packages: tuple[str, ...],
    *,
    no_remove: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Download optional packages with failover, then configure exactly once."""
    target = _target(context)
    _require_target_command(target, "usr/bin/apt-get")
    prefix = (
        "chroot", str(target), "/usr/bin/env",
        "DEBIAN_FRONTEND=noninteractive", "LC_ALL=C", "apt-get",
        "--yes", "--no-install-recommends",
        "-o", "Acquire::Retries=1",
        "-o", "Acquire::http::Timeout=15",
        "-o", "Acquire::https::Timeout=15",
    )
    if no_remove:
        prefix += ("--no-remove",)
    download = _download_with_mirror_fallback(
        context, runner, (*prefix, "--download-only", "install", *packages),
        timeout=3600,
    )
    if download.returncode != 0:
        return download
    # Once dpkg starts, retain the existing per-step failure/health policy.
    # Configuration failures must never start another mirror/download attempt.
    return runner.run(
        (*prefix, "--no-download", "install", *packages),
        check=False, timeout=3600,
    )


@dataclass
class RefreshPackageIndexesStep:
    """Refresh indexes, but preserve a usable offline installation."""

    runner: CommandRunner
    id: str = "refresh-package-indexes"
    title: str = "Refresh package indexes"
    failure_policy: FailurePolicy = FailurePolicy.WARNING
    progress_weight: int = 2
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        context.validate_plan()
        self.runner.require_commands(("chroot",))

    def execute(self, context: InstallContext) -> None:
        if not context.plan.software.install_updates:
            return
        if context.values.get("package_indexes_refreshed"):
            context.log("Reusing package indexes refreshed for an earlier step")
            return
        context.values["package_indexes_refreshed"] = False
        if context.values.get("network_online") is False:
            raise StepWarning(
                "Skipped package index refresh because the installer is offline"
            )
        refresh_package_indexes(context, self.runner)

    def verify(self, context: InstallContext) -> None:
        return None

    def cleanup(self, context: InstallContext) -> None:
        return None


@dataclass
class UpgradeSystemStep:
    """Apply upgrades only after a successful index refresh."""

    runner: CommandRunner
    id: str = "upgrade-system"
    title: str = "Install available updates"
    failure_policy: FailurePolicy = FailurePolicy.FATAL
    progress_weight: int = 8
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        context.validate_plan()
        self.runner.require_commands(("chroot",))

    def execute(self, context: InstallContext) -> None:
        context.values["system_upgraded"] = False
        context.values["system_upgrade_downloaded"] = False
        if not context.plan.software.install_updates:
            return
        if context.values.get("network_online") is False:
            raise StepWarning(
                "Skipped system updates because the installer is offline"
            )
        if not context.values.get("package_indexes_refreshed"):
            raise StepWarning(
                "Skipped system updates because package indexes were not refreshed"
            )
        target = _target(context)
        _require_target_command(target, "usr/bin/apt-get")
        command_prefix = (
            "chroot",
            str(target),
            "/usr/bin/env",
            "DEBIAN_FRONTEND=noninteractive",
            "LC_ALL=C",
            "apt-get",
            "--yes",
            "-o",
            "Dpkg::Options::=--force-confold",
        )
        try:
            download = _download_with_mirror_fallback(
                context, self.runner,
                (*command_prefix,
                 "-o", "Acquire::Retries=1",
                 "-o", "Acquire::http::Timeout=15",
                 "-o", "Acquire::https::Timeout=15",
                 "--download-only", "upgrade"),
                timeout=7200,
            )
        except CommandError as error:
            raise StepWarning(
                "Could not download every system update; skipped the upgrade "
                "to preserve the installation media's consistent package set"
            ) from error
        if download.returncode != 0:
            raise StepWarning(
                "Could not download every system update; skipped the upgrade "
                "to preserve the installation media's consistent package set"
            )
        context.values["system_upgrade_downloaded"] = True
        self.runner.run(
            (*command_prefix, "--no-download", "upgrade"),
            timeout=7200,
        )
        context.values["system_upgraded"] = True

    def verify(self, context: InstallContext) -> None:
        if not context.values.get("system_upgraded"):
            return
        target = _target(context)
        self.runner.run(
            ("chroot", str(target), "dpkg", "--audit"),
            timeout=300,
        )
        self.runner.run(
            ("chroot", str(target), "apt-get", "check"),
            timeout=600,
        )

    def cleanup(self, context: InstallContext) -> None:
        return None


def _package_is_installed(
    target: Path,
    package: str,
    runner: CommandRunner,
) -> bool:
    result = runner.run(
        (
            "chroot",
            str(target),
            "dpkg-query",
            "-W",
            "-f=${db:Status-Abbrev}",
            package,
        ),
        check=False,
        timeout=60,
    )
    return result.returncode == 0 and result.stdout.strip() in ("ii", "hi")


def _package_state_is_consistent(
    target: Path,
    runner: CommandRunner,
) -> bool:
    env_prefix = (
        "chroot",
        str(target),
        "/usr/bin/env",
        "DEBIAN_FRONTEND=noninteractive",
        "LC_ALL=C",
    )
    audit = runner.run(
        (*env_prefix, "dpkg", "--audit"),
        check=False,
        timeout=300,
    )
    dependency_check = runner.run(
        (*env_prefix, "apt-get", "check"),
        check=False,
        timeout=600,
    )
    return (
        audit.returncode == 0
        and not audit.stdout.strip()
        and dependency_check.returncode == 0
    )


def _recover_package_state(
    target: Path,
    runner: CommandRunner,
) -> bool:
    """Attempt one noninteractive dpkg --configure -a before failing."""
    if _package_state_is_consistent(target, runner):
        return True
    runner.run(
        (
            "chroot",
            str(target),
            "/usr/bin/env",
            "DEBIAN_FRONTEND=noninteractive",
            "LC_ALL=C",
            "dpkg",
            "--configure",
            "-a",
        ),
        check=False,
        timeout=600,
    )
    return _package_state_is_consistent(target, runner)


@dataclass
class InstallMultimediaCodecsStep:
    """Install the selected extended-format metapackage in the target."""

    runner: CommandRunner
    id: str = "install-multimedia-codecs"
    title: str = "Install extended multimedia format support"
    failure_policy: FailurePolicy = FailurePolicy.FATAL
    progress_weight: int = 3
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        context.validate_plan()
        self.runner.require_commands(("chroot",))

    def execute(self, context: InstallContext) -> None:
        context.values["multimedia_codecs_installed"] = False
        if not context.plan.software.install_multimedia_codecs:
            raise StepSkipped(
                "Skipped extended multimedia formats because they were not "
                "selected"
            )

        target = _target(context)
        if _package_is_installed(
            target, MULTIMEDIA_CODECS_PACKAGE, self.runner
        ):
            context.values["multimedia_codecs_installed"] = True
            context.log(
                "Extended multimedia format support is already installed"
            )
            return

        if context.values.get("network_online") is False:
            raise StepWarning(
                "Skipped extended multimedia formats because the installer "
                "is offline; everyday playback remains available"
            )

        _require_target_command(target, "usr/bin/apt-get")
        try:
            if not context.values.get("package_indexes_refreshed"):
                refresh_package_indexes(context, self.runner)
        except CommandError as error:
            raise StepWarning(
                "Could not refresh package indexes for extended multimedia "
                "formats; everyday playback remains available"
            ) from error

        result = install_target_packages(
            context, self.runner, (MULTIMEDIA_CODECS_PACKAGE,),
        )
        if result.returncode != 0:
            if not _recover_package_state(target, self.runner):
                raise CommandError(
                    "Extended multimedia format installation failed and "
                    "left an inconsistent package state"
                )
            raise StepWarning(
                "Could not download or install extended multimedia formats; "
                "everyday playback remains available"
            )

        context.values["multimedia_codecs_installed"] = True
        context.log(
            "Installed extended multimedia format support from "
            f"{MULTIMEDIA_CODECS_PACKAGE}"
        )

    def verify(self, context: InstallContext) -> None:
        if not context.plan.software.install_multimedia_codecs:
            return
        target = _target(context)
        if context.values.get("multimedia_codecs_installed") is not True:
            raise RuntimeError(
                "Extended multimedia format installation was not recorded"
            )
        if not _package_is_installed(
            target, MULTIMEDIA_CODECS_PACKAGE, self.runner
        ):
            raise RuntimeError(
                "Extended multimedia format metapackage is not installed"
            )

    def cleanup(self, context: InstallContext) -> None:
        return None


@dataclass
class InstallProPackagesStep:
    """Download and install Pro-exclusive optional packages after activation.

    Runs only for AnduinOS 2 Pro installations and only after
    ``ActivateProLicenseStep`` has written a verified signed license.
    Tolerates offline installations and transient download failures so the
    system install is never blocked; missing packages can be installed later
    from About AnduinOS (``aosver``).
    """

    runner: CommandRunner
    packages: tuple[str, ...] = PRO_EXTRA_PACKAGES
    id: str = "install-pro-packages"
    title: str = "Install AnduinOS Pro packages"
    failure_policy: FailurePolicy = FailurePolicy.WARNING
    progress_weight: int = 2
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        context.validate_plan()
        self.runner.require_commands(("chroot",))

    def execute(self, context: InstallContext) -> None:
        context.values["pro_packages_installed"] = False
        if not self.packages:
            raise StepSkipped("No extra AnduinOS Pro packages configured")

        if context.values.get("network_online") is False:
            raise StepSkipped(
                "Skipped AnduinOS Pro packages because the installer is offline; "
                "you can install them later in About AnduinOS"
            )

        if context.values.get("pro_license_written") != "signed":
            raise StepSkipped(
                "Skipped AnduinOS Pro packages because online activation did not "
                "complete during installation; you can install them in About "
                "AnduinOS once activated"
            )

        target = _target(context)
        missing = tuple(
            pkg
            for pkg in self.packages
            if not _package_is_installed(target, pkg, self.runner)
        )
        if not missing:
            context.values["pro_packages_installed"] = True
            context.log("AnduinOS Pro packages are already installed")
            return

        _require_target_command(target, "usr/bin/apt-get")
        try:
            if not context.values.get("package_indexes_refreshed"):
                refresh_package_indexes(context, self.runner)
        except CommandError as error:
            raise StepWarning(
                "Could not refresh package indexes for AnduinOS Pro packages; "
                "you can install them later in About AnduinOS"
            ) from error

        result = install_target_packages(context, self.runner, missing)
        if result.returncode != 0:
            if not _package_state_is_consistent(target, self.runner):
                raise StepWarning(
                    "AnduinOS Pro package installation returned an error; "
                    "you can retry from About AnduinOS after reboot"
                )
            raise StepWarning(
                "Could not download or install AnduinOS Pro packages; "
                "you can install them later in About AnduinOS"
            )

        context.values["pro_packages_installed"] = True
        context.log(
            "Installed AnduinOS Pro packages: " + ", ".join(missing)
        )

    def verify(self, context: InstallContext) -> None:
        if context.values.get("pro_packages_installed") is not True:
            return
        target = _target(context)
        for pkg in self.packages:
            if not _package_is_installed(target, pkg, self.runner):
                raise RuntimeError(
                    f"AnduinOS Pro package {pkg} is not installed after verification"
                )

    def cleanup(self, context: InstallContext) -> None:
        return None


@dataclass
class InstallIntelMediaStep:
    """Add Intel video acceleration to the target when third-party drivers are selected."""

    runner: CommandRunner
    id: str = "install-intel-media"
    title: str = "Install Intel video acceleration"
    failure_policy: FailurePolicy = FailurePolicy.FATAL
    progress_weight: int = 3
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        self.runner.require_commands(("chroot",))

    def execute(self, context: InstallContext) -> None:
        target = _target(context)
        missing = tuple(
            package for package in INTEL_MEDIA_PACKAGES
            if not _package_is_installed(target, package, self.runner)
        )
        if not missing:
            return
        if context.values.get("network_online") is False:
            raise StepWarning("Skipped Intel video acceleration because the installer is offline")

        if not context.values.get("package_indexes_refreshed"):
            try:
                refresh_package_indexes(context, self.runner)
            except CommandError as error:
                raise StepWarning("Could not refresh package indexes for Intel video acceleration") from error

        skipped = []
        for package in missing:
            try:
                result = install_target_packages(context, self.runner, (package,), no_remove=True)
                if result.returncode:
                    raise CommandError(f"APT could not install {package}")
            except CommandError as error:
                if not _recover_package_state(target, self.runner):
                    raise CommandError("Intel video acceleration installation left an inconsistent package state") from error
                skipped.append(package)
        if skipped:
            raise StepWarning("Could not download or install Intel video acceleration: " + ", ".join(skipped))

    def verify(self, context: InstallContext) -> None:
        target = _target(context)
        if not all(_package_is_installed(target, package, self.runner) for package in INTEL_MEDIA_PACKAGES):
            if not _package_state_is_consistent(target, self.runner):
                raise CommandError("Intel video acceleration installation left an inconsistent package state")
            raise StepWarning("Intel video acceleration packages are missing after installation")

    def cleanup(self, context: InstallContext) -> None:
        return None


@dataclass
class InstallThirdPartyDriversStep:
    """Install hardware-recommended non-free drivers only when requested."""

    runner: CommandRunner
    id: str = "install-third-party-drivers"
    title: str = "Install third-party hardware drivers"
    failure_policy: FailurePolicy = FailurePolicy.FATAL
    progress_weight: int = 8
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        context.validate_plan()
        self.runner.require_commands(("chroot",))

    def execute(self, context: InstallContext) -> None:
        context.values["third_party_drivers_installed"] = False
        if not context.plan.software.install_third_party_drivers:
            return
        if context.values.get("network_online") is False:
            raise StepWarning(
                "Skipped third-party drivers because the installer is offline"
            )
        target = _target(context)
        _require_target_command(target, "usr/bin/ubuntu-drivers")
        # Platform metapackages can bring in a different kernel flavour during
        # the first transaction. Resolve once more against that installed state,
        # never against uname -r (which is the Live kernel inside a chroot).
        for attempt in range(2):
            kernels = _installed_kernel_versions(target)
            result = self.runner.run(
                (
                    "chroot",
                    str(target),
                    "ubuntu-drivers",
                    "install",
                    "--no-oem",
                    "--package-list",
                    "/run/anduinos-installer-drivers",
                ),
                check=False,
                timeout=7200,
            )
            # Some ubuntu-drivers versions discard apt-get's nonzero return
            # value. A successful outer command is not a package health check.
            _verify_driver_package_state(self.runner, target)
            if result.returncode != 0:
                if attempt or _installed_kernel_versions(target) != kernels:
                    raise CommandError(
                        "Could not complete driver installation for the changed target kernels"
                    )
                raise StepWarning(
                    "Could not download or install the selected third-party "
                    "drivers; the base system remains usable"
                )
            if _installed_kernel_versions(target) == kernels:
                break
            if attempt == 1:
                raise CommandError(
                    "Driver installation kept changing the target kernels; "
                    "could not verify a stable driver selection"
                )
            context.log("Target kernels changed; resolving hardware drivers again")
        context.values["third_party_drivers_installed"] = True

    def verify(self, context: InstallContext) -> None:
        if context.values.get("third_party_drivers_installed"):
            _verify_driver_package_state(self.runner, _target(context))

    def cleanup(self, context: InstallContext) -> None:
        return None


def _installed_kernel_versions(target: Path) -> frozenset[str]:
    return frozenset(
        path.name.removeprefix("vmlinuz-")
        for path in (target / "boot").glob("vmlinuz-*")
        if path.is_file()
    )


def _verify_driver_package_state(runner: CommandRunner, target: Path) -> None:
    audit = runner.run(
        ("chroot", str(target), "dpkg", "--audit"),
        check=False,
        timeout=300,
    )
    dependency_check = runner.run(
        ("chroot", str(target), "apt-get", "check"),
        check=False,
        timeout=600,
    )
    if (
        audit.returncode != 0
        or audit.stdout.strip()
        or dependency_check.returncode != 0
    ):
        raise CommandError(
            "Third-party driver installation left an inconsistent package state"
        )


def verify_driver_boot_payload(
    context: InstallContext, runner: CommandRunner, grub_config: str
) -> None:
    """Check the final boot target, after DKMS and bootloader generation."""
    if not context.values.get("third_party_drivers_installed"):
        return
    target = _target(context)
    _verify_driver_package_state(runner, target)
    _require_target_command(target, "usr/libexec/anduinos-dracut-verify")
    runner.run(
        ("chroot", str(target), "/usr/libexec/anduinos-dracut-verify", "--verify-default"),
        timeout=300,
    )
    packages = runner.run(
        (
            "chroot", str(target), "dpkg-query", "-W",
            "-f=${binary:Package}\t${db:Status-Abbrev}\n",
        ),
        timeout=60,
        log_output=False,
    )
    has_nvidia_driver = any(
        name.startswith("nvidia-driver-") and status == "ii "
        for line in packages.stdout.splitlines()
        for name, separator, status in (line.partition("\t"),)
        if separator
    )
    if not has_nvidia_driver:
        return
    # The generated first Linux entry is the installer's default. Use its ABI,
    # not the newest generic kernel or the kernel running the Live installer.
    match = re.search(
        r"^\s*linux(?:efi|16)?\s+\S*/vmlinuz-([A-Za-z0-9._+-]+)(?:\s|$)",
        grub_config,
        re.MULTILINE,
    )
    if not match or match[1] not in _installed_kernel_versions(target):
        raise CommandError("Could not identify the target kernel for NVIDIA verification")
    version = match[1]
    for module in ("nvidia", "nvidia_modeset", "nvidia_drm", "nvidia_uvm"):
        result = runner.run(
            (
                "chroot",
                str(target),
                "modinfo", "-k", version, "-F", "vermagic", module,
            ),
            check=False,
            timeout=60,
        )
        vermagic = result.stdout.split()
        if result.returncode != 0 or not vermagic or vermagic[0] != version:
            raise CommandError(
                f"NVIDIA module {module} is missing or incompatible with target kernel {version}"
            )
