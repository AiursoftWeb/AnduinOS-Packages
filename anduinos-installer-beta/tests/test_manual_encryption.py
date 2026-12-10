"""Tests for Phase 1 manual LUKS2 encryption and unified storage option carving."""

import unittest
from dataclasses import replace
from unittest.mock import patch

from frontend import (
    FrontendPlanError,
    create_install_plan,
    prepare_encryption_credentials,
)
from helpers import TEST_INVENTORY_DIGEST, valid_plan
from installer_core.esp import NvramInspection
from installer_core.manual_graph_planning import (
    ManualStorageGraphError,
    build_manual_storage_graph,
    validate_manual_storage_graph,
)
from installer_core.manual_layout import (
    HARD_MINIMUM_ROOT_MIB,
    LUKS2_OVERHEAD_MIB,
    RECOVERY_SIZE_MIB,
    ManualPartitionRequest,
    ManualPartitionRole,
    apply_manual_storage_options,
)
from installer_core.model import (
    Architecture,
    EncryptionMode,
    Filesystem,
    Firmware,
    InstallMode,
    InstallPlan,
    SecureBoot,
    SwapEncryption,
)
from installer_core.probe import PlatformProbe
from installer_core.steps import InstallContext
from installer_core.storage_graph import (
    EncryptedVolumeType,
    StorageGraphAction,
)
from installer_core.storage_inventory import (
    EFI_SYSTEM_PARTITION_GUID,
    PartitionIdentity,
    PartitionInventory,
    StorageInventory,
)
from installer_core.storage_planning import build_manual_storage_execution_plan
from installer_core.storage_preservation import (
    PreservationError,
    capture_manual_preservation_snapshot,
    verify_manual_storage_result,
)
from installer_core.storage_steps import PrepareStorageStep
from installer_core.storage_ui import (
    build_manual_storage_preview,
    build_storage_workflow,
)
from installer_core.storage_write_set import StorageAction
from installer_core.swap_policy import calculate_manual_swap_sizing
from installer_core.validation import (
    ExecutionPolicy,
    PlanValidationError,
    validate_plan,
    validate_plan_for_execution,
)
from test_encryption import PASSPHRASE, RECOVERY, RecordingCryptsetup
from test_frontend import state as frontend_state
from test_guided_storage_planning import healthy_esp
from test_manual_layout import manual_disk, selection

MIB = 1024 * 1024
GIB = 1024 * MIB


def esp_root_selection(
    *,
    filesystem=Filesystem.BTRFS,
    root_start_mib=81 * 1024,
    root_end_mib=113 * 1024,
):
    base = selection(filesystem=filesystem)
    return replace(
        base,
        new_partitions=(
            ManualPartitionRequest(
                ManualPartitionRole.ROOT,
                root_start_mib,
                root_end_mib,
            ),
        ),
    )


def manual_encrypted_plan(
    *,
    filesystem=Filesystem.BTRFS,
    architecture=Architecture.AMD64,
    encryption=EncryptionMode.LUKS2,
    swap_size_mib=4096,
    swap_encryption=SwapEncryption.AUTO,
    include_recovery=True,
    disk=None,
):
    disk = disk or manual_disk()
    base_sel = esp_root_selection(filesystem=filesystem)
    carved = apply_manual_storage_options(
        base_sel,
        swap_size_mib=swap_size_mib,
        include_recovery=include_recovery,
        encrypted=encryption is EncryptionMode.LUKS2,
    )
    base = valid_plan(
        filesystem=filesystem,
        swap_size_mib=0,
        architecture=architecture,
    )
    draft = replace(
        base,
        storage=replace(
            base.storage,
            mode=InstallMode.MANUAL,
            disk=disk.identity,
            filesystem=filesystem,
            swap_size_mib=swap_size_mib,
            encryption=encryption,
            graph=None,
        ),
        swap=replace(
            base.swap,
            encryption=swap_encryption,
        ),
        boot=replace(base.boot, install_fallback_path=False),
    )
    graph = build_manual_storage_graph(
        draft,
        disk,
        carved,
        inventory_digest=TEST_INVENTORY_DIGEST,
    )
    plan = replace(
        draft,
        storage=replace(draft.storage, graph=graph),
        boot=replace(draft.boot, install_fallback_path=graph.creates_esp),
    )
    inventory = StorageInventory((disk,), TEST_INVENTORY_DIGEST)
    return plan, inventory


