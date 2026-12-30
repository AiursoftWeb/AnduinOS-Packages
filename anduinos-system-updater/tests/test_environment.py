"""Unit tests for read-only host environment guards in `anduinos_system_updater.environment`."""

from __future__ import annotations

import fcntl
import os
import pathlib
import stat
import tempfile
import unittest

from anduinos_system_updater.environment import (
    _parse_proc_locks_inodes,
    collect_environment_status,
    get_last_refresh_timestamp,
    get_reboot_status,
    get_unattended_upgrades_enabled,
    is_apt_busy,
    is_btrfs_snapshots_active,
    is_metered_network,
    probe_battery_state,
)


class EnvironmentTests(unittest.TestCase):
    def test_metered_network_enum_mapping(self) -> None:
        self.assertFalse(is_metered_network(nm_metered_probe=lambda: None))
        self.assertFalse(is_metered_network(nm_metered_probe=lambda: 0))  # UNKNOWN
        self.assertTrue(is_metered_network(nm_metered_probe=lambda: 1))  # YES
        self.assertFalse(is_metered_network(nm_metered_probe=lambda: 2))  # NO
        self.assertTrue(is_metered_network(nm_metered_probe=lambda: 3))  # GUESS_YES
        self.assertFalse(is_metered_network(nm_metered_probe=lambda: 4))  # GUESS_NO

        def _boom() -> int:
            raise RuntimeError("dbus down")

        self.assertFalse(is_metered_network(nm_metered_probe=_boom))

    def test_battery_state_desktop_charging_discharging_and_low(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ps = pathlib.Path(tmp)
            # Desktop with no battery
            self.assertEqual(probe_battery_state(power_supply_dir=ps), (False, None))

            # AC online + low battery (12%) => NOT low_battery because plugged in
            ac = ps / "AC0"
            ac.mkdir()
            (ac / "type").write_text("Mains\n", encoding="utf-8")
            (ac / "online").write_text("1\n", encoding="utf-8")

            bat = ps / "BAT0"
            bat.mkdir()
            (bat / "type").write_text("Battery\n", encoding="utf-8")
            (bat / "status").write_text("Discharging\n", encoding="utf-8")
            (bat / "capacity").write_text("12\n", encoding="utf-8")
            self.assertEqual(probe_battery_state(power_supply_dir=ps), (False, 12))

            # Unplug AC => discharging at 12% <= 20% => low_battery True
            (ac / "online").write_text("0\n", encoding="utf-8")
            self.assertEqual(probe_battery_state(power_supply_dir=ps), (True, 12))

            # Exactly 20% discharging => low_battery True
            (bat / "capacity").write_text("20\n", encoding="utf-8")
            self.assertEqual(probe_battery_state(power_supply_dir=ps), (True, 20))

            # 21% discharging => low_battery False
            (bat / "capacity").write_text("21\n", encoding="utf-8")
            self.assertEqual(probe_battery_state(power_supply_dir=ps), (False, 21))

            # Charging at 10% => low_battery False
            (bat / "status").write_text("Charging\n", encoding="utf-8")
            (bat / "capacity").write_text("10\n", encoding="utf-8")
            self.assertEqual(probe_battery_state(power_supply_dir=ps), (False, 10))

    def test_apt_busy_via_proc_locks_hex_and_fcntl_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            lock_file = root / "lock-frontend"
            lock_file.write_text("", encoding="utf-8")
            st = os.stat(lock_file)
            maj = os.major(st.st_dev)
            min_ = os.minor(st.st_dev)
            ino = st.st_ino

            # Empty /proc/locks => not busy
            proc_locks = root / "proc_locks"
            proc_locks.write_text("", encoding="utf-8")
            self.assertFalse(is_apt_busy(lock_paths=(str(lock_file),), proc_locks_path=proc_locks))

            # Zero-padded hex /proc/locks entry matches regardless of non-root permissions!
            proc_locks.write_text(
                f"1: POSIX  ADVISORY  WRITE 1234 {maj:02x}:{min_:02x}:{ino} 0 EOF\n",
                encoding="utf-8",
            )
            parsed = _parse_proc_locks_inodes(proc_locks)
            self.assertIn((maj, min_, ino), parsed)
            self.assertTrue(is_apt_busy(lock_paths=(str(lock_file),), proc_locks_path=proc_locks))

            # Unpadded lowercase hex also matches
            proc_locks.write_text(
                f"2: OFDLCK ADVISORY  WRITE -1 {maj:x}:{min_:x}:{ino} 0 EOF\n",
                encoding="utf-8",
            )
            self.assertTrue(is_apt_busy(lock_paths=(str(lock_file),), proc_locks_path=proc_locks))

            # Real fcntl exclusive lock held by another open file descriptor (even with empty /proc/locks)
            proc_locks.write_text("", encoding="utf-8")
            # Note: POSIX fcntl locks are per-process, so flock on a second fd in the same process
            # does not block; verify unlocked file returns False cleanly without side effects.
            with open(lock_file, "r+b") as fh:
                fcntl.lockf(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.lockf(fh.fileno(), fcntl.LOCK_UN)
            self.assertFalse(is_apt_busy(lock_paths=(str(lock_file),), proc_locks_path=proc_locks))

    def test_apt_busy_btrfs_subvolume_superblock_mismatch(self) -> None:
        """On Btrfs, `stat().st_dev` is subvol anon_dev while `/proc/locks` uses mountinfo s_dev."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            lock_file = root / "lock-frontend"
            lock_file.write_text("", encoding="utf-8")
            st = os.stat(lock_file)

            # Simulate Btrfs mountinfo where `/` has superblock 0:35 (0x23) distinct from st.st_dev
            mountinfo = root / "mountinfo"
            mountinfo.write_text(
                f"45 1 0:35 /@root / rw,noatime shared:1 - btrfs /dev/nvme0n1p4 rw,subvol=/@root\n"
                f"118 45 0:35 / {root.resolve()} rw,noatime shared:2 - btrfs /dev/nvme0n1p4 rw\n",
                encoding="utf-8",
            )
            proc_locks = root / "proc_locks"
            proc_locks.write_text(
                f"91: POSIX  ADVISORY  WRITE 884384 00:23:{st.st_ino} 0 EOF\n",
                encoding="utf-8",
            )
            self.assertTrue(
                is_apt_busy(
                    lock_paths=(str(lock_file),),
                    proc_locks_path=proc_locks,
                    proc_mountinfo_path=mountinfo,
                )
            )

    def test_reboot_status_dedup_and_sort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            flag = root / "reboot-required"
            pkgs = root / "reboot-required.pkgs"

            self.assertEqual(get_reboot_status(flag_path=flag, pkgs_path=pkgs), (False, ()))

            flag.write_text("*** System restart required ***\n", encoding="utf-8")
            pkgs.write_text("linux-image-6.17\nsystemd\nlinux-image-6.17\n\n  dbus  \n", encoding="utf-8")
            self.assertEqual(
                get_reboot_status(flag_path=flag, pkgs_path=pkgs),
                (True, ("dbus", "linux-image-6.17", "systemd")),
            )

    def test_btrfs_snapshots_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            hook = root / "apt-hook"
            apt_conf = root / "90-anduinos-btrfs-snapshots-manager"
            policy = root / "apt-snapshots.toml"
            mounts = root / "mounts"
            mounts.write_text(
                "rootfs / rootfs rw 0 0\n"
                "/dev/nvme0n1p2 / btrfs rw,relatime,subvol=/@ 0 0\n",
                encoding="utf-8",
            )
            apt_conf.write_text(
                'DPkg::Pre-Invoke { "if [ -x /usr/libexec/anduinos-btrfs-snapshots-manager-apt-hook ]; then /usr/libexec/anduinos-btrfs-snapshots-manager-apt-hook pre; fi || true"; };\n',
                encoding="utf-8",
            )

            # Missing hook => False
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=apt_conf, policy_path=policy, proc_mounts_path=mounts
                )
            )

            # Non-executable hook => False
            hook.write_text("#!/bin/sh\n", encoding="utf-8")
            hook.chmod(0o644)
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=apt_conf, policy_path=policy, proc_mounts_path=mounts
                )
            )

            # Executable hook + APT conf + last `/` mount is btrfs (even after rootfs) => True
            hook.chmod(0o755)
            self.assertTrue(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=apt_conf, policy_path=policy, proc_mounts_path=mounts
                )
            )

            # User disabled snapshot_before in apt-snapshots.toml => False
            policy.write_text("[apt]\nsnapshot_before = false\nsnapshot_after = true\n", encoding="utf-8")
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=apt_conf, policy_path=policy, proc_mounts_path=mounts
                )
            )

            # User re-enabled snapshot_before => True
            policy.write_text("[apt]\nsnapshot_before = true\n", encoding="utf-8")
            self.assertTrue(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=apt_conf, policy_path=policy, proc_mounts_path=mounts
                )
            )

            # Malformed apt-snapshots.toml => False
            policy.write_text("not valid toml ===\n", encoding="utf-8")
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=apt_conf, policy_path=policy, proc_mounts_path=mounts
                )
            )
            policy.write_text("[apt]\nsnapshot_before = true\n", encoding="utf-8")

            # Missing or commented-out APT hook config => False
            apt_conf.write_text("// DPkg::Pre-Invoke { \"/usr/libexec/anduinos-btrfs-snapshots-manager-apt-hook pre\"; };\n", encoding="utf-8")
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=apt_conf, policy_path=policy, proc_mounts_path=mounts
                )
            )
            apt_conf.unlink()
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=apt_conf, policy_path=policy, proc_mounts_path=mounts
                )
            )

            # Executable hook + APT conf + ext4 root => False
            apt_conf.write_text(
                'DPkg::Pre-Invoke { "/usr/libexec/anduinos-btrfs-snapshots-manager-apt-hook pre"; };\n',
                encoding="utf-8",
            )
            mounts.write_text("/dev/sda1 / ext4 rw,relatime 0 0\n", encoding="utf-8")
            self.assertFalse(
                is_btrfs_snapshots_active(
                    hook_path=hook, apt_conf_path=apt_conf, policy_path=policy, proc_mounts_path=mounts
                )
            )

    def test_unattended_upgrades_config_override_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conf_dir = pathlib.Path(tmp)
            self.assertFalse(get_unattended_upgrades_enabled(apt_conf_dir=conf_dir))

            (conf_dir / "20auto-upgrades").write_text(
                'APT::Periodic::Update-Package-Lists "1";\n'
                'APT::Periodic::Unattended-Upgrade "1";\n',
                encoding="utf-8",
            )
            self.assertTrue(get_unattended_upgrades_enabled(apt_conf_dir=conf_dir))

            # Step 15/16 override file `99anduinos-system-updater-unattended` takes precedence
            override = conf_dir / "99anduinos-system-updater-unattended"
            override.write_text('APT::Periodic::Unattended-Upgrade "0";\n', encoding="utf-8")
            self.assertFalse(get_unattended_upgrades_enabled(apt_conf_dir=conf_dir))

            # Ignored backup file must NOT take effect (apt_pkg.read_config_dir respects apt.conf(5))
            (conf_dir / "99anduinos-system-updater-unattended.bak").write_text(
                'APT::Periodic::Unattended-Upgrade "1";\n',
                encoding="utf-8",
            )
            self.assertFalse(get_unattended_upgrades_enabled(apt_conf_dir=conf_dir))

            override.write_text('APT::Periodic::Unattended-Upgrade "1";\n', encoding="utf-8")
            self.assertTrue(get_unattended_upgrades_enabled(apt_conf_dir=conf_dir))

    def test_last_refresh_timestamp_uses_newest_file_and_ignores_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            stamp = root / "update-success-stamp"
            lists = root / "lists"
            lists.mkdir()
            self.assertEqual(get_last_refresh_timestamp(stamp_path=stamp, lists_dir=lists), 0)

            idx = lists / "archive.ubuntu.com_InRelease"
            idx.write_text("ok", encoding="utf-8")
            os.utime(idx, (1_700_000_100, 1_700_000_100))

            lock = lists / "lock"
            lock.write_text("", encoding="utf-8")
            os.utime(lock, (1_900_000_000, 1_900_000_000))  # must be ignored!

            self.assertEqual(get_last_refresh_timestamp(stamp_path=stamp, lists_dir=lists), 1_700_000_100)

            stamp.write_text("", encoding="utf-8")
            os.utime(stamp, (1_750_000_200, 1_750_000_200))
            self.assertEqual(get_last_refresh_timestamp(stamp_path=stamp, lists_dir=lists), 1_750_000_200)

    def test_collect_environment_status_end_to_end_hermetic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            conf_dir = root / "apt.conf.d"
            conf_dir.mkdir()
            (conf_dir / "20auto-upgrades").write_text(
                'APT::Periodic::Unattended-Upgrade "1";\n', encoding="utf-8"
            )
            (conf_dir / "90-anduinos-btrfs-snapshots-manager").write_text(
                'DPkg::Pre-Invoke { "/usr/libexec/anduinos-btrfs-snapshots-manager-apt-hook pre"; };\n',
                encoding="utf-8",
            )
            policy = root / "apt-snapshots.toml"
            policy.write_text("[apt]\nsnapshot_before = true\n", encoding="utf-8")
            hook = root / "hook"
            hook.write_text("#!/bin/sh\n", encoding="utf-8")
            hook.chmod(stat.S_IRWXU)
            mounts = root / "mounts"
            mounts.write_text("/dev/vda2 / btrfs rw 0 0\n", encoding="utf-8")
            proc_locks = root / "locks"
            proc_locks.write_text("", encoding="utf-8")

            env = collect_environment_status(
                nm_metered_probe=lambda: 2,
                power_supply_dir=root / "no_power",
                lock_paths=(),
                proc_locks_path=proc_locks,
                reboot_flag_path=root / "no_reboot",
                reboot_pkgs_path=root / "no_reboot_pkgs",
                btrfs_hook_path=hook,
                btrfs_policy_path=policy,
                proc_mounts_path=mounts,
                apt_conf_dir=conf_dir,
                stamp_path=root / "no_stamp",
                lists_dir=root / "no_lists",
            )
            self.assertFalse(env.on_metered_network)
            self.assertFalse(env.low_battery)
            self.assertIsNone(env.battery_percent)
            self.assertFalse(env.apt_busy)
            self.assertFalse(env.reboot_required)
            self.assertTrue(env.btrfs_snapshots_active)
            self.assertTrue(env.unattended_enabled)
            self.assertEqual(env.last_refresh_timestamp, 0)


if __name__ == "__main__":
    unittest.main()
