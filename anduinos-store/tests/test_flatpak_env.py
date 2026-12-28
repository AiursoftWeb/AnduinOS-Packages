"""Unit tests for dynamic Flatpak remotes enumeration, AppStream discovery, and installed state."""

from __future__ import annotations

import gzip
import pathlib
import subprocess
import tempfile
import unittest

from anduinos_store.flatpak_env import FlatpakEnvironment, parse_flatpak_keyfile_permissions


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

    def test_permission_badges_use_translatable_templates_without_fstring_baking(self):
        from unittest import mock
        from anduinos_store import flatpak_env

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


if __name__ == "__main__":
    unittest.main()
