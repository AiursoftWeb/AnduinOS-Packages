"""Compose the current erase-disk layout, commands and typed write set."""

from __future__ import annotations

from dataclasses import dataclass

from .btrfs import BTRFS_SUBVOLUMES
from .boot_commands import (
    GuidedBootCommandPlan,
    build_guided_coexistence_boot_commands,
    build_manual_boot_commands,
)
from .esp import (
    GUIDED_ESP_MINIMUM_FREE_BYTES,
    EspReuseInspection,
    NvramInspection,
    validate_esp_replacement,
)
from .layout import PartitionLayout, build_erase_disk_layout
from .model import Filesystem, InstallMode, InstallPlan
from .resize import ResizeInspection
from .storage_commands import (
    StorageCommandPlan,
    build_guided_coexistence_storage_commands,
    build_manual_storage_commands,
    build_storage_commands,
    partition_path,
    installation_mapper_name,
    EncryptedVolumeCommandPlan,
)
from .storage_graph import BlockReferenceKind, StorageGraphAction
from .storage_graph_planning import validate_guided_coexistence_graph
from .manual_graph_planning import validate_manual_storage_graph
from .manual_write_set import build_manual_storage_write_set
from .storage_inventory import (
    DiskInventory,
    PartitionIdentity,
    PartitionInventory,
    StorageInventory,
)
from .storage_write_set import (
    StorageAction,
    StorageWriteSet,
    build_erase_disk_write_set,
    build_guided_coexistence_write_set,
)
from .validation import validate_plan


@dataclass(frozen=True)
class EraseDiskExecutionPlan:
    """One immutable source for release-one storage execution and display."""

    layout: PartitionLayout
    commands: StorageCommandPlan
    write_set: StorageWriteSet


@dataclass(frozen=True)
class GuidedCoexistenceExecutionPlan:
    """Frozen free-space writes and shared-ESP boot policy."""

    commands: StorageCommandPlan
    boot_commands: GuidedBootCommandPlan
    write_set: StorageWriteSet
    esp_partition_number: int
    reuses_esp: bool


@dataclass(frozen=True)
class ManualStorageExecutionPlan:
    """Frozen GPT edits, formats and vendor-only UEFI boot writes."""

    commands: StorageCommandPlan
    boot_commands: GuidedBootCommandPlan
    write_set: StorageWriteSet
    esp_partition_number: int
    reuses_esp: bool
    resize_inspections: tuple[ResizeInspection, ...] = ()


def build_erase_disk_execution_plan(
    plan: InstallPlan,
) -> EraseDiskExecutionPlan:
    layout = build_erase_disk_layout(plan)
    commands = build_storage_commands(plan, layout)
    write_set = build_erase_disk_write_set(plan)
    _verify_parity(plan, layout, commands, write_set)
    return EraseDiskExecutionPlan(layout, commands, write_set)


def build_guided_coexistence_execution_plan(
    plan: InstallPlan,
    inventory: StorageInventory,
    *,
    esp_inspection: EspReuseInspection | None,
    nvram_inspection: NvramInspection,
    target: str = "/target",
) -> GuidedCoexistenceExecutionPlan:
    """Compile only after current topology and boot prerequisites pass."""

    if plan.storage.mode is not InstallMode.GUIDED_COEXISTENCE:
        raise ValueError("Plan is not guided coexistence")
    validate_plan(plan, allow_guided_compilation=True)
    disk = validate_guided_coexistence_graph(plan, inventory)
    graph = plan.storage.graph
    assert graph is not None
    esp, reused = _guided_esp_partition(plan, disk)
    _validate_guided_prerequisites(
        esp,
        reused=reused,
        esp_inspection=esp_inspection,
        nvram_inspection=nvram_inspection,
        replacement=plan.boot.esp_replacement,
    )
    commands = build_guided_coexistence_storage_commands(plan, inventory)
    write_set = build_guided_coexistence_write_set(plan, inventory)
    boot_commands = build_guided_coexistence_boot_commands(
        plan,
        target,
        disk_path=disk.identity.path,
        esp_partition_number=esp.identity.number,
    )
    execution = GuidedCoexistenceExecutionPlan(
        commands=commands,
        boot_commands=boot_commands,
        write_set=write_set,
        esp_partition_number=esp.identity.number,
        reuses_esp=reused,
    )
    _verify_guided_parity(plan, execution)
    return execution


