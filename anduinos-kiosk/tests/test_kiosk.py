"""Unit tests for anduinos-kiosk v2 three-primitive config, recipe compiler, runtime, and scripts."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from unittest import mock

from anduinos_kiosk.helper import _check_kiosk_user_can_read
from anduinos_kiosk.ppt import patch_odp, patch_pptx, prepare_presentation_copy
from anduinos_kiosk.web import (
    CSS_BEGIN,
    CSS_END,
    build_web_launch_argv,
    resolve_firefox_profile_dir,
    sync_firefox_fullscreen_css,
)

from anduinos_kiosk.config import (
    PRESET_BY_ID,
    PRESETS,
    ConfigValidationError,
    KioskConfig,
    RecipeConfig,
    apply_preset,
    compile_recipe_to_primitives,
    hash_exit_password,
    load_config,
    load_public_config,
    save_configs,
    verify_exit_password,
)
from anduinos_kiosk.runtime import (
    _command_needs_network,
    build_dconf_keyfile_and_locks,
    build_firefox_kiosk_policies,
    execute_session_primitives,
    wait_for_network_online,
)
from anduinos_kiosk.system_ops import (
    build_target_exec,
    find_kiosk_grubenv,
    has_battery,
    is_btrfs_root,
    is_kiosk_boot,
    is_user_privileged,
    validate_new_username,
)

PKG_ROOT = Path(__file__).resolve().parents[1]


class KioskConfigTests(unittest.TestCase):
    def test_four_presets_present_and_advanced_expands(self) -> None:
        ids = [p.id for p in PRESETS]
        self.assertEqual(
            ids,
            ["gaming_console", "digital_signage", "public_terminal", "advanced"],
        )
        self.assertTrue(PRESET_BY_ID["advanced"].expand_advanced)
        self.assertFalse(PRESET_BY_ID["gaming_console"].expand_advanced)
        # Legacy preset ID alias still works seamlessly
        aliased = apply_preset(KioskConfig(), "personal_dashboard")
        self.assertEqual(aliased.preset, "digital_signage")
        self.assertEqual(aliased.storage.system_protection, "overlayfs")
        self.assertFalse(aliased.storage.rollback_home)

    def test_gaming_preset_uses_desktop_once_writable_and_normal_sleep(self) -> None:
        cfg = apply_preset(KioskConfig(), "gaming_console")
        self.assertEqual(cfg.session, "desktop")
        self.assertEqual(cfg.launch_mode, "once")
        self.assertEqual(cfg.storage.system_protection, "none")
        self.assertFalse(cfg.storage.rollback_home)
        self.assertFalse(cfg.power.inhibit_idle_ac)
        self.assertTrue(cfg.power.allow_battery_sleep)
        self.assertEqual(cfg.planned_snapshots(btrfs_available=True), [])

        pub = apply_preset(KioskConfig(), "public_terminal")
        self.assertEqual(pub.storage.system_protection, "overlayfs")
        self.assertTrue(pub.storage.rollback_home)
        self.assertTrue(pub.power.inhibit_idle_ac)
        self.assertFalse(pub.power.allow_battery_sleep)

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
            cfg.session = "kiosk"
            cfg.launch_mode = "keepalive"
            cfg.command = ["/usr/games/gnome-chess"]
            cfg.exit_password_salt, cfg.exit_password_hash = hash_exit_password("123456")

            save_configs(cfg, private_path=priv, public_path=pub)
            self.assertEqual(priv.stat().st_mode & 0o777, 0o600)
            self.assertEqual(pub.stat().st_mode & 0o777, 0o644)

            pub_raw = json.loads(pub.read_text(encoding="utf-8"))
            self.assertEqual(pub_raw["version"], 2)
            self.assertEqual(pub_raw["session"], "kiosk")
            self.assertEqual(pub_raw["launch_mode"], "keepalive")
            self.assertEqual(pub_raw["command"], ["/usr/games/gnome-chess"])
            self.assertNotIn("exit_password_hash", pub_raw)
            self.assertNotIn("exit_password_salt", pub_raw)

            reloaded = load_config(priv)
            assert reloaded is not None
            self.assertEqual(reloaded.user, "chess")
            self.assertTrue(verify_exit_password("123456", reloaded.exit_password_salt, reloaded.exit_password_hash))
            self.assertEqual(load_public_config(pub).user, "chess")  # type: ignore[union-attr]

    def test_v1_config_migrates_cleanly_to_v2_primitives(self) -> None:
        v1_web = {
            "version": 1,
            "preset": "personal_dashboard",
            "user": "kiosk",
            "session_mode": "single_app",
            "target": {"type": "web", "browser": "firefox", "urls": ["https://grafana.local"]},
            "behavior": {"watchdog_restart": True},
        }
        migrated = KioskConfig.from_dict(v1_web)
        self.assertEqual(migrated.version, 2)
        self.assertEqual(migrated.session, "kiosk")
        self.assertEqual(migrated.launch_mode, "keepalive")
        self.assertEqual(migrated.command, ["firefox", "--kiosk", "https://grafana.local"])

        v1_desktop = {
            "version": 1,
            "preset": "public_terminal",
            "user": "guest",
            "session_mode": "desktop",
            "target": {"type": "desktop"},
            "behavior": {"watchdog_restart": False},
        }
        migrated_desk = KioskConfig.from_dict(v1_desktop)
        self.assertEqual(migrated_desk.session, "desktop")
        self.assertEqual(migrated_desk.launch_mode, "none")
        self.assertEqual(migrated_desk.command, [])

    def test_primitive_validation_rules(self) -> None:
        salt, digest = hash_exit_password("123456")

        # desktop + none with empty command is valid
        cfg = KioskConfig(
            user="guest",
            session="desktop",
            launch_mode="none",
            command=[],
            exit_password_salt=salt,
            exit_password_hash=digest,
        )
        cfg.validate(require_password_hash=True)

        # kiosk + none is rejected (blank screen)
        bad_kiosk_none = KioskConfig(
            user="guest",
            session="kiosk",
            launch_mode="none",
            command=[],
            exit_password_salt=salt,
            exit_password_hash=digest,
        )
        with self.assertRaises(ConfigValidationError):
            bad_kiosk_none.validate(require_password_hash=True)

        # once without command is rejected
        bad_once_empty = KioskConfig(
            user="guest",
            session="desktop",
            launch_mode="once",
            command=[],
            exit_password_salt=salt,
            exit_password_hash=digest,
        )
        with self.assertRaises(ConfigValidationError):
            bad_once_empty.validate(require_password_hash=True)


class RecipeAndRuntimeTests(unittest.TestCase):
    def test_recipe_compiler_variants_including_photo_slideshow(self) -> None:
        sess, mode, argv = compile_recipe_to_primitives(
            RecipeConfig(kind="web", browser="firefox", urls=["https://grafana.local"])
        )
        self.assertEqual((sess, mode, argv), ("kiosk", "keepalive", ["firefox", "--kiosk", "https://grafana.local"]))

        sess, mode, argv = compile_recipe_to_primitives(
            RecipeConfig(kind="video", media_dir="/home/kiosk/Videos", media_mute=True)
        )
        self.assertEqual((sess, mode), ("kiosk", "keepalive"))
        self.assertEqual(argv[0], "mpv")
        self.assertIn("--loop-playlist=inf", argv)
        self.assertIn("--mute=yes", argv)
        self.assertEqual(argv[-1], "/home/kiosk/Videos")

        sess, mode, argv = compile_recipe_to_primitives(
            RecipeConfig(kind="photo", media_dir="/home/kiosk/Photos", image_seconds=12, media_shuffle=True)
        )
        self.assertEqual((sess, mode), ("kiosk", "keepalive"))
        self.assertIn("--image-display-duration=12", argv)
        self.assertIn("--shuffle", argv)
        self.assertEqual(argv[-1], "/home/kiosk/Photos")

        sess, mode, argv = compile_recipe_to_primitives(
            RecipeConfig(kind="music", media_dir="/home/kiosk/Music")
        )
        self.assertEqual((sess, mode), ("kiosk", "keepalive"))
        self.assertIn("--no-video", argv)

        sess, mode, argv = compile_recipe_to_primitives(
            RecipeConfig(kind="app", desktop_id="steam.desktop", exec_argv=["/usr/bin/steam"], steam_big_picture=True),
            default_session="desktop",
            default_launch_mode="once",
        )
        self.assertEqual((sess, mode, argv), ("desktop", "once", ["/usr/bin/steam", "-tenfoot"]))

        sess, mode, argv = compile_recipe_to_primitives(RecipeConfig(kind="desktop"))
        self.assertEqual((sess, mode, argv), ("desktop", "none", []))

    def test_execute_session_primitives_four_quadrants(self) -> None:
        # 1. desktop + none -> exits cleanly without spawning
        spawned: list[list[str]] = []
        cfg = KioskConfig(user="guest", session="desktop", launch_mode="none", command=[])
        rc = execute_session_primitives(cfg, desktop_autostart=True, popen_fn=lambda a: spawned.append(a))
        self.assertEqual(rc, 0)
        self.assertEqual(spawned, [])

        # 2. desktop + once -> spawns command once via Popen and returns 0
        cfg = KioskConfig(user="gamer", session="desktop", launch_mode="once", command=["steam", "-tenfoot"])
        rc = execute_session_primitives(cfg, desktop_autostart=True, popen_fn=lambda a: spawned.append(a))
        self.assertEqual(rc, 0)
        self.assertEqual(spawned, [["steam", "-tenfoot"]])

        # 3. kiosk + once -> runs command once then holds session (no GDM relogin loop)
        ran: list[list[str]] = []
        held = []
        cfg = KioskConfig(user="kiosk", session="kiosk", launch_mode="once", command=["/usr/local/bin/show"])
        rc = execute_session_primitives(
            cfg,
            desktop_autostart=False,
            run_fn=lambda a, check=False: ran.append(a),
            hold_fn=lambda: (held.append(True), 0)[1],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(ran, [["/usr/local/bin/show"]])
        self.assertEqual(held, [True])

        # 4. kiosk + keepalive -> restarts on exit
        calls: list[list[str]] = []

        def fake_run(argv: list[str], check: bool = False) -> None:
            calls.append(argv)
            if len(calls) >= 2:
                raise StopIteration()

        cfg = KioskConfig(user="kiosk", session="kiosk", launch_mode="keepalive", command=["/usr/games/gnome-chess"])
        with self.assertRaises(StopIteration):
            execute_session_primitives(cfg, run_fn=fake_run, sleep_fn=lambda _s: None)
        self.assertEqual(len(calls), 2)

    def test_build_target_exec_returns_primitive_command_directly(self) -> None:
        cfg = KioskConfig(command=["mpv", "--fs", "/srv/media"])
        self.assertEqual(build_target_exec(cfg), ["mpv", "--fs", "/srv/media"])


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

    def test_has_battery_detection_excludes_hid_peripherals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ps = Path(tmp)
            # Desktop: only AC mains
            (ps / "AC").mkdir()
            (ps / "AC" / "type").write_text("Mains\n", encoding="utf-8")
            self.assertFalse(has_battery(ps))

            # Desktop with wireless mouse battery (scope=Device) -> still False
            (ps / "hidpp_battery_0").mkdir()
            (ps / "hidpp_battery_0" / "type").write_text("Battery\n", encoding="utf-8")
            (ps / "hidpp_battery_0" / "scope").write_text("Device\n", encoding="utf-8")
            self.assertFalse(has_battery(ps))

            # Laptop / handheld system battery -> True
            (ps / "BAT0").mkdir()
            (ps / "BAT0" / "type").write_text("Battery\n", encoding="utf-8")
            (ps / "BAT0" / "scope").write_text("System\n", encoding="utf-8")
            self.assertTrue(has_battery(ps))

    def test_username_validation_and_root_privileged(self) -> None:
        self.assertTrue(is_user_privileged("root"))
        self.assertEqual(validate_new_username("kiosk_display01"), "kiosk_display01")
        for bad in ("root", "A", "123user", "bad user", "x"):
            with self.assertRaises(ValueError):
                validate_new_username(bad)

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
        self.assertIn("timers.target", boot_unit)
        self.assertIn("ConditionKernelCommandLine=anduinos.kiosk=1", hotkey_unit)

        grub_cfg = (PKG_ROOT / "data/grub/95-anduinos-kiosk.cfg").read_text(encoding="utf-8")
        self.assertIn(r"\${anduinos_kiosk_args}", grub_cfg)

        wayland_desktop = (PKG_ROOT / "data/wayland/anduinos-kiosk.desktop").read_text(encoding="utf-8")
        self.assertIn("X-GDM-SessionRegisters=true", wayland_desktop)

        autostart_desktop = (PKG_ROOT / "data/autostart/anduinos-kiosk-desktop-launch.desktop").read_text(encoding="utf-8")
        self.assertIn("desktop-autostart-gate", autostart_desktop)
        gate_script = (PKG_ROOT / "scripts/desktop-autostart-gate").read_text(encoding="utf-8")
        self.assertIn("/run/anduinos-kiosk/desktop-autostart", gate_script)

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
        self.assertIn("# [kiosk-overlay] UUID=4cf26993 /var/log btrfs defaults,subvol=@log 0 0", rewritten)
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
        self.assertEqual(pol["Autoplay"], {"Default": "allow-audio-video", "Locked": True})
        self.assertEqual(pol["PictureInPicture"], {"Enabled": False, "Locked": True})
        self.assertEqual(pol["Preferences"]["media.autoplay.default"]["Value"], 0)
        self.assertEqual(pol["Preferences"]["media.autoplay.blocking_policy"]["Value"], 0)
        self.assertEqual(
            pol["Preferences"]["media.videocontrols.picture-in-picture.video-toggle.enabled"]["Value"],
            False,
        )
        self.assertEqual(
            pol["Preferences"]["toolkit.legacyUserProfileCustomizations.stylesheets"]["Value"],
            True,
        )

    def test_web_fullscreen_video_recipe_firefox_css_and_chromium_extension(self) -> None:
        sess, mode, argv = compile_recipe_to_primitives(
            RecipeConfig(
                kind="web",
                browser="firefox",
                urls=["https://tv.cctv.com/live/cctv1"],
                web_fullscreen_video=True,
            )
        )
        self.assertEqual(
            (sess, mode, argv),
            (
                "kiosk",
                "keepalive",
                ["anduinos-kiosk-web", "--fullscreen-video", "--browser", "firefox", "https://tv.cctv.com/live/cctv1"],
            ),
        )

        # Firefox first-boot profile creation + idempotent fenced CSS write & clean removal
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            cmd = build_web_launch_argv(
                "firefox",
                "https://tv.cctv.com/live/cctv1",
                fullscreen_video=True,
                home=fake_home,
                prepare_profile=True,
            )
            self.assertEqual(cmd[:3], ["firefox", "--kiosk", "--profile"])
            prof = Path(cmd[3])
            self.assertEqual(prof, resolve_firefox_profile_dir(home=fake_home, create=False))
            css_file = prof / "chrome" / "userContent.css"
            self.assertTrue(css_file.is_file())
            css_txt = css_file.read_text(encoding="utf-8")
            self.assertIn(CSS_BEGIN, css_txt)
            self.assertIn("html:has(video)", css_txt)

            # Preserves custom user CSS when stripping our fenced block
            css_file.write_text("/* user custom */\n" + css_txt, encoding="utf-8")
            sync_firefox_fullscreen_css(prof, enabled=False)
            cleaned = css_file.read_text(encoding="utf-8")
            self.assertIn("/* user custom */", cleaned)
            self.assertNotIn(CSS_BEGIN, cleaned)
            self.assertNotIn(CSS_END, cleaned)

            # Chromium Flatpak passes read-only --filesystem grant + --load-extension
            ext_dir = PKG_ROOT / "data" / "web-video-fs"
            self.assertTrue((ext_dir / "manifest.json").is_file())
            self.assertTrue((ext_dir / "content.js").is_file())
            with mock.patch("shutil.which", return_value=None):
                flatpak_cmd = build_web_launch_argv(
                    "chromium",
                    "https://tv.cctv.com/live/cctv1",
                    fullscreen_video=True,
                    ext_dir=ext_dir,
                )
            self.assertEqual(flatpak_cmd[:2], ["flatpak", "run"])
            self.assertIn(f"--filesystem={ext_dir}:ro", flatpak_cmd)
            self.assertIn(f"--load-extension={ext_dir}", flatpak_cmd)
            self.assertIn("--autoplay-policy=no-user-gesture-required", flatpak_cmd)
            self.assertEqual(flatpak_cmd[-1], "https://tv.cctv.com/live/cctv1")

    def test_chromium_chrome_enable_autoplay_and_web_waits_for_network(self) -> None:
        _s, _m, chrome_argv = compile_recipe_to_primitives(
            RecipeConfig(kind="web", browser="chrome", urls=["https://tv.cctv.com/live/cctv1"])
        )
        self.assertIn("--autoplay-policy=no-user-gesture-required", chrome_argv)
        _s2, _m2, chromium_argv = compile_recipe_to_primitives(
            RecipeConfig(kind="web", browser="chromium", urls=["https://tv.cctv.com/live/cctv1"])
        )
        self.assertIn("--autoplay-policy=no-user-gesture-required", chromium_argv)

        self.assertTrue(_command_needs_network(["firefox", "--kiosk", "https://tv.cctv.com/live/cctv1"]))
        self.assertTrue(_command_needs_network(["mpv", "--fs", "http://192.168.1.2/live.m3u8"]))
        self.assertFalse(_command_needs_network(["/usr/games/gnome-chess"]))

        waited: list[bool] = []
        web_cfg = KioskConfig(
            user="kiosk",
            session="kiosk",
            launch_mode="once",
            command=["firefox", "--kiosk", "https://tv.cctv.com/live/cctv1"],
        )
        execute_session_primitives(
            web_cfg,
            run_fn=lambda _a, check=False: None,
            hold_fn=lambda: 0,
            wait_online_fn=lambda: waited.append(True),
        )
        self.assertEqual(waited, [True])

        waited.clear()
        local_cfg = KioskConfig(
            user="kiosk",
            session="kiosk",
            launch_mode="once",
            command=["/usr/games/gnome-chess"],
        )
        execute_session_primitives(
            local_cfg,
            run_fn=lambda _a, check=False: None,
            hold_fn=lambda: 0,
            wait_online_fn=lambda: waited.append(True),
        )
        self.assertEqual(waited, [])

        nm_calls: list[list[str]] = []
        wait_for_network_online(
            timeout_seconds=12,
            which_fn=lambda name: "/usr/bin/nm-online" if name == "nm-online" else None,
            run_fn=lambda argv, check=False: nm_calls.append(argv),
        )
        self.assertEqual(nm_calls, [["nm-online", "-q", "-t", "12"]])

    def test_pause_updates_toggles_dconf_notification_banners(self) -> None:
        cfg_quiet = apply_preset(KioskConfig(), "digital_signage")
        text_q, _locks_q = build_dconf_keyfile_and_locks(cfg_quiet)
        self.assertIn("show-banners=false", text_q)

        cfg_gaming = apply_preset(KioskConfig(), "gaming_console")
        self.assertFalse(cfg_gaming.behavior.updates_paused)
        text_g, _locks_g = build_dconf_keyfile_and_locks(cfg_gaming)
        self.assertNotIn("show-banners=false", text_g)

    def test_ppt_recipe_compiles_live_cli_command(self) -> None:
        sess, mode, argv = compile_recipe_to_primitives(
            RecipeConfig(kind="ppt", ppt_file="/home/kiosk/Slides/demo.pptx", ppt_seconds=12, ppt_loop=True)
        )
        self.assertEqual((sess, mode), ("kiosk", "keepalive"))
        self.assertEqual(argv, ["anduinos-kiosk-ppt", "--seconds", "12", "--loop", "/home/kiosk/Slides/demo.pptx"])

        _s2, _m2, argv_noloop = compile_recipe_to_primitives(
            RecipeConfig(kind="ppt", ppt_file="/home/kiosk/Slides/demo.odp", ppt_seconds=0, ppt_loop=False)
        )
        self.assertEqual(argv_noloop, ["anduinos-kiosk-ppt", "--seconds", "0", "--no-loop", "/home/kiosk/Slides/demo.odp"])

    def test_ppt_patch_pptx_injects_loop_kiosk_and_slide_timings_non_mutating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "deck.pptx"
            dst = Path(tmp) / "out.pptx"
            with zipfile.ZipFile(src, "w") as z:
                z.writestr(
                    "[Content_Types].xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                    '<Default Extension="xml" ContentType="application/xml"/>'
                    "</Types>",
                )
                z.writestr(
                    "ppt/_rels/presentation.xml.rels",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>'
                    "</Relationships>",
                )
                z.writestr(
                    "ppt/slides/slide1.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld/></p:sld>',
                )
                z.writestr(
                    "ppt/slides/slide2.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld/></p:sld>',
                )

            orig_bytes = src.read_bytes()
            patch_pptx(src, dst, seconds=5, loop=True)
            self.assertEqual(src.read_bytes(), orig_bytes)

            with zipfile.ZipFile(dst, "r") as z:
                pres_props = ET.fromstring(z.read("ppt/presProps.xml"))
                show_pr = pres_props.find("{http://schemas.openxmlformats.org/presentationml/2006/main}showPr")
                self.assertIsNotNone(show_pr)
                self.assertEqual(show_pr.get("loop"), "1")
                self.assertEqual(show_pr.get("useTimings"), "1")
                kiosk_el = show_pr.find("{http://schemas.openxmlformats.org/presentationml/2006/main}kiosk")
                self.assertIsNotNone(kiosk_el)
                self.assertEqual(kiosk_el.get("restart"), "0")

                for sname in ("ppt/slides/slide1.xml", "ppt/slides/slide2.xml"):
                    sld = ET.fromstring(z.read(sname))
                    tr = sld.find("{http://schemas.openxmlformats.org/presentationml/2006/main}transition")
                    self.assertIsNotNone(tr)
                    self.assertEqual(tr.get("advClick"), "0")
                    self.assertEqual(tr.get("advTm"), "5000")

                self.assertIn("presProps.xml", z.read("ppt/_rels/presentation.xml.rels").decode("utf-8"))
                self.assertIn("/ppt/presProps.xml", z.read("[Content_Types].xml").decode("utf-8"))

    def test_ppt_patch_odp_injects_endless_and_duration_non_mutating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "deck.odp"
            dst = Path(tmp) / "out.odp"
            with zipfile.ZipFile(src, "w") as z:
                z.writestr("mimetype", "application/vnd.oasis.opendocument.presentation", compress_type=zipfile.ZIP_STORED)
                z.writestr(
                    "content.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                    ' xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"'
                    ' xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"'
                    ' xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0">'
                    "<office:automatic-styles/>"
                    "<office:body><office:presentation>"
                    '<draw:page draw:name="page1"/>'
                    "</office:presentation></office:body></office:document-content>",
                )

            orig_bytes = src.read_bytes()
            patch_odp(src, dst, seconds=6, loop=True)
            self.assertEqual(src.read_bytes(), orig_bytes)

            with zipfile.ZipFile(dst, "r") as z:
                self.assertEqual(z.getinfo("mimetype").compress_type, zipfile.ZIP_STORED)
                content = z.read("content.xml").decode("utf-8")
                self.assertIn('endless="true"', content)
                self.assertIn('pause="PT0S"', content)
                self.assertIn('transition-type="automatic"', content)
                self.assertIn('duration="PT6S"', content)

            copied = prepare_presentation_copy(src, seconds=4, loop=True, work_dir=Path(tmp) / "work")
            self.assertTrue(copied.is_file())

    def test_kiosk_helper_preflight_checks_target_file_existence_and_readability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing.pptx")
            with self.assertRaises(RuntimeError):
                _check_kiosk_user_can_read("kiosk", missing)

            real_file = Path(tmp) / "private.pptx"
            real_file.write_bytes(b"test")
            with mock.patch("os.geteuid", return_value=0), \
                 mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1)) as m_run:
                with self.assertRaises(PermissionError) as ctx:
                    _check_kiosk_user_can_read("kiosk", str(real_file))
                self.assertIn("cannot read", str(ctx.exception))
                self.assertIn("/home/kiosk/", str(ctx.exception))
                self.assertEqual(
                    m_run.call_args[0][0],
                    ["runuser", "-u", "kiosk", "--", "test", "-r", str(real_file)],
                )

            real_dir = Path(tmp) / "media_dir"
            real_dir.mkdir()
            with mock.patch("os.geteuid", return_value=0), \
                 mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as m_dir:
                _check_kiosk_user_can_read("kiosk", str(real_dir))
                self.assertEqual(
                    [c[0][0] for c in m_dir.call_args_list],
                    [
                        ["runuser", "-u", "kiosk", "--", "test", "-r", str(real_dir)],
                        ["runuser", "-u", "kiosk", "--", "test", "-x", str(real_dir)],
                    ],
                )

    def test_idle_cursor_parker_timeout_reset_and_device_filter(self) -> None:
        from anduinos_kiosk.runtime import (
            CURSOR_PARK_DEVICE_NAME,
            IdleCursorParker,
            is_physical_pointer_device,
        )

        # Device filter: accepts physical REL/ABS mice, rejects our own virtual UInput mouse and keyboards
        self.assertTrue(is_physical_pointer_device("Logitech USB Mouse", {2: [0, 1, 8]}))
        self.assertTrue(is_physical_pointer_device("QEMU USB Tablet", {3: [(0, None), (1, None)]}))
        self.assertFalse(is_physical_pointer_device(CURSOR_PARK_DEVICE_NAME, {2: [0, 1]}))
        self.assertFalse(is_physical_pointer_device("AT Translated Set 2 keyboard", {1: [1, 2, 67]}))

        # Disabled parker never parks
        parks: list[int] = []
        disabled = IdleCursorParker(enabled=False, park_fn=lambda: parks.append(1), timeout_sec=3.0, now=100.0)
        self.assertFalse(disabled.maybe_park(now=200.0))
        self.assertEqual(parks, [])

        # Enabled parker parks once after 3.0s idle, resets on physical activity and on new Wayland session
        parker = IdleCursorParker(enabled=True, park_fn=lambda: parks.append(1), timeout_sec=3.0, now=10.0)
        self.assertFalse(parker.maybe_park(now=12.9))
        self.assertTrue(parker.maybe_park(now=13.0))
        self.assertEqual(len(parks), 1)
        # Does not double-park while still idle
        self.assertFalse(parker.maybe_park(now=25.0))
        self.assertEqual(len(parks), 1)
        # Physical motion resets timer
        parker.note_activity(now=30.0)
        self.assertFalse(parker.maybe_park(now=32.5))
        self.assertTrue(parker.maybe_park(now=33.1))
        self.assertEqual(len(parks), 2)
        # New Wayland session appearance resets timer so boot cursor gets parked 3s after session start
        parker.note_session_marker(1700000001.0, now=40.0)
        self.assertFalse(parker.maybe_park(now=42.0))
        self.assertTrue(parker.maybe_park(now=43.0))
        self.assertEqual(len(parks), 3)
        # Same session marker does not re-reset
        parker.note_session_marker(1700000001.0, now=50.0)
        self.assertFalse(parker.maybe_park(now=55.0))
        # /dev/input topology change (hot-plugged USB/wireless mouse) re-arms parking after 3s
        self.assertFalse(parker.note_input_topology_change(1000, now=56.0))
        self.assertFalse(parker.note_input_topology_change(1000, now=57.0))
        self.assertFalse(parker.maybe_park(now=60.0))
        self.assertTrue(parker.note_input_topology_change(2000, now=61.0))
        self.assertFalse(parker.maybe_park(now=63.5))
        self.assertTrue(parker.maybe_park(now=64.1))
        self.assertEqual(len(parks), 4)

        # mpv video & photo recipes explicitly pass Wayland GPU fallback, --no-osc, and --cursor-autohide=3000
        _, _, v_argv = compile_recipe_to_primitives(RecipeConfig(kind="video", media_dir="/home/kiosk/Videos"))
        self.assertIn("--gpu-context=wayland", v_argv)
        self.assertIn("--vo=gpu,wlshm", v_argv)
        self.assertIn("--no-osc", v_argv)
        self.assertIn("--cursor-autohide=3000", v_argv)
        _, _, p_argv = compile_recipe_to_primitives(RecipeConfig(kind="photo", media_dir="/home/kiosk/Photos"))
        self.assertIn("--gpu-context=wayland", p_argv)
        self.assertIn("--vo=gpu,wlshm", p_argv)
        self.assertIn("--no-osc", p_argv)
        self.assertIn("--cursor-autohide=3000", p_argv)

    def test_postinst_skips_dracut_and_update_grub_when_unchanged(self) -> None:
        import os

        postinst = Path(__file__).resolve().parents[1] / "scripts" / "postinst.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            calls_log = root / "calls.log"
            state_dir = root / "state"
            dracut_dir = root / "dracut"
            dracut_dir.mkdir()
            (dracut_dir / "module-setup.sh").write_text("#!/bin/bash\ncheck() { return 0; }\n", encoding="utf-8")
            (dracut_dir / "kiosk-pre-pivot.sh").write_text("#!/bin/sh\necho v1\n", encoding="utf-8")

            boot_dir = root / "boot"
            (boot_dir / "grub").mkdir(parents=True)
            grub_cfg = boot_dir / "grub" / "grub.cfg"
            grub_cfg.write_text("# initial grub\n", encoding="utf-8")
            mods_dir = root / "modules"
            (mods_dir / "7.3.0-23-generic").mkdir(parents=True)
            (boot_dir / "initrd.img-7.3.0-23-generic").write_bytes(b"initrd")
            (mods_dir / "7.3.0-24-generic").mkdir(parents=True)
            (boot_dir / "initrd.img-7.3.0-24-generic").write_bytes(b"initrd")

            grub_d = root / "grub.d"
            grub_d.mkdir()
            (grub_d / "02_anduinos_kiosk_env").write_text("# env v1\n", encoding="utf-8")
            (grub_d / "43_anduinos_kiosk_escape").write_text("# escape v1\n", encoding="utf-8")
            grub_def_d = root / "grub.def.d"
            grub_def_d.mkdir()
            (grub_def_d / "95-anduinos-kiosk.cfg").write_text("# def v1\n", encoding="utf-8")

            lsinitrd_mode = root / "lsinitrd_has_mod"
            lsinitrd_mode.write_text("1", encoding="utf-8")

            for name, body in {
                "dracut": f'#!/bin/sh\necho "dracut:$*" >> "{calls_log}"\n',
                "update-grub": (
                    f'#!/bin/sh\necho "update-grub:$ANDUINOS_OS_PROBER_CACHE_ONLY" >> "{calls_log}"\n'
                    f'printf "02_anduinos_kiosk_env\\n43_anduinos_kiosk_escape\\n" >> "{grub_cfg}"\n'
                ),
                "lsinitrd": (
                    f'#!/bin/sh\nif [ "$(cat "{lsinitrd_mode}")" = "1" ]; then echo anduinos-kiosk; fi\n'
                ),
            }.items():
                p = fake_bin / name
                p.write_text(body, encoding="utf-8")
                p.chmod(0o755)

            def run_postinst(kver: str = "7.3.0-23-generic") -> list[str]:
                calls_log.unlink(missing_ok=True)
                env = os.environ.copy()
                env.update(
                    {
                        "PATH": f"{fake_bin}:{env.get('PATH', '/usr/bin:/bin')}",
                        "KIOSK_POSTINST_STATE_DIR": str(state_dir),
                        "KIOSK_POSTINST_DRACUT_DIR": str(dracut_dir),
                        "KIOSK_POSTINST_BOOT_DIR": str(boot_dir),
                        "KIOSK_POSTINST_MODULES_DIR": str(mods_dir),
                        "KIOSK_POSTINST_GRUB_CFG": str(grub_cfg),
                        "KIOSK_POSTINST_GRUB_D_DIR": str(grub_d),
                        "KIOSK_POSTINST_GRUB_DEFAULT_D_DIR": str(grub_def_d),
                        "KIOSK_POSTINST_KVER": kver,
                    }
                )
                subprocess.run(["sh", str(postinst), "configure"], env=env, check=True)
                return calls_log.read_text(encoding="utf-8").splitlines() if calls_log.is_file() else []

            # 1. First install: runs both dracut and update-grub once
            c1 = run_postinst()
            self.assertEqual(len(c1), 2)
            self.assertTrue(c1[0].startswith("dracut:--force --add anduinos-kiosk "))
            self.assertEqual(c1[1], "update-grub:1")

            # 2. Routine UI/Python upgrade (unchanged dracut & grub files): skips BOTH!
            c2 = run_postinst()
            self.assertEqual(c2, [])

            # 3. Dracut module edited: rebuilds dracut ONLY, still skips update-grub
            (dracut_dir / "kiosk-pre-pivot.sh").write_text("#!/bin/sh\necho v2\n", encoding="utf-8")
            c3 = run_postinst()
            self.assertEqual(len(c3), 1)
            self.assertTrue(c3[0].startswith("dracut:"))

            # 4. Kernel upgraded & new initrd already includes anduinos-kiosk: skips dracut & updates stamp
            c4 = run_postinst(kver="7.3.0-24-generic")
            self.assertEqual(c4, [])
            self.assertTrue((state_dir / "dracut.sha256").read_text(encoding="utf-8").startswith("7.3.0-24-generic "))

            # 5. Kernel changed & new initrd is missing anduinos-kiosk: rebuilds dracut
            lsinitrd_mode.write_text("0", encoding="utf-8")
            c5 = run_postinst(kver="7.3.0-23-generic")
            self.assertEqual(len(c5), 1)
            self.assertTrue(c5[0].startswith("dracut:"))

            # 6. GRUB script edited OR grub.cfg missing sections: runs update-grub ONLY
            (grub_d / "43_anduinos_kiosk_escape").write_text("# escape v2\n", encoding="utf-8")
            c6 = run_postinst(kver="7.3.0-23-generic")
            self.assertEqual(c6, ["update-grub:1"])

            grub_cfg.write_text("# regenerated without kiosk entries\n", encoding="utf-8")
            c7 = run_postinst(kver="7.3.0-23-generic")
            self.assertEqual(c7, ["update-grub:1"])
            self.assertEqual(run_postinst(kver="7.3.0-23-generic"), [])

    def test_bypass_payment_emits_gpl_notice_to_stderr(self) -> None:
        import io
        import json
        import os

        from anduinos_kiosk import cli
        from anduinos_kiosk.license_gate import emit_bypass_payment_notice

        class FakeTty(io.StringIO):
            def isatty(self) -> bool:
                return True

        # Non-TTY stream: plain text, no ANSI escapes
        plain = io.StringIO()
        emit_bypass_payment_notice(plain)
        self.assertIn("https://www.anduinos.com/pro", plain.getvalue())
        self.assertIn("GPL", plain.getvalue())
        self.assertNotIn("\033[1;31m", plain.getvalue())

        # TTY stream without NO_COLOR: bold red ANSI
        tty = FakeTty()
        with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=False):
            os.environ.pop("NO_COLOR", None)
            emit_bypass_payment_notice(tty)
        self.assertTrue(tty.getvalue().startswith("\033[1;31m"))
        self.assertTrue(tty.getvalue().endswith("\033[0m\n"))

        # NO_COLOR disables ANSI even on TTY
        tty_nocolor = FakeTty()
        with mock.patch.dict(os.environ, {"NO_COLOR": "1", "TERM": "xterm-256color"}, clear=False):
            emit_bypass_payment_notice(tty_nocolor)
        self.assertNotIn("\033[1;31m", tty_nocolor.getvalue())

        # CLI `anduinos-kiosk --bypass-payment status` emits notice to stderr and valid JSON to stdout
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with mock.patch("sys.stdout", out_buf), mock.patch("sys.stderr", err_buf):
            rc = cli.main(["--bypass-payment", "status"])
        self.assertEqual(rc, 0)
        self.assertIn("https://www.anduinos.com/pro", err_buf.getvalue())
        parsed = json.loads(out_buf.getvalue())
        self.assertTrue(parsed["pro_activated"])

    def test_all_gettext_strings_present_in_pot_and_zh_cn(self) -> None:
        import ast

        pkg_root = Path(__file__).resolve().parents[1]
        pot_text = (pkg_root / "po" / "anduinos-kiosk.pot").read_text(encoding="utf-8")
        zh_text = (pkg_root / "po" / "zh_CN.po").read_text(encoding="utf-8")

        entries: dict[str, str] = {}
        cur_id: str | None = None
        cur_str = ""
        mode: str | None = None
        for line in zh_text.splitlines():
            if line.startswith('msgid "'):
                if cur_id is not None:
                    entries[cur_id] = cur_str
                cur_id = ast.literal_eval(line[6:])
                cur_str = ""
                mode = "id"
            elif line.startswith('msgstr "'):
                cur_str = ast.literal_eval(line[7:])
                mode = "str"
            elif line.startswith('"') and mode == "id":
                cur_id = (cur_id or "") + ast.literal_eval(line)
            elif line.startswith('"') and mode == "str":
                cur_str += ast.literal_eval(line)
            elif not line.strip():
                if cur_id is not None:
                    entries[cur_id] = cur_str
                cur_id = None
                cur_str = ""
                mode = None
        if cur_id is not None:
            entries[cur_id] = cur_str

        missing = []
        for py_path in sorted((pkg_root / "src").rglob("*.py")):
            tree = ast.parse(py_path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in ("_", "N_")
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    msg = node.args[0].value
                    if not entries.get(msg, "").strip():
                        missing.append(f"{py_path.name}:{node.lineno}: {msg!r}")
        self.assertEqual(missing, [])
        self.assertIn("activation is required to configure Kiosk Mode", pot_text)

    def test_has_separate_home_mount_detection(self) -> None:
        from anduinos_kiosk.system_ops import has_separate_home_mount

        with tempfile.TemporaryDirectory() as tmp:
            m_single = Path(tmp) / "single.mountinfo"
            m_single.write_text(
                "29 1 8:2 / / rw,relatime - ext4 /dev/sda2 rw\n",
                encoding="utf-8",
            )
            self.assertFalse(has_separate_home_mount(m_single))

            m_sep = Path(tmp) / "sep.mountinfo"
            m_sep.write_text(
                "29 1 8:2 / / rw,relatime - ext4 /dev/sda2 rw\n"
                "30 29 8:3 / /home rw,relatime - ext4 /dev/sda3 rw\n",
                encoding="utf-8",
            )
            self.assertTrue(has_separate_home_mount(m_sep))

    def test_cmd_enable_hard_rejects_unsupported_non_btrfs_storage(self) -> None:
        import json
        from anduinos_kiosk.config import KioskConfig, apply_preset, hash_exit_password
        from anduinos_kiosk.helper import cmd_enable

        def _make_raw(preset_id: str, *, sys_prot: str | None = None, rollback_home: bool | None = None) -> str:
            cfg = apply_preset(KioskConfig(), preset_id)
            cfg.user = "kiosk"
            cfg.recipe.kind = "desktop"
            cfg.compile_from_recipe()
            if sys_prot is not None:
                cfg.storage.system_protection = sys_prot
            if rollback_home is not None:
                cfg.storage.rollback_home = rollback_home
            cfg.exit_password_salt, cfg.exit_password_hash = hash_exit_password("1234")
            return json.dumps(cfg.to_dict(include_secrets=True))

        fake_pw = mock.Mock(pw_uid=1001, pw_gid=1001)
        with mock.patch("anduinos_kiosk.helper.require_pro_license_exact"), \
             mock.patch("anduinos_kiosk.helper.pwd.getpwnam", return_value=fake_pw), \
             mock.patch("anduinos_kiosk.helper.is_user_privileged", return_value=False), \
             mock.patch("anduinos_kiosk.helper._preflight_dependencies"), \
             mock.patch("anduinos_kiosk.helper.save_configs") as m_save, \
             mock.patch("anduinos_kiosk.helper.write_grubenv", return_value=Path("/tmp/kiosk-grubenv")) as m_grub:

            # 1) Non-Btrfs + separate /home: rollback_home=True MUST be hard-rejected (no silent downgrade)
            with mock.patch("anduinos_kiosk.helper.is_btrfs_root", return_value=False), \
                 mock.patch("anduinos_kiosk.helper.has_separate_home_mount", return_value=True):
                with self.assertRaisesRegex(ValueError, "rollback_home"):
                    cmd_enable(_make_raw("public_terminal"), bypass_payment=True)
                m_save.assert_not_called()
                m_grub.assert_not_called()

                # btrfs_rollback MUST also be rejected on non-Btrfs
                with self.assertRaisesRegex(ValueError, "btrfs_rollback"):
                    cmd_enable(_make_raw("advanced", sys_prot="btrfs_rollback", rollback_home=False), bypass_payment=True)
                m_save.assert_not_called()

                # overlayfs + Keep Data IS allowed when /home is a separate mount
                res = cmd_enable(_make_raw("digital_signage"), bypass_payment=True)
                self.assertTrue(res["ok"])
                self.assertEqual(res["env"]["anduinos_kiosk_overlay"], "1")
                self.assertEqual(res["env"]["anduinos_kiosk_rollback_home"], "0")

            m_save.reset_mock()
            m_grub.reset_mock()

            # 2) Single-partition ext4 (non-Btrfs, no separate /home): overlayfs MUST be hard-rejected
            with mock.patch("anduinos_kiosk.helper.is_btrfs_root", return_value=False), \
                 mock.patch("anduinos_kiosk.helper.has_separate_home_mount", return_value=False):
                with self.assertRaisesRegex(ValueError, "OverlayFS"):
                    cmd_enable(_make_raw("digital_signage"), bypass_payment=True)
                m_save.assert_not_called()
                m_grub.assert_not_called()

                # Writable mode (none + Keep Data) succeeds cleanly on single-partition ext4
                res2 = cmd_enable(_make_raw("gaming_console"), bypass_payment=True)
                self.assertTrue(res2["ok"])
                self.assertEqual(res2["env"]["anduinos_kiosk_overlay"], "0")
                self.assertEqual(res2["env"]["anduinos_kiosk_rollback_home"], "0")

    def test_grub_escape_preserves_luks2_params_key_handoff_and_separate_boot(self) -> None:
        import os

        script = Path(__file__).resolve().parents[1] / "data" / "grub" / "43_anduinos_kiosk_escape"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            boot_dir = tmp_path / "boot"
            boot_dir.mkdir()
            (boot_dir / "vmlinuz-7.3.0-23-generic").write_bytes(b"vmlinuz")
            (boot_dir / "initrd.img-7.3.0-23-generic").write_bytes(b"initrd")

            grub_default = tmp_path / "grub"
            grub_default_d = tmp_path / "grub.d"
            grub_default_d.mkdir()
            key_file = tmp_path / "machine.key"
            key_file.write_bytes(b"K" * 64)

            probe = tmp_path / "fake-grub-probe"
            probe.write_text(
                "#!/bin/sh\n"
                'target=""; path=""\n'
                'for a in "$@"; do\n'
                '  case "$a" in --target=*) target="${a#--target=}" ;; *) path="$a" ;; esac\n'
                "done\n"
                'if [ "$path" = "/" ]; then\n'
                '  [ "$target" = "fs_uuid" ] && echo "$FAKE_ROOT_UUID" || echo "$FAKE_ROOT_FS"\n'
                "else\n"
                '  [ "$target" = "fs_uuid" ] && echo "$FAKE_BOOT_UUID" || echo "$FAKE_BOOT_FS"\n'
                "fi\n",
                encoding="utf-8",
            )
            probe.chmod(0o755)

            # Case 1: LUKS2 encrypted Btrfs Pro root (same /boot on encrypted @root)
            grub_default.write_text(
                'GRUB_CMDLINE_LINUX="rd.luks.uuid=luks-aaaa-bbbb"\n'
                'GRUB_CMDLINE_LINUX_DEFAULT="quiet splash"\n',
                encoding="utf-8",
            )
            (grub_default_d / "50-anduinos-crypt.cfg").write_text(
                'GRUB_ENABLE_CRYPTODISK=y\n'
                'GRUB_ANDUINOS_CRYPT_HANDOFF=y\n',
                encoding="utf-8",
            )
            (grub_default_d / "95-anduinos-kiosk.cfg").write_text(
                'GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT \\${anduinos_kiosk_args}"\n',
                encoding="utf-8",
            )
            env1 = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "GRUB_PROBE": str(probe),
                "BOOT_DIR": str(boot_dir),
                "GRUB_DEFAULT_FILE": str(grub_default),
                "GRUB_DEFAULT_D": str(grub_default_d),
                "ANDUINOS_LUKS_KEY_PATH": str(key_file),
                "FAKE_ROOT_UUID": "root-uuid-1111",
                "FAKE_ROOT_FS": "btrfs",
                "FAKE_BOOT_UUID": "root-uuid-1111",
                "FAKE_BOOT_FS": "btrfs",
            }
            out1 = subprocess.check_output(["sh", str(script)], env=env1, text=True)
            self.assertIn("Normal Desktop — Bypass Kiosk Once", out1)
            self.assertIn("search --no-floppy --fs-uuid --set=root root-uuid-1111", out1)
            self.assertIn(
                "linux /@root/boot/vmlinuz-7.3.0-23-generic root=UUID=root-uuid-1111 ro rootflags=subvol=@root rd.luks.uuid=luks-aaaa-bbbb quiet splash",
                out1,
            )
            self.assertIn(
                "initrd /@root/boot/initrd.img-7.3.0-23-generic newc:/anduinos-unlock.key:/@root/etc/anduinos-luks/machine.key",
                out1,
            )
            self.assertNotIn("anduinos_kiosk_args", out1)
            self.assertNotIn("anduinos.kiosk", out1)

            # Case 2: Separate /boot ext4 partition + unencrypted ext4 root
            (grub_default_d / "50-anduinos-crypt.cfg").unlink()
            grub_default.write_text(
                'GRUB_CMDLINE_LINUX=""\n'
                'GRUB_CMDLINE_LINUX_DEFAULT="quiet splash anduinos.kiosk=1"\n',
                encoding="utf-8",
            )
            env2 = dict(env1)
            env2.update({
                "FAKE_ROOT_UUID": "root-uuid-2222",
                "FAKE_ROOT_FS": "ext4",
                "FAKE_BOOT_UUID": "boot-uuid-3333",
                "FAKE_BOOT_FS": "ext4",
            })
            out2 = subprocess.check_output(["sh", str(script)], env=env2, text=True)
            self.assertIn("search --no-floppy --fs-uuid --set=root boot-uuid-3333", out2)
            self.assertIn("linux /vmlinuz-7.3.0-23-generic root=UUID=root-uuid-2222 ro quiet splash", out2)
            self.assertIn("initrd /initrd.img-7.3.0-23-generic\n", out2)
            self.assertNotIn("newc:/anduinos-unlock.key", out2)
            self.assertNotIn("anduinos.kiosk", out2)

    def test_audit_078_quiet_mode_pauses_anduinos_updater_system_and_user_units(self) -> None:
        import os

        from anduinos_kiosk.runtime import (
            PAUSED_UPDATE_UNITS,
            PAUSED_USER_UPDATE_UNITS,
            _pause_update_units,
        )

        self.assertIn("anduinos-system-updater-refresh.timer", PAUSED_UPDATE_UNITS)
        self.assertIn("anduinos-system-updater-refresh.service", PAUSED_UPDATE_UNITS)
        self.assertIn("anduinos-system-updater-notify.timer", PAUSED_USER_UPDATE_UNITS)
        self.assertIn("anduinos-system-updater-notify.service", PAUSED_USER_UPDATE_UNITS)

        with tempfile.TemporaryDirectory() as tmp:
            sys_dir = Path(tmp) / "sys"
            user_dir = Path(tmp) / "user"
            _pause_update_units(sys_run_dir=sys_dir, user_run_dir=user_dir, invoke_systemctl=False)
            for unit in PAUSED_UPDATE_UNITS:
                self.assertEqual(os.readlink(sys_dir / unit), "/dev/null")
            for unit in PAUSED_USER_UPDATE_UNITS:
                self.assertEqual(os.readlink(user_dir / unit), "/dev/null")

    def test_audit_078_exit_cleanup_and_reconfigure_removed_and_shortcuts_locked(self) -> None:
        from anduinos_kiosk.helper import cleanup_kiosk_exit_artifacts
        from anduinos_kiosk.runtime import build_dconf_keyfile_and_locks
        from anduinos_kiosk.web import sync_firefox_fullscreen_css

        pkg_root = Path(__file__).resolve().parents[1]
        gui_src = (pkg_root / "src" / "anduinos_kiosk" / "gui.py").read_text(encoding="utf-8")
        helper_src = (pkg_root / "src" / "anduinos_kiosk" / "helper.py").read_text(encoding="utf-8")
        self.assertNotIn("Exit & Reconfigure", gui_src)
        self.assertNotIn("--reconfigure", gui_src)
        self.assertNotIn("--reconfigure", helper_src)
        self.assertNotIn("100% offline?", gui_src)

        cfg = KioskConfig(user="kioskuser")
        cfg.behavior.block_shortcuts = True
        dconf_text, locks = build_dconf_keyfile_and_locks(cfg)
        self.assertIn("terminal=@as []", dconf_text)
        self.assertIn("/org/gnome/settings-daemon/plugins/media-keys/terminal", locks)

        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = Path(tmp) / "snaps"
            (snap_dir / "golden-root").mkdir(parents=True)
            (snap_dir / "golden-home").mkdir(parents=True)
            home_dir = Path(tmp) / "home"
            prof = home_dir / ".mozilla" / "firefox" / "kiosk.default-release"
            prof.mkdir(parents=True)
            (home_dir / ".mozilla" / "firefox" / "profiles.ini").write_text(
                "[Profile0]\nName=kiosk\nIsRelative=1\nPath=kiosk.default-release\nDefault=1\n",
                encoding="utf-8",
            )
            css_path = sync_firefox_fullscreen_css(prof, enabled=True)
            self.assertIn("ANDUINOS-KIOSK-FULLSCREEN-VIDEO", css_path.read_text(encoding="utf-8"))

            deleted: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                deleted.append(list(cmd))
                Path(cmd[-1]).rmdir()
                return mock.Mock(returncode=0)

            with mock.patch("anduinos_kiosk.helper.subprocess.run", side_effect=fake_run):
                res = cleanup_kiosk_exit_artifacts(cfg, snapshot_dir=snap_dir, user_home=home_dir)

            self.assertEqual(len(res["removed_snapshots"]), 2)
            self.assertEqual(len(res["cleaned_css"]), 1)
            self.assertFalse(snap_dir.exists())
            self.assertNotIn("ANDUINOS-KIOSK-FULLSCREEN-VIDEO", css_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
