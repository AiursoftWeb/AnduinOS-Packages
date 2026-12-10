"""Translate a validated layout into explicit storage commands.

This module is intentionally pure: command generation is unit-testable and
does not itself execute anything against a disk.
"""

from __future__ import annotations

from dataclasses import dataclass

from .layout import PartitionLayout, PartitionSpec, RECOVERY_LABEL
from .model import EncryptionMode, Filesystem, InstallMode, InstallPlan
from .storage_graph import EncryptedVolumeType, GraphFilesystem, StorageGraphAction
from .storage_inventory import StorageInventory
from .validation import validate_plan


@dataclass(frozen=True)
class PartitionResizeCommandPlan:
    target_reference_id: str
    disk: str
    device: str
    partition_number: int
    original_size_bytes: int
    target_size_bytes: int
    target_end_bytes: int
    filesystem: GraphFilesystem = GraphFilesystem.NTFS


@dataclass(frozen=True)
class EncryptedVolumeCommandPlan:
    name: str
    source: str
    mapper_name: str
    volume_type: EncryptedVolumeType

    @property
    def device(self) -> str:
        return "/dev/mapper/" + self.mapper_name


def installation_mapper_name(name: str) -> str:
    # Separate from the installed system's anduinos-root/anduinos-swap names.
    # A Live session may already have another installed root unlocked.
    return {"root": "anduinos-install-root", "swap": "anduinos-install-swap"}[name]


@dataclass(frozen=True)
class StorageCommandPlan:
    partition: tuple[tuple[str, ...], ...]
    format: tuple[tuple[str, ...], ...]
    devices: dict[str, str]
    deactivate_swap_devices: tuple[str, ...] = ()
    partition_resizes: tuple[PartitionResizeCommandPlan, ...] = ()
    encrypted_volumes: tuple[EncryptedVolumeCommandPlan, ...] = ()

    @property
    def filesystem_devices(self) -> dict[str, str]:
        devices = dict(self.devices)
        devices.update((item.name, item.device) for item in self.encrypted_volumes)
        return devices


def partition_path(disk: str, number: int) -> str:
    separator = "p" if disk.startswith(("/dev/nvme", "/dev/mmcblk")) else ""
    return f"{disk}{separator}{number}"


def build_storage_commands(
    plan: InstallPlan, layout: PartitionLayout
) -> StorageCommandPlan:
    validate_plan(plan)
    disk = plan.storage.disk.path
    partition_commands: list[tuple[str, ...]] = [
        ("parted", "--script", disk, "mklabel", layout.table)
    ]
    devices: dict[str, str] = {}

    for part in layout.partitions:
        end = f"{part.end_mib}MiB" if part.end_mib is not None else "100%"
        filesystem_hint = _parted_filesystem_hint(part)
        command = [
            "parted",
            "--script",
            disk,
            "unit",
            "MiB",
            "mkpart",
            part.name,
        ]
        if filesystem_hint:
            command.append(filesystem_hint)
        command.extend((f"{part.start_mib}MiB", end))
        partition_commands.append(tuple(command))
        for flag in part.flags:
            if flag == "swap":
                continue
            partition_commands.append(
                (
                    "parted",
                    "--script",
                    disk,
                    "set",
                    str(part.number),
                    flag,
                    "on",
                )
            )
        devices[part.name] = partition_path(disk, part.number)

    encrypted_volumes = []
    if plan.storage.encryption is EncryptionMode.LUKS2:
        encrypted_volumes.append(EncryptedVolumeCommandPlan(
            "root", devices["root"], installation_mapper_name("root"),
            EncryptedVolumeType.LUKS2,
        ))
        if plan.encrypted_swap:
            encrypted_volumes.append(EncryptedVolumeCommandPlan(
                "swap", devices["swap"], installation_mapper_name("swap"),
                EncryptedVolumeType.RANDOM_SWAP,
            ))
    filesystem_devices = dict(devices)
    filesystem_devices.update((item.name, item.device) for item in encrypted_volumes)

    format_commands: list[tuple[str, ...]] = [
        ("mkfs.vfat", "-F", "32", "-n", "ANDUIN_EFI", devices["efi-system"]),
    ]
    if "swap" in devices:
        format_commands.append(
            ("mkswap", "-L", "AnduinOS-swap", filesystem_devices["swap"])
        )
    root = filesystem_devices["root"]
    if "recovery" in devices:
        format_commands.append(("mkfs.ext4", "-F", "-L", RECOVERY_LABEL, devices["recovery"]))
    format_commands.append(
        _format_command(
            GraphFilesystem(plan.storage.filesystem.value),
            root,
        )
    )

    return StorageCommandPlan(
        partition=tuple(partition_commands),
        format=tuple(format_commands),
        devices=devices,
        encrypted_volumes=tuple(encrypted_volumes),
    )


