"""Install and verify the unsigned GRUB foundation for Milestone 3C."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import tempfile
from uuid import UUID

from anduinos_secureboot.boot_chain import (
    UNLOCK_ENV_NAME,
    format_grubenv,
    graphical_grub_configuration,
    unlock_keyboards,
    verify_grub_configuration,
)
from anduinos_secureboot.defaults import atomic_write

from . import display_compatibility
from .boot_commands import build_boot_commands
from .command import CommandRunner
from .esp import (
    EspReuseInspection,
    detect_legacy_uefi_graphics,
    nvram_boot_order,
    stale_vendor_nvram_entries,
    verify_nvram_entry,
    verify_preserved_esp_tree,
)
from .execution_boundaries import emit_boundary
from .esp_replacement import replace_esp_vendor
from .model import Architecture, EncryptionMode, Filesystem, Firmware, InstallMode, InstallPlan
from .software import verify_driver_boot_payload
from .secure_boot import deploy_grub_companions, prepare_grub_signature
from .steps import FailurePolicy, InstallContext
from .storage_planning import (
    GuidedCoexistenceExecutionPlan,
    ManualStorageExecutionPlan,
)


GRUB_PLATFORM_MODULES = {
    "i386-pc": Path("usr/lib/grub/i386-pc/modinfo.sh"),
    "x86_64-efi": Path("usr/lib/grub/x86_64-efi/modinfo.sh"),
    "arm64-efi": Path("usr/lib/grub/arm64-efi/modinfo.sh"),
}


@dataclass
class PrepareDisplayCompatibilityStep:
    id: str = "prepare-display-compatibility"
    title: str = "Prepare display compatibility mode"
    failure_policy: FailurePolicy = FailurePolicy.FATAL
    progress_weight: int = 1
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        context.validate_plan()

    def execute(self, context: InstallContext) -> None:
        atomic_write(
            _target(context) / display_compatibility.GRUB_SCRIPT,
            Path(display_compatibility.__file__).read_bytes(),
            0o755,
        )

    def verify(self, context: InstallContext) -> None:
        if not os.access(_target(context) / display_compatibility.GRUB_SCRIPT, os.X_OK):
            raise RuntimeError("The display compatibility boot generator is missing or not executable")

    def cleanup(self, context: InstallContext) -> None:
        return None


@dataclass
class InstallBootloaderStep:
    runner: CommandRunner
    id: str = "install-bootloader"
    title: str = "Install kernel and bootloader"
    failure_policy: FailurePolicy = FailurePolicy.FATAL
    progress_weight: int = 8
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        # Target files do not exist yet: all preflight checks intentionally run
        # before partitioning. Validate only inputs available at that boundary.
        context.validate_plan()
        if context.plan.storage.encryption is EncryptionMode.LUKS2:
            # The Live payload is copied into the new system. Reject old media
            # before partitioning, rather than discovering an Ubuntu-only GRUB
            # after the encrypted root has already been created.
            suffix = "x64" if context.plan.platform.architecture is Architecture.AMD64 else "aa64"
            self.runner.run(("test", "-s", f"/usr/lib/anduinos-grub/grub{suffix}.efi"))
            self.runner.run(("grep", "-a", "-q", "function anduinos_unlock {",
                             f"/usr/lib/anduinos-grub/grub{suffix}.efi"))
            self.runner.run(("grep", "-q", "GRUB_ANDUINOS_CRYPT_HANDOFF", "/etc/grub.d/10_linux"))

    def execute(self, context: InstallContext) -> None:
        target = _target(context)
        required = (
            target / "usr/sbin/grub-install",
            target / "usr/sbin/update-grub",
            target / "usr/bin/dracut",
            target / "usr/bin/lsinitrd",
        )
        missing = [str(path) for path in required if not path.is_file()]
        if missing:
            raise RuntimeError(
                "Target bootloader tools are missing: " + ", ".join(missing)
            )
        if not (target / "boot/efi").is_dir():
            raise RuntimeError("EFI System Partition is not mounted")
        if not context.values.get("target_efi_mounted"):
            raise RuntimeError("EFI mount state is not active")
        guided = context.plan.storage.mode is InstallMode.GUIDED_COEXISTENCE
        manual = context.plan.storage.mode is InstallMode.MANUAL
        vendor_only = guided or manual
        if vendor_only:
            execution_key = (
                "guided_storage_execution_plan"
                if guided
                else "manual_storage_execution_plan"
            )
            storage_execution = context.values.get(execution_key)
            if not isinstance(
                storage_execution,
                (GuidedCoexistenceExecutionPlan, ManualStorageExecutionPlan),
            ):
                raise RuntimeError("Vendor-only boot command plan is missing")
            commands = storage_execution.boot_commands
            installs = (commands.install,)
        else:
            commands = build_boot_commands(context.plan, str(target))
            installs = commands.installs
        explicit_nvram = bool(commands.nvram_create)
        context.values["boot_command_plan"] = commands
        _verify_grub_platform_modules(target, installs)
        _verify_grub_install_options(self.runner, target, installs)
        devices = context.values.get("partition_devices", {})
        context.log(
            "Bootloader target disk: "
            f"{context.plan.storage.disk.path} (selected disk only)"
        )
        if not vendor_only and commands.bios_required:
            context.log(
                "Installing Legacy BIOS GRUB to "
                f"{context.plan.storage.disk.path}"
            )
        context.log(
            "Installing UEFI bootloader to "
            f"{devices.get('efi-system', 'the selected disk ESP')} "
            "mounted at /boot/efi"
        )
        if vendor_only and not context.plan.boot.install_fallback_path:
            context.log(
                "Only EFI/AnduinOS may change on the selected EFI System "
                "Partition"
            )
        if explicit_nvram:
            context.log(
                "Creating and placing an AnduinOS UEFI Boot#### entry first"
            )
        else:
            context.log("UEFI Boot#### entries will not be modified")
        if not vendor_only:
            context.log(
                "Other disks and Windows EFI boot files will not be modified"
            )
        _check_encrypted_boot_inputs(context, self.runner, target)
        # Identity preparation runs before optional package upgrades. Refresh
        # its derived GRUB image now so grub-install cannot deploy an older
        # package's signature cache. The toolkit reuses an unchanged image;
        # it neither replaces the identity nor requires enrollment on this boot.
        prepare_grub_signature(self.runner, target, context.plan)
        self.runner.run(commands.initrd, timeout=1200)
        prefix = "guided" if guided else "manual"
        for command in installs:
            if vendor_only:
                emit_boundary(context, f"{prefix}-boot-files", "before")
                replace_esp_vendor(context, target, self.runner)
            self.runner.run(command, timeout=300)
            if any(arg.startswith("--target=") and arg.endswith("-efi") for arg in command):
                deploy_grub_companions(self.runner, target, context.plan)
            if vendor_only:
                emit_boundary(context, f"{prefix}-boot-files", "after")
        if context.plan.storage.encryption is EncryptionMode.LUKS2:
            _configure_graphical_unlock(context, target, runner=self.runner)
        self.runner.run(commands.configure, timeout=300)
        if explicit_nvram:
            if vendor_only:
                emit_boundary(context, f"{prefix}-nvram", "before")
            _prune_stale_vendor_nvram(self.runner, context, commands)
            self.runner.run(commands.nvram_create, timeout=30)
            _ensure_vendor_nvram_first(self.runner, context, commands)
            if vendor_only:
                emit_boundary(context, f"{prefix}-nvram", "after")

    def verify(self, context: InstallContext) -> None:
        target = _target(context)
        commands = context.values.get("boot_command_plan")
        if commands is None:
            raise RuntimeError("Boot command plan is missing")

        kernels = {
            path.name.removeprefix("vmlinuz-")
            for path in (target / "boot").glob("vmlinuz-*")
            if path.is_file()
        }
        initrds = {
            path.name.removeprefix("initrd.img-")
            for path in (target / "boot").glob("initrd.img-*")
            if path.is_file()
        }
        matching_versions = kernels.intersection(initrds)
        if not kernels or not matching_versions:
            raise RuntimeError("No kernel has a matching Dracut initrd")

        forbidden_live_modules = {
            "dmsquash-live",
            "dmsquash-live-autooverlay",
            "livenet",
            "anduinos-live-layers",
        }
        for version in sorted(matching_versions):
            modules = set(
                self.runner.run(
                    (
                        "chroot",
                        str(target),
                        "lsinitrd",
                        "-m",
                        f"/boot/initrd.img-{version}",
                    ),
                    timeout=60,
                ).stdout.splitlines()
            )
            unexpected = sorted(forbidden_live_modules.intersection(modules))
            if unexpected:
                raise RuntimeError(
                    "Installed-system initrd contains Live modules: "
                    + ", ".join(unexpected)
                )
            if context.plan.storage.encryption is EncryptionMode.LUKS2:
                required = {"anduinos-crypt", "crypt", "systemd-cryptsetup"}
                if not required.issubset(modules):
                    raise RuntimeError("Encrypted initrd is missing the standard root handoff")
                inventory = self.runner.run(
                    ("chroot", str(target), "lsinitrd", f"/boot/initrd.img-{version}"),
                    timeout=60,
                ).stdout
                if any(name in inventory for name in (
                    "etc/anduinos-luks/machine.key", "anduinos-unlock.key",
                    "cryptsetup-keys.d/anduinos-root.key",
                )):
                    raise RuntimeError("The generated initrd contains a persistent disk credential")
            if (
                context.plan.storage.filesystem is Filesystem.BTRFS
                and "anduinos-btrfs-snapshots-manager" not in modules
            ):
                raise RuntimeError(
                    "Btrfs target initrd is missing Disk Snapshots Manager recovery"
                )

        grub_cfg = target / "boot/grub/grub.cfg"
        if not grub_cfg.is_file():
            raise RuntimeError("GRUB configuration was not generated")
        config = grub_cfg.read_text(encoding="utf-8", errors="replace")
        if "menuentry " not in config or "vmlinuz-" not in config:
            raise RuntimeError("GRUB configuration has no Linux boot entry")
        verify_driver_boot_payload(context, self.runner, config)
        _verify_encrypted_boot_output(context, target, config)

        guided = context.plan.storage.mode is InstallMode.GUIDED_COEXISTENCE
        manual = context.plan.storage.mode is InstallMode.MANUAL
        vendor_only = guided or manual
        explicit_nvram = bool(commands.nvram_create)
        if explicit_nvram:
            loader = (
                target
                / "boot/efi"
                / commands.loader_path.replace("\\", "/").lstrip("/")
            )
            if not loader.is_file():
                raise RuntimeError(
                    f"AnduinOS vendor UEFI loader is missing: {loader}"
                )
            efi_loader = loader
            _verify_vendor_nvram(
                self.runner,
                context,
                commands,
                require_first=True,
            )
        else:
            fallback = target / "boot/efi" / commands.efi_fallback
            if not fallback.is_file():
                raise RuntimeError(
                    f"UEFI fallback loader is missing: {fallback}"
                )
            efi_loader = fallback
        if vendor_only:
            inspection_key = (
                "guided_esp_inspection" if guided else "manual_esp_inspection"
            )
            inspection = context.values.get(inspection_key)
            if isinstance(inspection, EspReuseInspection):
                verify_preserved_esp_tree(
                    inspection.preserved_entries,
                    target / "boot/efi",
                )
        expected_machine = (
            0x8664
            if context.plan.platform.architecture is Architecture.AMD64
            else 0xAA64
        )
        actual_machine = read_pe_machine(efi_loader)
        if actual_machine != expected_machine:
            raise RuntimeError(
                f"UEFI loader machine 0x{actual_machine:04x} does not match "
                f"expected 0x{expected_machine:04x}"
            )

        target_architecture = self.runner.run(
            ("chroot", str(target), "dpkg", "--print-architecture"),
            timeout=10,
        ).stdout.strip()
        if target_architecture != context.plan.platform.architecture.value:
            raise RuntimeError(
                f"Target userspace architecture is {target_architecture!r}"
            )

        if not vendor_only and commands.bios_required:
            bios_modules = target / "boot/grub/i386-pc"
            if not bios_modules.is_dir() or not (
                bios_modules / "normal.mod"
            ).is_file():
                raise RuntimeError("Legacy BIOS GRUB modules are missing")

    def cleanup(self, context: InstallContext) -> None:
        return None


def _check_encrypted_boot_inputs(
    context: InstallContext, runner: CommandRunner, target: Path,
) -> None:
    if context.plan.storage.encryption is not EncryptionMode.LUKS2:
        return
    suffix = "x64" if context.plan.platform.architecture is Architecture.AMD64 else "aa64"
    if not (target / f"usr/lib/anduinos-grub/grub{suffix}.efi").is_file():
        raise RuntimeError("Encrypted installation requires the native AnduinOS GRUB package")
    image = target / f"usr/lib/anduinos-grub/grub{suffix}.efi"
    if b"function anduinos_unlock {" not in image.read_bytes():
        raise RuntimeError("Update AnduinOS GRUB to support the graphical disk unlock page")
    if (context.values.get("recovery_volume_uuid")
            and b"set anduinos_unlock_recovery=$4" not in image.read_bytes()):
        raise RuntimeError("Update AnduinOS GRUB to support the independent recovery entry")
    generator = target / "etc/grub.d/10_linux"
    if not generator.is_file() or "GRUB_ANDUINOS_CRYPT_HANDOFF" not in generator.read_text():
        raise RuntimeError("Update AnduinOS GRUB to support encrypted-root menu generation")
    (target / "boot/grub").mkdir(parents=True, exist_ok=True)
    for probe_target, expected in (
        ("cryptodisk_uuid", context.values["root_luks_uuid"]),
        ("fs_uuid", context.values["root_filesystem_uuid"]),
    ):
        actual = runner.run(
            ("chroot", str(target), "grub-probe", f"--target={probe_target}", "/boot/grub"),
            timeout=30,
        ).stdout.strip()
        if UUID(actual) != UUID(expected):
            raise RuntimeError("Encrypted boot files do not belong to the installation root")
    prefix = runner.run(
        ("chroot", str(target), "grub-mkrelpath", "/boot/grub"), timeout=30,
    ).stdout.strip()
    if prefix != _encrypted_root_prefix(context) + "/boot/grub":
        raise RuntimeError("Encrypted boot files have an unsupported filesystem location")


def _encrypted_root_prefix(context: InstallContext) -> str:
    return "/@root" if context.plan.storage.filesystem is Filesystem.BTRFS else ""


def _configure_graphical_unlock(
    context: InstallContext,
    target: Path,
    *,
    runner: CommandRunner | None = None,
    legacy_text_mode: bool | None = None,
) -> None:
    # grub-install has just created this installation's vendor stub. Verify
    # both volume identities before replacing its direct cryptomount command;
    # the existing later fallback step copies the exact configured chain.
    stub = target / "boot/efi/EFI/AnduinOS/grub.cfg"
    if stub.is_symlink() or not stub.is_file():
        raise RuntimeError("Encrypted EFI configuration is missing or redirected")
    keyboard = context.plan.regional.keyboard
    layouts = unlock_keyboards(target / "usr/share/anduinos-grub/unlock-keyboards.tsv")
    layout = keyboard.layout if not keyboard.variant and keyboard.layout in layouts else ""
    configured = graphical_grub_configuration(
        stub.read_text(), context.values["root_filesystem_uuid"],
        _encrypted_root_prefix(context) + "/boot/grub", context.values["root_luks_uuid"],
        context.values.get("recovery_volume_uuid", ""),
        keyboard=layout,
    )
    atomic_write(stub, configured.encode(), 0o644)

    use_text_mode = False
    reason = ""
    if legacy_text_mode is not None:
        use_text_mode = bool(legacy_text_mode)
        reason = "override"
    elif context.plan.platform.firmware is Firmware.UEFI:
        use_text_mode, reason = detect_legacy_uefi_graphics(runner)

    unlock_env = stub.parent / UNLOCK_ENV_NAME
    if unlock_env.is_symlink():
        raise RuntimeError("Encrypted EFI unlock environment is redirected")
    env_payload = (
        format_grubenv({"anduinos_unlock_mode": "text", "anduinos_unlock_gfx_pending": "0"})
        if use_text_mode
        else format_grubenv({})
    )
    atomic_write(unlock_env, env_payload, 0o644)

    if use_text_mode:
        context.log(
            f"Legacy UEFI firmware detected ({reason}); defaulting boot unlock and GRUB menu to text mode"
        )
        control_panel_cfg = target / "etc/default/grub.d/99-anduinos-control-panel.cfg"
        if not control_panel_cfg.exists() and not control_panel_cfg.is_symlink():
            control_panel_cfg.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(
                control_panel_cfg,
                b'# Managed by AnduinOS Control Panel.\nGRUB_TERMINAL_OUTPUT="console"\n',
                0o644,
            )


def _verify_encrypted_boot_output(
    context: InstallContext, target: Path, config: str,
) -> None:
    if context.plan.storage.encryption is not EncryptionMode.LUKS2:
        return
    verify_grub_configuration(
        (target / "boot/efi/EFI/AnduinOS/grub.cfg").read_text(),
        context.values["root_filesystem_uuid"],
        _encrypted_root_prefix(context) + "/boot/grub",
        context.values["root_luks_uuid"],
        context.values.get("recovery_volume_uuid", ""),
    )
    # Inspect only upstream Linux entries. RE and foreign-system entries have
    # their own lifecycle and must not accidentally receive this root's key.
    start = "### BEGIN /etc/grub.d/10_linux ###"
    end = "### END /etc/grub.d/10_linux ###"
    if config.count(start) != 1 or config.count(end) != 1:
        raise RuntimeError("Encrypted Linux menu generation could not be identified")
    linux = config.split(start, 1)[1].split(end, 1)[0]
    initrds = [line.split() for line in linux.splitlines() if line.strip().startswith("initrd\t")]
    handoff = f"newc:/anduinos-unlock.key:{_encrypted_root_prefix(context)}/etc/anduinos-luks/machine.key"
    if not initrds or any(arguments.count(handoff) != 1 for arguments in initrds):
        raise RuntimeError("An encrypted Linux entry is missing its RAM credential handoff")
    kernels = [line.split() for line in linux.splitlines() if line.strip().startswith("linux\t")]
    required = {
        "root=UUID=" + context.values["root_filesystem_uuid"],
        "rd.luks.uuid=luks-" + context.values["root_luks_uuid"],
    }
    if not kernels or any(not required.issubset(arguments) for arguments in kernels):
        raise RuntimeError("An encrypted Linux entry identifies the wrong root volume")


def _prune_stale_vendor_nvram(
    runner: CommandRunner,
    context: InstallContext,
    commands,
) -> None:
    """Remove stale AnduinOS Boot#### entries whose GPT PARTUUID no longer exists."""
    try:
        listing = runner.run(commands.nvram_verify, check=False, timeout=30, log_output=False)
    except (OSError, RuntimeError):
        return
    if listing.returncode != 0 or not listing.stdout:
        return
    # Avoid invoking lsblk if there are no existing AnduinOS entries to inspect.
    if "AnduinOS" not in listing.stdout:
        return
    try:
        partuuids_result = runner.run(
            ("lsblk", "-n", "-o", "PARTUUID"),
            check=False,
            timeout=15,
            log_output=False,
        )
    except (OSError, RuntimeError):
        return
    if partuuids_result.returncode != 0:
        return
    existing_partuuids = {
        line.strip() for line in partuuids_result.stdout.splitlines() if line.strip()
    }
    stale = stale_vendor_nvram_entries(listing.stdout, existing_partuuids, label="AnduinOS")
    for number in stale:
        context.log(f"Removing stale AnduinOS UEFI boot entry Boot{number}")
        try:
            runner.run(
                ("efibootmgr", "--bootnum", number, "--delete-bootnum"),
                check=False,
                timeout=30,
            )
        except (OSError, RuntimeError):
            continue