def encrypted_post_write_inventory(
    plan,
    inventory,
    *,
    root_fs="crypto_luks",
    root_uuid="luks-uuid-1234",
    swap_fs="",
    swap_uuid="",
    swap_partuuid="swap-partuuid-1234",
):
    disk = inventory.disks[0]
    graph = plan.storage.graph
    encrypted_by_partition = {
        item.partition_id: item for item in graph.encrypted_volumes
    }
    filesystems = {
        item.block_id: item.filesystem.value for item in graph.filesystems
    }
    additions = []
    for item in graph.partitions:
        enc = encrypted_by_partition.get(item.partition_id)
        if enc is not None and enc.volume_type is EncryptedVolumeType.LUKS2:
            fs_type = root_fs
            fs_uuid = root_uuid
            partuuid = f"new-part-{item.number}"
        elif (
            enc is not None
            and enc.volume_type is EncryptedVolumeType.RANDOM_SWAP
        ):
            fs_type = swap_fs
            fs_uuid = swap_uuid
            partuuid = swap_partuuid
        else:
            fs_type = filesystems[item.partition_id]
            fs_uuid = f"new-fs-{item.number}"
            partuuid = f"new-part-{item.number}"
        additions.append(
            PartitionInventory(
                identity=PartitionIdentity(
                    path=f"{disk.identity.path}p{item.number}",
                    number=item.number,
                    partuuid=partuuid,
                    start_bytes=item.start_mib * MIB,
                    size_bytes=(item.end_mib - item.start_mib) * MIB,
                ),
                parent_disk_id=disk.identity.stable_id,
                partition_type=(
                    EFI_SYSTEM_PARTITION_GUID
                    if item.name == "efi-system"
                    else "linux-test"
                ),
                filesystem_type=fs_type,
                filesystem_uuid=fs_uuid,
                flags=item.flags,
            )
        )
    updated = replace(
        disk,
        partition_table="gpt",
        partitions=(*disk.partitions, *additions),
        free_extents=(),
        topology_digest="f" * 64,
    )
    return StorageInventory((updated,), "9" * 64)