def build_guided_coexistence_storage_commands(
    plan: InstallPlan,
    inventory: StorageInventory,
) -> StorageCommandPlan:
    """Compile a freshly validated coexistence graph into fixed commands."""

    if plan.storage.mode is not InstallMode.GUIDED_COEXISTENCE:
        raise ValueError("Plan is not guided coexistence")
    # Keep the import local: ordinary erase-disk validation imports this
    # module through storage planning.
    from .storage_graph_planning import validate_guided_coexistence_graph

    disk = validate_guided_coexistence_graph(plan, inventory)
    graph = plan.storage.graph
    assert graph is not None
    disk_path = disk.identity.path
    partition_commands: list[tuple[str, ...]] = []
    devices = {
        item.name: partition_path(disk_path, item.number)
        for item in graph.partitions
    }

    for part in graph.partitions:
        filesystem = next(
            item.filesystem
            for item in graph.filesystems
            if item.block_id == part.partition_id
        )
        filesystem_hint = _graph_parted_filesystem_hint(filesystem)
        command = [
            "parted",
            "--script",
            disk_path,
            "unit",
            "MiB",
            "mkpart",
            part.name,
        ]
        if filesystem_hint:
            command.append(filesystem_hint)
        if part.end_mib is None:
            raise RuntimeError("Coexistence partition has no bounded end")
        command.extend((f"{part.start_mib}MiB", f"{part.end_mib}MiB"))
        partition_commands.append(tuple(command))
        for flag in part.flags:
            if flag == "swap":
                continue
            partition_commands.append(
                (
                    "parted",
                    "--script",
                    disk_path,
                    "set",
                    str(part.number),
                    flag,
                    "on",
                )
            )

    boot_target = graph.boot_targets[0]
    if "efi-system" not in devices:
        existing_esp = next(
            (
                item
                for item in disk.partitions
                if _existing_partition_reference_id(
                    disk.identity.stable_id,
                    item.identity.partuuid,
                )
                == boot_target.efi_filesystem_id
            ),
            None,
        )
        if existing_esp is not None:
            devices["efi-system"] = existing_esp.identity.path
    expected_devices = {"efi-system", "root"}
    if plan.storage.swap_size_mib:
        expected_devices.add("swap")
    if set(devices) != expected_devices:
        raise RuntimeError("Coexistence graph did not resolve target devices")

    formatted_ids = {
        item.target_id
        for item in graph.operations
        if item.action is StorageGraphAction.FORMAT
    }
    declarations = {
        item.block_id: item
        for item in graph.filesystems
        if item.block_id in formatted_ids
    }
    format_commands: list[tuple[str, ...]] = []
    for part in graph.partitions:
        declaration = declarations.get(part.partition_id)
        if declaration is None:
            continue
        device = partition_path(disk_path, part.number)
        format_commands.append(_format_command(declaration.filesystem, device))

    return StorageCommandPlan(
        partition=tuple(partition_commands),
        format=tuple(format_commands),
        devices=devices,
    )


