import tempfile
import unittest
from itertools import product
from pathlib import Path
import subprocess
from unittest.mock import Mock, patch

from fakes import FakeRunner
from helpers import valid_plan
from installer_core.software import (
    INTEL_MEDIA_PACKAGES,
    MULTIMEDIA_CODECS_PACKAGE,
    InstallIntelMediaStep,
    InstallMultimediaCodecsStep,
    InstallThirdPartyDriversStep,
    RefreshPackageIndexesStep,
    UpgradeSystemStep,
)
from installer_core.command import CommandError
from installer_core.executor import InstallerExecutor
from installer_core.model import Architecture
from installer_core.steps import InstallContext, StepSkipped, StepWarning


def context_for(target: Path, *, updates: bool = True) -> InstallContext:
    return InstallContext(
        valid_plan(install_updates=updates),
        lambda _message: None,
        {"target": target, "chroot_environment_ready": True},
    )


def prepare_apt(target: Path) -> None:
    apt_get = target / "usr/bin/apt-get"
    apt_get.parent.mkdir(parents=True, exist_ok=True)
    apt_get.touch()


class CodecInstallRunner(FakeRunner):
    """Report the codec metapackage missing once, then installed."""

    def __init__(self):
        super().__init__()
        self.codec_queries = 0

    def run(self, command, **kwargs):
        command = tuple(command)
        if "dpkg-query" in command and command[-1] == MULTIMEDIA_CODECS_PACKAGE:
            self.commands.append((command, kwargs))
            self.codec_queries += 1
            if self.codec_queries == 1:
                return subprocess.CompletedProcess(command, 1, "", "missing")
            return subprocess.CompletedProcess(command, 0, "ii ", "")
        return super().run(command, **kwargs)


