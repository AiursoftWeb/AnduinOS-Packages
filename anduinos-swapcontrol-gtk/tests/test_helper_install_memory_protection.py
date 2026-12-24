"""Contract tests for the swapcontrol polkit helper's install-memory-protection action."""
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "data" / "helper"


class HelperInstallMemoryProtectionTests(unittest.TestCase):
    def test_rejects_extra_arguments(self):
        result = subprocess.run(
            ["bash", str(HELPER), "install-memory-protection", "extra-package"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)

    def _run_with_stubs(self, *, check_enabled_rc: int, is_enabled_out: str):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            log_file = tmp_path / "calls.log"

            fake_apt = tmp_path / "apt-get"
            fake_apt.write_text(
                "#!/bin/bash\n"
                f'printf "apt|%s|%s\\n" "${{DEBIAN_FRONTEND:-}}" "$*" >> "{log_file}"\n'
                "echo 'fake apt output'\n",
                encoding="utf-8",
            )
            fake_apt.chmod(fake_apt.stat().st_mode | stat.S_IXUSR)

            fake_uresourced = tmp_path / "uresourced-helper"
            fake_uresourced.write_text(
                "#!/bin/bash\n"
                f'printf "uresourced|%s\\n" "$*" >> "{log_file}"\n'
                f'if [ "$1" = "check-enabled" ]; then exit {check_enabled_rc}; fi\n'
                "echo 'reconciled uresourced'\n",
                encoding="utf-8",
            )
            fake_uresourced.chmod(fake_uresourced.stat().st_mode | stat.S_IXUSR)

            fake_systemctl = tmp_path / "systemctl"
            fake_systemctl.write_text(
                "#!/bin/bash\n"
                f'printf "systemctl|%s\\n" "$*" >> "{log_file}"\n'
                f'if [ "$1" = "is-enabled" ]; then echo "{is_enabled_out}"; fi\n',
                encoding="utf-8",
            )
            fake_systemctl.chmod(fake_systemctl.stat().st_mode | stat.S_IXUSR)

            patched_helper = tmp_path / "helper"
            source = HELPER.read_text(encoding="utf-8")
            self.assertIn("/usr/bin/apt-get update", source)
            self.assertIn("/usr/bin/apt-get install -y anduinos-uresourced", source)
            self.assertIn("/usr/lib/anduinos-uresourced/helper apply", source)
            patched_helper.write_text(
                source.replace("/usr/bin/apt-get", str(fake_apt))
                .replace("/usr/lib/anduinos-uresourced/helper", str(fake_uresourced))
                .replace("/usr/bin/systemctl", str(fake_systemctl)),
                encoding="utf-8",
            )

            result = subprocess.run(
                ["bash", str(patched_helper), "install-memory-protection"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result, log_file.read_text(encoding="utf-8").splitlines()

    def test_invokes_noninteractive_apt_and_reconciles_enabled_service(self):
        result, lines = self._run_with_stubs(
            check_enabled_rc=0,
            is_enabled_out="disabled",
        )
        self.assertIn("fake apt output", result.stdout)
        self.assertIn("reconciled uresourced", result.stdout)
        self.assertEqual(
            lines,
            [
                "apt|noninteractive|update",
                "apt|noninteractive|install -y anduinos-uresourced",
                "uresourced|check-enabled",
                "systemctl|is-enabled uresourced.service",
                "systemctl|enable uresourced.service",
                "uresourced|apply",
            ],
        )

    def test_respects_disabled_config_and_skips_enable(self):
        _, lines = self._run_with_stubs(
            check_enabled_rc=1,
            is_enabled_out="disabled",
        )
        self.assertEqual(
            lines,
            [
                "apt|noninteractive|update",
                "apt|noninteractive|install -y anduinos-uresourced",
                "uresourced|check-enabled",
                "uresourced|apply",
            ],
        )

    def test_does_not_enable_masked_service(self):
        _, lines = self._run_with_stubs(
            check_enabled_rc=0,
            is_enabled_out="masked",
        )
        self.assertEqual(
            lines,
            [
                "apt|noninteractive|update",
                "apt|noninteractive|install -y anduinos-uresourced",
                "uresourced|check-enabled",
                "systemctl|is-enabled uresourced.service",
                "uresourced|apply",
            ],
        )


if __name__ == "__main__":
    unittest.main()