def resolve_guided_esp_partition(
    plan: InstallPlan,
    inventory: StorageInventory,
) -> tuple[PartitionInventory, bool]:
    """Resolve the selected ESP from a freshly validated guided graph."""

    if plan.storage.mode is not InstallMode.GUIDED_COEXISTENCE:
        raise ValueError("Plan is not guided coexistence")
    validate_plan(plan, allow_guided_compilation=True)
    disk = validate_guided_coexistence_graph(plan, inventory)
    return _guided_esp_partition(plan, disk)


def build_manual_storage_execution_plan(
    plan: InstallPlan,
    inventory: StorageInventory,
    *,
    esp_inspection: EspReuseInspection | None,
    nvram_inspection: NvramInspection,
    resize_inspections: tuple[ResizeInspection, ...] = (),
    target: str = "/target",
) -> ManualStorageExecutionPlan:
    """Compile manual disk writes only after fresh topology validation."""

    if plan.storage.mode is not InstallMode.MANUAL:
        raise ValueError("Plan is not manual partitioning")
    validate_plan(plan, allow_guided_compilation=True)
    disk = validate_manual_storage_graph(plan, inventory)
    esp, reused = _graph_esp_partition(plan, disk)
    _validate_guided_prerequisites(
        esp,
        reused=reused,
        esp_inspection=esp_inspection,
        nvram_inspection=nvram_inspection,
        replacement=plan.boot.esp_replacement,
    )
    commands = build_manual_storage_commands(plan, inventory)
    if len(resize_inspections) != len(commands.partition_resizes):
        raise RuntimeError("Every partition resize requires a fresh safety inspection")
    for resize, inspection in zip(
        commands.partition_resizes,
        resize_inspections,
        strict=True,
    ):
        if (
            not inspection.safe
            or inspection.filesystem != resize.filesystem.value
            or inspection.device != resize.device
            or inspection.current_size_bytes != resize.original_size_bytes
            or inspection.target_size_bytes != resize.target_size_bytes
            or resize.target_size_bytes < inspection.minimum_size_bytes
            or resize.target_size_bytes > inspection.maximum_size_bytes
        ):
            raise RuntimeError(
                "Partition resize did not pass the fresh safety inspection: "
                + inspection.message
            )
    execution = ManualStorageExecutionPlan(
        commands=commands,
        boot_commands=build_manual_boot_commands(
            plan,
            target,
            disk_path=disk.identity.path,
            esp_partition_number=esp.identity.number,
        ),
        write_set=build_manual_storage_write_set(plan, inventory),
        esp_partition_number=esp.identity.number,
        reuses_esp=reused,
        resize_inspections=resize_inspections,
    )
    _verify_manual_parity(plan, disk, execution)
    return execution


def resolve_manual_esp_partition(
    plan: InstallPlan,
    inventory: StorageInventory,
) -> tuple[PartitionInventory, bool]:
    """Resolve the selected ESP from a freshly validated manual graph."""

    if plan.storage.mode is not InstallMode.MANUAL:
        raise ValueError("Plan is not manual partitioning")
    validate_plan(plan, allow_guided_compilation=True)
    disk = validate_manual_storage_graph(plan, inventory)
    return _graph_esp_partition(plan, disk)