class ManualCarvingAndSizingTests(unittest.TestCase):
    def test_apply_manual_storage_options_carves_swap_and_recovery(self):
        base = esp_root_selection(root_start_mib=81 * 1024, root_end_mib=113 * 1024)
        unchanged = apply_manual_storage_options(
            base, swap_size_mib=0, include_recovery=False, encrypted=False
        )
        self.assertEqual(unchanged, base)

        carved = apply_manual_storage_options(
            base, swap_size_mib=4096, include_recovery=True, encrypted=True
        )
        by_role = {item.role: item for item in carved.new_partitions}
        self.assertEqual(set(by_role), {
            ManualPartitionRole.SWAP,
            ManualPartitionRole.RECOVERY,
            ManualPartitionRole.ROOT,
        })
        self.assertEqual(by_role[ManualPartitionRole.SWAP].start_mib, 81 * 1024)
        self.assertEqual(by_role[ManualPartitionRole.SWAP].end_mib, 81 * 1024 + 4096)
        self.assertEqual(by_role[ManualPartitionRole.RECOVERY].start_mib, 81 * 1024 + 4096)
        self.assertEqual(
            by_role[ManualPartitionRole.RECOVERY].end_mib,
            81 * 1024 + 4096 + RECOVERY_SIZE_MIB,
        )
        self.assertEqual(
            by_role[ManualPartitionRole.ROOT].start_mib,
            81 * 1024 + 4096 + RECOVERY_SIZE_MIB,
        )
        self.assertEqual(by_role[ManualPartitionRole.ROOT].end_mib, 113 * 1024)
        self.assertEqual(carved.filesystem, Filesystem.BTRFS)

    def test_apply_manual_storage_options_rejects_undersized_root_after_carving(self):
        exact_span = HARD_MINIMUM_ROOT_MIB + RECOVERY_SIZE_MIB + LUKS2_OVERHEAD_MIB
        base_ok = esp_root_selection(root_start_mib=81 * 1024, root_end_mib=81 * 1024 + exact_span)
        carved = apply_manual_storage_options(
            base_ok, swap_size_mib=0, include_recovery=True, encrypted=True
        )
        root = next(p for p in carved.new_partitions if p.role is ManualPartitionRole.ROOT)
        self.assertEqual(root.size_mib, HARD_MINIMUM_ROOT_MIB + LUKS2_OVERHEAD_MIB)

        base_too_small = esp_root_selection(
            root_start_mib=81 * 1024, root_end_mib=81 * 1024 + exact_span - 1
        )
        with self.assertRaisesRegex(ValueError, "less than 6 GiB"):
            apply_manual_storage_options(
                base_too_small, swap_size_mib=0, include_recovery=True, encrypted=True
            )

    def test_apply_manual_storage_options_rejects_preexisting_swap_or_recovery(self):
        base = esp_root_selection()
        with_swap = replace(
            base,
            new_partitions=(
                *base.new_partitions,
                ManualPartitionRequest(ManualPartitionRole.SWAP, 113 * 1024, 115 * 1024),
            ),
        )
        with self.assertRaisesRegex(ValueError, "already declares"):
            apply_manual_storage_options(with_swap, swap_size_mib=2048)

    def test_calculate_manual_swap_sizing_handles_normal_and_small_roots(self):
        overhead = RECOVERY_SIZE_MIB + LUKS2_OVERHEAD_MIB
        normal = calculate_manual_swap_sizing(
            16 * GIB,
            32 * GIB,
            layout_overhead_mib=overhead,
        )
        self.assertEqual(normal.swap_size_mib, 8192)
        self.assertEqual(normal.maximum_custom_mib, 11 * 1024)

        # Small expert root (10 GiB) degrades gracefully down to HARD_MINIMUM_ROOT_MIB (6 GiB).
        small = calculate_manual_swap_sizing(
            8 * GIB,
            10 * GIB,
            layout_overhead_mib=0,
        )
        self.assertEqual(small.maximum_custom_mib, 4 * 1024)
        self.assertEqual(small.swap_size_mib, 2048)

        # Bare minimum 6 GiB root -> zram-only (0 MiB disk swap max).
        minimal = calculate_manual_swap_sizing(
            8 * GIB,
            HARD_MINIMUM_ROOT_MIB * MIB,
            layout_overhead_mib=0,
        )
        self.assertEqual(minimal.maximum_custom_mib, 0)
        self.assertEqual(minimal.swap_size_mib, 0)

        # Below hard minimum + overhead raises.
        with self.assertRaisesRegex(ValueError, "less than 6 GiB"):
            calculate_manual_swap_sizing(
                8 * GIB,
                HARD_MINIMUM_ROOT_MIB * MIB,
                layout_overhead_mib=overhead,
            )


