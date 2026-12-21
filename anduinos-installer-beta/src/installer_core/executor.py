"""Composition root for the new privileged installer backend."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from .china_mirrors import SwitchChinaSourcesStep
from .command import CommandRunner
from .display_compatibility import (
    intel_graphics_visible,
    intel_integrated_graphics_visible,
)
from .encryption import EncryptionCredentials
from .chroot_env import EnterChrootStep, LeaveChrootStep
from .bootloader import (
    CreateFallbackBootChainStep,
    InstallBootloaderStep,
    PrepareDisplayCompatibilityStep,
)
from .secure_boot import (
    EnrollSecureBootStep,
    PrepareSecureBootStep,
    VerifyDkmsSignaturesStep,
)
from .software import (
    InstallIntelMediaStep,
    InstallMultimediaCodecsStep,
    InstallProPackagesStep,
    InstallThirdPartyDriversStep,
    RefreshPackageIndexesStep,
    UpgradeSystemStep,
)
from .execution_steps import (
    CheckInstallationMediaStep,
    CopySystemStep,
    DetectBootEnvironmentStep,
    UnmountTargetStep,
    VerifyTargetDiskStep,
)
from .language_support import InstallLanguagePacksStep
from .live_cleanup import RemoveLivePackagesStep
from .mirrors import SelectFastestAptMirrorStep
from .network import DetectNetworkConnectivityStep, RecheckNetworkConnectivityStep
from .model import Architecture, Filesystem, Firmware, InstallMode, InstallPlan
from .other_systems import CheckOtherDiskSystemsStep
from .linux_systems import CheckLinuxSystemsStep
from .regional_config import ConfigureKeyboardStep, InstallInputMethodStep
from .remote_access import ProvisionRemoteAccessStep
from .steps import (
    InstallContext,
    InstallResult,
    InstallStep,
    StepRunner,
    StepStatus,
)
from .storage_steps import MountTargetStep, PrepareStorageStep
from .pro_activation import ActivateProLicenseStep
from .system_config import ConfigureGameModeStep, ConfigureSystemStep
from .target_config import ConfigureStorageStep
from .snapshots_manager import (
    DeployRecoveryEnvironmentStep,
    CreateFactorySnapshotStep,
    EnsureSnapshotsManagerStep,
)
from .wifi_migration import MigrateWifiConnectionStep
from .validation import ExecutionPolicy, validate_plan_for_execution


class InstallerExecutor:
    """Execute the fixed release-one pipeline for an immutable plan."""

    def __init__(
        self,
        log: Callable[[str], None],
        progress: Callable[[str, int, int], None] | None = None,
        status: Callable[[str, StepStatus, str], None] | None = None,
        *,
        target: Path = Path("/target"),
        runner: CommandRunner | None = None,
        execution_policy: ExecutionPolicy = ExecutionPolicy.RELEASE,
    ):
        self.log = log
        self.progress = progress
        self.status = status
        self.target = target
        self.runner = runner or CommandRunner(log)
        self.execution_policy = execution_policy

    def run(
        self, plan: InstallPlan, *,
        encryption_credentials: EncryptionCredentials | None = None,
        signed_license: dict[str, str] | None = None,
        pro_activation_code: str | None = None,
    ) -> InstallResult:
        context = None
        try:
            validate_plan_for_execution(plan, self.execution_policy)
            context = InstallContext(
                plan,
                self.log,
                execution_policy=self.execution_policy,
                encryption_credentials=encryption_credentials,
                signed_license=signed_license,
                pro_activation_code=pro_activation_code,
            )
            steps = self.build_steps(plan)
            return StepRunner(steps, self.progress, self.status).run(context)
        finally:
            if encryption_credentials is not None:
                encryption_credentials.clear()
            if context is not None:
                context.encryption_credentials = None
                context.signed_license = None
                context.pro_activation_code = None

    def build_steps(self, plan: InstallPlan) -> list[InstallStep]:
        """Build the canonical ordered pipeline without executing it."""

        steps: list[InstallStep] = [
            DetectBootEnvironmentStep(self.runner),
            DetectNetworkConnectivityStep(),
            VerifyTargetDiskStep(self.runner),
            CheckInstallationMediaStep(self.runner),
            PrepareStorageStep(self.runner, target=self.target),
            MountTargetStep(self.runner, target=self.target),
            CopySystemStep(self.runner),
            MigrateWifiConnectionStep(self.runner),
            ConfigureStorageStep(self.runner),
            EnterChrootStep(self.runner, target=self.target),
            RemoveLivePackagesStep(self.runner),
            ConfigureKeyboardStep(),
            RecheckNetworkConnectivityStep(),
            SelectFastestAptMirrorStep(),
            # Establish the target-owned DKMS key before any package operation
            # can build kernel modules. Never let an upgrade inherit the
            # copied Live image's signing identity.
            PrepareSecureBootStep(self.runner),
        ]
        if plan.software.download_from_china:
            steps.append(SwitchChinaSourcesStep(self.runner))
        steps.extend((
            InstallLanguagePacksStep(self.runner),
            InstallInputMethodStep(self.runner),
        ))
        steps.append(ConfigureSystemStep(self.runner))
        steps.append(ConfigureGameModeStep(self.runner))
        if self.execution_policy in (
            ExecutionPolicy.PRO,
            ExecutionPolicy.GUIDED_DESTRUCTIVE_TEST_PRO,
        ):
            steps.append(ActivateProLicenseStep())
            steps.append(InstallProPackagesStep(self.runner))
        if plan.software.install_updates:
            steps.extend(
                (
                    RefreshPackageIndexesStep(self.runner),
                    UpgradeSystemStep(self.runner),
                )
            )
        if plan.software.install_multimedia_codecs:
            steps.append(InstallMultimediaCodecsStep(self.runner))
        if (
            plan.software.install_third_party_drivers
            and plan.platform.architecture is Architecture.AMD64
            and intel_graphics_visible()
        ):
            steps.append(InstallIntelMediaStep(self.runner))
        if plan.storage.filesystem is Filesystem.BTRFS:
            steps.append(EnsureSnapshotsManagerStep(self.runner))
        if plan.software.install_third_party_drivers:
            steps.append(InstallThirdPartyDriversStep(self.runner))
        # Run after every target package transaction. This gives the installed
        # machine fresh SSH host identity and reapplies the package-owned,
        # default-off remote-access policy as the final network-service state.
        steps.append(ProvisionRemoteAccessStep(self.runner))
        if plan.recovery_enabled:
            steps.append(DeployRecoveryEnvironmentStep(self.runner))
        steps.append(VerifyDkmsSignaturesStep(self.runner))
        if intel_integrated_graphics_visible():
            steps.append(PrepareDisplayCompatibilityStep())
        steps.append(InstallBootloaderStep(self.runner))
        if plan.platform.firmware is Firmware.UEFI and plan.boot.install_fallback_path:
            steps.append(CreateFallbackBootChainStep(self.runner))
        steps.append(EnrollSecureBootStep(self.runner))
        if plan.platform.firmware is Firmware.UEFI:
            steps.append(CheckOtherDiskSystemsStep(self.runner))
            steps.append(CheckLinuxSystemsStep(self.runner))
        if plan.storage.filesystem is Filesystem.BTRFS:
            steps.append(CreateFactorySnapshotStep(self.runner))
        steps.extend(
            (
                LeaveChrootStep(self.runner),
                UnmountTargetStep(self.runner),
            )
        )
        return steps


def describe_installation_pipeline(
    plan: InstallPlan,
    *,
    execution_policy: ExecutionPolicy = ExecutionPolicy.RELEASE,
) -> tuple[tuple[str, int], ...]:
    """Return the production step IDs and weights for UI simulation."""

    executor = InstallerExecutor(
        lambda _message: None,
        execution_policy=execution_policy,
    )
    return tuple(
        (step.id, max(1, step.progress_weight))
        for step in executor.build_steps(plan)
    )
