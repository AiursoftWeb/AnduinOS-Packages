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

    def test_invokes_noninteractive_apt_update_and_installs_only_uresourced(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            log_file = tmp_path / "apt.log"
            fake_apt = tmp_path / "apt-get"
            fake_apt.write_text(
                "#!/bin/bash\n"
                f'printf "%s|%s\\n" "${{DEBIAN_FRONTEND:-}}" "$*" >> "{log_file}"\n'
                "echo 'fake apt output'\n",
                encoding="utf-8",
            )
            fake_apt.chmod(fake_apt.stat().st_mode | stat.S_IXUSR)

            patched_helper = tmp_path / "helper"
            source = HELPER.read_text(encoding="utf-8")
            self.assertIn("/usr/bin/apt-get update", source)
            self.assertIn("/usr/bin/apt-get install -y anduinos-uresourced", source)
            patched_helper.write_text(
                source.replace("/usr/bin/apt-get", str(fake_apt)),
                encoding="utf-8",
            )

            result = subprocess.run(
                ["bash", str(patched_helper), "install-memory-protection"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("fake apt output", result.stdout)
            lines = log_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                lines,
                [
                    "noninteractive|update",
                    "noninteractive|install -y anduinos-uresourced",
                ],
            )


if __name__ == "__main__":
    unittest.main()