class PackageUpdateTests(unittest.TestCase):
    def test_intel_media_requires_third_party_drivers_and_an_amd64_intel_gpu(self):
        for arch, intel, drivers, codecs in product(Architecture, (False, True), (False, True), (False, True)):
            plan = valid_plan(
                architecture=arch, install_third_party_drivers=drivers, install_multimedia_codecs=codecs,
            )
            with (
                self.subTest(arch=arch, intel=intel, drivers=drivers, codecs=codecs),
                patch("installer_core.executor.intel_graphics_visible", return_value=intel),
                patch("installer_core.executor.intel_integrated_graphics_visible", return_value=False),
            ):
                steps = [step.id for step in InstallerExecutor(Mock()).build_steps(plan)]
                expected = arch is Architecture.AMD64 and intel and drivers
                self.assertEqual("install-intel-media" in steps, expected)
                self.assertEqual("install-multimedia-codecs" in steps, codecs)
                self.assertNotIn("prepare-display-compatibility", steps)
                if expected:
                    self.assertLess(
                        steps.index("install-intel-media"),
                        steps.index("install-third-party-drivers"),
                    )

    def test_intel_media_reuses_indexes_and_only_installs_missing_video_packages(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            runner = FakeRunner()
            context = context_for(target)
            context.values["package_indexes_refreshed"] = True
            with patch("installer_core.software._package_is_installed", side_effect=(True, False, True, True)):
                step = InstallIntelMediaStep(runner)
                step.execute(context)
                step.verify(context)
            commands = [command for command, _ in runner.commands]
            self.assertEqual(len(commands), 2)
            self.assertTrue(all(command[-2:] == ("install", INTEL_MEDIA_PACKAGES[1]) for command in commands))
            self.assertTrue(all("--no-remove" in command for command in commands))
            self.assertIn("--download-only", commands[0])
            self.assertIn("--no-download", commands[1])

    def test_intel_media_failures_preserve_optional_install_and_package_health(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            runner = FakeRunner()
            context = context_for(target)
            context.values.update(network_online=False, package_indexes_refreshed=True)
            step = InstallIntelMediaStep(runner)
            with patch("installer_core.software._package_is_installed", return_value=False):
                with self.assertRaisesRegex(StepWarning, "offline"):
                    step.execute(context)
                self.assertEqual(runner.commands, [])
                context.values["network_online"] = True
                with patch("installer_core.software.install_target_packages", side_effect=CommandError("APT failed")):
                    with self.assertRaisesRegex(StepWarning, "Could not download or install"):
                        step.execute(context)
                    with patch("installer_core.software._package_state_is_consistent", return_value=False):
                        with self.assertRaisesRegex(CommandError, "inconsistent"):
                            step.execute(context)

    def test_intel_media_skips_a_package_requiring_removals_and_installs_the_other(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            runner = FakeRunner()
            context = context_for(target)
            context.values["package_indexes_refreshed"] = True
            refused = subprocess.CompletedProcess([], 100, "", "Packages need to be removed")
            installed = subprocess.CompletedProcess([], 0, "", "")
            with (
                patch("installer_core.software._package_is_installed", return_value=False),
                patch("installer_core.software.install_target_packages", side_effect=(refused, installed)) as install,
            ):
                with self.assertRaisesRegex(StepWarning, INTEL_MEDIA_PACKAGES[0]):
                    InstallIntelMediaStep(runner).execute(context)
            self.assertEqual(
                [(call.args[2], call.kwargs) for call in install.call_args_list],
                [((package,), {"no_remove": True}) for package in INTEL_MEDIA_PACKAGES],
            )

    def test_selected_multimedia_formats_install_one_owned_metapackage(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            runner = CodecInstallRunner()
            context = InstallContext(
                valid_plan(install_multimedia_codecs=True),
                lambda _message: None,
                {
                    "target": target,
                    "chroot_environment_ready": True,
                    "network_online": True,
                },
            )
            step = InstallMultimediaCodecsStep(runner)
            step.execute(context)
            step.verify(context)

        self.assertTrue(context.values["multimedia_codecs_installed"])
        install_commands = [
            command
            for command, _kwargs in runner.commands
            if command[-2:] == ("install", MULTIMEDIA_CODECS_PACKAGE)
        ]
        self.assertEqual(len(install_commands), 2)
        self.assertIn("--download-only", install_commands[0])
        self.assertIn("--no-download", install_commands[1])
        self.assertIn("--no-install-recommends", install_commands[0])
        self.assertTrue(context.values["package_indexes_refreshed"])

    def test_unselected_multimedia_formats_do_not_probe_or_run_apt(self):
        runner = FakeRunner()
        context = InstallContext(
            valid_plan(install_multimedia_codecs=False),
            lambda _message: None,
        )
        with self.assertRaisesRegex(StepSkipped, "not selected"):
            InstallMultimediaCodecsStep(runner).execute(context)
        self.assertEqual(runner.commands, [])

    def test_selected_multimedia_formats_warn_without_network(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            runner = FakeRunner()
            context = InstallContext(
                valid_plan(install_multimedia_codecs=True),
                lambda _message: None,
                {
                    "target": target,
                    "chroot_environment_ready": True,
                    "network_online": False,
                },
            )
            with self.assertRaisesRegex(StepWarning, "offline"):
                InstallMultimediaCodecsStep(runner).execute(context)

        self.assertEqual(len(runner.commands), 1)
        self.assertIn("dpkg-query", runner.commands[0][0])
        self.assertFalse(
            any("apt-get" in command for command, _kwargs in runner.commands)
        )

    def test_clean_multimedia_download_failure_is_only_a_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            runner = CodecInstallRunner()
            context = InstallContext(
                valid_plan(install_multimedia_codecs=True),
                lambda _message: None,
                {
                    "target": target,
                    "chroot_environment_ready": True,
                    "network_online": True,
                    "package_indexes_refreshed": True,
                },
            )
            install = (
                "chroot",
                str(target),
                "/usr/bin/env",
                "DEBIAN_FRONTEND=noninteractive",
                "LC_ALL=C",
                "apt-get",
                "--yes",
                "--no-install-recommends",
                "-o",
                "Acquire::Retries=1",
                "-o",
                "Acquire::http::Timeout=15",
                "-o",
                "Acquire::https::Timeout=15",
                "--download-only",
                "install",
                MULTIMEDIA_CODECS_PACKAGE,
            )
            runner.outputs[install] = ("", "download failed", 100)
            with self.assertRaisesRegex(StepWarning, "Could not download"):
                InstallMultimediaCodecsStep(runner).execute(context)

        self.assertFalse(context.values["multimedia_codecs_installed"])
        self.assertTrue(
            any(command[-2:] == ("apt-get", "check") for command, _ in runner.commands)
        )

    def test_inconsistent_multimedia_failure_remains_fatal(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            runner = CodecInstallRunner()
            context = InstallContext(
                valid_plan(install_multimedia_codecs=True),
                lambda _message: None,
                {
                    "target": target,
                    "chroot_environment_ready": True,
                    "network_online": True,
                    "package_indexes_refreshed": True,
                },
            )
            install = (
                "chroot",
                str(target),
                "/usr/bin/env",
                "DEBIAN_FRONTEND=noninteractive",
                "LC_ALL=C",
                "apt-get",
                "--yes",
                "--no-install-recommends",
                "-o",
                "Acquire::Retries=1",
                "-o",
                "Acquire::http::Timeout=15",
                "-o",
                "Acquire::https::Timeout=15",
                "--no-download",
                "install",
                MULTIMEDIA_CODECS_PACKAGE,
            )
            runner.outputs[install] = ("", "dpkg failed", 100)
            audit = (
                "chroot",
                str(target),
                "/usr/bin/env",
                "DEBIAN_FRONTEND=noninteractive",
                "LC_ALL=C",
                "dpkg",
                "--audit",
            )
            runner.outputs[audit] = ("half-configured package", "", 0)
            with self.assertRaisesRegex(RuntimeError, "inconsistent"):
                InstallMultimediaCodecsStep(runner).execute(context)
            self.assertTrue(
                any(
                    command[-3:] == ("dpkg", "--configure", "-a")
                    and "LC_ALL=C" in command
                    for command, _ in runner.commands
                )
            )

    def test_recoverable_multimedia_dpkg_state_warns_instead_of_aborting(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            audit = (
                "chroot",
                str(target),
                "/usr/bin/env",
                "DEBIAN_FRONTEND=noninteractive",
                "LC_ALL=C",
                "dpkg",
                "--audit",
            )
            configure = (
                "chroot",
                str(target),
                "/usr/bin/env",
                "DEBIAN_FRONTEND=noninteractive",
                "LC_ALL=C",
                "dpkg",
                "--configure",
                "-a",
            )

            class RecoveringRunner(CodecInstallRunner):
                def __init__(self):
                    super().__init__()
                    self.repaired = False

                def run(self, command, **kwargs):
                    command = tuple(command)
                    if command == configure:
                        self.commands.append((command, kwargs))
                        self.repaired = True
                        return subprocess.CompletedProcess(command, 0, "", "")
                    if command == audit:
                        self.commands.append((command, kwargs))
                        if not self.repaired:
                            return subprocess.CompletedProcess(
                                command, 0, "libc-bin half-configured\n", ""
                            )
                        return subprocess.CompletedProcess(command, 0, "", "")
                    return super().run(command, **kwargs)

            runner = RecoveringRunner()
            context = InstallContext(
                valid_plan(install_multimedia_codecs=True),
                lambda _message: None,
                {
                    "target": target,
                    "chroot_environment_ready": True,
                    "network_online": True,
                    "package_indexes_refreshed": True,
                },
            )
            install = (
                "chroot",
                str(target),
                "/usr/bin/env",
                "DEBIAN_FRONTEND=noninteractive",
                "LC_ALL=C",
                "apt-get",
                "--yes",
                "--no-install-recommends",
                "-o",
                "Acquire::Retries=1",
                "-o",
                "Acquire::http::Timeout=15",
                "-o",
                "Acquire::https::Timeout=15",
                "--no-download",
                "install",
                MULTIMEDIA_CODECS_PACKAGE,
            )
            runner.outputs[install] = ("", "libc-bin postinst failed", 100)
            with self.assertRaisesRegex(StepWarning, "Could not download or install"):
                InstallMultimediaCodecsStep(runner).execute(context)

        self.assertFalse(context.values["multimedia_codecs_installed"])
        self.assertTrue(
            any(command == configure for command, _ in runner.commands)
        )

    def test_refresh_then_upgrade_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            runner = FakeRunner()
            context = context_for(target)
            RefreshPackageIndexesStep(runner).execute(context)
            UpgradeSystemStep(runner).execute(context)
            UpgradeSystemStep(runner).verify(context)

        commands = [item[0] for item in runner.commands]
        self.assertTrue(context.values["package_indexes_refreshed"])
        self.assertTrue(context.values["system_upgrade_downloaded"])
        self.assertTrue(context.values["system_upgraded"])
        self.assertTrue(any(command[-1] == "update" for command in commands))
        upgrades = [command for command in commands if command[-1] == "upgrade"]
        self.assertEqual(len(upgrades), 2)
        self.assertIn("--download-only", upgrades[0])
        self.assertIn("--no-download", upgrades[1])
        self.assertTrue(any(command[-2:] == ("dpkg", "--audit") for command in commands))
        self.assertTrue(any(command[-2:] == ("apt-get", "check") for command in commands))

    def test_offline_refresh_failure_prevents_upgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            runner = FakeRunner()
            context = context_for(target)
            update_command = (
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
            runner.outputs[update_command] = ("", "offline", 100)
            with self.assertRaisesRegex(RuntimeError, "Could not refresh"):
                RefreshPackageIndexesStep(runner).execute(context)
            with self.assertRaisesRegex(StepWarning, "indexes"):
                UpgradeSystemStep(runner).execute(context)

        self.assertFalse(context.values["package_indexes_refreshed"])
        self.assertFalse(context.values["system_upgraded"])
        self.assertFalse(
            any(item[0][-1] == "upgrade" for item in runner.commands)
        )

    def test_offline_mode_skips_all_network_package_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            runner = FakeRunner()
            context = context_for(target)
            context.values["network_online"] = False

            with self.assertRaisesRegex(StepWarning, "offline"):
                RefreshPackageIndexesStep(runner).execute(context)
            with self.assertRaisesRegex(StepWarning, "offline"):
                UpgradeSystemStep(runner).execute(context)

        self.assertEqual(runner.commands, [])
        self.assertFalse(context.values["package_indexes_refreshed"])
        self.assertFalse(context.values["system_upgraded"])

    def test_failed_update_download_never_starts_package_installation(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            runner = FakeRunner()
            context = context_for(target)
            context.values["package_indexes_refreshed"] = True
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
            download = (
                *command_prefix,
                "-o",
                "Acquire::Retries=1",
                "-o",
                "Acquire::http::Timeout=15",
                "-o",
                "Acquire::https::Timeout=15",
                "--download-only",
                "upgrade",
            )
            runner.outputs[download] = ("", "network lost", 100)

            with self.assertRaisesRegex(StepWarning, "download every"):
                UpgradeSystemStep(runner).execute(context)

        self.assertFalse(context.values["system_upgrade_downloaded"])
        self.assertFalse(context.values["system_upgraded"])
        self.assertFalse(
            any("--no-download" in item[0] for item in runner.commands)
        )

    def test_failed_selected_mirror_restores_original_and_retries(self):
        class SequentialRunner(FakeRunner):
            def __init__(self):
                super().__init__()
                self.update_attempts = 0

            def run(self, command, **kwargs):
                command = tuple(command)
                self.commands.append((command, kwargs))
                if command[-1] == "update":
                    self.update_attempts += 1
                    return subprocess.CompletedProcess(
                        command, 100 if self.update_attempts == 1 else 0, "", ""
                    )
                return subprocess.CompletedProcess(command, 0, "", "")

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            source = target / "etc/apt/sources.list.d/ubuntu.sources"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"URIs: http://selected.example/ubuntu/\n")
            context = context_for(target)
            context.values.update(
                {
                    "apt_mirror_source": source,
                    "apt_mirror_original": b"URIs: http://original.example/ubuntu/\n",
                    "apt_mirror_original_mode": 0o644,
                }
            )
            runner = SequentialRunner()
            RefreshPackageIndexesStep(runner).execute(context)
            self.assertEqual(
                source.read_bytes(),
                b"URIs: http://original.example/ubuntu/\n",
            )
            self.assertEqual(runner.update_attempts, 2)
            self.assertTrue(context.values["package_indexes_refreshed"])
            self.assertTrue(context.values["apt_mirror_rolled_back"])

    def test_all_measured_index_refreshes_fail_without_a_fifth_attempt(self):
        class OfflineRunner(FakeRunner):
            def run(self, command, **kwargs):
                self.commands.append((tuple(command), kwargs))
                return subprocess.CompletedProcess(command, 100, "", "archive unavailable")

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            source = target / "ubuntu.sources"
            source.write_text("URIs: https://one.example/ubuntu/\n")
            context = context_for(target)
            context.values.update({
                "apt_mirror_source": source,
                "apt_mirror_original": b"URIs: https://original.example/ubuntu/\n",
                "apt_mirror_original_mode": 0o640,
                "apt_mirror_remaining": [f"https://{n}.example/ubuntu/" for n in (2, 3, 4)],
            })
            runner = OfflineRunner()
            with self.assertRaisesRegex(CommandError, "Could not refresh"):
                RefreshPackageIndexesStep(runner).execute(context)
            self.assertEqual(len(runner.commands), 4)
            self.assertEqual(source.read_bytes(), context.values["apt_mirror_original"])
            self.assertEqual(source.stat().st_mode & 0o777, 0o640)
            self.assertFalse(context.values["package_indexes_refreshed"])

    def test_disabled_updates_run_no_apt_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = FakeRunner()
            context = context_for(Path(directory), updates=False)
            RefreshPackageIndexesStep(runner).execute(context)
            UpgradeSystemStep(runner).execute(context)
        self.assertEqual(runner.commands, [])

    def test_third_party_drivers_use_ubuntu_drivers_no_oem(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            command = target / "usr/bin/ubuntu-drivers"
            command.parent.mkdir(parents=True, exist_ok=True)
            command.touch()
            runner = FakeRunner()
            context = InstallContext(
                valid_plan(install_third_party_drivers=True),
                lambda _message: None,
                {"target": target, "chroot_environment_ready": True},
            )
            InstallThirdPartyDriversStep(runner).execute(context)

        self.assertTrue(context.values["third_party_drivers_installed"])
        self.assertEqual(
            runner.commands[0][0],
            (
                "chroot",
                str(target),
                "ubuntu-drivers",
                "install",
                "--no-oem",
                "--package-list",
                "/run/anduinos-installer-drivers",
            ),
        )

    def test_disabled_third_party_drivers_run_no_command(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = FakeRunner()
            context = InstallContext(
                valid_plan(install_third_party_drivers=False),
                lambda _message: None,
                {
                    "target": Path(directory),
                    "chroot_environment_ready": True,
                },
            )
            InstallThirdPartyDriversStep(runner).execute(context)
        self.assertEqual(runner.commands, [])

    def test_failed_driver_download_warns_when_package_state_is_clean(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            command = target / "usr/bin/ubuntu-drivers"
            command.parent.mkdir(parents=True)
            command.touch()
            runner = FakeRunner()
            context = InstallContext(
                valid_plan(install_third_party_drivers=True),
                lambda _message: None,
                {"target": target, "chroot_environment_ready": True},
            )
            install = (
                "chroot",
                str(target),
                "ubuntu-drivers",
                "install",
                "--no-oem",
                "--package-list",
                "/run/anduinos-installer-drivers",
            )
            runner.outputs[install] = ("", "network lost", 100)

            with self.assertRaisesRegex(StepWarning, "base system"):
                InstallThirdPartyDriversStep(runner).execute(context)

        commands = [item[0] for item in runner.commands]
        self.assertIn(("chroot", str(target), "dpkg", "--audit"), commands)
        self.assertIn(("chroot", str(target), "apt-get", "check"), commands)
        self.assertFalse(context.values["third_party_drivers_installed"])

    def test_failed_driver_install_is_fatal_if_dpkg_is_inconsistent(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            command = target / "usr/bin/ubuntu-drivers"
            command.parent.mkdir(parents=True)
            command.touch()
            runner = FakeRunner()
            context = InstallContext(
                valid_plan(install_third_party_drivers=True),
                lambda _message: None,
                {"target": target, "chroot_environment_ready": True},
            )
            install = (
                "chroot",
                str(target),
                "ubuntu-drivers",
                "install",
                "--no-oem",
                "--package-list",
                "/run/anduinos-installer-drivers",
            )
            audit = ("chroot", str(target), "dpkg", "--audit")
            runner.outputs[install] = ("", "install failed", 100)
            runner.outputs[audit] = ("unpacked package remains\n", "", 0)

            with self.assertRaisesRegex(RuntimeError, "inconsistent"):
                InstallThirdPartyDriversStep(runner).execute(context)

        self.assertFalse(context.values["third_party_drivers_installed"])

    def test_offline_third_party_drivers_warn_without_running_command(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = FakeRunner()
            context = InstallContext(
                valid_plan(install_third_party_drivers=True),
                lambda _message: None,
                {
                    "target": Path(directory),
                    "chroot_environment_ready": True,
                    "network_online": False,
                },
            )
            with self.assertRaisesRegex(StepWarning, "offline"):
                InstallThirdPartyDriversStep(runner).execute(context)
        self.assertEqual(runner.commands, [])


class MirrorFallbackTests(unittest.TestCase):
    def exercise(self, *, failed_downloads=1, third_party=False, configure_error=False):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            source = target / "etc/apt/sources.list.d/ubuntu.sources"
            source.parent.mkdir(parents=True)
            source.write_text("URIs: https://one.example/ubuntu/\n")
            context = context_for(target)
            context.values.update({
                "package_indexes_refreshed": True,
                "apt_mirror_source": source,
                "apt_mirror_original": b"URIs: https://original.example/ubuntu/\n",
                "apt_mirror_original_mode": 0o644,
                "apt_mirror_selected": "https://one.example/ubuntu/",
                "apt_mirror_remaining": [f"https://{n}.example/ubuntu/" for n in (2, 3, 4)],
            })

            class Runner(FakeRunner):
                downloads = 0
                installs = 0

                def run(self, command, **kwargs):
                    self.commands.append((tuple(command), kwargs))
                    if "--download-only" in command:
                        self.downloads += 1
                        if self.downloads <= failed_downloads:
                            uri = "https://third-party.example/" if third_party else context.values["apt_mirror_selected"]
                            return subprocess.CompletedProcess(command, 100, "", f"E: Failed to fetch {uri}pool/pkg.deb 404 Not Found")
                    if "--no-download" in command:
                        self.installs += 1
                        if configure_error:
                            raise CommandError("postinst failed")
                    return subprocess.CompletedProcess(command, 0, "", "")

            runner = Runner()
            error = None
            try:
                UpgradeSystemStep(runner).execute(context)
            except (StepWarning, CommandError) as caught:
                error = caught
            return runner, context, source.read_text(), error

    def test_stale_mirror_retries_download_then_installs_once(self):
        runner, context, source, error = self.exercise()
        self.assertIsNone(error)
        self.assertEqual(runner.downloads, 2)
        self.assertEqual(runner.installs, 1)
        self.assertIn("https://2.example/", source)
        self.assertTrue(context.values["system_upgraded"])
        updates = [c for c, _ in runner.commands if c[-1] == "update"]
        self.assertEqual(len(updates), 1)
        self.assertIn("APT::Update::Error-Mode=any", updates[0])

    def test_four_failed_mirrors_restore_source_without_installing(self):
        runner, context, source, error = self.exercise(failed_downloads=4)
        self.assertIsInstance(error, StepWarning)
        self.assertEqual(runner.downloads, 4)
        self.assertEqual(runner.installs, 0)
        self.assertIn("original.example", source)
        self.assertFalse(context.values["package_indexes_refreshed"])

    def test_third_party_failure_does_not_change_ubuntu_mirror(self):
        runner, context, source, error = self.exercise(third_party=True)
        self.assertIsInstance(error, StepWarning)
        self.assertEqual(runner.downloads, 1)
        self.assertEqual(runner.installs, 0)
        self.assertIn("one.example", source)

    def test_configuration_failure_is_fatal_without_retry(self):
        runner, context, source, error = self.exercise(failed_downloads=0, configure_error=True)
        self.assertIsInstance(error, CommandError)
        self.assertEqual(runner.downloads, 1)
        self.assertEqual(runner.installs, 1)
        self.assertIn("one.example", source)


class OptionalPackageMirrorTests(unittest.TestCase):
    def exercise(
        self, *, failures=1, failure_url=None,
        configure_failure=False, index_failure=False,
    ):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            prepare_apt(target)
            source = target / "ubuntu.sources"
            source.write_text("URIs: https://one.example/ubuntu/\n")
            context = InstallContext(
                valid_plan(install_multimedia_codecs=True), lambda _message: None,
                {
                    "target": target,
                    "chroot_environment_ready": True,
                    "network_online": True,
                    "package_indexes_refreshed": True,
                    "apt_mirror_source": source,
                    "apt_mirror_selected": "https://one.example/ubuntu/",
                    "apt_mirror_original": b"URIs: https://original.example/ubuntu/\n",
                    "apt_mirror_original_mode": 0o640,
                    "apt_mirror_remaining": [
                        f"https://{i}.example/ubuntu/" for i in (2, 3, 4)
                    ],
                },
            )

            class Runner(CodecInstallRunner):
                downloads = 0
                configurations = 0

                def run(self, command, **kwargs):
                    if "install" in command:
                        self.commands.append((tuple(command), kwargs))
                        if "--no-download" in command:
                            self.configurations += 1
                            return subprocess.CompletedProcess(
                                command, 100 if configure_failure else 0,
                                "", "postinst failed" if configure_failure else "",
                            )
                        self.downloads += 1
                        if self.downloads <= failures:
                            url = failure_url or context.values["apt_mirror_selected"]
                            return subprocess.CompletedProcess(
                                command, 100, "",
                                f"E: Failed to fetch {url}pool/codec.deb 403 Forbidden",
                            )
                        return subprocess.CompletedProcess(command, 0, "", "")
                    if index_failure and command[-1] == "update":
                        self.commands.append((tuple(command), kwargs))
                        return subprocess.CompletedProcess(
                            command, 100, "", "index unavailable",
                        )
                    return super().run(command, **kwargs)

            runner = Runner()
            error = None
            try:
                InstallMultimediaCodecsStep(runner).execute(context)
            except (CommandError, StepWarning) as caught:
                error = caught
            return (
                runner, context, source.read_text(),
                source.stat().st_mode & 0o777, error,
            )

    def test_codec_fetch_403_tries_next_mirror_before_configuring_once(self):
        runner, context, source, _mode, error = self.exercise()
        self.assertIsNone(error)
        self.assertEqual((runner.downloads, runner.configurations), (2, 1))
        self.assertIn("https://2.example/", source)
        self.assertTrue(context.values["multimedia_codecs_installed"])
        installs = [c for c, _ in runner.commands if "install" in c]
        self.assertTrue(all("LC_ALL=C" in c for c in installs))
        self.assertTrue(all("--download-only" in c for c in installs[:-1]))
        self.assertIn("--no-download", installs[-1])

    def test_four_codec_fetch_failures_restore_source_without_configuring(self):
        runner, context, source, mode, error = self.exercise(failures=4)
        self.assertIsInstance(error, StepWarning)
        self.assertEqual((runner.downloads, runner.configurations), (4, 0))
        self.assertEqual(source, context.values["apt_mirror_original"].decode())
        self.assertEqual(mode, 0o640)
        self.assertFalse(context.values["package_indexes_refreshed"])

    def test_other_repository_failure_does_not_consume_ubuntu_mirrors(self):
        runner, context, source, _mode, error = self.exercise(
            failure_url="https://addon.example/",
        )
        self.assertIsInstance(error, StepWarning)
        self.assertEqual((runner.downloads, runner.configurations), (1, 0))
        self.assertEqual(len(context.values["apt_mirror_remaining"]), 3)
        self.assertIn("one.example", source)

    def test_package_configuration_failure_never_retries_on_another_mirror(self):
        runner, context, source, _mode, error = self.exercise(
            failures=0, configure_failure=True,
        )
        self.assertIsInstance(error, StepWarning)
        self.assertEqual((runner.downloads, runner.configurations), (1, 1))
        self.assertEqual(len(context.values["apt_mirror_remaining"]), 3)
        self.assertIn("one.example", source)

    def test_exhausted_index_refresh_never_configures_partial_downloads(self):
        runner, context, _source, _mode, error = self.exercise(index_failure=True)
        self.assertIsInstance(error, StepWarning)
        self.assertEqual((runner.downloads, runner.configurations), (1, 0))
        self.assertFalse(context.values["package_indexes_refreshed"])
