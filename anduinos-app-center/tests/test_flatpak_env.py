"""Unit tests for dynamic Flatpak remotes enumeration, AppStream discovery, and installed state."""

from __future__ import annotations

import gzip
import pathlib
import subprocess
import tempfile
import unittest

from anduinos_app_center.flatpak_env import FlatpakEnvironment, parse_flatpak_keyfile_permissions


def _cp(stdout: str = "", rc: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["flatpak"], returncode=rc, stdout=stdout, stderr="")


class FlatpakEnvironmentTests(unittest.TestCase):
    def test_dynamic_remotes_supports_china_mirrors_and_skips_disabled(self):
        def fake_run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            if "--system" in cmd:
                return _cp(
                    "flathub\thttps://mirrors.ustc.edu.cn/flathub\tFlathub (USTC)\tsystem\n"
                    "flathub-beta\thttps://flathub.org/beta-repo/\tFlathub Beta\tsystem,disabled\n"
                    "custom-org\thttps://repo.example.org/flatpak\tCustom Org\tsystem\n"
                )
            if "--user" in cmd:
                return _cp("sjtu\thttps://mirror.sjtu.edu.cn/flathub\tSJTU Mirror\tuser\n")
            return _cp("", 1)

        env = FlatpakEnvironment(runner=fake_run)
        remotes = env.list_remotes(include_user=True, include_disabled=False)
        self.assertEqual([r.name for r in remotes], ["flathub", "custom-org", "sjtu"])
        self.assertTrue(remotes[0].is_flathub_compatible)
        self.assertFalse(remotes[1].is_flathub_compatible)
        self.assertTrue(remotes[2].is_flathub_compatible)

        all_remotes = env.list_remotes(include_user=True, include_disabled=True)
        self.assertIn("flathub-beta", [r.name for r in all_remotes])

    def test_find_appstream_sources_discovers_all_enabled_remotes_system_first(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            sys_root = root / "sys"
            usr_root = root / "usr"
            for base, remote in ((sys_root, "flathub"), (sys_root, "custom-org"), (usr_root, "user-repo")):
                active = base / "appstream" / remote / "x86_64" / "active"
                (active / "icons" / "128x128").mkdir(parents=True, exist_ok=True)
                with gzip.open(active / "appstream.xml.gz", "wb") as gz:
                    gz.write(b"<components/>")

            def fake_run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
                if "--system" in cmd:
                    return _cp(
                        "custom-org\thttps://repo.example.org/\tCustom\tsystem\n"
                        "flathub\thttps://mirrors.ustc.edu.cn/flathub\tFlathub\tsystem\n"
                    )
                return _cp("user-repo\thttps://user.example.org/\tUser\tuser\n")

            env = FlatpakEnvironment(system_root=sys_root, user_root=usr_root, runner=fake_run)
            sources = env.find_appstream_sources(include_user=True)
            self.assertEqual([(s.remote_name, s.scope) for s in sources], [
                ("flathub", "system"),
                ("custom-org", "system"),
                ("user-repo", "user"),
            ])
            self.assertIsNotNone(sources[0].icons_dir)

    def test_list_installed_deduplicates_system_and_user_preferring_system(self):
        def fake_run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            if "list" in cmd:
                return _cp(
                    "org.blender.Blender\tuser\t4.3.0\t800 MB\tflathub\n"
                    "org.blender.Blender\tsystem\t4.4.0\t820 MB\tflathub\n"
                    "com.obsproject.Studio\tsystem\t31.0\t450 MB\tflathub\n"
                    "org.kde.krita\tuser\t5.2.9\t300 MB\tflathub\n"
                )
            return _cp()

        env = FlatpakEnvironment(runner=fake_run)
        installed = env.list_installed_apps()
        self.assertEqual(set(installed), {"org.blender.Blender", "com.obsproject.Studio", "org.kde.krita"})
        self.assertEqual(installed["org.blender.Blender"].scope, "system")
        self.assertEqual(installed["org.blender.Blender"].version, "4.4.0")
        self.assertEqual(installed["org.kde.krita"].scope, "user")

    def test_list_available_updates_unions_system_and_user(self):
        def fake_run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            if "--system" in cmd:
                return _cp("org.blender.Blender\ncom.obsproject.Studio\n")
            if "--user" in cmd:
                return _cp("org.kde.krita\n")
            return _cp("", 1)

        env = FlatpakEnvironment(runner=fake_run)
        self.assertEqual(
            env.list_available_updates(),
            {"org.blender.Blender", "com.obsproject.Studio", "org.kde.krita"},
        )

    def test_parse_flatpak_keyfile_permissions(self):
        sample = """[Context]
shared=network;ipc;
sockets=x11;wayland;pulseaudio;
devices=dri;
filesystems=home;xdg-download;
"""
        badges = parse_flatpak_keyfile_permissions(sample)
        titles = {b.title: b.level for b in badges}
        self.assertEqual(titles["Home folder access"], "standard")
        self.assertEqual(titles["Network access"], "standard")
        self.assertEqual(titles["GPU acceleration"], "safe")
        self.assertEqual(titles["Wayland display"], "safe")
        self.assertEqual(titles["Legacy X11 windowing"], "standard")

    def test_high_risk_paths_bus_sockets_and_truncation_visibility(self):
        sample = """[Context]
shared=network;
sockets=wayland;x11;session-bus;ssh-auth;
features=devel;
filesystems=~/.ssh;xdg-config/autostart;xdg-download;xdg-pictures;xdg-music;

[Session Bus Policy]
org.freedesktop.Flatpak=talk
"""
        badges = parse_flatpak_keyfile_permissions(sample)
        by_title = {b.title: b for b in badges}
        self.assertEqual(by_title["Sensitive folder access"].level, "broad")
        self.assertIn("~/.ssh", by_title["Sensitive folder access"].detail)
        self.assertEqual(by_title["Host & bus access"].level, "broad")
        self.assertIn("org.freedesktop.Flatpak", by_title["Host & bus access"].detail)
        self.assertEqual(by_title["Credential agent access"].level, "broad")
        self.assertEqual(by_title["Debugging & tracing"].level, "broad")
        self.assertEqual(by_title["Wayland display"].level, "safe")
        self.assertEqual(by_title["Legacy X11 windowing"].level, "standard")
        self.assertIn("+1 more", by_title["Scoped folder access"].detail)

        root_badges = parse_flatpak_keyfile_permissions("[Context]\nfilesystems=/;\n")
        self.assertEqual({b.title: b.level for b in root_badges}["Full system files"], "broad")

        reset_badges = parse_flatpak_keyfile_permissions("[Context]\nfilesystems=host-reset;\n")
        self.assertEqual({b.title: b.level for b in reset_badges}["Full system files"], "broad")

        tilde_badges = parse_flatpak_keyfile_permissions("[Context]\nfilesystems=~;\n")
        self.assertEqual({b.title: b.level for b in tilde_badges}["Home folder access"], "standard")

        parent_cfg = parse_flatpak_keyfile_permissions(
            "[Context]\nfilesystems=xdg-config;~/.local/share;\n\n[System Bus Policy]\norg.freedesktop.systemd1=talk\norg.freedesktop.UDisks2=talk\n"
        )
        parent_map = {b.title: b for b in parent_cfg}
        self.assertEqual(parent_map["Sensitive folder access"].level, "broad")
        self.assertIn("xdg-config", parent_map["Sensitive folder access"].detail)
        self.assertEqual(parent_map["Host & bus access"].level, "broad")
        self.assertIn("org.freedesktop.systemd1", parent_map["Host & bus access"].detail)

    def test_permission_badges_use_translatable_templates_without_fstring_baking(self):
        from unittest import mock
        from anduinos_app_center import flatpak_env

        seen_msgids: list[str] = []

        def fake_gettext(msg: str) -> str:
            seen_msgids.append(msg)
            return f"TR:{msg}"

        with mock.patch.object(flatpak_env, "_", side_effect=fake_gettext):
            badges = flatpak_env.build_permission_badges(
                filesystems=["xdg-download:ro", "xdg-pictures"],
                shared=["network"],
                sockets=["wayland"],
                devices=["dri"],
            )
        self.assertIn("Limited to specific folders (%s)", seen_msgids)
        scoped_badge = next(b for b in badges if "xdg-download" in b.detail)
        self.assertEqual(scoped_badge.detail, "TR:Limited to specific folders (xdg-download, xdg-pictures)")

    def test_check_available_updates_reports_offline_when_system_fails_even_if_user_ok(self):
        def fake_run(cmd, _timeout):
            if "--system" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "Could not resolve hostname")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        env = FlatpakEnvironment(runner=fake_run)
        updates, ok = env.check_available_updates()
        self.assertEqual(updates, set())
        self.assertFalse(ok)

    def test_sync_appstream_runs_noninteractive_for_enabled_scopes_and_handles_errors(self):
        # 1. System remote only -> runs --system --noninteractive (skips --user)
        seen_cmds: list[list[str]] = []

        def ok_system_only(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            seen_cmds.append(cmd)
            if "remotes" in cmd and "--system" in cmd:
                return _cp("flathub\thttps://dl.flathub.org/repo/\tFlathub\tsystem\n")
            if "remotes" in cmd and "--user" in cmd:
                return _cp("")
            if "update" in cmd and "--appstream" in cmd and "--system" in cmd:
                return _cp("Updating appstream data for remote flathub\n")
            return _cp("", 1)

        env = FlatpakEnvironment(runner=ok_system_only)
        ok, err = env.sync_appstream()
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertIn(["flatpak", "update", "--appstream", "--system", "--noninteractive"], seen_cmds)
        self.assertNotIn(["flatpak", "update", "--appstream", "--user", "--noninteractive"], seen_cmds)

        # 2. System fails offline -> returns clean last stderr line
        def offline_system(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            if "remotes" in cmd and "--system" in cmd:
                return _cp("flathub\thttps://dl.flathub.org/repo/\tFlathub\tsystem\n")
            if "remotes" in cmd:
                return _cp("")
            return subprocess.CompletedProcess(
                cmd, 1, "", "Warning: mirror unreachable\nerror: Unable to load summary from remote flathub\n"
            )

        env2 = FlatpakEnvironment(runner=offline_system)
        ok2, err2 = env2.sync_appstream()
        self.assertFalse(ok2)
        self.assertIn("Unable to load summary", err2)

        # 2b. Flatpak CLI quirk: exits 0 while printing localized `Error updating appstream2: ...` to stderr when offline
        def soft_zero_offline(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            if "remotes" in cmd and "--system" in cmd:
                return _cp("flathub\thttps://dl.flathub.org/repo/\tFlathub\tsystem\n")
            if "remotes" in cmd:
                return _cp("")
            return subprocess.CompletedProcess(
                cmd,
                0,
                "正在为远程仓库 flathub 更新 appstream 数据\n",
                "更新时出错: Error updating appstream2: 在远程仓库 flathub 中没有引用“appstream2/x86_64”\n",
            )

        env2b = FlatpakEnvironment(runner=soft_zero_offline)
        ok2b, err2b = env2b.sync_appstream()
        self.assertFalse(ok2b)
        self.assertEqual(err2b, "Could not download the Flathub catalog.")

        # 3. Timeout -> clean translatable error
        def timeout_run(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            if "remotes" in cmd and "--system" in cmd:
                return _cp("flathub\thttps://dl.flathub.org/repo/\tFlathub\tsystem\n")
            if "remotes" in cmd:
                return _cp("")
            raise subprocess.TimeoutExpired(cmd, 120.0)

        env3 = FlatpakEnvironment(runner=timeout_run)
        ok3, err3 = env3.sync_appstream()
        self.assertFalse(ok3)
        self.assertIn("Timed out", err3)

        # 4. Zero remotes -> explicit message without invoking `flatpak update`
        with tempfile.TemporaryDirectory() as empty_td:
            env4 = FlatpakEnvironment(
                system_root=pathlib.Path(empty_td) / "sys",
                user_root=pathlib.Path(empty_td) / "usr",
                runner=lambda cmd, _t: _cp(""),
            )
            ok4, err4 = env4.sync_appstream()
            self.assertFalse(ok4)
            self.assertIn("No Flatpak remotes", err4)

    def test_engine_sync_appstream_and_reload_populates_fresh_catalog(self):
        from anduinos_app_center.engine import StoreEngine
        from anduinos_app_center.flathub_api import FlathubApiClient

        sample_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<components version="0.8">'
            b'<component type="desktop-application">'
            b"<id>org.videolan.VLC</id>"
            b"<name>VLC</name>"
            b"<summary>Media player</summary>"
            b"</component>"
            b"</components>"
        )

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            sys_root = root / "sys"
            usr_root = root / "usr"

            def fake_run(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
                if "remotes" in cmd and "--system" in cmd:
                    return _cp("flathub\thttps://dl.flathub.org/repo/\tFlathub\tsystem\n")
                if "update" in cmd and "--appstream" in cmd and "--system" in cmd:
                    active = sys_root / "appstream" / "flathub" / "x86_64" / "active"
                    active.mkdir(parents=True, exist_ok=True)
                    with gzip.open(active / "appstream.xml.gz", "wb") as gz:
                        gz.write(sample_xml)
                    return _cp("")
                return _cp("")

            env = FlatpakEnvironment(system_root=sys_root, user_root=usr_root, runner=fake_run)
            engine = StoreEngine(
                cache_root=root / "cache",
                locale_tag="en_US",
                flatpak_env=env,
                api_client=FlathubApiClient(root / "api", root / "shots", http_get=lambda _u, _t: b"{}"),
            )
            try:
                self.assertEqual(engine.ensure_catalog(), 0)
                self.assertEqual([r.name for r in engine.remotes], ["flathub"])
                count, ok, err = engine.sync_appstream_and_reload()
                self.assertTrue(ok)
                self.assertEqual(err, "")
                self.assertEqual(count, 1)
                self.assertIn("org.videolan.VLC", engine.apps)
            finally:
                engine.close()


if __name__ == "__main__":
    unittest.main()
