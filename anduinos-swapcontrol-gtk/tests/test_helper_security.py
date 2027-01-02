"""Security & contract tests for the swapcontrol Polkit helper."""
from pathlib import Path
import os
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "data" / "helper"


class HelperSecurityTests(unittest.TestCase):
    def _make_sandbox_helper(self, tmp_path: Path):
        etc_sysctl = tmp_path / "etc" / "sysctl.d"
        etc_default = tmp_path / "etc" / "default"
        etc_sysctl.mkdir(parents=True)
        etc_default.mkdir(parents=True)

        sysctl_conf = etc_sysctl / "90-anduinos-swapcontrol.conf"
        zram_conf = etc_default / "anduinos-zram"
        zswap_conf = etc_default / "anduinos-zswap"

        source = HELPER.read_text(encoding="utf-8")
        patched = (
            source.replace(
                "readonly SYSCTL_CONF=/etc/sysctl.d/90-anduinos-swapcontrol.conf",
                f"readonly SYSCTL_CONF={sysctl_conf}",
            )
            .replace(
                "readonly ZRAM_CONF=/etc/default/anduinos-zram",
                f"readonly ZRAM_CONF={zram_conf}",
            )
            .replace(
                "readonly ZSWAP_CONF=/etc/default/anduinos-zswap",
                f"readonly ZSWAP_CONF={zswap_conf}",
            )
        )
        self.assertIn(f"readonly SYSCTL_CONF={sysctl_conf}", patched)
        self.assertIn(f"readonly ZRAM_CONF={zram_conf}", patched)
        self.assertIn(f"readonly ZSWAP_CONF={zswap_conf}", patched)

        patched_helper = tmp_path / "helper"
        patched_helper.write_text(patched, encoding="utf-8")
        return patched_helper, sysctl_conf, zram_conf, zswap_conf

    def test_helper_bash_syntax_and_no_tee_subcommand(self):
        syntax = subprocess.run(
            ["bash", "-n", str(HELPER)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        source = HELPER.read_text(encoding="utf-8")
        self.assertNotIn("/usr/bin/tee", source)
        self.assertNotIn("    tee)", source)

    def test_tee_subcommand_is_rejected_for_all_legacy_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper, sysctl_conf, zram_conf, zswap_conf = self._make_sandbox_helper(
                Path(tmp)
            )
            for target in (
                "/etc/default/anduinos-zram",
                "/etc/default/anduinos-zswap",
                "/etc/sysctl.d/90-anduinos-swapcontrol.conf",
                str(zram_conf),
            ):
                result = subprocess.run(
                    ["bash", str(helper), "tee", target],
                    input="ZRAM_ENABLED=yes\n/bin/sh -c 'id > /tmp/pwned'\n",
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0)
            self.assertFalse(sysctl_conf.exists())
            self.assertFalse(zram_conf.exists())
            self.assertFalse(zswap_conf.exists())

    def test_write_swappiness_valid_values_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper, sysctl_conf, _, _ = self._make_sandbox_helper(Path(tmp))
            for val in ("0", "10", "60", "100"):
                result = subprocess.run(
                    ["bash", str(helper), "write-swappiness", val],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                expected = (
                    "# AnduinOS Swap Control — managed by anduinos-swapcontrol-gtk\n"
                    "# Do not edit manually.\n"
                    "\n"
                    f"vm.swappiness = {val}\n"
                )
                self.assertEqual(sysctl_conf.read_text(encoding="utf-8"), expected)
                self.assertEqual(stat.S_IMODE(sysctl_conf.stat().st_mode), 0o644)
                # Ensure no leftover temporary files in /etc/sysctl.d
                self.assertEqual(
                    [p.name for p in sysctl_conf.parent.iterdir()],
                    ["90-anduinos-swapcontrol.conf"],
                )

    def test_write_swappiness_rejects_injection_and_invalid_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper, sysctl_conf, _, _ = self._make_sandbox_helper(Path(tmp))
            bad_invocations = [
                [],
                ["60", "extra"],
                [""],
                ["-1"],
                ["101"],
                ["08"],
                ["060"],
                ["60\nkernel.core_pattern=|/tmp/pwn"],
                ["60\rkernel.modprobe=/tmp/pwn"],
                ["60; id"],
                ["$(id)"],
                ["abc"],
            ]
            for args in bad_invocations:
                result = subprocess.run(
                    ["bash", str(helper), "write-swappiness", *args],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    result.returncode,
                    2,
                    f"Expected exit 2 for args={args!r}, got {result.returncode}",
                )
            self.assertFalse(sysctl_conf.exists())

    def test_write_zram_config_disable_and_multi_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper, _, zram_conf, _ = self._make_sandbox_helper(Path(tmp))

            res = subprocess.run(
                ["bash", str(helper), "write-zram-config", "disable"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(
                zram_conf.read_text(encoding="utf-8"),
                "# Managed by anduinos-swapcontrol-gtk. Do not edit manually.\n"
                "ZRAM_ENABLED=no\n",
            )
            self.assertEqual(stat.S_IMODE(zram_conf.stat().st_mode), 0o644)

            specs = [
                "8192:lz4:100",
                "4096:zstd:-2",
                "512:lzo-rle:0",
                "1024:842:32767",
                "2048:deflate:-32768",
                "1024:lz4hc:10",
                "1024:lzo:5",
            ]
            res = subprocess.run(
                ["bash", str(helper), "write-zram-config", *specs],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            content = zram_conf.read_text(encoding="utf-8")
            self.assertIn("ZRAM_ENABLED=yes\nZRAM_DEVICE_COUNT=7\n", content)
            self.assertIn("ZRAM_0_SIZE_MB=8192\nZRAM_0_ALGORITHM=lz4\nZRAM_0_PRIORITY=100\n", content)
            self.assertIn("ZRAM_1_SIZE_MB=4096\nZRAM_1_ALGORITHM=zstd\nZRAM_1_PRIORITY=-2\n", content)
            self.assertIn("ZRAM_6_SIZE_MB=1024\nZRAM_6_ALGORITHM=lzo\nZRAM_6_PRIORITY=5\n", content)

            # Verify POSIX sourcing matches setup-zram.sh contract cleanly
            sourced = subprocess.run(
                [
                    "sh",
                    "-c",
                    'set -eu; set -a; . "$1"; set +a; '
                    'printf "%s|%s|%s|%s|%s" '
                    '"$ZRAM_ENABLED" "$ZRAM_DEVICE_COUNT" '
                    '"$ZRAM_0_SIZE_MB" "$ZRAM_1_ALGORITHM" "$ZRAM_1_PRIORITY"',
                    "sh",
                    str(zram_conf),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(sourced.returncode, 0, sourced.stderr)
            self.assertEqual(sourced.stdout, "yes|7|8192|zstd|-2")

    def test_write_zram_config_rejects_injection_and_invalid_specs(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper, _, zram_conf, _ = self._make_sandbox_helper(Path(tmp))
            bad_invocations = [
                [],
                ["disable", "1024:lz4:100"],
                ["1024:lz4:100"] * 17,  # exceeds MAX_ZRAM_DEVICES
                ["1024:lz4:100$(id)"],
                ["1024:lz4:100`id`"],
                ["1024:lz4:100;id"],
                ["1024:lz4:100\n/bin/sh -c id"],
                ["1024:lz4\nid:100"],
                ["$(id):lz4:100"],
                ["1024:'lz4':100"],
                ["1024:gzip:100"],
                ["1024:--help:100"],
                ["0:lz4:100"],
                ["01024:lz4:100"],
                ["-1024:lz4:100"],
                ["16777217:lz4:100"],
                ["99999999999999999999:lz4:100"],
                ["1024:lz4:08"],
                ["1024:lz4:-0"],
                ["1024:lz4:-01"],
                ["1024:lz4:32768"],
                ["1024:lz4:-32769"],
                ["1024:lz4:100:extra"],
                ["1024:lz4"],
            ]
            for args in bad_invocations:
                result = subprocess.run(
                    ["bash", str(helper), "write-zram-config", *args],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    result.returncode,
                    2,
                    f"Expected exit 2 for args={args!r}, got {result.returncode}",
                )
            self.assertFalse(zram_conf.exists())

    def test_write_zswap_config_valid_and_adversarial(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper, _, _, zswap_conf = self._make_sandbox_helper(Path(tmp))

            res = subprocess.run(
                ["bash", str(helper), "write-zswap-config", "yes", "lz4", "20", "90", "Y"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(
                zswap_conf.read_text(encoding="utf-8"),
                "# Managed by anduinos-swapcontrol-gtk. Do not edit manually.\n"
                "ZSWAP_ENABLED=yes\n"
                "ZSWAP_COMPRESSOR=lz4\n"
                "ZSWAP_MAX_POOL_PERCENT=20\n"
                "ZSWAP_ACCEPT_THRESHOLD=90\n"
                "ZSWAP_SHRINKER=Y\n",
            )
            self.assertEqual(stat.S_IMODE(zswap_conf.stat().st_mode), 0o644)

            res = subprocess.run(
                ["bash", str(helper), "write-zswap-config", "no", "zstd", "0", "100", "N"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("ZSWAP_ENABLED=no\nZSWAP_COMPRESSOR=zstd\n", zswap_conf.read_text(encoding="utf-8"))

            zswap_conf.unlink()
            bad_invocations = [
                [],
                ["yes", "lz4", "20", "90"],
                ["yes", "lz4", "20", "90", "Y", "extra"],
                ["true", "lz4", "20", "90", "Y"],
                ["yes\nid", "lz4", "20", "90", "Y"],
                ["yes", "gzip", "20", "90", "Y"],
                ["yes", "lz4;id", "20", "90", "Y"],
                ["yes", "$(id)", "20", "90", "Y"],
                ["yes", "lz4", "101", "90", "Y"],
                ["yes", "lz4", "08", "90", "Y"],
                ["yes", "lz4", "-1", "90", "Y"],
                ["yes", "lz4", "20\nid", "90", "Y"],
                ["yes", "lz4", "20", "101", "Y"],
                ["yes", "lz4", "20", "90\r/bin/sh", "Y"],
                ["yes", "lz4", "20", "90", "yes"],
                ["yes", "lz4", "20", "90", "Y;id"],
            ]
            for args in bad_invocations:
                result = subprocess.run(
                    ["bash", str(helper), "write-zswap-config", *args],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    result.returncode,
                    2,
                    f"Expected exit 2 for args={args!r}, got {result.returncode}",
                )
            self.assertFalse(zswap_conf.exists())

    def test_write_config_refuses_symlinks_and_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            helper, sysctl_conf, zram_conf, zswap_conf = self._make_sandbox_helper(tmp_path)

            victim = tmp_path / "victim"
            victim.write_text("original", encoding="utf-8")

            # Live symlink
            os.symlink(victim, sysctl_conf)
            res = subprocess.run(
                ["bash", str(helper), "write-swappiness", "60"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 1)
            self.assertEqual(victim.read_text(encoding="utf-8"), "original")

            # Dangling symlink
            os.symlink(tmp_path / "does-not-exist", zram_conf)
            res = subprocess.run(
                ["bash", str(helper), "write-zram-config", "disable"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 1)
            self.assertFalse((tmp_path / "does-not-exist").exists())

            # Target is a directory
            zswap_conf.mkdir()
            res = subprocess.run(
                ["bash", str(helper), "write-zswap-config", "no", "lz4", "20", "90", "N"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 1)
            self.assertTrue(zswap_conf.is_dir())

    def test_hardened_argument_guards_for_resize_sysctl_systemctl_rm(self):
        bad_cases = [
            ["swapfile-resize", "08"],
            ["swapfile-resize", "010"],
            ["swapfile-resize", "65"],
            ["swapfile-resize", "18446744073709551616"],
            ["swapfile-resize", "1\n2"],
            ["sysctl", "-w", "kernel.core_pattern=|/tmp/pwn"],
            ["sysctl", "-w", "vm.swappiness=60\nkernel.modprobe=/tmp/pwn"],
            ["sysctl", "-w", "vm.swappiness=101"],
            ["sysctl", "-w", "vm.swappiness=08"],
            ["systemctl", "restart", "ssh.service"],
            ["systemctl", "restart", "anduinos-zram.service\n"],
            ["rm", "-f", "/etc/passwd"],
        ]
        for args in bad_cases:
            res = subprocess.run(
                ["bash", str(HELPER), *args],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                res.returncode,
                2,
                f"Expected exit 2 for args={args!r}, got {res.returncode} ({res.stderr!r})",
            )


if __name__ == "__main__":
    unittest.main()
