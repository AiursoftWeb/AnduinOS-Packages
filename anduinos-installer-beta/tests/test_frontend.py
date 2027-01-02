import io
import json
import subprocess
import unittest
from dataclasses import replace
from unittest.mock import call, patch

from helpers import TEST_INVENTORY_DIGEST, TEST_TOPOLOGY_DIGEST
from frontend import (
    DevelopmentExecutorClient,
    ExecutorClient,
    FrontendPlanError,
    StorageStrategy,
    _run_privileged_parted,
    apply_storage_strategy,
    bind_storage_target,
    clear_plaintext_passwords,
    clear_storage_target,
    create_install_plan,
)
from installer_core.model import (
    Architecture,
    DiskIdentity,
    Filesystem,
    Firmware,
    InstallMode,
    SecureBoot,
)
from installer_core.probe import PlatformProbe
from installer_core.storage_inventory import DiskInventory, StorageInventory
from installer_core.storage_ui import (
    build_guided_storage_preview,
    build_storage_workflow,
    recommended_guided_selection,
)
from pages import _uses_external_drive_mode
from test_coexistence import windows_disk


def inventory_for(disk):
    return StorageInventory(
        (
            DiskInventory(
                identity=disk,
                partition_table="gpt",
                partition_table_uuid="test-table",
                partitions=(),
                free_extents=(),
                topology_digest=TEST_TOPOLOGY_DIGEST,
            ),
        ),
        TEST_INVENTORY_DIGEST,
    )


def state():
    return {
        "lang": "en_US",
        "locale": "en_US.UTF-8",
        "keyboard": "us",
        "disk": "/dev/sda",
        "disk_size_bytes": 64 * 1024**3,
        "disk_stable_id": "serial:test",
        "disk_model": "Test",
        "filesystem": "btrfs",
        "username": "alice",
        "full_name": "Alice Example",
        "password": "plaintext-secret",
        "password_confirmation": "plaintext-secret",
        "sudo_without_password": False,
        "automatic_login": False,
        "ssh_password_login": False,
        "hostname": "anduinos",
        "timezone": "Asia/Singapore",
        "install_updates": True,
        "install_third_party_drivers": False,
        "install_multimedia_codecs": False,
    }


def guided_state():
    disk = windows_disk(free_gib=24)
    inventory = StorageInventory((disk,), "e" * 64)
    platform = PlatformProbe(
        Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
    )
    workflow = build_storage_workflow(inventory, platform)
    preview = build_guided_storage_preview(
        workflow,
        recommended_guided_selection(workflow.disks[0], Filesystem.BTRFS),
    )
    values = state()
    values.update(
        {
            "disk": disk.identity.path,
            "disk_size_bytes": disk.identity.expected_size_bytes,
            "disk_stable_id": disk.identity.stable_id,
            "disk_model": disk.identity.model,
            "storage_mode": InstallMode.GUIDED_COEXISTENCE.value,
            "guided_storage_preview_model": preview,
        }
    )
    return values, disk, inventory, platform