def _verify_vendor_nvram(
    runner: CommandRunner,
    context: InstallContext,
    commands,
    *,
    require_first: bool = False,
) -> tuple[str, str]:
    devices = context.values.get("partition_devices", {})
    esp = str(devices.get("efi-system") or "")
    if not esp:
        raise RuntimeError("EFI System Partition is unresolved")
    partuuid = runner.run(
        ("blkid", "-s", "PARTUUID", "-o", "value", esp),
        timeout=10,
    ).stdout.strip()
    if not partuuid:
        raise RuntimeError("EFI System Partition has no PARTUUID")
    output = runner.run(commands.nvram_verify, timeout=30).stdout
    number = verify_nvram_entry(
        output,
        label="AnduinOS",
        partuuid=partuuid,
        loader=commands.loader_path,
        require_first=require_first,
    )
    return number, output


def _ensure_vendor_nvram_first(
    runner: CommandRunner,
    context: InstallContext,
    commands,
) -> None:
    number, output = _verify_vendor_nvram(runner, context, commands)
    current_order = nvram_boot_order(output)
    desired_order = (number,) + tuple(
        item for item in current_order if item != number
    )
    if current_order != desired_order:
        runner.run(
            ("efibootmgr", "--bootorder", ",".join(desired_order)),
            timeout=30,
        )
    _verify_vendor_nvram(
        runner,
        context,
        commands,
        require_first=True,
    )


