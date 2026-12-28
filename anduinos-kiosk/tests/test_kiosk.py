"""Unit tests for anduinos-kiosk core config, presets, security, dconf overlay, and scripts."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest import mock

from anduinos_kiosk.config import (
    PRESET_BY_ID,
    PRESETS,
    ConfigValidationError,
    KioskConfig,
    apply_preset,
    hash_exit_password,
    load_config,
    load_public_config,
    save_configs,
    verify_exit_password,
)
from anduinos_kiosk.runtime import build_dconf_keyfile_and_locks, build_firefox_kiosk_policies
from anduinos_kiosk.system_ops import (
    build_target_exec,
    find_kiosk_grubenv,
    is_btrfs_root,
    is_kiosk_boot,
    is_user_privileged,
    validate_new_username,
)

PKG_ROOT = Path(__file__).resolve().parents[1]


class KioskConfigTests(unittest.TestCase):
    def test_five_presets_present_and_advanced_expands(self) -> None:
        ids = [p.id for p in PRESETS]
        self.assertEqual(
            ids,
            ["gaming_console", "personal_dashboard", "digital_signage", "public_terminal", "advanced"],
        )
        self.assertTrue(PRESET_BY_ID["advanced"].expand_advanced)
        self.assertFalse(PRESET_BY_ID["gaming_console"].expand_advanced)

    def test_gaming_preset_keeps_disks_writable_and_battery_sleep(self) -> None:
        cfg = apply_preset(KioskConfig(), "gaming_console")
        self.assertEqual(cfg.storage.system_protection, "none")
        self.assertFalse(cfg.storage.rollback_home)
        self.assertTrue(cfg.power.inhibit_idle_ac)
        self.assertTrue(cfg.power.allow_battery_sleep)
        self.assertEqual(cfg.planned_snapshots(btrfs_available=True), [])

    def test_3x2_snapshot_matrix(self) -> None:
        cases = [
            ("none", False, True, []),
            ("none", True, True, ["golden-home"]),
            ("btrfs_rollback", False, True, ["golden-root"]),
            ("btrfs_rollback", True, True, ["golden-root", "golden-home"]),
            ("overlayfs", False, True, ["golden-root"]),
            ("overlayfs", True, True, ["golden-root", "golden-home"]),
            ("overlayfs", True, False, []),
        ]
        for sys_prot, rb_home, btrfs, expected in cases:
            cfg = KioskConfig()
            cfg.storage.system_protection = sys_prot
            cfg.storage.rollback_home = rb_home
            self.assertEqual(cfg.planned_snapshots(btrfs_available=btrfs), expected)

    def test_scrypt_password_roundtrip(self) -> None:
        salt, digest = hash_exit_password("123456")
        self.assertTrue(verify_exit_password("123456", salt, digest))
        self.assertFalse(verify_exit_password("000000", salt, digest))
        self.assertFalse(verify_exit_password("", salt, digest))
        with self.assertRaises(ConfigValidationError):
            hash_exit_password("12")

    def test_save_configs_strips_secrets_from_public_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            priv = Path(tmp) / "kiosk.json"
            pub = Path(tmp) / "kiosk-public.json"
            cfg = apply_preset(KioskConfig(), "gaming_console")
            cfg.user = "chess"
            cfg.target.desktop_id = "org.gnome.Chess.desktop"
            cfg.target.exec_argv = ["/usr/games/gnome-chess"]
            cfg.exit_password_salt, cfg.exit_password_hash = hash_exit_password("123456")

            save_configs(cfg, private_path=priv, public_path=pub)
            self.assertEqual(priv.stat().st_mode & 0o777, 0o600)
            self.assertEqual(pub.stat().st_mode & 0o777, 0o644)

            pub_raw = json.loads(pub.read_text(encoding="utf-8"))
            self.assertNotIn("exit_password_hash", pub_raw)
            self.assertNotIn("exit_password_salt", pub_raw)

            reloaded = load_config(priv)
            assert reloaded is not None
            self.assertEqual(reloaded.user, "chess")
            self.assertTrue(verify_exit_password("123456", reloaded.exit_password_salt, reloaded.exit_password_hash))
            self.assertEqual(load_public_config(pub).user, "chess")  # type: ignore[union-attr]


class SystemOpsTests(unittest.TestCase):
    def test_esp_grubenv_case_insensitive_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            efi = Path(tmp) / "EFI"
            (efi / "AnduinOS").mkdir(parents=True)
            resolved = find_kiosk_grubenv(efi_root=efi, bios_fallback=Path(tmp) / "bios-env")
            self.assertEqual(resolved, efi / "AnduinOS" / "kiosk-grubenv")

            empty_efi = Path(tmp) / "EmptyEFI"
            empty_efi.mkdir()
            fallback = find_kiosk_grubenv(efi_root=empty_efi, bios_fallback=Path(tmp) / "bios-env")
            self.assertEqual(fallback, Path(tmp) / "bios-env")

    def test_cmdline_and_btrfs_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cmd = Path(tmp) / "cmdline"
            cmd.write_text("root=UUID=abc ro quiet splash\n", encoding="utf-8")
            self.assertFalse(is_kiosk_boot(cmd))
            cmd.write_text("root=UUID=abc anduinos.kiosk=1 anduinos.kiosk.overlay=1\n", encoding="utf-8")
            self.assertTrue(is_kiosk_boot(cmd))

            mi = Path(tmp) / "mountinfo"
            mi.write_text("25 1 0:23 /@root / rw - btrfs /dev/vda5 rw,subvol=/@root\n", encoding="utf-8")
            self.assertTrue(is_btrfs_root(mi))
            mi.write_text("25 1 8:1 / / rw - ext4 /dev/sda1 rw\n", encoding="utf-8")
            self.assertFalse(is_btrfs_root(mi))

    def test_username_validation_and_root_privileged(self) -> None:
        self.assertTrue(is_user_privileged("root"))
        self.assertEqual(validate_new_username("kiosk_display01"), "kiosk_display01")
        for bad in ("root", "A", "123user", "bad user", "x"):
            with self.assertRaises(ValueError):
                validate_new_username(bad)

    def test_build_target_exec_variants(self) -> None:
        cfg = KioskConfig()
        cfg.target.type = "web"
        cfg.target.browser = "firefox"
        cfg.target.urls = ["https://grafana.local"]
        self.assertEqual(build_target_exec(cfg), ["firefox", "--kiosk", "https://grafana.local"])

        cfg.target.type = "video"
        cfg.target.media_dir = "/home/kiosk/Videos"
        cfg.target.media_mute = True
        argv = build_target_exec(cfg)
        self.assertEqual(argv[0], "mpv")
        self.assertIn("--loop-playlist=inf", argv)
        self.assertIn("--mute=yes", argv)
        self.assertEqual(argv[-1], "/home/kiosk/Videos")

        cfg.target.type = "app"
        cfg.target.exec_argv = ["/usr/games/gnome-chess"]
        self.assertEqual(build_target_exec(cfg), ["/usr/games/gnome-chess"])

    def test_dconf_ram_overlay_keyfile_and_locks(self) -> None:
        cfg = apply_preset(KioskConfig(), "digital_signage")
        text, locks = build_dconf_keyfile_and_locks(cfg)
        self.assertIn("button-layout=''", text)
        self.assertIn("idle-delay=uint32 0", text)
        self.assertIn("show-banners=false", text)
        self.assertIn("/org/gnome/desktop/wm/preferences/button-layout", locks)
        self.assertIn("/org/gnome/desktop/interface/enable-hot-corners", locks)

    def test_packaging_and_system_contracts(self) -> None:
        dracut_hook = (PKG_ROOT / "data/dracut/93anduinos-kiosk/kiosk-pre-pivot.sh").read_text(encoding="utf-8")
        self.assertIn("getargbool 0 anduinos.kiosk || return 0", dracut_hook)
        self.assertIn("@snapshots/anduinos-kiosk/golden-root", dracut_hook)
        self.assertIn("tmpfs /var/log tmpfs", dracut_hook)

        boot_unit = (PKG_ROOT / "data/systemd/anduinos-kiosk-boot.service").read_text(encoding="utf-8")
        hotkey_unit = (PKG_ROOT / "data/systemd/anduinos-kiosk-hotkeyd.service").read_text(encoding="utf-8")
        self.assertIn("ConditionKernelCommandLine=anduinos.kiosk=1", boot_unit)
        self.assertIn("ConditionKernelCommandLine=anduinos.kiosk=1", hotkey_unit)

        grub_cfg = (PKG_ROOT / "data/grub/95-anduinos-kiosk.cfg").read_text(encoding="utf-8")
        self.assertIn(r"\${anduinos_kiosk_args}", grub_cfg)

        wayland_desktop = (PKG_ROOT / "data/wayland/anduinos-kiosk.desktop").read_text(encoding="utf-8")
        self.assertIn("X-GDM-SessionRegisters=true", wayland_desktop)

    def test_dracut_fstab_sed_rewrite_executes_cleanly(self) -> None:
        dracut_hook = (PKG_ROOT / "data/dracut/93anduinos-kiosk/kiosk-pre-pivot.sh").read_text(encoding="utf-8")
        sed_exprs = re.findall(r"-e '([^']+)'", dracut_hook)
        self.assertEqual(len(sed_exprs), 2)

        sample_fstab = (
            "# /etc/fstab: static file system information.\n"
            "UUID=4cf26993 / btrfs defaults,subvol=@root 0 0\n"
            "UUID=4cf26993 /home btrfs defaults,subvol=@home 0 0\n"
            "UUID=4cf26993 /var/log btrfs defaults,subvol=@log 0 0\n"
            "UUID=ABCD-1234 /boot/efi vfat umask=0077 0 1\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            fstab = Path(tmp) / "fstab"
            fstab.write_text(sample_fstab, encoding="utf-8")
            cmd = ["sed", "-i", "-E"]
            for expr in sed_exprs:
                cmd.extend(["-e", expr])
            cmd.append(str(fstab))
            subprocess.run(cmd, check=True)
            rewritten = fstab.read_text(encoding="utf-8")

        self.assertIn("# [kiosk-overlay] UUID=4cf26993 / btrfs defaults,subvol=@root 0 0", rewritten)
        self.assertIn("\nUUID=4cf26993 /home btrfs defaults,subvol=@home 0 0\n", rewritten)
        self.assertIn("# [kiosk-overlay] UUID=4cf26993 /var/log btrfs defaults,subvol=@log 0 0\n", rewritten)
        self.assertIn("tmpfs /var/log tmpfs defaults,nosuid,nodev,size=256M 0 0\n", rewritten)
        self.assertIn("UUID=ABCD-1234 /boot/efi vfat umask=0077 0 1", rewritten)

    def test_firefox_kiosk_policy_suppresses_terms_and_preserves_existing(self) -> None:
        merged = build_firefox_kiosk_policies(
            {
                "policies": {
                    "Homepage": {"URL": "https://intranet.local"},
                    "Preferences": {"custom.pref": {"Value": 1, "Status": "default"}},
                }
            }
        )
        pol = merged["policies"]
        self.assertEqual(pol["Homepage"], {"URL": "https://intranet.local"})
        self.assertTrue(pol["SkipTermsOfUse"])
        self.assertEqual(pol["OverrideFirstRunPage"], "")
        self.assertTrue(pol["DontCheckDefaultBrowser"])
        self.assertTrue(pol["UserMessaging"]["SkipOnboarding"])
        self.assertEqual(pol["Preferences"]["custom.pref"], {"Value": 1, "Status": "default"})
        self.assertEqual(pol["Preferences"]["termsofuse.bypassNotification"]["Value"], True)

    def test_desktop_session_mode_validates_without_app_exec(self) -> None:
        cfg = apply_preset(KioskConfig(), "gaming_console")
        cfg.user = "kiosk"
        cfg.session_mode = "desktop"
        cfg.exit_password_salt, cfg.exit_password_hash = hash_exit_password("123456")
        cfg.validate(require_password_hash=True)


if __name__ == "__main__":
    unittest.main()