class FrontendPlanTests(unittest.TestCase):
    def test_external_erase_disk_policy_crosses_the_frontend_boundary(self):
        values = state()
        disk = DiskIdentity(
            "/dev/sda", "serial:external", 64 * 1024**3, "USB Test", "usb"
        )
        inventory = inventory_for(disk)
        inventory = replace(
            inventory,
            disks=(replace(
                inventory.disks[0], removable=True, transport="usb"
            ),),
        )
        values["disk_stable_id"] = disk.stable_id
        values["disk_model"] = disk.model
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED
        )
        with patch("frontend.hash_password", return_value="$6$salt$hash"):
            plan = create_install_plan(
                values,
                inventory=inventory,
                platform=platform,
            )
        self.assertTrue(plan.boot.external_target)
        self.assertTrue(plan.boot.install_fallback_path)

    def test_external_target_state_is_visible_and_cleared_with_the_target(self):
        disk = DiskIdentity(
            "/dev/sda", "serial:external", 64 * 1024**3, "USB Test", "usb"
        )
        inventory = inventory_for(disk)
        inventory = replace(
            inventory,
            disks=(replace(
                inventory.disks[0], removable=True, transport="usb"
            ),),
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED
        )
        choice = build_storage_workflow(inventory, platform).disks[0]
        values = state()

        bind_storage_target(values, choice)
        self.assertTrue(values["disk_external"])
        self.assertTrue(_uses_external_drive_mode(values))

        values["storage_mode"] = InstallMode.MANUAL.value
        self.assertFalse(_uses_external_drive_mode(values))

        clear_storage_target(values)
        self.assertFalse(values["disk_external"])

    def test_ntfs_inspection_uses_only_the_polkit_read_only_mode(self):
        from frontend import probe_ntfs_resize
        from installer_core.ntfs_resize import (
            NtfsResizeBlockReason,
            NtfsResizeInspection,
        )

        inspection = NtfsResizeInspection(
            device="/dev/nvme0n1p3",
            filesystem="ntfs",
            current_size_bytes=128 * 1024**3,
            minimum_size_bytes=24 * 1024**3,
            maximum_size_bytes=128 * 1024**3 - 1024**2,
            block_reason=NtfsResizeBlockReason.NONE,
            message="safe",
            probe_exit_code=0,
        )
        with (
            patch("frontend.os.geteuid", return_value=1000),
            patch("frontend.subprocess.run") as run,
        ):
            run.return_value = subprocess.CompletedProcess(
                [], 0, inspection.to_json(), ""
            )
            self.assertEqual(
                probe_ntfs_resize("/dev/nvme0n1p3"), inspection
            )
        run.assert_called_once_with(
            [
                "pkexec",
                "/usr/bin/anduinos-installer-storage-probe",
                "--ntfs-inspect",
                "/dev/nvme0n1p3",
            ],
            capture_output=True,
            text=True,
            timeout=720,
            check=False,
        )

    def test_pkexec_probe_timeouts_exceed_worst_case_inner_sums(self):
        from frontend import (
            _PKEXEC_EXT4_INSPECT_TIMEOUT_SECONDS,
            _PKEXEC_NTFS_INSPECT_TIMEOUT_SECONDS,
            _PKEXEC_PARTED_MIN_TIMEOUT_SECONDS,
        )
        from installer_core.ntfs_resize import (
            NTFS_CHECK_TIMEOUT_SECONDS,
            NTFS_INFO_TIMEOUT_SECONDS,
            NTFS_PROBE_TIMEOUT_SECONDS,
        )
        from storage_probe_cli import PROBE_COMMAND_TIMEOUT_SECONDS

        parted_inner = 2 * PROBE_COMMAND_TIMEOUT_SECONDS
        ntfs_inner = (
            PROBE_COMMAND_TIMEOUT_SECONDS
            + NTFS_PROBE_TIMEOUT_SECONDS
            + NTFS_CHECK_TIMEOUT_SECONDS
            + NTFS_INFO_TIMEOUT_SECONDS
        )
        ext4_inner = PROBE_COMMAND_TIMEOUT_SECONDS + 3 * 1800

        self.assertGreater(_PKEXEC_PARTED_MIN_TIMEOUT_SECONDS, parted_inner)
        self.assertGreater(_PKEXEC_NTFS_INSPECT_TIMEOUT_SECONDS, ntfs_inner)
        self.assertGreater(_PKEXEC_EXT4_INSPECT_TIMEOUT_SECONDS, ext4_inner)

    def test_storage_geometry_uses_only_the_polkit_probe_when_unprivileged(self):
        command = [
            "parted",
            "--machine",
            "--script",
            "/dev/nvme0n1",
            "unit",
            "B",
            "print",
            "free",
        ]
        with (
            patch("frontend.os.geteuid", return_value=1000),
            patch("frontend.subprocess.run") as run,
        ):
            _run_privileged_parted(command, capture_output=True, text=True)
        run.assert_called_once_with(
            [
                "pkexec",
                "/usr/bin/anduinos-installer-storage-probe",
                "/dev/nvme0n1",
            ],
            capture_output=True,
            text=True,
        )

    def test_storage_geometry_widens_pkexec_timeout_and_translates_kill_eperm(self):
        command = [
            "parted",
            "--machine",
            "--script",
            "/dev/nvme0n1",
            "unit",
            "B",
            "print",
            "free",
        ]
        with (
            patch("frontend.os.geteuid", return_value=1000),
            patch("frontend.subprocess.run") as run,
        ):
            _run_privileged_parted(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.call_args.kwargs["timeout"], 75)

        def timeout_then_eperm(*_args, **_kwargs):
            try:
                raise subprocess.TimeoutExpired(["pkexec"], 75)
            except subprocess.TimeoutExpired:
                raise PermissionError(1, "Operation not permitted")

        with (
            patch("frontend.os.geteuid", return_value=1000),
            patch("frontend.subprocess.run", side_effect=timeout_then_eperm),
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                _run_privileged_parted(command, capture_output=True, text=True, timeout=30)

    def test_esp_and_resize_probes_translate_pkexec_timeout_eperm(self):
        from frontend import probe_esp_replacement, probe_partition_resize
        from installer_core.storage_inventory import (
            PartitionIdentity,
            PartitionInventory,
        )

        esp = PartitionInventory(
            identity=PartitionIdentity(
                path="/dev/sda1",
                number=1,
                partuuid="11111111-1111-1111-1111-111111111111",
                start_bytes=1024 * 1024,
                size_bytes=512 * 1024 * 1024,
            ),
            parent_disk_id="serial:test",
            partition_type="c12a7328-f81f-11d2-ba4b-00a0c93ec93b",
            filesystem_type="vfat",
            filesystem_uuid="ABCD-1234",
            filesystem_label="ESP",
            mountpoints=(),
            flags=("esp",),
        )

        def timeout_then_eperm(cmd, *_args, **kwargs):
            try:
                raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 600))
            except subprocess.TimeoutExpired:
                raise PermissionError(1, "Operation not permitted")

        with (
            patch("frontend.os.geteuid", return_value=1000),
            patch("frontend.subprocess.run", side_effect=timeout_then_eperm),
        ):
            with self.assertRaises(FrontendPlanError) as esp_err:
                probe_esp_replacement(esp)
            self.assertIn("timed out", str(esp_err.exception))
            self.assertNotIn("Operation not permitted", str(esp_err.exception))

            for fs in ("ntfs", "ext4"):
                with self.assertRaises(FrontendPlanError) as resize_err:
                    probe_partition_resize("/dev/sda2", filesystem=fs)
                self.assertIn("timed out", str(resize_err.exception))
                self.assertNotIn("Operation not permitted", str(resize_err.exception))

        # A real PermissionError without TimeoutExpired context must stay intact.
        with (
            patch("frontend.os.geteuid", return_value=1000),
            patch(
                "frontend.subprocess.run",
                side_effect=PermissionError(1, "Operation not permitted"),
            ),
        ):
            with self.assertRaisesRegex(FrontendPlanError, "Operation not permitted"):
                probe_esp_replacement(esp)
            with self.assertRaisesRegex(FrontendPlanError, "Operation not permitted"):
                probe_partition_resize("/dev/sda2", filesystem="ntfs")

    def test_storage_geometry_rejects_any_mutating_privileged_command(self):
        with patch("frontend.subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "non-read-only"):
                _run_privileged_parted(
                    [
                        "parted",
                        "--script",
                        "/dev/nvme0n1",
                        "mklabel",
                        "gpt",
                    ]
                )
        run.assert_not_called()

    def make_plan(self):
        values = state()
        disk = DiskIdentity(
            "/dev/sda", "serial:test", 64 * 1024**3, "Test", "test"
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with (
            patch("frontend.hash_password", return_value="$6$salt$hash"),
            patch(
                "frontend.probe_storage_inventory",
                return_value=inventory_for(disk),
            ),
            patch("frontend.probe_platform", return_value=platform),
        ):
            return create_install_plan(values)

    def make_guided_plan(self):
        values, _disk, inventory, platform = guided_state()
        with (
            patch("frontend.hash_password", return_value="$6$salt$hash"),
            patch(
                "frontend.probe_storage_inventory",
                return_value=inventory,
            ),
            patch("frontend.probe_platform", return_value=platform),
        ):
            return create_install_plan(values)

    def test_zero_disk_swap_crosses_frontend_boundary_for_both_modes(self):
        erase_values = state()
        erase_values["swap_size_mib"] = 0
        erase_disk = DiskIdentity(
            "/dev/sda", "serial:test", 64 * 1024**3, "Test", "test"
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with patch("frontend.hash_password", return_value="$6$salt$hash"):
            erase_plan = create_install_plan(
                erase_values,
                inventory=inventory_for(erase_disk),
                platform=platform,
            )
        self.assertEqual(erase_plan.storage.swap_size_mib, 0)

        guided_values, _disk, inventory, guided_platform = guided_state()
        guided_values["swap_size_mib"] = 0
        with patch("frontend.hash_password", return_value="$6$salt$hash"):
            guided_plan = create_install_plan(
                guided_values,
                inventory=inventory,
                platform=guided_platform,
            )
        self.assertEqual(guided_plan.storage.swap_size_mib, 0)
        self.assertNotIn(
            "swap",
            {item.name for item in guided_plan.storage.graph.partitions},
        )

    def test_reprobes_disk_hashes_password_and_clears_all_plaintext(self):
        values = state()
        cleared = []
        values["_clear_password_ui"] = lambda: cleared.append(True)
        disk = DiskIdentity(
            "/dev/sda", "serial:test", 64 * 1024**3, "Test", "test"
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with (
            patch("frontend.hash_password", return_value="$6$salt$hash"),
            patch(
                "frontend.probe_storage_inventory",
                return_value=inventory_for(disk),
            ),
            patch("frontend.probe_platform", return_value=platform),
        ):
            plan = create_install_plan(values)
        self.assertEqual(values["password"], "")
        self.assertEqual(values["password_confirmation"], "")
        self.assertNotIn("_clear_password_ui", values)
        self.assertEqual(cleared, [True])
        self.assertNotIn("plaintext-secret", repr(plan))
        self.assertEqual(plan.identity.password_hash, "$6$salt$hash")

    def test_normalizes_rfc_hostname_before_creating_the_plan(self):
        values = state()
        values["hostname"] = "TT-VIEW-71"
        disk = DiskIdentity(
            "/dev/sda", "serial:test", 64 * 1024**3, "Test", "test"
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with (
            patch("frontend.hash_password", return_value="$6$salt$hash"),
            patch(
                "frontend.probe_storage_inventory",
                return_value=inventory_for(disk),
            ),
            patch("frontend.probe_platform", return_value=platform),
        ):
            plan = create_install_plan(values)
        self.assertEqual(plan.identity.hostname, "tt-view-71")

    def test_confirmation_preview_keeps_password_until_explicit_clear(self):
        values = state()
        disk = DiskIdentity(
            "/dev/sda", "serial:test", 64 * 1024**3, "Test", "test"
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with patch("frontend.hash_password", return_value="$6$salt$hash"):
            plan = create_install_plan(
                values,
                inventory=inventory_for(disk),
                platform=platform,
                clear_passwords=False,
            )
        self.assertEqual(values["password"], "plaintext-secret")
        self.assertEqual(plan.identity.password_hash, "$6$salt$hash")

        clear_plaintext_passwords(values)
        self.assertEqual(values["password"], "")
        self.assertEqual(values["password_confirmation"], "")

    def test_rejects_mismatched_password_confirmation(self):
        values = state()
        values["password_confirmation"] = "different-secret"
        with self.assertRaisesRegex(FrontendPlanError, "do not match"):
            create_install_plan(values)
        self.assertEqual(values["password"], "")
        self.assertEqual(values["password_confirmation"], "")

    def test_empty_password_is_rejected_even_with_unsafe_options(self):
        values = state()
        values["password"] = ""
        values["password_confirmation"] = ""
        values["sudo_without_password"] = True
        values["automatic_login"] = True
        values["ssh_password_login"] = True
        with (
            patch(
                "frontend.hash_password",
                side_effect=AssertionError("must not hash an empty password"),
            ),
            self.assertRaisesRegex(FrontendPlanError, "password is required"),
        ):
            create_install_plan(values)
        self.assertEqual(values["password"], "")
        self.assertEqual(values["password_confirmation"], "")

    def test_missing_password_confirmation_is_rejected(self):
        values = state()
        values["password_confirmation"] = ""
        with self.assertRaisesRegex(FrontendPlanError, "password is required"):
            create_install_plan(values)
        self.assertEqual(values["password"], "")
        self.assertEqual(values["password_confirmation"], "")

    def test_executor_client_sends_one_plan_and_maps_json_events(self):
        class CapturingInput:
            def __init__(self):
                self.value = ""
                self.closed = False

            def write(self, value):
                self.value += value

            def close(self):
                self.closed = True

        class FakeProcess:
            def __init__(self):
                self.stdin = CapturingInput()
                self.stdout = io.StringIO(
                    '{"event":"log","message":"Preparing"}\n'
                    '{"event":"progress","step":"partition","done":2,"total":9}\n'
                    '{"event":"step-status","step":"partition",'
                    '"status":"running","message":""}\n'
                    '{"event":"step-status","step":"partition",'
                    '"status":"succeeded","message":""}\n'
                    '{"event":"complete","error":""}\n'
                )
                self.stderr = io.StringIO("")

            def wait(self):
                return 0

        process = FakeProcess()
        with (
            patch("frontend.os.geteuid", return_value=1000),
            patch("frontend.subprocess.Popen", return_value=process) as popen,
        ):
            logs = []
            progress = []
            statuses = []
            succeeded, error = ExecutorClient("/test/executor").run(
                self.make_plan(),
                logs.append,
                lambda step, done, total: progress.append((step, done, total)),
                lambda step, status, message: statuses.append(
                    (step, status, message)
                ),
            )

        command = popen.call_args.args[0]
        self.assertEqual(
            command,
            [
                "/usr/bin/sudo",
                "--non-interactive",
                "/usr/bin/systemd-inhibit",
                "--what=shutdown:sleep:idle",
                "--mode=block",
                "--why=Installing AnduinOS",
                "/test/executor",
            ],
        )
        self.assertTrue(process.stdin.closed)
        self.assertEqual(process.stdin.value.count("\n"), 1)
        self.assertNotIn("plaintext-secret", process.stdin.value)
        self.assertEqual(logs, ["Preparing"])
        self.assertEqual(progress, [("partition", 2, 9)])
        self.assertEqual(
            statuses,
            [
                ("partition", "running", ""),
                ("partition", "succeeded", ""),
            ],
        )
        self.assertTrue(succeeded)
        self.assertEqual(error, "")

    def test_root_executor_acquires_inhibitor_without_nested_sudo(self):
        class FakeProcess:
            def __init__(self):
                self.stdin = io.StringIO()
                self.stdout = io.StringIO('{"event":"complete","error":""}\n')
                self.stderr = io.StringIO("")

            def wait(self):
                return 0

        process = FakeProcess()
        process.stdin.close = lambda: None
        with (
            patch("frontend.os.geteuid", return_value=0),
            patch("frontend.subprocess.Popen", return_value=process) as popen,
        ):
            succeeded, error = ExecutorClient("/test/executor").run(
                self.make_plan(),
                lambda _message: None,
                lambda *_args: None,
            )

        self.assertTrue(succeeded)
        self.assertEqual(error, "")
        self.assertEqual(
            popen.call_args.args[0],
            [
                "/usr/bin/systemd-inhibit",
                "--what=shutdown:sleep:idle",
                "--mode=block",
                "--why=Installing AnduinOS",
                "/test/executor",
            ],
        )

    def test_native_preview_preserves_both_executor_opt_ins_across_sudo(self):
        from installer_core.destructive_test import (
            GUIDED_TEST_ENVIRONMENT,
            GUIDED_TEST_FLAG,
        )

        process = unittest.mock.Mock()
        process.stdin = io.StringIO()
        process.stdin.close = lambda: None
        process.stdout = io.StringIO('{"event":"complete","error":""}\n')
        process.stderr = io.StringIO("")
        process.wait.return_value = 0
        with (
            patch("frontend.os.geteuid", return_value=1000),
            patch("frontend.subprocess.Popen", return_value=process) as spawn,
        ):
            succeeded, error = ExecutorClient(
                "/test/executor", destructive_test=True
            ).run(self.make_plan(), lambda _message: None, lambda *_args: None)

        self.assertTrue(succeeded, error)
        command = spawn.call_args.args[0]
        self.assertEqual(command[:2], ["/usr/bin/sudo", "--non-interactive"])
        self.assertIn("/usr/bin/systemd-inhibit", command)
        self.assertEqual(command[-5:], [
            "/usr/bin/env",
            f"{GUIDED_TEST_ENVIRONMENT}=1",
            "/usr/bin/python3",
            "/usr/lib/anduinos-installer-beta/executor_cli.py",
            GUIDED_TEST_FLAG,
        ])
        self.assertNotIn("/test/executor", command)
        self.assertNotIn("plaintext-secret", " ".join(command))

    def test_development_client_never_starts_a_process(self):
        logs = []
        progress = []
        statuses = []
        with (
            patch(
                "frontend.subprocess.Popen",
                side_effect=AssertionError("must not start a process"),
            ),
            patch("frontend.time.sleep") as sleep,
        ):
            succeeded, error = DevelopmentExecutorClient().run(
                self.make_plan(),
                logs.append,
                lambda step, done, total: progress.append((step, done, total)),
                lambda step, status, message: statuses.append(
                    (step, status, message)
                ),
            )
        self.assertTrue(succeeded)
        self.assertEqual(error, "")
        self.assertTrue(progress)
        self.assertEqual(progress[-1][0], "complete")
        self.assertTrue(any("privileged executor is disabled" in item for item in logs))
        self.assertTrue(any("No disk" in item for item in logs))
        self.assertTrue(statuses)
        step_count = len(statuses) // 2
        self.assertEqual(sleep.call_args_list, [call(1)] * (4 * step_count))
        for index, message in enumerate(logs):
            if message.endswith("simulated; no command was executed"):
                self.assertEqual(logs[index + 1:index + 5],
                                 [f"sleep {second}" for second in range(4)])
        for index in range(0, len(statuses), 2):
            self.assertEqual(statuses[index][1], "running")
            self.assertEqual(statuses[index + 1][1], "succeeded")
        simulated = "\n".join(logs)
        self.assertIn("Firmware mode: UEFI", simulated)
        self.assertIn("Secure Boot: enabled", simulated)
        self.assertIn("Selected target disk: /dev/sda", simulated)
        self.assertIn("Other disks and EFI System Partitions", simulated)
        self.assertIn("[refresh-package-indexes]", simulated)
        self.assertIn("[upgrade-system]", simulated)
        self.assertIn("Target filesystem: btrfs", simulated)
        self.assertIn("[ensure-snapshots-manager]", simulated)
        self.assertIn("retain the package copied from the Live system", simulated)
        self.assertNotIn("[install-third-party-drivers]", simulated)
        step_order = [
            step for step, status, _message in statuses
            if status == "running"
        ]
        self.assertIn("configure-keyboard-layout", step_order)
        self.assertIn("install-language-packs", step_order)
        self.assertIn("install-input-method", step_order)
        self.assertLess(
            step_order.index("prepare-secure-boot"),
            step_order.index("refresh-package-indexes"),
        )

    def test_development_pipeline_honors_software_choices(self):
        values = state()
        values["install_updates"] = False
        values["install_third_party_drivers"] = True
        values["install_multimedia_codecs"] = True
        values["filesystem"] = Filesystem.EXT4.value
        disk = DiskIdentity(
            "/dev/sda", "serial:test", 64 * 1024**3, "Test", "test"
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with (
            patch("frontend.hash_password", return_value="$6$salt$hash"),
            patch(
                "frontend.probe_storage_inventory",
                return_value=inventory_for(disk),
            ),
            patch("frontend.probe_platform", return_value=platform),
        ):
            plan = create_install_plan(values)
        logs = []
        with patch("frontend.time.sleep"):
            succeeded, error = DevelopmentExecutorClient().run(
                plan, logs.append, lambda *_args: None
            )
        self.assertTrue(succeeded)
        self.assertEqual(error, "")
        simulated = "\n".join(logs)
        self.assertNotIn("[refresh-package-indexes]", simulated)
        self.assertNotIn("[upgrade-system]", simulated)
        self.assertIn("[install-third-party-drivers]", simulated)
        self.assertIn("[install-multimedia-codecs]", simulated)
        self.assertNotIn("[ensure-snapshots-manager]", simulated)
        self.assertIn("Target filesystem: ext4", simulated)
        self.assertIn("remove the live payload", simulated)

    def test_rejects_disk_that_changed_after_selection(self):
        values = state()
        replacement = DiskIdentity(
            "/dev/sda", "serial:replacement", 64 * 1024**3
        )
        with (
            patch("frontend.hash_password", return_value="$6$salt$hash"),
            patch(
                "frontend.probe_storage_inventory",
                return_value=inventory_for(replacement),
            ),
        ):
            with self.assertRaisesRegex(FrontendPlanError, "changed"):
                create_install_plan(values)
        self.assertEqual(values["password"], "")

    def test_device_path_is_only_a_display_hint(self):
        values = state()
        moved = DiskIdentity(
            "/dev/vda", "serial:test", 64 * 1024**3, "Test", "test"
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with (
            patch("frontend.hash_password", return_value="$6$salt$hash"),
            patch(
                "frontend.probe_storage_inventory",
                return_value=inventory_for(moved),
            ),
            patch("frontend.probe_platform", return_value=platform),
        ):
            plan = create_install_plan(values)
        self.assertEqual(plan.storage.disk.path, "/dev/vda")
        self.assertNotIn("/dev/", json.dumps(plan.storage.graph.to_dict()))

    def test_preprobed_snapshot_does_not_probe_again(self):
        values = state()
        disk = DiskIdentity(
            "/dev/sda", "serial:test", 64 * 1024**3, "Test", "test"
        )
        inventory = inventory_for(disk)
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with (
            patch("frontend.hash_password", return_value="$6$salt$hash"),
            patch(
                "frontend.probe_storage_inventory",
                side_effect=AssertionError("inventory was already probed"),
            ),
            patch(
                "frontend.probe_platform",
                side_effect=AssertionError("platform was already probed"),
            ),
        ):
            plan = create_install_plan(
                values,
                inventory=inventory,
                platform=platform,
            )
        self.assertEqual(plan.storage.disk.stable_id, "serial:test")

    def test_preprobed_snapshot_rejects_disappeared_target(self):
        values = state()
        replacement = DiskIdentity(
            "/dev/sda", "serial:replacement", 64 * 1024**3
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with patch("frontend.hash_password", return_value="$6$salt$hash"):
            with self.assertRaisesRegex(FrontendPlanError, "changed"):
                create_install_plan(
                    values,
                    inventory=inventory_for(replacement),
                    platform=platform,
                )

    def test_preprobed_snapshot_rejects_changed_capacity(self):
        values = state()
        resized = DiskIdentity(
            "/dev/sda", "serial:test", 128 * 1024**3, "Test", "test"
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with patch("frontend.hash_password", return_value="$6$salt$hash"):
            with self.assertRaisesRegex(FrontendPlanError, "changed"):
                create_install_plan(
                    values,
                    inventory=inventory_for(resized),
                    platform=platform,
                )

    def test_preprobed_snapshot_rejects_changed_topology(self):
        values = state()
        values["disk_topology_digest"] = "1" * 64
        disk = DiskIdentity(
            "/dev/sda", "serial:test", 64 * 1024**3, "Test", "test"
        )
        platform = PlatformProbe(
            Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
        )
        with patch("frontend.hash_password", return_value="$6$salt$hash"):
            with self.assertRaisesRegex(FrontendPlanError, "topology changed"):
                create_install_plan(
                    values,
                    inventory=inventory_for(disk),
                    platform=platform,
                )

    def test_target_change_clears_topology_dependent_storage_choices(self):
        values, _disk, inventory, platform = guided_state()
        values["storage_strategy"] = StorageStrategy.ADVANCED.value
        values["guided_extent_id"] = "stale-extent"
        values["guided_esp_partuuid"] = "stale-esp"
        values["disk_topology_digest"] = "0" * 64
        choice = build_storage_workflow(inventory, platform).disks[0]

        self.assertTrue(bind_storage_target(values, choice))
        self.assertEqual(values["storage_strategy"], "")
        self.assertEqual(values["guided_extent_id"], "")
        self.assertEqual(values["guided_esp_partuuid"], "")
        self.assertEqual(
            values["disk_topology_digest"], choice.disk.topology_digest
        )
        self.assertTrue(values["disk_erase_available"])

    def test_same_target_preserves_strategy_until_topology_changes(self):
        values, _disk, inventory, platform = guided_state()
        choice = build_storage_workflow(inventory, platform).disks[0]
        bind_storage_target(values, choice)
        apply_storage_strategy(
            values, StorageStrategy.ADVANCED
        )
        self.assertFalse(bind_storage_target(values, choice))
        self.assertEqual(
            values["storage_strategy"],
            StorageStrategy.ADVANCED.value,
        )

        changed = replace(
            choice,
            disk=replace(choice.disk, topology_digest="1" * 64),
        )
        self.assertTrue(bind_storage_target(values, changed))
        self.assertEqual(values["storage_strategy"], "")

    def test_storage_strategy_maps_to_mode_and_filesystem(self):
        values = state()
        values["guided_extent_id"] = "old"
        apply_storage_strategy(values, StorageStrategy.ERASE_EXT4)
        self.assertEqual(values["storage_mode"], "erase-disk")
        self.assertEqual(values["filesystem"], "ext4")
        self.assertEqual(values["guided_extent_id"], "")

        apply_storage_strategy(
            values, StorageStrategy.ADVANCED
        )
        self.assertEqual(values["storage_mode"], "manual")
        self.assertEqual(values["filesystem"], "btrfs")

        values["filesystem"] = Filesystem.EXT4.value
        apply_storage_strategy(values, StorageStrategy.ADVANCED)
        self.assertEqual(values["filesystem"], "ext4")

        clear_storage_target(values)
        self.assertEqual(values["disk_stable_id"], "")
        self.assertEqual(values["storage_strategy"], "")
        self.assertFalse(values["disk_erase_available"])

    def test_guided_state_builds_from_a_fresh_topology_probe(self):
        values, _disk, inventory, platform = guided_state()
        old_preview = values["guided_storage_preview_model"]
        with (
            patch("frontend.hash_password", return_value="$6$salt$hash"),
            patch("frontend.probe_storage_inventory", return_value=inventory),
            patch("frontend.probe_platform", return_value=platform),
        ):
            plan = create_install_plan(values)
        self.assertIs(plan.storage.mode, InstallMode.GUIDED_COEXISTENCE)
        self.assertEqual(plan.storage.graph, old_preview.graph)
        self.assertIsNot(values["guided_storage_preview_model"], old_preview)
        self.assertEqual(values["password"], "")
        self.assertEqual(values["password_confirmation"], "")

    def test_guided_state_rejects_a_changed_free_extent(self):
        values, disk, _inventory, platform = guided_state()
        changed = replace(disk, free_extents=())
        inventory = StorageInventory((changed,), "f" * 64)
        with (
            patch("frontend.hash_password", return_value="$6$salt$hash"),
            patch("frontend.probe_storage_inventory", return_value=inventory),
            patch("frontend.probe_platform", return_value=platform),
        ):
            with self.assertRaisesRegex(
                FrontendPlanError, "unallocated space or EFI partition changed"
            ):
                create_install_plan(values)

    def test_executor_client_starts_public_helper_for_guided_plan(self):
        class FakeProcess:
            def __init__(self):
                self.stdin = io.StringIO()
                self.stdout = io.StringIO(
                    '{"event":"complete","error":""}\n'
                )
                self.stderr = io.StringIO("")

            def wait(self):
                return 0

        process = FakeProcess()
        process.stdin.close = lambda: None
        with patch("frontend.subprocess.Popen", return_value=process) as popen:
            succeeded, error = ExecutorClient("/test/executor").run(
                self.make_guided_plan(),
                lambda _message: None,
                lambda *_args: None,
            )
        self.assertTrue(succeeded)
        self.assertEqual(error, "")
        popen.assert_called_once()


class DiskCredentialWizardTests(unittest.TestCase):
    def test_native_preview_requires_the_existing_vm_marker_and_virtualization(self):
        from frontend import disposable_encryption_preview
        from installer_core.destructive_test import GUIDED_TEST_ENVIRONMENT

        with (
            patch.dict("os.environ", {}, clear=True),
            patch("frontend.detect_virtualization") as probe,
        ):
            self.assertFalse(disposable_encryption_preview())
            probe.assert_not_called()

        for virtualization, expected in (
            ("kvm", True), ("qemu", True), ("", False), ("docker", False)
        ):
            with (
                self.subTest(virtualization=virtualization),
                patch.dict("os.environ", {GUIDED_TEST_ENVIRONMENT: "1"}),
                patch("frontend.detect_virtualization", return_value=virtualization),
            ):
                self.assertEqual(disposable_encryption_preview(), expected)

    def test_native_preview_builds_a_real_encrypted_plan_without_simulation(self):
        from installer_core.model import EncryptionMode

        values = self.encrypted_state()
        values.update(development_mode=False, _encryption_preview=True, has_pro_entitlement=True)
        self.assertIs(self.make_plan(values).storage.encryption, EncryptionMode.LUKS2)

    def encrypted_state(self):
        values = state()
        values.update(development_mode=True, has_pro_entitlement=True, disk_password="disk-example-only",
                      disk_password_confirmation="disk-example-only",
                      disk_recovery_key="bcdefghjknprstuv" * 3, disk_recovery_key_saved=True,
                      swap_encryption="plain")
        return values

    def make_plan(self, values, **kwargs):
        disk = DiskIdentity("/dev/sda", "serial:test", 64 * 1024**3, "Test", "test")
        platform = PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED)
        with patch("frontend.hash_password", return_value="$6$salt$hash"):
            return create_install_plan(values, inventory=inventory_for(disk),
                                       platform=platform, **kwargs)

    def test_encrypted_choices_keep_secrets_out_of_plan_and_preserve_plain_swap(self):
        from installer_core.model import EncryptionMode, SwapEncryption
        values = self.encrypted_state()
        secrets = (values["disk_password"], values["disk_recovery_key"])
        plan = self.make_plan(values)
        self.assertIs(plan.storage.encryption, EncryptionMode.LUKS2)
        self.assertIs(plan.swap.encryption, SwapEncryption.PLAIN)
        serialized = json.dumps(plan.to_dict())
        for secret in secrets:
            self.assertNotIn(secret, serialized)
        for key in ("disk_password", "disk_password_confirmation", "disk_recovery_key"):
            self.assertEqual(values[key], "")

    def test_ext4_and_btrfs_share_the_same_opt_in_encryption_policy(self):
        from installer_core.model import EncryptionMode
        for filesystem in ("ext4", "btrfs"):
            with self.subTest(filesystem=filesystem):
                values = self.encrypted_state()
                values["filesystem"] = filesystem
                plan = self.make_plan(values)
                self.assertIs(plan.storage.encryption, EncryptionMode.LUKS2)
                self.assertEqual(plan.storage.filesystem.value, filesystem)

    def test_bios_cannot_accept_disk_credentials(self):
        values = self.encrypted_state()
        disk = DiskIdentity("/dev/sda", "serial:test", 64 * 1024**3, "Test", "test")
        with patch("frontend.hash_password", return_value="$6$salt$hash"):
            with self.assertRaisesRegex(FrontendPlanError, "requires UEFI"):
                create_install_plan(
                    values, inventory=inventory_for(disk),
                    platform=PlatformProbe(Architecture.AMD64, Firmware.BIOS, SecureBoot.DISABLED),
                )
        self.assertEqual(values["disk_password"], "")
        self.assertEqual(values["disk_recovery_key"], "")

    def test_confirmation_cancellation_keeps_editable_credentials(self):
        values = self.encrypted_state()
        self.make_plan(values, clear_passwords=False)
        self.assertEqual(values["disk_password"], "disk-example-only")
        self.assertEqual(values["disk_recovery_key"], "bcdefghjknprstuv" * 3)
        self.assertTrue(values["disk_recovery_key_saved"])

    def test_invalid_or_unacknowledged_disk_credentials_never_become_plain_installation(self):
        for updates in ({"disk_password_confirmation": "different"},
                        {"disk_recovery_key_saved": False},
                        {"has_pro_entitlement": False},
                        {"disk_password": "short", "disk_password_confirmation": "short"}):
            with self.subTest(updates=updates):
                values = self.encrypted_state()
                values.update(updates)
                with self.assertRaises((ValueError, FrontendPlanError)):
                    self.make_plan(values)

    def test_first_box_surfaces_unmappable_and_non_ascii_before_mismatch(self):
        from frontend import prepare_encryption_credentials
        from installer_core.encryption import UnmappablePassphraseError

        de_values = self.encrypted_state()
        de_values.update(keyboard="de", keyboard_variant="",
                         disk_password="Pass<", disk_password_confirmation="")
        with self.assertRaises(UnmappablePassphraseError) as err:
            prepare_encryption_credentials(de_values)
        self.assertEqual(err.exception.unmappable_chars, ("<",))

        ru_values = self.encrypted_state()
        ru_values.update(keyboard="ru", keyboard_variant="",
                         disk_password="привет123", disk_password_confirmation="")
        with self.assertRaisesRegex(ValueError, "printable ASCII"):
            prepare_encryption_credentials(ru_values)

    def test_plain_empty_inputs_preserve_default_policy(self):
        from installer_core.model import EncryptionMode, SwapEncryption
        plan = self.make_plan(state())
        self.assertIs(plan.storage.encryption, EncryptionMode.NONE)
        self.assertIs(plan.swap.encryption, SwapEncryption.AUTO)

    def test_new_target_or_strategy_invalidates_saved_key_and_visible_entries(self):
        values = self.encrypted_state()
        cleared = []
        values["_clear_disk_password_ui"] = lambda: cleared.append(True)
        apply_storage_strategy(values, StorageStrategy.ADVANCED)
        self.assertEqual(cleared, [True])
        self.assertFalse(values["disk_recovery_key_saved"])
        self.assertEqual(values["disk_recovery_key"], "")

    def test_executor_transports_credentials_on_separate_private_line_then_clears(self):
        from installer_core.encryption import EncryptionCredentials
        values = self.encrypted_state()
        plan = self.make_plan(values, clear_passwords=False)
        credential = EncryptionCredentials("disk-example-only", "bcdefghjknprstuv" * 3)
        stream = io.StringIO()
        stream.close = lambda: None
        class Process:
            stdin = stream
            stdout = io.StringIO('{"event":"complete","error":""}\n')
            stderr = io.StringIO("")
            def wait(self):
                return 0
        logs = []
        with patch("frontend.subprocess.Popen", return_value=Process()) as spawn:
            ok, error = ExecutorClient("/test/executor").run(
                plan, logs.append, lambda *_args: None,
                encryption_credentials=credential)
        self.assertTrue(ok, error)
        lines = stream.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertNotIn("passphrase", json.loads(lines[0]))
        self.assertEqual(json.loads(lines[1]), {
            "passphrase": "disk-example-only", "recovery_key": "bcdefghjknprstuv" * 3})
        self.assertNotIn("disk-example-only", str(spawn.call_args))
        self.assertNotIn("bcdefghjknprstuv" * 3, "\n".join(logs))
        self.assertEqual(credential.passphrase, "")
        self.assertEqual(credential.recovery_key, "")

    def test_missing_credentials_fail_before_starting_helper(self):
        plan = self.make_plan(self.encrypted_state())
        with patch("frontend.subprocess.Popen") as spawn:
            ok, _error = ExecutorClient("/test/executor").run(
                plan, lambda *_args: None, lambda *_args: None)
        self.assertFalse(ok)
        spawn.assert_not_called()

    def test_pages_never_calls_install_plan_properties_as_methods(self):
        import ast
        from pathlib import Path
        from installer_core.model import InstallPlan

        plan_properties = {
            name
            for name, attr in vars(InstallPlan).items()
            if isinstance(attr, property)
        }
        self.assertIn("recovery_enabled", plan_properties)
        pages_path = Path(__file__).resolve().parents[1] / "src" / "pages.py"
        tree = ast.parse(pages_path.read_text(encoding="utf-8"))
        bad_calls = [
            f"{node.lineno}:{node.func.attr}()"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in plan_properties
        ]
        self.assertEqual(bad_calls, [])