class ManualEncryptionPipelineTests(unittest.TestCase):
    def test_manual_luks2_matrix_graph_commands_parity_and_serialization(self):
        for arch in Architecture:
            for filesystem in (Filesystem.BTRFS, Filesystem.EXT4):
                for swap_size_mib, swap_enc in (
                    (0, SwapEncryption.AUTO),
                    (4096, SwapEncryption.AUTO),
                    (4096, SwapEncryption.PLAIN),
                ):
                    for include_recovery in (False, True):
                        with self.subTest(
                            arch=arch,
                            filesystem=filesystem,
                            swap_size_mib=swap_size_mib,
                            swap_enc=swap_enc,
                            include_recovery=include_recovery,
                        ):
                            plan, inventory = manual_encrypted_plan(
                                filesystem=filesystem,
                                architecture=arch,
                                swap_size_mib=swap_size_mib,
                                swap_encryption=swap_enc,
                                include_recovery=include_recovery,
                            )
                            validate_plan(plan)
                            validate_manual_storage_graph(plan, inventory)
                            validate_plan_for_execution(plan, ExecutionPolicy.PRO)
                            self.assertEqual(InstallPlan.from_dict(plan.to_dict()), plan)

                            execution = build_manual_storage_execution_plan(
                                plan,
                                inventory,
                                esp_inspection=healthy_esp(plan, inventory),
                                nvram_inspection=NvramInspection(available=True),
                            )
                            commands = execution.commands
                            self.assertEqual(
                                commands.filesystem_devices["root"],
                                "/dev/mapper/anduinos-install-root",
                            )
                            self.assertNotEqual(
                                commands.devices["root"],
                                commands.filesystem_devices["root"],
                            )
                            self.assertNotIn(
                                commands.devices["root"],
                                [cmd[-1] for cmd in commands.format],
                            )
                            expect_enc_swap = swap_size_mib > 0 and swap_enc is SwapEncryption.AUTO
                            self.assertEqual(
                                len(plan.storage.graph.encrypted_volumes),
                                2 if expect_enc_swap else 1,
                            )
                            self.assertEqual(len(commands.encrypted_volumes), 2 if expect_enc_swap else 1)
                            if expect_enc_swap:
                                self.assertEqual(
                                    commands.filesystem_devices["swap"],
                                    "/dev/mapper/anduinos-install-swap",
                                )
                                self.assertNotIn(
                                    commands.devices["swap"],
                                    [cmd[-1] for cmd in commands.format],
                                )
                            elif swap_size_mib > 0:
                                self.assertEqual(
                                    commands.filesystem_devices["swap"],
                                    commands.devices["swap"],
                                )
                            self.assertEqual("recovery" in commands.devices, include_recovery)
                            self.assertEqual(
                                bool(plan.storage.graph.subvolumes),
                                filesystem is Filesystem.BTRFS,
                            )
                            write_actions = [op.action for op in execution.write_set.operations]
                            self.assertIn(StorageAction.CREATE_LUKS, write_actions)
                            self.assertIn(StorageAction.OPEN_ENCRYPTED_VOLUME, write_actions)

    def test_pro_policy_enforced_for_manual_encryption_and_recovery(self):
        enc_plan, _ = manual_encrypted_plan(include_recovery=False, swap_size_mib=0)
        with self.assertRaisesRegex(PlanValidationError, "Encrypted installation"):
            validate_plan_for_execution(enc_plan, ExecutionPolicy.RELEASE)
        validate_plan_for_execution(enc_plan, ExecutionPolicy.PRO)

        re_only_plan, _ = manual_encrypted_plan(
            encryption=EncryptionMode.NONE,
            include_recovery=True,
            swap_size_mib=0,
        )
        with self.assertRaisesRegex(PlanValidationError, "recovery|Pro"):
            validate_plan_for_execution(re_only_plan, ExecutionPolicy.RELEASE)
        validate_plan_for_execution(re_only_plan, ExecutionPolicy.PRO)

        free_manual_plan, _ = manual_encrypted_plan(
            encryption=EncryptionMode.NONE,
            include_recovery=False,
            swap_size_mib=2048,
        )
        validate_plan_for_execution(free_manual_plan, ExecutionPolicy.RELEASE)

    def test_manual_luks2_rejects_bios_and_graph_tampering(self):
        plan, inventory = manual_encrypted_plan(swap_size_mib=2048)
        bios_plan = replace(plan, platform=replace(plan.platform, firmware=Firmware.BIOS))
        with self.assertRaisesRegex(PlanValidationError, "UEFI"):
            validate_plan(bios_plan)

        # Dropping CREATE_LUKS must fail graph validation.
        missing_luks = replace(
            plan.storage.graph,
            operations=tuple(
                op
                for op in plan.storage.graph.operations
                if op.action is not StorageGraphAction.CREATE_LUKS
            ),
        )
        with self.assertRaises(ManualStorageGraphError):
            validate_manual_storage_graph(
                replace(plan, storage=replace(plan.storage, graph=missing_luks)),
                inventory,
            )

        # Pointing FORMAT at raw root partition instead of encrypted volume must fail.
        root_part = next(p for p in plan.storage.graph.partitions if p.name == "root")
        tampered_ops = tuple(
            replace(op, target_id=root_part.partition_id)
            if op.action is StorageGraphAction.FORMAT and op.target_id == plan.storage.graph.encrypted_volumes[0].volume_id
            else op
            for op in plan.storage.graph.operations
        )
        with self.assertRaises(ManualStorageGraphError):
            validate_manual_storage_graph(
                replace(
                    plan,
                    storage=replace(
                        plan.storage,
                        graph=replace(plan.storage.graph, operations=tampered_ops),
                    ),
                ),
                inventory,
            )

    def test_prepare_storage_step_wipes_raw_sources_before_opening_encrypted_volumes(self):
        plan, inventory = manual_encrypted_plan(
            filesystem=Filesystem.BTRFS,
            swap_size_mib=4096,
            swap_encryption=SwapEncryption.AUTO,
            include_recovery=True,
        )
        execution = build_manual_storage_execution_plan(
            plan,
            inventory,
            esp_inspection=healthy_esp(plan, inventory),
            nvram_inspection=NvramInspection(available=True),
        )
        runner = RecordingCryptsetup()
        creds = prepare_encryption_credentials(
            {
                "storage_mode": "manual",
                "disk_password": PASSPHRASE,
                "disk_password_confirmation": PASSPHRASE,
                "disk_recovery_key": RECOVERY,
                "disk_recovery_key_saved": True,
                "has_pro_entitlement": True,
            }
        )
        context = InstallContext(
            plan,
            lambda _message: None,
            values={"storage_execution_plan": execution},
            encryption_credentials=creds,
        )
        with patch("installer_core.storage_steps.Path.exists", return_value=True):
            PrepareStorageStep(runner).execute(context)

        commands = [tuple(cmd) for cmd, _kwargs in runner.commands]
        wipe_root = ("wipefs", "--all", "--", execution.commands.devices["root"])
        wipe_swap = ("wipefs", "--all", "--", execution.commands.devices["swap"])
        luks_format = next(
            i for i, cmd in enumerate(commands) if cmd[:2] == ("cryptsetup", "luksFormat")
        )
        plain_open = next(
            i
            for i, cmd in enumerate(commands)
            if cmd[:2] == ("cryptsetup", "open") and "--type" in cmd and "plain" in cmd
        )
        self.assertIn(wipe_root, commands)
        self.assertIn(wipe_swap, commands)
        self.assertLess(commands.index(wipe_root), luks_format)
        self.assertLess(commands.index(wipe_swap), plain_open)
        self.assertTrue(
            any(
                cmd[0] == "mkfs.btrfs" and cmd[-1] == "/dev/mapper/anduinos-install-root"
                for cmd in commands
            )
        )
        self.assertTrue(
            any(
                cmd[0] == "mkswap" and cmd[-1] == "/dev/mapper/anduinos-install-swap"
                for cmd in commands
            )
        )
        encrypted_sources = {
            item.device: item.source for item in execution.commands.encrypted_volumes
        }
        expected_trigger = (
            "udevadm",
            "trigger",
            "--action=change",
            "--settle",
            *(
                encrypted_sources.get(cmd[-1], cmd[-1])
                for cmd in execution.commands.format
            ),
        )
        self.assertIn(expected_trigger, commands)
        self.assertNotIn("/dev/mapper/anduinos-install-root", expected_trigger)
        self.assertNotIn("/dev/mapper/anduinos-install-swap", expected_trigger)

    def test_manual_preservation_verifies_luks2_and_random_swap_headers(self):
        plan, inventory = manual_encrypted_plan(
            filesystem=Filesystem.EXT4,
            swap_size_mib=2048,
            swap_encryption=SwapEncryption.AUTO,
            include_recovery=True,
        )
        execution = build_manual_storage_execution_plan(
            plan,
            inventory,
            esp_inspection=healthy_esp(plan, inventory),
            nvram_inspection=NvramInspection(available=True),
        )
        snapshot = capture_manual_preservation_snapshot(plan, inventory, execution.write_set)

        good_after = encrypted_post_write_inventory(plan, inventory)
        verify_manual_storage_result(plan, snapshot, good_after)

        # Raw root still has plaintext FS instead of crypto_luks -> fail.
        bad_root = encrypted_post_write_inventory(plan, inventory, root_fs="ext4")
        with self.assertRaisesRegex(PreservationError, "New partition filesystem changed: root"):
            verify_manual_storage_result(plan, snapshot, bad_root)

        # Raw random-key swap still has stale plaintext FS signature -> fail.
        stale_swap = encrypted_post_write_inventory(plan, inventory, swap_fs="btrfs")
        with self.assertRaisesRegex(PreservationError, "New partition filesystem changed: swap"):
            verify_manual_storage_result(plan, snapshot, stale_swap)