def _verify_parity(
    plan: InstallPlan,
    layout: PartitionLayout,
    commands: StorageCommandPlan,
    write_set: StorageWriteSet,
) -> None:
    """Fail closed if execution and user-visible declarations drift."""

    layout_names = {item.name for item in layout.partitions}
    if set(commands.devices) != layout_names:
        raise RuntimeError("Storage command devices do not match the layout")

    table_operations = [
        item
        for item in write_set.operations
        if item.action is StorageAction.REPLACE_PARTITION_TABLE
    ]
    if (
        len(table_operations) != 1
        or table_operations[0].detail("table") != layout.table
    ):
        raise RuntimeError("Storage write set does not match the partition table")

    creates = {
        item.detail("name"): item.display_path
        for item in write_set.operations
        if item.action is StorageAction.CREATE_PARTITION
    }
    if creates != commands.devices:
        raise RuntimeError("Storage write set partition devices drifted")

    devices = commands.filesystem_devices
    expected_formats = {
        devices["efi-system"]: "vfat",
        devices["root"]: plan.storage.filesystem.value,
    }
    if "swap" in commands.devices:
        expected_formats[devices["swap"]] = "swap"
    if "recovery" in commands.devices:
        expected_formats[commands.devices["recovery"]] = "ext4"
    command_formats = _command_formats(commands)
    if command_formats != expected_formats:
        raise RuntimeError("Storage format commands do not match the layout")
    declared_formats = {
        item.display_path: item.detail("filesystem")
        for item in write_set.operations
        if item.action is StorageAction.FORMAT
    }
    if declared_formats != command_formats:
        raise RuntimeError("Storage write set formats drifted")

    actual_subvolumes = tuple(
        item.detail("name")
        for item in write_set.operations
        if item.action is StorageAction.CREATE_SUBVOLUME
    )
    expected_subvolumes = (
        tuple(item.name for item in BTRFS_SUBVOLUMES)
        if plan.storage.filesystem is Filesystem.BTRFS
        else ()
    )
    if actual_subvolumes != expected_subvolumes:
        raise RuntimeError("Storage write set subvolumes drifted")

    graph = plan.storage.graph
    if graph is None:
        raise RuntimeError("Storage graph is missing")
    if graph.partition_table != layout.table:
        raise RuntimeError("Storage graph partition table drifted")
    names = {item.partition_id: item.name for item in graph.partitions}
    expected_volumes = tuple(
        EncryptedVolumeCommandPlan(
            names[item.partition_id], commands.devices[names[item.partition_id]],
            installation_mapper_name(names[item.partition_id]), item.volume_type,
        )
        for item in graph.encrypted_volumes
    )
    if commands.encrypted_volumes != expected_volumes:
        raise RuntimeError("Encrypted volume commands drifted from the storage graph")
    graph_operations = tuple(
        (item.action.value, item.target_id) for item in graph.operations
    )
    declared_operations = tuple(
        (item.action.value, item.target_id) for item in write_set.operations
    )
    if graph_operations != declared_operations:
        raise RuntimeError("Storage graph operations drifted")


def _command_formats(commands: StorageCommandPlan) -> dict[str, str]:
    result: dict[str, str] = {}
    command_types = {
        "mkfs.vfat": "vfat",
        "mkswap": "swap",
        "mkfs.btrfs": "btrfs",
        "mkfs.ext4": "ext4",
    }
    for command in commands.format:
        filesystem = command_types.get(command[0])
        if filesystem is None or len(command) < 2:
            raise RuntimeError("Storage command plan has an unknown formatter")
        device = command[-1]
        if device in result:
            raise RuntimeError("Storage command plan formats a device twice")
        result[device] = filesystem
    return result


def _guided_esp_partition(
    plan: InstallPlan,
    disk: DiskInventory,
) -> tuple[PartitionInventory, bool]:
    return _graph_esp_partition(plan, disk)


def _graph_esp_partition(
    plan: InstallPlan,
    disk: DiskInventory,
) -> tuple[PartitionInventory, bool]:
    graph = plan.storage.graph
    assert graph is not None
    esp_id = graph.boot_targets[0].efi_filesystem_id
    references = {
        item.reference_id: item
        for item in graph.block_references
        if item.kind is BlockReferenceKind.PARTITION
    }
    reference = references.get(esp_id)
    if reference is not None:
        partition = next(
            item
            for item in disk.partitions
            if item.identity.partuuid == reference.stable_id
        )
        return partition, True
    declaration = next(
        item for item in graph.partitions if item.partition_id == esp_id
    )
    return (
        PartitionInventory(
            identity=_new_partition_identity(
                disk.identity.path,
                declaration.number,
                declaration.start_mib,
                declaration.end_mib,
            ),
            parent_disk_id=disk.identity.stable_id,
        ),
        False,
    )


def _new_partition_identity(
    disk_path: str,
    number: int,
    start_mib: int,
    end_mib: int | None,
) -> PartitionIdentity:
    if end_mib is None:
        raise RuntimeError("Coexistence ESP has no bounded end")
    return PartitionIdentity(
        path=partition_path(disk_path, number),
        number=number,
        partuuid="",
        start_bytes=start_mib * 1024 * 1024,
        size_bytes=(end_mib - start_mib) * 1024 * 1024,
    )