def build_manual_storage_commands(
    plan: InstallPlan,
    inventory: StorageInventory,
) -> StorageCommandPlan:
    """Compile one canonical manual GPT graph into fixed commands."""

    if plan.storage.mode is not InstallMode.MANUAL:
        raise ValueError("Plan is not manual partitioning")
    from .manual_graph_planning import validate_manual_storage_graph

    disk = validate_manual_storage_graph(plan, inventory)
    graph = plan.storage.graph
    assert graph is not None
    disk_path = disk.identity.path
    existing_by_reference = {
        _existing_partition_reference_id(
            disk.identity.stable_id,
            item.identity.partuuid,
        ): item
        for item in disk.partitions
    }
    resize_declarations = {
        item.target_reference_id: item for item in graph.partition_resizes
    }
    delete_references = tuple(
        item.target_id
        for item in graph.operations
        if item.action is StorageGraphAction.DELETE_PARTITION
    )
    replace_table = any(
        item.action is StorageGraphAction.REPLACE_PARTITION_TABLE
        for item in graph.operations
    )
    partition_commands: list[tuple[str, ...]] = []
    if replace_table:
        partition_commands.append(
            ("parted", "--script", disk_path, "mklabel", "gpt")
        )
    else:
        partition_commands.extend(
            (
                "parted",
                "--script",
                disk_path,
                "rm",
                str(existing_by_reference[item].identity.number),
            )
            for item in delete_references
        )

    filesystems = {
        item.block_id: item.filesystem for item in graph.filesystems
    }
    encrypted_by_partition = {
        item.partition_id: item for item in graph.encrypted_volumes
    }
    devices: dict[str, str] = {}
    for part in graph.partitions:
        volume = encrypted_by_partition.get(part.partition_id)
        block_id = volume.volume_id if volume is not None else part.partition_id
        filesystem = filesystems[block_id]
        command = [
            "parted",
            "--script",
            disk_path,
            "unit",
            "MiB",
            "mkpart",
            part.name,
        ]
        filesystem_hint = _graph_parted_filesystem_hint(filesystem)
        if filesystem_hint:
            command.append(filesystem_hint)
        command.extend(
            (f"{part.start_mib}MiB", f"{part.end_mib}MiB")
        )
        partition_commands.append(tuple(command))
        for flag in part.flags:
            if flag == "swap":
                continue
            partition_commands.append(
                (
                    "parted",
                    "--script",
                    disk_path,
                    "set",
                    str(part.number),
                    flag,
                    "on",
                )
            )
        devices[part.name] = partition_path(disk_path, part.number)

    boot_target = graph.boot_targets[0]
    existing_esp = existing_by_reference.get(
        boot_target.efi_filesystem_id
    )
    if existing_esp is not None:
        devices["efi-system"] = existing_esp.identity.path
    expected_devices = {"efi-system", "root"}
    if plan.storage.swap_size_mib:
        expected_devices.add("swap")
    if any(item.name == "recovery" for item in graph.partitions):
        expected_devices.add("recovery")
    if set(devices) != expected_devices:
        raise RuntimeError("Manual graph did not resolve target devices")

    part_names = {item.partition_id: item.name for item in graph.partitions}
    encrypted_volumes = tuple(
        EncryptedVolumeCommandPlan(
            part_names[item.partition_id],
            devices[part_names[item.partition_id]],
            installation_mapper_name(part_names[item.partition_id]),
            item.volume_type,
        )
        for item in graph.encrypted_volumes
    )
    filesystem_devices = dict(devices)
    filesystem_devices.update(
        (item.name, item.device) for item in encrypted_volumes
    )

    formatted_ids = {
        item.target_id
        for item in graph.operations
        if item.action is StorageGraphAction.FORMAT
    }
    format_commands_list: list[tuple[str, ...]] = []
    for part in graph.partitions:
        volume = encrypted_by_partition.get(part.partition_id)
        target_id = (
            volume.volume_id if volume is not None else part.partition_id
        )
        if target_id not in formatted_ids:
            continue
        if part.name == "recovery":
            format_commands_list.append(
                ("mkfs.ext4", "-F", "-L", RECOVERY_LABEL, devices[part.name])
            )
        else:
            format_commands_list.append(
                _format_command(
                    filesystems[target_id],
                    filesystem_devices[part.name],
                )
            )
    format_commands = tuple(format_commands_list)
    deactivate_swap_devices = tuple(
        item.identity.path
        for item in disk.partitions
        if item.filesystem_type.casefold() == "swap"
        and (
            replace_table
            or _existing_partition_reference_id(
                disk.identity.stable_id,
                item.identity.partuuid,
            )
            in delete_references
        )
    )
    partition_resizes = tuple(
        PartitionResizeCommandPlan(
            target_reference_id=target_id,
            filesystem=declaration.filesystem,
            disk=disk_path,
            device=existing_by_reference[target_id].identity.path,
            partition_number=existing_by_reference[target_id].identity.number,
            original_size_bytes=declaration.original_size_bytes,
            target_size_bytes=declaration.target_size_bytes,
            target_end_bytes=(
                existing_by_reference[target_id].identity.start_bytes
                + declaration.target_size_bytes
                - 1
            ),
        )
        for target_id, declaration in resize_declarations.items()
    )
    return StorageCommandPlan(
        partition=tuple(partition_commands),
        format=format_commands,
        devices=devices,
        deactivate_swap_devices=deactivate_swap_devices,
        partition_resizes=partition_resizes,
        encrypted_volumes=encrypted_volumes,
    )


def _parted_filesystem_hint(partition: PartitionSpec) -> str | None:
    return {
        "fat32": "fat32",
        "linux-swap": "linux-swap",
        "btrfs": "btrfs",
        "ext4": "ext4",
    }.get(partition.filesystem or "")


def _graph_parted_filesystem_hint(
    filesystem: GraphFilesystem,
) -> str | None:
    return {
        GraphFilesystem.VFAT: "fat32",
        GraphFilesystem.SWAP: "linux-swap",
        GraphFilesystem.BTRFS: "btrfs",
        GraphFilesystem.EXT4: "ext4",
    }[filesystem]


def _format_command(
    filesystem: GraphFilesystem,
    device: str,
) -> tuple[str, ...]:
    if filesystem is GraphFilesystem.VFAT:
        return ("mkfs.vfat", "-F", "32", "-n", "ANDUIN_EFI", device)
    if filesystem is GraphFilesystem.SWAP:
        return ("mkswap", "-L", "AnduinOS-swap", device)
    if filesystem is GraphFilesystem.BTRFS:
        return ("mkfs.btrfs", "--force", "--label", "AnduinOS", device)
    if filesystem is GraphFilesystem.EXT4:
        return ("mkfs.ext4", "-F", "-L", "AnduinOS", device)
    raise RuntimeError(f"Unsupported target filesystem: {filesystem}")


def _existing_partition_reference_id(
    disk_stable_id: str,
    partuuid: str,
) -> str:
    return f"disk:{disk_stable_id}:existing-partition:{partuuid}"