def _target(context: InstallContext) -> Path:
    target = context.values.get("target")
    if not isinstance(target, Path):
        raise RuntimeError("Target filesystem is not mounted")
    return target


@dataclass
class CreateFallbackBootChainStep:
    runner: CommandRunner
    id: str = "create-fallback-boot-chain"
    title: str = "Create fallback boot chain"
    failure_policy: FailurePolicy = FailurePolicy.FATAL
    progress_weight: int = 1
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        context.validate_plan()
        self.runner.require_commands(("openssl", "sbattach", "sbverify"))

    def execute(self, context: InstallContext) -> None:
        context.validate_plan()
        if not context.values.get("target_efi_mounted"):
            raise RuntimeError("EFI mount state is not active")
        _deploy_portable_fallback(self.runner, _target(context), context.plan)

    def verify(self, context: InstallContext) -> None:
        _verify_portable_fallback(self.runner, _target(context), context.plan)

    def cleanup(self, context: InstallContext) -> None:
        return None


def _portable_fallback_paths(
    target: Path,
    plan: InstallPlan,
) -> tuple[tuple[Path, Path], ...]:
    suffix = (
        "x64" if plan.platform.architecture is Architecture.AMD64 else "aa64"
    )
    boot_name = "BOOTX64.EFI" if suffix == "x64" else "BOOTAA64.EFI"
    vendor = target / "boot/efi/EFI/AnduinOS"
    fallback = target / "boot/efi/EFI/BOOT"
    pairs = [
        (vendor / f"grub{suffix}.efi", fallback / f"grub{suffix}.efi"),
        (vendor / f"mm{suffix}.efi", fallback / f"mm{suffix}.efi"),
        (vendor / "grub.cfg", fallback / "grub.cfg"),
    ]
    bootnext = vendor / f"bootnext{suffix}.efi"
    if bootnext.is_file() and not bootnext.is_symlink():
        pairs.append((bootnext, fallback / f"bootnext{suffix}.efi"))
    unlock_env = vendor / UNLOCK_ENV_NAME
    if unlock_env.is_file() and not unlock_env.is_symlink():
        pairs.append((unlock_env, fallback / UNLOCK_ENV_NAME))
    pairs.append((vendor / f"shim{suffix}.efi", fallback / boot_name))
    return tuple(pairs)