def _validate_guided_prerequisites(
    esp: PartitionInventory,
    *,
    reused: bool,
    esp_inspection: EspReuseInspection | None,
    nvram_inspection: NvramInspection,
    replacement=None,
) -> None:
    if not nvram_inspection.available:
        reason = nvram_inspection.reason or "UEFI variables are unavailable"
        raise RuntimeError(
            "Cannot safely create the AnduinOS firmware boot entry: " + reason
        )
    if not reused:
        if replacement is not None:
            raise RuntimeError("ESP replacement authorization does not refer to a reused ESP")
        if esp_inspection is not None:
            raise RuntimeError("An ESP inspection was supplied for a new ESP")
        return
    if esp_inspection is None:
        raise RuntimeError("A fresh shared ESP inspection is required")
    if (
        esp_inspection.partuuid != esp.identity.partuuid
        or esp_inspection.filesystem_uuid != esp.filesystem_uuid
    ):
        raise RuntimeError("Shared ESP identity changed after inspection")
    if not esp_inspection.healthy:
        reason = esp_inspection.reason or "FAT consistency check failed"
        raise RuntimeError("Shared ESP is not healthy: " + reason)
    validate_esp_replacement(esp_inspection, replacement)
    if esp_inspection.free_bytes < GUIDED_ESP_MINIMUM_FREE_BYTES:
        required_mib = GUIDED_ESP_MINIMUM_FREE_BYTES // (1024 * 1024)
        raise RuntimeError(
            f"Shared ESP requires at least {required_mib} MiB free space"
        )


def _verify_guided_parity(
    plan: InstallPlan,
    execution: GuidedCoexistenceExecutionPlan,
) -> None:
    graph = plan.storage.graph
    assert graph is not None
    graph_operations = tuple(
        (item.action.value, item.target_id) for item in graph.operations
    )
    write_operations = tuple(
        (item.action.value, item.target_id)
        for item in execution.write_set.operations
    )
    if graph_operations != write_operations:
        raise RuntimeError("Coexistence graph and write set drifted")

    forbidden = {"mklabel", "mktable", "rm", "resizepart"}
    if any(
        forbidden.intersection(command)
        for command in execution.commands.partition
    ):
        raise RuntimeError("Coexistence commands contain a forbidden table edit")
    creates = tuple(
        command
        for command in execution.commands.partition
        if "mkpart" in command
    )
    if len(creates) != len(graph.partitions):
        raise RuntimeError("Coexistence partition commands drifted")
    for declaration, command in zip(graph.partitions, creates, strict=True):
        if command[-2:] != (
            f"{declaration.start_mib}MiB",
            f"{declaration.end_mib}MiB",
        ):
            raise RuntimeError("Coexistence partition geometry drifted")

    expected_formats = {
        execution.commands.devices[
            next(
                part.name
                for part in graph.partitions
                if part.partition_id == item.target_id
            )
        ]: next(
            filesystem.filesystem.value
            for filesystem in graph.filesystems
            if filesystem.block_id == item.target_id
        )
        for item in graph.operations
        if item.action is StorageGraphAction.FORMAT
    }
    if _command_formats(execution.commands) != expected_formats:
        raise RuntimeError("Coexistence format commands drifted")

    boot = execution.boot_commands
    if (
        "--no-extra-removable" not in boot.install
        or "--no-nvram" not in boot.install
        or any("i386-pc" in item for item in boot.install)
    ):
        raise RuntimeError("Coexistence boot command violates shared ESP policy")
    nvram_writes = tuple(
        item
        for item in execution.write_set.operations
        if item.action is StorageAction.UPDATE_NVRAM
    )
    if len(nvram_writes) != 1 or (
        nvram_writes[0].detail("loader") != boot.loader_path
    ):
        raise RuntimeError("Coexistence NVRAM command drifted")


