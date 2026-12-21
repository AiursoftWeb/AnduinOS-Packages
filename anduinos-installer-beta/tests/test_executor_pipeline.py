from installer_core.validation import ExecutionPolicy
import unittest
from unittest.mock import patch

from helpers import valid_plan as _valid_plan


def valid_plan(**kwargs):
    kwargs.setdefault("include_recovery", kwargs.get("filesystem", "btrfs") == "btrfs")
    return _valid_plan(**kwargs)
from installer_core.executor import (
    InstallerExecutor,
    describe_installation_pipeline,
)
from test_guided_storage_graph import guided_plan


class CapturingStepRunner:
    captured = ()

    def __init__(self, steps, _progress, _status):
        type(self).captured = tuple(step.id for step in steps)

    def run(self, _context):
        return object()


class ExecutorPipelineTests(unittest.TestCase):
    def test_guided_pipeline_is_available_under_default_beta_policy(self):
        plan, _inventory = guided_plan()
        with patch("installer_core.executor.StepRunner", CapturingStepRunner):
            InstallerExecutor(lambda _message: None, execution_policy=ExecutionPolicy.PRO).run(plan)
        self.assertIn("prepare-storage", CapturingStepRunner.captured)
        self.assertIn("install-bootloader", CapturingStepRunner.captured)

    def test_software_and_secure_boot_order_is_fixed(self):
        with patch("installer_core.executor.StepRunner", CapturingStepRunner):
            InstallerExecutor(lambda _message: None, execution_policy=ExecutionPolicy.PRO).run(valid_plan())
        pipeline = CapturingStepRunner.captured
        self.assertEqual(
            pipeline[:4],
            (
                "detect-boot-environment",
                "detect-network-connectivity",
                "verify-target-disk",
                "check-installation-media",
            ),
        )
        expected = (
            "check-installation-media",
            "prepare-storage",
            "mount-target",
            "copy-system",
            "migrate-wifi-connection",
            "configure-keyboard-layout",
            "recheck-network-connectivity",
            "select-fastest-apt-mirror",
            "prepare-secure-boot",
            "install-language-packs",
            "install-input-method",
            "configure-system",
            "configure-gamemode",
            "refresh-package-indexes",
            "upgrade-system",
            "ensure-snapshots-manager",
            "provision-remote-access",
            "deploy-recovery-environment",
            "verify-dkms-signatures",
            "install-bootloader",
            "enroll-secure-boot",
            "check-other-disk-systems",
            "check-linux-systems",
            "create-factory-snapshot",
        )
        positions = tuple(pipeline.index(step) for step in expected)
        self.assertEqual(positions, tuple(sorted(positions)))
        self.assertLess(
            pipeline.index("migrate-wifi-connection"),
            pipeline.index("configure-storage"),
        )
        self.assertLess(
            pipeline.index("enter-chroot"),
            pipeline.index("remove-live-packages"),
        )
        self.assertLess(
            pipeline.index("remove-live-packages"),
            pipeline.index("configure-keyboard-layout"),
        )
        self.assertLess(
            pipeline.index("remove-live-packages"),
            pipeline.index("install-bootloader"),
        )
        self.assertNotIn("install-third-party-drivers", pipeline)
        described = tuple(
            step_id
            for step_id, _weight in describe_installation_pipeline(
                valid_plan(), execution_policy=ExecutionPolicy.PRO
            )
        )
        self.assertEqual(described, pipeline)

    def test_optional_driver_step_is_only_present_when_selected(self):
        plan = valid_plan(install_third_party_drivers=True)
        with patch("installer_core.executor.StepRunner", CapturingStepRunner):
            InstallerExecutor(lambda _message: None, execution_policy=ExecutionPolicy.PRO).run(plan)
        self.assertIn(
            "install-third-party-drivers", CapturingStepRunner.captured
        )
        pipeline = CapturingStepRunner.captured
        self.assertLess(
            pipeline.index("prepare-secure-boot"),
            pipeline.index("install-third-party-drivers"),
        )
        self.assertLess(
            pipeline.index("install-third-party-drivers"),
            pipeline.index("verify-dkms-signatures"),
        )

    def test_optional_multimedia_step_is_only_present_when_selected(self):
        plan = valid_plan(install_multimedia_codecs=True)
        with patch("installer_core.executor.StepRunner", CapturingStepRunner):
            InstallerExecutor(lambda _message: None, execution_policy=ExecutionPolicy.PRO).run(plan)
        pipeline = CapturingStepRunner.captured
        self.assertIn("install-multimedia-codecs", pipeline)
        self.assertLess(
            pipeline.index("upgrade-system"),
            pipeline.index("install-multimedia-codecs"),
        )
        self.assertLess(
            pipeline.index("install-multimedia-codecs"),
            pipeline.index("provision-remote-access"),
        )

        with patch("installer_core.executor.StepRunner", CapturingStepRunner):
            InstallerExecutor(lambda _message: None, execution_policy=ExecutionPolicy.PRO).run(valid_plan())
        self.assertNotIn(
            "install-multimedia-codecs", CapturingStepRunner.captured
        )

    def test_snapshots_manager_step_is_only_present_for_btrfs(self):
        from installer_core.model import Filesystem

        with patch("installer_core.executor.StepRunner", CapturingStepRunner):
            InstallerExecutor(lambda _message: None, execution_policy=ExecutionPolicy.PRO).run(
                valid_plan(filesystem=Filesystem.EXT4)
            )
        self.assertNotIn(
            "ensure-snapshots-manager",
            CapturingStepRunner.captured,
        )
        self.assertNotIn(
            "create-factory-snapshot",
            CapturingStepRunner.captured,
        )

        with patch("installer_core.executor.StepRunner", CapturingStepRunner):
            InstallerExecutor(lambda _message: None, execution_policy=ExecutionPolicy.PRO).run(valid_plan())
        self.assertIn(
            "ensure-snapshots-manager",
            CapturingStepRunner.captured,
        )
        self.assertIn(
            "create-factory-snapshot",
            CapturingStepRunner.captured,
        )
        self.assertLess(
            CapturingStepRunner.captured.index("ensure-snapshots-manager"),
            CapturingStepRunner.captured.index("create-factory-snapshot"),
        )
        self.assertLess(
            CapturingStepRunner.captured.index("create-factory-snapshot"),
            CapturingStepRunner.captured.index("leave-chroot"),
        )

    def test_other_disk_system_check_is_uefi_only_and_near_the_end(self):
        with patch("installer_core.executor.StepRunner", CapturingStepRunner):
            InstallerExecutor(lambda _message: None, execution_policy=ExecutionPolicy.PRO).run(valid_plan())
        pipeline = CapturingStepRunner.captured
        self.assertLess(
            pipeline.index("enroll-secure-boot"),
            pipeline.index("check-other-disk-systems"),
        )
        self.assertLess(
            pipeline.index("check-other-disk-systems"),
            pipeline.index("leave-chroot"),
        )

        from installer_core.model import Firmware, SecureBoot

        bios_plan = valid_plan(
            firmware=Firmware.BIOS,
            secure_boot=SecureBoot.NOT_APPLICABLE,
        )
        with patch("installer_core.executor.StepRunner", CapturingStepRunner):
            InstallerExecutor(lambda _message: None, execution_policy=ExecutionPolicy.PRO).run(bios_plan)
        self.assertNotIn(
            "check-other-disk-systems", CapturingStepRunner.captured
        )
