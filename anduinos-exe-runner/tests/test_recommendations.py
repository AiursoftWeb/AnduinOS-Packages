import gettext
import glob
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest


PKG_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RECS_PATH = os.path.join(PKG_DIR, "assets", "recommendations.json")
RUNNER_PATH = os.path.join(PKG_DIR, "assets", "anduinos-exe-runner")
PO_DIR = os.path.join(PKG_DIR, "po")

FORBIDDEN_DOMAINS = (
    "zorin.com",
    "zorinos.com",
)

APP_ID_RE = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+){2,}$")


def load_runner_module():
    """Import assets/anduinos-exe-runner without requiring a display or GTK runtime."""
    fake_gi = types.ModuleType("gi")
    fake_gi.require_version = lambda *args, **kwargs: None
    fake_repo = types.ModuleType("gi.repository")
    for mod_name in ("Gtk", "Adw", "GLib", "Gio", "Pango"):
        mod = types.ModuleType(mod_name)
        if mod_name == "Adw":
            mod.Application = type("Application", (), {})
        setattr(fake_repo, mod_name, mod)
    fake_gi.repository = fake_repo

    prev_gi = sys.modules.get("gi")
    prev_repo = sys.modules.get("gi.repository")
    sys.modules["gi"] = fake_gi
    sys.modules["gi.repository"] = fake_repo
    try:
        loader = importlib.machinery.SourceFileLoader("anduinos_exe_runner_mod", RUNNER_PATH)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module
    finally:
        if prev_gi is None:
            sys.modules.pop("gi", None)
        else:
            sys.modules["gi"] = prev_gi
        if prev_repo is None:
            sys.modules.pop("gi.repository", None)
        else:
            sys.modules["gi.repository"] = prev_repo


def synthesize_sample(pattern: str) -> str:
    s = pattern.lstrip("^").rstrip("$")
    s = re.sub(r"\\s\+", " ", s)
    s = re.sub(r"\\s\*", " ", s)
    s = re.sub(r"\\b", "", s)
    s = re.sub(r"\[0-9\]\+", "1", s)
    s = re.sub(r"\\d\+", "1", s)
    s = re.sub(r"\([^()|]+\|[^()]+\)", lambda m: m.group(0)[1:-1].split("|")[0], s)
    s = re.sub(r"\([^()]+\)\?", "", s)
    s = re.sub(r"\([^()]+\)", lambda m: m.group(0)[1:-1], s)
    s = s.replace(r".*\.", "1.")
    s = s.replace(".*", "1")
    s = s.replace(r"\.", ".")
    s = s.replace("?", "")
    return s


class RecommendationsAuditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(RECS_PATH, encoding="utf-8") as f:
            cls.recs = json.load(f)
        cls.runner = load_runner_module()
        cls.compiled = [
            (idx, rec, re.compile(rec["pattern"], re.IGNORECASE))
            for idx, rec in enumerate(cls.recs)
        ]

    def test_schema_and_hygiene(self):
        seen_patterns = set()
        seen_targets = set()
        valid_templates = set(self.runner.RECOMMENDATION_REASON_TEMPLATES.keys())

        for idx, rec in enumerate(self.recs):
            pat = rec.get("pattern", "")
            self.assertTrue(pat.startswith("^") and pat.endswith("$"), f"#{idx} not anchored: {pat}")
            self.assertNotIn(pat, seen_patterns, f"Duplicate pattern at #{idx}: {pat}")
            seen_patterns.add(pat)

            # Must match .exe or .msi only (is_supported_windows_file rejects other extensions)
            self.assertRegex(
                pat,
                r"\\\.(exe|msi|\(exe\|msi\))\$$",
                f"#{idx} does not end with escaped .exe/.msi: {pat}",
            )
            for unreachable in ("|zip", "|msix", "|iso"):
                self.assertNotIn(unreachable, pat.lower(), f"#{idx} contains unreachable ext: {pat}")

            target = rec.get("target", "")
            self.assertTrue(target, f"#{idx} missing target")
            self.assertNotIn("unknown app", target.lower(), f"#{idx} has Unknown App placeholder")
            self.assertNotIn(target.lower(), seen_targets, f"Duplicate target at #{idx}: {target}")
            seen_targets.add(target.lower())

            tmpl = rec.get("template")
            self.assertIn(tmpl, valid_templates, f"#{idx} invalid template: {tmpl}")

            if "app_id" in rec:
                self.assertRegex(rec["app_id"], APP_ID_RE, f"#{idx} malformed app_id: {rec['app_id']}")

            if "docs_url" in rec:
                url = rec["docs_url"]
                self.assertTrue(url.startswith("https://"), f"#{idx} non-HTTPS docs_url: {url}")
                for bad in FORBIDDEN_DOMAINS:
                    self.assertNotIn(bad, url.lower(), f"#{idx} forbidden competitor URL: {url}")

            # Ensure action button exists unless explicitly informational/preinstalled
            if "app_name" in rec and tmpl not in ("preinstalled", "sdk_runtime", "antivirus"):
                self.assertTrue(
                    "app_id" in rec or "docs_url" in rec,
                    f"#{idx} ({target}) has app_name without app_id or docs_url",
                )

            # Semantic consistency guards
            app_name = rec.get("app_name") or target
            if tmpl == "creative_drm":
                self.assertNotEqual(
                    app_name.lower(), target.lower(),
                    f"#{idx} creative_drm recommends itself ({target})",
                )
            if tmpl == "native_alternative":
                self.assertNotEqual(
                    app_name.lower(), target.lower(),
                    f"#{idx} native_alternative has app_name == target ({target})",
                )
            if tmpl in ("web_app", "linux_download"):
                self.assertIn("docs_url", rec, f"#{idx} ({target}) {tmpl} missing docs_url")
            for awkward in ("website", "download page", "instructions"):
                self.assertNotIn(
                    awkward,
                    (rec.get("app_name") or "").lower(),
                    f"#{idx} awkward app_name: {rec.get('app_name')!r}",
                )

    def test_no_rule_shadowing(self):
        for idx, rec, rx in self.compiled:
            sample = synthesize_sample(rec["pattern"])
            if not rx.match(sample):
                continue
            for prev_idx, prev_rec, prev_rx in self.compiled[:idx]:
                self.assertIsNone(
                    prev_rx.match(sample),
                    f"Rule #{idx} ({rec['target']}) is shadowed by #{prev_idx} ({prev_rec['target']}) on {sample!r}",
                )

    def test_real_world_filename_regression_matrix(self):
        cases = [
            ("Rufus-4.5.exe", "io.gitlab.adhami3310.Impression"),
            ("cpu-z_2.09-en.exe", "io.missioncenter.MissionCenter"),
            ("cpuz_x64.exe", "io.missioncenter.MissionCenter"),
            ("cpuz_x32.exe", "io.missioncenter.MissionCenter"),
            ("gpuz.exe", "io.missioncenter.MissionCenter"),
            ("WinDirStat-x64.msi", "org.gnome.baobab"),
            ("VSCodeUserSetup-x64-1.95.0.exe", "com.visualstudio.code"),
            ("GoLand-2026.1.exe", "com.jetbrains.GoLand"),
            ("gog_galaxy_2.0.exe", "com.heroicgameslauncher.hgl"),
            ("GoogleEarthProWin-Setup.exe", "https://www.google.com/earth/about/versions/#download-pro"),
            ("GoogleDriveSetup.exe", None),
            ("go1.23.4.windows-amd64.msi", "https://learn.microsoft.com/en-us/dotnet/core/install/linux"),
            ("Thunderbird Setup 128.0.exe", "org.mozilla.thunderbird"),
            ("Thunder11Setup.exe", "net.agalwood.Motrix"),
            ("SteamSetup.exe", "com.valvesoftware.Steam"),
            ("LibreOffice_24.8.2_Win_x86-64.msi", "org.libreoffice.LibreOffice"),
            ("Teams_windows_x64.exe", "https://teams.microsoft.com/"),
            ("AnyDesk.exe", "com.anydesk.Anydesk"),
            ("TeamViewer_Setup_x64.exe", "https://www.teamviewer.com/download/linux/"),
            ("CitrixWorkspaceApp.exe", "https://www.citrix.com/downloads/workspace-app/"),
            ("EpicInstaller-15.17.1.msi", "com.heroicgameslauncher.hgl"),
            ("DaVinci_Resolve_19.0_Windows.exe", "https://www.blackmagicdesign.com/products/davinciresolve"),
            ("Fusion360ClientDownloader.exe", "org.freecad.FreeCAD"),
            ("Autodesk_Fusion_Installer.exe", "org.freecad.FreeCAD"),
            ("PlexMediaServer-1.41.0-x86_64.exe", "https://www.plex.tv/media-server-downloads/?cat=computer&plat=linux#plex-media-server"),
            ("Plex-1.95-for-Windows-Installer.exe", "tv.plex.PlexDesktop"),
            ("7z2408-x64.exe", "org.gnome.FileRoller"),
            ("OutlookSetup.exe", "org.gnome.Evolution"),
            ("Notion Setup 3.10.exe", "https://www.notion.so/login"),
            ("SurfsharkSetup.exe", "com.surfshark.Surfshark"),
            ("NordVPNInstaller.exe", "https://nordvpn.com/download/linux/"),
            ("MullvadVPN-2026.1.exe", "https://mullvad.net/download/vpn/linux"),
            ("Sublime_Text_build_4180_x64_setup.exe", "com.sublimehq.SublimeText"),
            ("JellyfinMediaPlayer-1.11.1-windows-x64.exe", "org.jellyfin.JellyfinDesktop"),
            ("GitHubDesktopSetup-x64.exe", "https://github.com/shiftkey/desktop/releases"),
            ("SSMS-Setup-ENU.exe", "io.dbeaver.DBeaverCommunity"),
            ("DiscordSetup.exe", "com.discordapp.Discord"),
            ("OBS-Studio-30.2.3-Windows-Installer.exe", "com.obsproject.Studio"),
            ("WPS_Office_Setup.exe", "com.wps.Office"),
            ("ONLYOFFICE-DesktopEditors.exe", "org.onlyoffice.desktopeditors"),
            ("avast_free_antivirus_setup_online.exe", None),
            ("Bambu_Studio_win-v01.10.01.50.exe", "com.bambulab.BambuStudio"),
            ("OrcaSlicer_Windows_Installer_V2.2.0.exe", "com.orcaslicer.OrcaSlicer"),
            ("PrusaSlicer-2.8.1+win64.exe", "com.prusa3d.PrusaSlicer"),
            ("AutoCAD_2026_Win_64bit.exe", "org.librecad.librecad"),
            ("SolidWorksSetup.exe", "org.freecad.FreeCAD"),
            ("KiCad-8.0.6-x86_64.exe", "org.kicad.KiCad"),
            ("Anki-24.11-windows-qt6.exe", "net.ankiweb.Anki"),
            ("Zotero-7.0.9_x64_setup.exe", "org.zotero.Zotero"),
            ("DBeaver-ce-24.3.0-x86_64-setup.exe", "io.dbeaver.DBeaverCommunity"),
            ("Navicat17_Premium_en_x64.exe", "io.dbeaver.DBeaverCommunity"),
            ("MobaXterm_Installer_v24.4.msi", "org.remmina.Remmina"),
            ("RustDesk-1.3.5-x86_64.exe", "com.rustdesk.RustDesk"),
            ("LocalSend-1.16.1-windows-x86-64.exe", "org.localsend.localsend_app"),
            ("WeChatSetup.exe", "com.tencent.WeChat"),
            ("DingTalk_v7.6.0.exe", "com.dingtalk.DingTalk"),
            ("Feishu-win32_ia32-7.30.exe", "cn.feishu.Feishu"),
            ("TencentMeeting_0300000000_3.28.exe", "com.tencent.wemeet"),
            ("CloudMusic_3.0.0.exe", "com.github.gmg137.netease-cloud-music-gtk"),
            ("QQMusic_Setup_20.43.exe", "com.qq.QQmusic"),
            ("Clash.Verge_2.0.3_x64-setup.exe", "https://github.com/clash-verge-rev/clash-verge-rev/releases"),
            ("PotPlayerSetup64.exe", "io.github.celluloid_player.Celluloid"),
            ("Bandizip-Setup-x64.exe", "io.github.peazip.PeaZip"),
            ("Everything-1.4.1.1026.x64-Setup.exe", "io.github.cboxdoerfer.FSearch"),
            ("PrismLauncher-Windows-MSVC-Setup-9.2.exe", "org.prismlauncher.PrismLauncher"),
            ("Modrinth.App_0.9.1_x64-setup.exe", "com.modrinth.ModrinthApp"),
            ("MoonlightSetup-6.1.0.exe", "com.moonlight_stream.Moonlight"),
            ("MSI_Afterburner_Setup.exe", "io.github.ilya_zlobintsev.LACT"),
            ("LogiOptionsPlus_Installer.exe", "io.github.pwr_solaar.solaar"),
            ("Stream_Deck_6.8.0.msi", "com.core447.StreamController"),
            ("CCleaner_Setup.exe", "org.bleachbit.BleachBit"),
            ("Godot_v4.3-stable_win64.exe", "org.godotengine.Godot"),
            ("UnityHubSetup.exe", "com.unity.UnityHub"),
            ("LM-Studio-0.3.6-x64.exe", "https://lmstudio.ai/download"),
            ("sai2-setup.exe", "org.kde.krita"),
            ("LyX-2.4.2-Installer.exe", "org.lyx.LyX"),
            ("Zed-0.165-x86_64.exe", "dev.zed.Zed"),
        ]
        for filename, expected_action in cases:
            matched = next((rec for _, rec, rx in self.compiled if rx.match(filename)), None)
            self.assertIsNotNone(matched, f"Expected a recommendation for {filename}")
            actual = matched.get("app_id") or matched.get("docs_url")
            self.assertEqual(actual, expected_action, f"Wrong recommendation for {filename}: {matched}")

    def test_templated_localization_in_all_locales(self):
        po_files = sorted(glob.glob(os.path.join(PO_DIR, "*.po")))
        self.assertGreaterEqual(len(po_files), 28)

        with tempfile.TemporaryDirectory() as tmpdir:
            for po_path in po_files:
                locale = os.path.basename(po_path)[:-3]
                mo_dir = os.path.join(tmpdir, locale, "LC_MESSAGES")
                os.makedirs(mo_dir, exist_ok=True)
                mo_path = os.path.join(mo_dir, "anduinos-exe-runner.mo")
                res = subprocess.run(
                    ["msgfmt", "--check", po_path, "-o", mo_path],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"msgfmt failed for {locale}: {res.stderr}")

                trans = gettext.translation("anduinos-exe-runner", localedir=tmpdir, languages=[locale])
                for rec in self.recs:
                    heading, body = self.runner.format_recommendation(rec, translator=trans.gettext)
                    self.assertTrue(heading and body)
                    self.assertNotIn("{target}", heading, f"Unexpanded placeholder in {locale}: {heading}")
                    self.assertNotIn("{target}", body, f"Unexpanded placeholder in {locale}: {body}")
                    self.assertNotIn("{app}", body, f"Unexpanded placeholder in {locale}: {body}")

            # Verify non-English locale actually translates recommendation dialog text
            zh = gettext.translation("anduinos-exe-runner", localedir=tmpdir, languages=["zh_CN"])
            sample_rec = next(r for r in self.recs if r["target"] == "Autodesk Fusion")
            heading, body = self.runner.format_recommendation(sample_rec, translator=zh.gettext)
            self.assertIn("正在寻找", heading)
            self.assertIn("Autodesk Fusion", heading)
            self.assertIn("FreeCAD", body)
            self.assertIn("原生 Linux", body)

            # Verify Adobe Photoshop uses web_app (never recommends installing Photoshop on Linux)
            ps_rec = next(r for r in self.recs if r["target"] == "Adobe Photoshop")
            self.assertEqual(ps_rec["template"], "web_app")
            _, ps_body = self.runner.format_recommendation(ps_rec, translator=zh.gettext)
            self.assertIn("浏览器", ps_body)

    def test_is_supported_windows_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # Valid minimal PE executable (.exe): MZ header + PE offset 0x40 + PE\0\0
            valid_exe = os.path.join(tmpdir, "valid.exe")
            with open(valid_exe, "wb") as f:
                header = bytearray(64)
                header[0:2] = b"MZ"
                header[60:64] = (64).to_bytes(4, "little")
                f.write(header)
                f.write(b"PE\0\0")
            self.assertTrue(self.runner.is_supported_windows_file(valid_exe))

            # Valid minimal OLE compound file (.msi)
            valid_msi = os.path.join(tmpdir, "valid.msi")
            with open(valid_msi, "wb") as f:
                f.write(self.runner.OLE_COMPOUND_FILE_MAGIC + b"\x00" * 16)
            self.assertTrue(self.runner.is_supported_windows_file(valid_msi))

            # Plain text renamed to .exe must be rejected
            fake_exe = os.path.join(tmpdir, "fake.exe")
            with open(fake_exe, "wb") as f:
                f.write(b"not a real PE file at all")
            self.assertFalse(self.runner.is_supported_windows_file(fake_exe))

            # Valid PE magic with .zip extension must be rejected
            zip_file = os.path.join(tmpdir, "archive.zip")
            with open(zip_file, "wb") as f:
                f.write(b"PK\x03\x04")
            self.assertFalse(self.runner.is_supported_windows_file(zip_file))

            # Non-existent path must return False
            self.assertFalse(self.runner.is_supported_windows_file(os.path.join(tmpdir, "missing.exe")))

    def test_no_false_positives_on_unrelated_filenames(self):
        unrelated = [
            "setup.exe",
            "installer.exe",
            "uninstall.exe",
            "update.exe",
            "launcher.exe",
            "saintsrow.exe",
            "sailfish.exe",
            "zedgraph.exe",
            "lyxus_driver.exe",
            "goodgame.exe",
            "gopro_quik.exe",
            "thunderbolt_firmware.exe",
            "notepad.exe",
            "game_patch_v1.2.exe",
            "my_custom_tool.exe",
            "foobar_game.exe",
        ]
        for filename in unrelated:
            matched = next((rec for _, rec, rx in self.compiled if rx.match(filename)), None)
            self.assertIsNone(matched, f"Unexpected false positive for {filename}: {matched}")


if __name__ == "__main__":
    unittest.main()