def _verify_manual_parity(
    plan: InstallPlan,
    disk: DiskInventory,
    execution: ManualStorageExecutionPlan,
) -> None:
    graph = plan.storage.graph
    assert graph is not None
    graph_operations = tuple(
        (item.action.value, item.target_id) for item in graph.operations
    )
    write_operations = tuple(
        (item.action.value, item.target_id)
        for item in execution.write_set.operations
    )
    if graph_operations != write_operations:
        raise RuntimeError("Manual graph and write set drifted")

    partition_commands = execution.commands.partition
    if any(
        "resizepart" in item or "move" in item
        for item in partition_commands
    ):
        raise RuntimeError("Manual commands contain a forbidden geometry edit")
    resize_declarations = {
        item.target_reference_id: item for item in graph.partition_resizes
    }
    resize_operations = tuple(
        item.target_id
        for item in graph.operations
        if item.action is StorageGraphAction.RESIZE_PARTITION
    )
    if tuple(resize_declarations) != resize_operations or len(
        execution.commands.partition_resizes
    ) != len(resize_operations):
        raise RuntimeError("Manual partition resize commands drifted")
    existing_by_reference = {
        f"disk:{disk.identity.stable_id}:existing-partition:"
        f"{item.identity.partuuid}": item
        for item in disk.partitions
    }
    for target_id, resize in zip(
        resize_operations,
        execution.commands.partition_resizes,
        strict=True,
    ):
        declaration = resize_declarations[target_id]
        partition = existing_by_reference[target_id]
        if (
            resize.target_reference_id != target_id
            or resize.filesystem is not declaration.filesystem
            or resize.disk != disk.identity.path
            or resize.device != partition.identity.path
            or resize.partition_number != partition.identity.number
            or resize.original_size_bytes != declaration.original_size_bytes
            or resize.target_size_bytes != declaration.target_size_bytes
            or resize.target_end_bytes
            != partition.identity.start_bytes + declaration.target_size_bytes - 1
        ):
            raise RuntimeError("Manual partition resize commands drifted")
    replaces_table = any(
        item.action is StorageGraphAction.REPLACE_PARTITION_TABLE
        for item in graph.operations
    )
    mklabels = tuple(item for item in partition_commands if "mklabel" in item)
    removals = tuple(item for item in partition_commands if "rm" in item)
    if replaces_table:
        expected_mklabel = (
            (
                "parted",
                "--script",
                disk.identity.path,
                "mklabel",
                "gpt",
            ),
        )
        if mklabels != expected_mklabel or removals:
            raise RuntimeError("Manual replacement-table commands drifted")
    else:
        references = {
            item.reference_id: item.stable_id
            for item in graph.block_references
            if item.kind is BlockReferenceKind.PARTITION
        }
        numbers = {
            item.identity.partuuid: item.identity.number
            for item in disk.partitions
        }
        expected_removals = tuple(
            (
                "parted",
                "--script",
                disk.identity.path,
                "rm",
                str(numbers[references[operation.target_id]]),
            )
            for operation in graph.operations
            if operation.action is StorageGraphAction.DELETE_PARTITION
        )
        if mklabels or removals != expected_removals:
            raise RuntimeError("Manual delete commands drifted")

    creates = tuple(item for item in partition_commands if "mkpart" in item)
    if len(creates) != len(graph.partitions):
        raise RuntimeError("Manual partition commands drifted")
    for declaration, command in zip(graph.partitions, creates, strict=True):
        if command[-2:] != (
            f"{declaration.start_mib}MiB",
            f"{declaration.end_mib}MiB",
        ):
            raise RuntimeError("Manual partition geometry drifted")

    encrypted_by_partition = {
        item.partition_id: item for item in graph.encrypted_volumes
    }
    part_names = {item.partition_id: item.name for item in graph.partitions}
    expected_volumes = tuple(
        EncryptedVolumeCommandPlan(
            part_names[item.partition_id],
            execution.commands.devices[part_names[item.partition_id]],
            installation_mapper_name(part_names[item.partition_id]),
            item.volume_type,
        )
        for item in graph.encrypted_volumes
    )
    if execution.commands.encrypted_volumes != expected_volumes:
        raise RuntimeError(
            "Manual encrypted volume commands drifted from the storage graph"
        )
    filesystems = {
        item.block_id: item.filesystem.value for item in graph.filesystems
    }
    fs_devices = execution.commands.filesystem_devices
    expected_formats = {
        fs_devices[item.name]: filesystems[
            encrypted_by_partition[item.partition_id].volume_id
            if item.partition_id in encrypted_by_partition
            else item.partition_id
        ]
        for item in graph.partitions
    }
    declared_formats = {
        item.display_path: item.detail("filesystem")
        for item in execution.write_set.operations
        if item.action is StorageAction.FORMAT
    }
    if declared_formats != expected_formats:
        raise RuntimeError("Manual write set formats drifted")
    if _command_formats(execution.commands) != expected_formats:
        raise RuntimeError("Manual format commands drifted")

    boot = execution.boot_commands
    if (
        "--no-extra-removable" not in boot.install
        or "--no-nvram" not in boot.install
        or any("i386-pc" in item for item in boot.install)
    ):
        raise RuntimeError("Manual boot command violates vendor-only policy")
    nvram_writes = tuple(
        item
        for item in execution.write_set.operations
        if item.action is StorageAction.UPDATE_NVRAM
    )
    if len(nvram_writes) != 1 or (
        nvram_writes[0].detail("loader") != boot.loader_path
    ):
        raise RuntimeError("Manual NVRAM command drifted")
