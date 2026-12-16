"""Convert unprivileged wizard choices into a validated installation plan."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from languages import DEFAULT_LOCALE, Language, language_for_locale

from .btrfs import BtrfsCompression
from .model import (
    AccessSpec,
    EncryptionMode,
    SwapSpec,
    SwapEncryption,
    BootSpec,
    AuthenticationMode,
    Firmware,
    Filesystem,
    IdentitySpec,
    InstallMode,
    InstallPlan,
    KeyboardSpec,
    MokPasswordPolicy,
    PlatformSpec,
    RegionalSpec,
    SCHEMA_VERSION,
    SoftwareSpec,
    SourceSpec,
    StorageSpec,
)
from .hostnames import normalize_hostname
from .layout import erase_disk_overhead_mib
from .probe import PlatformProbe
from .storage_graph_planning import build_erase_disk_storage_graph
from .storage_inventory import DiskTopologyBinding
from .swap_policy import (
    calculate_swap_sizing,
    probe_physical_memory_bytes,
    validate_disk_swap_selection,
)
from .validation import validate_plan
from .model import DiskIdentity, SecureBoot


def build_plan(
    choices: Mapping[str, object],
    disk: DiskIdentity,
    platform: PlatformProbe,
    password_hash: str,
    *,
    disk_binding: DiskTopologyBinding,
    inventory_digest: str,
    storage_override: StorageSpec | None = None,
    physical_memory_probe=probe_physical_memory_bytes,
) -> InstallPlan:
    locale = str(choices.get("locale") or DEFAULT_LOCALE)
    language = language_for_locale(locale)
    if language is None:
        raise ValueError(f"Unsupported installer locale: {locale}")
    if storage_override is None:
        include_recovery = (
            bool(choices.get("has_pro_entitlement"))
            and bool(choices.get("include_recovery", True))
        )
        swap_sizing = calculate_swap_sizing(
            physical_memory_probe(),
            disk.expected_size_bytes,
            layout_overhead_mib=erase_disk_overhead_mib(
                Filesystem(str(choices.get("filesystem") or "btrfs")),
                encrypted=choices.get("encryption", "none") == "luks2",
                include_recovery=include_recovery,
            ),
        )
        requested_swap = choices.get("swap_size_mib")
        swap_size_mib = (
            swap_sizing.swap_size_mib
            if requested_swap is None
            else requested_swap
        )
        validate_disk_swap_selection(swap_size_mib, swap_sizing)
        storage = StorageSpec(
            mode=InstallMode.ERASE_DISK,
            disk=disk,
            filesystem=Filesystem(str(choices.get("filesystem") or "btrfs")),
            swap_size_mib=swap_size_mib,
            encryption=EncryptionMode(str(choices.get("encryption", "none"))),
            include_recovery=include_recovery,
            btrfs_compression=BtrfsCompression(
                choices.get("btrfs_compression", "balanced")
            ),
        )
    else:
        if storage_override.disk != disk:
            raise ValueError("Storage override does not match the selected disk")
        storage = storage_override
    plan = InstallPlan(
        schema_version=SCHEMA_VERSION,
        source=SourceSpec(),
        storage=storage,
        platform=PlatformSpec(
            architecture=platform.architecture,
            firmware=platform.firmware,
            secure_boot=platform.secure_boot,
        ),
        identity=IdentitySpec(
            hostname=normalize_hostname(str(choices.get("hostname") or "")),
            username=str(choices.get("username") or ""),
            full_name=str(choices.get("full_name") or ""),
            authentication=AuthenticationMode.PASSWORD,
            password_hash=password_hash,
        ),
        swap=SwapSpec(encryption=SwapEncryption(str(choices.get("swap_encryption", "auto")))),
        access=AccessSpec(
            sudo_without_password=bool(
                choices.get("sudo_without_password", False)
            ),
            automatic_login=bool(
                choices.get("automatic_login", False)
            ),
            ssh_password_login=bool(
                choices.get("ssh_password_login", False)
            ),
        ),
        regional=RegionalSpec(
            locale=locale,
            timezone=str(choices.get("timezone") or ""),
            keyboard=KeyboardSpec(
                str(choices.get("keyboard") or ""),
                str(choices.get("keyboard_variant") or ""),
            ),
            input_methods=_input_method_choices(choices, language),
        ),
        software=SoftwareSpec(
            download_from_china=(
                language.code == "zh_CN"
                and bool(choices.get("download_from_china", False))
            ),
            install_updates=bool(choices.get("install_updates", True)),
            install_third_party_drivers=bool(
                choices.get("install_third_party_drivers", False)
            ),
            install_multimedia_codecs=bool(
                choices.get("install_multimedia_codecs", False)
            ),
        ),
        boot=BootSpec(
            # This flag authorizes our verified, direct shim -> GRUB portable
            # chain.  It never authorizes grub-install's removable-media
            # deployment: every UEFI grub-install still receives
            # --no-extra-removable to exclude fb*.efi (issue #422).
            install_fallback_path=(
                storage.graph.creates_esp if storage.graph is not None else True
            ),
            external_target=disk_binding.external,
            mok_password_policy=(
                MokPasswordPolicy.ANDUINOS_DEFAULT
                if platform.secure_boot is SecureBoot.ENABLED
                else MokPasswordPolicy.NOT_APPLICABLE
            )
        ),
    )
    if storage_override is None:
        graph = build_erase_disk_storage_graph(
            plan,
            disk_binding,
            inventory_digest,
        )
        plan = replace(plan, storage=replace(plan.storage, graph=graph))
    validate_plan(plan)
    return plan


def _input_method_choices(
    choices: Mapping[str, object], language: Language
) -> tuple[str, ...]:
    selected = choices.get("input_methods", language.default_input_methods)
    if not isinstance(selected, (tuple, list)):
        raise ValueError("Input methods must be a list or tuple")
    if not all(isinstance(method_id, str) for method_id in selected):
        raise ValueError("Input method identifiers must be strings")
    return tuple(selected)