def _verify_signed_image(
    runner: CommandRunner,
    path: Path,
    expected_machine: int,
) -> None:
    if read_pe_machine(path) != expected_machine:
        raise RuntimeError(
            f"Portable EFI loader has the wrong architecture: {path}"
        )
    # Listing an Authenticode record is not signature verification. Extract
    # the embedded PKCS#7 certificates and require one of them to validate the
    # PE digest, while firmware testing separately proves db/dbx acceptance.
    with tempfile.TemporaryDirectory(
        prefix="anduinos-portable-efi-"
    ) as directory:
        signature = Path(directory) / "signature.der"
        runner.run(
            ("sbattach", "--detach", str(signature), str(path)),
            timeout=30,
        )
        certificates = runner.run(
            (
                "openssl", "pkcs7", "-inform", "DER", "-in",
                str(signature), "-print_certs",
            ),
            timeout=30,
        ).stdout
        for index, pem in enumerate(re.findall(
            r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
            certificates,
            re.DOTALL,
        )):
            certificate = Path(directory) / f"certificate-{index}.pem"
            certificate.write_text(pem + "\n", encoding="ascii")
            result = runner.run(
                ("sbverify", "--cert", str(certificate), str(path)),
                check=False,
                timeout=30,
            )
            if result.returncode == 0:
                return
    raise RuntimeError(f"Portable EFI loader signature is invalid: {path}")