class FrontendManualUnifiedStorageTests(unittest.TestCase):
    def _manual_state(self, *, filesystem="btrfs", pro=True, encrypted=True, include_recovery=True, swap_size_mib=4096):
        disk = manual_disk()
        inventory = StorageInventory((disk,), TEST_INVENTORY_DIGEST)
        platform = PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED)
        workflow = build_storage_workflow(inventory, platform)
        base_sel = esp_root_selection(filesystem=Filesystem(filesystem))
        preview = build_manual_storage_preview(workflow, base_sel)
        values = frontend_state()
        values.update(
            {
                "disk": disk.identity.path,
                "disk_size_bytes": disk.identity.expected_size_bytes,
                "disk_stable_id": disk.identity.stable_id,
                "disk_model": disk.identity.model,
                "storage_mode": InstallMode.MANUAL.value,
                "filesystem": filesystem,
                "manual_storage_preview_model": preview,
                "swap_size_mib": swap_size_mib,
                "has_pro_entitlement": pro,
                "include_recovery": include_recovery,
                "disk_password": PASSPHRASE if encrypted else "",
                "disk_password_confirmation": PASSPHRASE if encrypted else "",
                "disk_recovery_key": RECOVERY if encrypted else "",
                "disk_recovery_key_saved": encrypted,
                "swap_encryption": "auto",
            }
        )
        return values, inventory, platform

    def test_frontend_manual_creates_carved_encrypted_plan(self):
        values, inventory, platform = self._manual_state(
            filesystem="btrfs", pro=True, encrypted=True, include_recovery=True, swap_size_mib=4096
        )
        plan = create_install_plan(values, inventory=inventory, platform=platform)
        self.assertEqual(plan.storage.mode, InstallMode.MANUAL)
        self.assertEqual(plan.storage.encryption, EncryptionMode.LUKS2)
        self.assertEqual(plan.storage.swap_size_mib, 4096)
        self.assertEqual(plan.swap.encryption, SwapEncryption.AUTO)
        self.assertTrue(any(p.name == "recovery" for p in plan.storage.graph.partitions))
        self.assertEqual(len(plan.storage.graph.encrypted_volumes), 2)
        validate_plan_for_execution(plan, ExecutionPolicy.PRO)

    def test_frontend_manual_pro_can_opt_out_of_recovery(self):
        values, inventory, platform = self._manual_state(
            filesystem="ext4", pro=True, encrypted=True, include_recovery=False, swap_size_mib=0
        )
        plan = create_install_plan(values, inventory=inventory, platform=platform)
        self.assertEqual(plan.storage.encryption, EncryptionMode.LUKS2)
        self.assertEqual(plan.storage.swap_size_mib, 0)
        self.assertFalse(any(p.name == "recovery" for p in plan.storage.graph.partitions))
        self.assertEqual(len(plan.storage.graph.encrypted_volumes), 1)

    def test_frontend_manual_non_pro_rejects_encryption_and_disables_recovery(self):
        values, inventory, platform = self._manual_state(
            filesystem="btrfs", pro=False, encrypted=True, include_recovery=True, swap_size_mib=2048
        )
        with self.assertRaisesRegex(FrontendPlanError, "Encrypted installation"):
            create_install_plan(values, inventory=inventory, platform=platform)

        values["disk_password"] = ""
        values["disk_password_confirmation"] = ""
        values["disk_recovery_key"] = ""
        values["disk_recovery_key_saved"] = False
        values["password"] = "plaintext-secret"
        values["password_confirmation"] = "plaintext-secret"
        plan = create_install_plan(values, inventory=inventory, platform=platform)
        self.assertEqual(plan.storage.encryption, EncryptionMode.NONE)
        self.assertFalse(any(p.name == "recovery" for p in plan.storage.graph.partitions))
        self.assertEqual(plan.storage.swap_size_mib, 2048)
        validate_plan_for_execution(plan, ExecutionPolicy.RELEASE)

    def test_frontend_erase_disk_pro_can_opt_out_of_recovery(self):
        disk = manual_disk()
        inventory = StorageInventory((disk,), TEST_INVENTORY_DIGEST)
        platform = PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED)
        values = frontend_state()
        values.update(
            {
                "disk": disk.identity.path,
                "disk_size_bytes": disk.identity.expected_size_bytes,
                "disk_stable_id": disk.identity.stable_id,
                "disk_model": disk.identity.model,
                "has_pro_entitlement": True,
                "include_recovery": False,
            }
        )
        plan = create_install_plan(values, inventory=inventory, platform=platform)
        self.assertFalse(any(p.name == "recovery" for p in plan.storage.graph.partitions))
        self.assertFalse(plan.recovery_enabled)

        values["include_recovery"] = True
        values["password"] = "plaintext-secret"
        values["password_confirmation"] = "plaintext-secret"
        plan_with_re = create_install_plan(values, inventory=inventory, platform=platform)
        self.assertTrue(any(p.name == "recovery" for p in plan_with_re.storage.graph.partitions))
        self.assertTrue(plan_with_re.recovery_enabled)


if __name__ == "__main__":
    unittest.main()