def _deploy_portable_fallback(
    runner: CommandRunner,
    target: Path,
    plan: InstallPlan,
) -> None:
    """Deploy the installer-owned portable chain, never GRUB's fallback set.

    All UEFI ``grub-install`` calls intentionally use
    ``--no-extra-removable``, even for an erase-disk plan.  Allowing
    grub-install to manage EFI/BOOT can install shim's ``fb*.efi`` NVRAM
    registrar and reproduce the ResetSystem loop tracked by issue #422.
    Only an ESP created by this installation may receive this chain.
    Reused ESPs must remain untouched, even if their fallback path is empty.
    This intent is expressed by ``install_fallback_path`` and lands
    here after the vendor chain exists.  The copied chain boots shim directly,
    retains MokManager, excludes the registrar, and is verified below.

    Keep this separation explicit: changing the grub-install flag is not an
    equivalent implementation of portable mode.
    """

    if (
        not plan.storage.graph
        or not plan.storage.graph.creates_esp
        or not plan.boot.install_fallback_path
    ):
        raise RuntimeError("Portable fallback is not authorized for this plan")
    fallback = target / "boot/efi/EFI/BOOT"
    if fallback.is_symlink():
        raise RuntimeError("Portable EFI fallback directory is redirected")
    fallback.mkdir(parents=True, exist_ok=True)
    if fallback.resolve() != fallback:
        raise RuntimeError("Portable EFI fallback directory is redirected")
    expected_machine = (
        0x8664
        if plan.platform.architecture is Architecture.AMD64
        else 0xAA64
    )
    pairs = _portable_fallback_paths(target, plan)
    for source, destination in pairs:
        if source.is_symlink() or not source.is_file():
            raise RuntimeError(
                f"Portable EFI source is missing or redirected: {source}"
            )
        temporary = destination.with_name(f".{destination.name}.anduinos-new")
        if temporary.exists() or temporary.is_symlink():
            raise RuntimeError(
                f"Portable EFI staging path already exists: {temporary}"
            )
        try:
            shutil.copyfile(source, temporary)
            with temporary.open("rb") as stream:
                os.fsync(stream.fileno())
            if destination.suffix.lower() == ".efi":
                _verify_signed_image(runner, temporary, expected_machine)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    directory = os.open(fallback, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    _verify_portable_fallback(runner, target, plan)


def _verify_portable_fallback(
    runner: CommandRunner,
    target: Path,
    plan: InstallPlan,
) -> None:
    expected_machine = (
        0x8664
        if plan.platform.architecture is Architecture.AMD64
        else 0xAA64
    )
    for source, destination in _portable_fallback_paths(target, plan):
        if destination.is_symlink() or not destination.is_file():
            raise RuntimeError(
                f"Portable EFI fallback is missing or redirected: {destination}"
            )
        if source.read_bytes() != destination.read_bytes():
            raise RuntimeError(
                f"Portable EFI fallback does not match vendor payload: {destination}"
            )
        if destination.suffix.lower() == ".efi":
            _verify_signed_image(runner, destination, expected_machine)
    suffix = "x64" if plan.platform.architecture is Architecture.AMD64 else "aa64"
    registrar = target / "boot/efi/EFI/BOOT" / f"fb{suffix}.efi"
    if registrar.exists() or registrar.is_symlink():
        raise RuntimeError(
            "Portable EFI fallback must not contain the NVRAM registration loader"
        )


def _verify_grub_install_options(
    runner: CommandRunner,
    target: Path,
    installs: tuple[tuple[str, ...], ...],
) -> None:
    result = runner.run(
        ("chroot", str(target), "grub-install", "--help"),
        timeout=30,
        log_output=False,
    )
    help_text = f"{result.stdout}\n{result.stderr}"
    planned_options = {
        argument.split("=", 1)[0]
        for command in installs
        for argument in command
        if argument.startswith("--")
    }
    unsupported = sorted(
        option for option in planned_options if option not in help_text
    )
    if unsupported:
        raise RuntimeError(
            "Target grub-install does not support planned option(s): "
            + ", ".join(unsupported)
        )


def _verify_grub_platform_modules(
    target: Path,
    installs: tuple[tuple[str, ...], ...],
) -> None:
    planned_targets = {
        argument.split("=", 1)[1]
        for command in installs
        for argument in command
        if argument.startswith("--target=")
    }
    unknown = sorted(planned_targets - GRUB_PLATFORM_MODULES.keys())
    if unknown:
        raise RuntimeError(
            "Unsupported GRUB platform target(s): " + ", ".join(unknown)
        )
    missing = tuple(
        target / GRUB_PLATFORM_MODULES[platform]
        for platform in sorted(planned_targets)
        if not (target / GRUB_PLATFORM_MODULES[platform]).is_file()
    )
    if missing:
        raise RuntimeError(
            "Target GRUB platform modules are missing: "
            + ", ".join(str(path) for path in missing)
        )


def read_pe_machine(path: Path) -> int:
    """Return the PE machine type of an EFI executable."""

    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) < 64 or header[:2] != b"MZ":
            raise RuntimeError(f"UEFI loader is not a PE executable: {path}")
        pe_offset = int.from_bytes(header[0x3C:0x40], "little")
        stream.seek(pe_offset)
        pe_header = stream.read(6)
    if len(pe_header) != 6 or pe_header[:4] != b"PE\0\0":
        raise RuntimeError(f"UEFI loader has an invalid PE header: {path}")
    return int.from_bytes(pe_header[4:6], "little")
