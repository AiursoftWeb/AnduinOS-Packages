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
import time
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

            if "store_alternatives" in rec:
                alts = rec["store_alternatives"]
                self.assertIsInstance(alts, list, f"#{idx} store_alternatives must be a list")
                self.assertGreater(len(alts), 0, f"#{idx} store_alternatives must not be empty")
                seen_alt_ids = set()
                for alt in alts:
                    self.assertIsInstance(alt, dict, f"#{idx} store_alternatives item must be a dict")
                    alt_id = alt.get("app_id", "")
                    alt_name = alt.get("app_name", "")
                    self.assertRegex(alt_id, APP_ID_RE, f"#{idx} malformed store_alternatives app_id: {alt_id}")
                    self.assertTrue(isinstance(alt_name, str) and alt_name.strip(), f"#{idx} missing store_alternatives app_name")
                    self.assertNotIn(alt_id, seen_alt_ids, f"#{idx} duplicate store_alternatives app_id: {alt_id}")
                    seen_alt_ids.add(alt_id)

            if "store_aliases" in rec:
                aliases = rec["store_aliases"]
                self.assertIsInstance(aliases, list, f"#{idx} store_aliases must be a list")
                self.assertGreater(len(aliases), 0, f"#{idx} store_aliases must not be empty")
                seen_aliases = set()
                for alias in aliases:
                    self.assertTrue(isinstance(alias, str) and alias.strip(), f"#{idx} invalid store_aliases item: {alias!r}")
                    key = alias.strip().lower()
                    self.assertNotIn(key, seen_aliases, f"#{idx} duplicate store_aliases item: {alias!r}")
                    seen_aliases.add(key)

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
            ("go1.23.4.windows-amd64.msi", "https://go.dev/doc/install"),
            ("node-v22.11.0-x64.msi", "https://nodejs.org/en/download"),
            ("PowerShell-7.4.6-win-x64.msi", "https://learn.microsoft.com/en-us/powershell/scripting/install/installing-powershell-on-linux"),
            ("dotnet-sdk-10.0.100-win-x64.exe", "https://learn.microsoft.com/en-us/dotnet/core/install/linux"),
            ("RStudio-2024.09.1.exe", "https://posit.co/download/rstudio-desktop/"),
            ("Anaconda3-2024.10-Windows-x86_64.exe", "https://www.anaconda.com/download"),
            ("FastCopy5.7.15_installer.exe", None),
            ("KeePass-2.57.1-Setup.exe", "org.keepassxc.KeePassXC"),
            ("Bitwarden-Installer-2024.10.0.exe", "com.bitwarden.desktop"),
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
            ("AffinityPhoto-2.5.exe", "org.gimp.GIMP"),
            ("AffinityDesigner-2.5.exe", "org.gimp.GIMP"),
            ("Photoshop_CS6_Setup.exe", "org.gimp.GIMP"),
            ("Illustrator_CS6_Setup.exe", "org.inkscape.Inkscape"),
            ("RobloxPlayerLauncher.exe", "org.vinegarhq.Sober"),
            ("RobloxStudioLauncher.exe", "org.vinegarhq.Vinegar"),
            ("Adobe_Illustrator_Installer.exe", "org.inkscape.Inkscape"),
            ("Skype-8.120.exe", "https://teams.microsoft.com/"),
            ("LastPassInstaller.exe", "https://lastpass.com/"),
            ("TunnelBear-Installer.exe", "https://www.tunnelbear.com/blog/setting-up-tunnelbear-on-linux/"),
            ("iTunes64Setup.exe", "org.strawberrymusicplayer.strawberry"),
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

            # Verify Affinity uses native_alternative recommending GIMP (never a third-party Wine script)
            aff_rec = next(r for r in self.recs if r["target"] == "Affinity")
            self.assertEqual(aff_rec["template"], "native_alternative")
            self.assertEqual(aff_rec["app_id"], "org.gimp.GIMP")
            self.assertNotIn("docs_url", aff_rec)
            aff_heading, aff_body = self.runner.format_recommendation(aff_rec, translator=zh.gettext)
            self.assertIn("Affinity", aff_heading)
            self.assertIn("GIMP", aff_body)
            self.assertIn("原生 Linux", aff_body)

            # Verify PlayOnLinux is removed and Roblox wrappers use community_compat (not native_alternative)
            for rec in self.recs:
                self.assertNotEqual(rec.get("app_id"), "com.playonlinux.PlayOnLinux4")
            for target_name, app_name in (
                ("Roblox Player Launcher", "Sober"),
                ("Roblox Studio Launcher", "Vinegar"),
            ):
                rb_rec = next(r for r in self.recs if r["target"] == target_name)
                self.assertEqual(rb_rec["template"], "community_compat")
                rb_heading, rb_body = self.runner.format_recommendation(rb_rec, translator=zh.gettext)
                self.assertIn(target_name, rb_heading)
                self.assertIn(app_name, rb_body)
                self.assertIn("非官方社区兼容层", rb_body)

            # Verify Audit #034 six corrected recommendations
            illu = next(r for r in self.recs if r["target"] == "Adobe Illustrator")
            self.assertEqual(illu["template"], "creative_drm")
            self.assertEqual(illu["app_id"], "org.inkscape.Inkscape")
            self.assertNotIn("docs_url", illu)

            skype = next(r for r in self.recs if r["target"] == "Skype (Microsoft Teams)")
            self.assertEqual(skype["template"], "web_app")
            self.assertEqual(skype["docs_url"], "https://teams.microsoft.com/")

            lastpass = next(r for r in self.recs if r["target"] == "LastPass")
            self.assertEqual(lastpass["template"], "web_app")
            self.assertEqual(lastpass["docs_url"], "https://lastpass.com/")

            tb = next(r for r in self.recs if r["target"] == "TunnelBear VPN")
            self.assertEqual(tb["app_name"], "TunnelBear (OpenVPN)")

            itunes = next(r for r in self.recs if r["target"] == "Apple iTunes")
            self.assertEqual(itunes["template"], "native_alternative")
            self.assertEqual(itunes["app_id"], "org.strawberrymusicplayer.strawberry")
            self.assertNotIn("docs_url", itunes)

            netease = next(r for r in self.recs if r["target"] == "NetEase Cloud Music")
            self.assertEqual(netease["template"], "native_alternative")
            self.assertEqual(netease["app_name"], "NetEase Cloud Music GTK (Community)")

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


class SearchJsonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = load_runner_module()
        cls.recs = cls.runner.load_recommendations(RECS_PATH)

    def _search(self, query, **kwargs):
        return self.runner.search_recommendations(query, recommendations=self.recs, **kwargs)

    def test_common_windows_software_queries(self):
        # 30+ real-world Windows switcher queries -> expected top Flathub App ID
        cases = [
            ("photoshop", "org.gimp.GIMP", True),
            ("Adobe Photoshop", "org.gimp.GIMP", True),
            ("Adobe Photoshop 2026", "org.gimp.GIMP", True),
            ("photoshop 2025", "org.gimp.GIMP", True),
            ("photoshop.exe", "org.gimp.GIMP", True),
            ("ps", "org.gimp.GIMP", True),
            ("ps 2026", "org.gimp.GIMP", True),
            ("illustrator", "org.inkscape.Inkscape", True),
            ("lightroom", "org.darktable.Darktable", True),
            ("premiere", "org.kde.kdenlive", True),
            ("premiere pro", "org.kde.kdenlive", True),
            ("notepad++", "com.github.dail8859.NotepadNext", True),
            ("npp", "com.github.dail8859.NotepadNext", True),
            ("notepad", "com.github.dail8859.NotepadNext", True),
            ("cpuz", "io.missioncenter.MissionCenter", True),
            ("cpu-z", "io.missioncenter.MissionCenter", True),
            ("gpuz", "io.missioncenter.MissionCenter", True),
            ("aida64", "io.missioncenter.MissionCenter", True),
            ("crystaldiskinfo", "io.missioncenter.MissionCenter", True),
            ("winrar", "org.gnome.FileRoller", True),
            ("7-zip", "org.gnome.FileRoller", True),
            ("7zip", "org.gnome.FileRoller", True),
            ("7z", "org.gnome.FileRoller", True),
            ("rufus", "io.gitlab.adhami3310.Impression", True),
            ("Rufus-4.5.exe", "io.gitlab.adhami3310.Impression", True),
            ("paint.net", "com.github.PintaProject.Pinta", True),
            ("paintnet", "com.github.PintaProject.Pinta", True),
            ("word", "org.libreoffice.LibreOffice", True),
            ("ms word", "org.libreoffice.LibreOffice", True),
            ("excel", "org.libreoffice.LibreOffice", True),
            ("ms excel", "org.libreoffice.LibreOffice", True),
            ("powerpoint", "org.libreoffice.LibreOffice", True),
            ("ms powerpoint", "org.libreoffice.LibreOffice", True),
            ("office 2024", "org.libreoffice.LibreOffice", True),
            ("microsoft office", "org.libreoffice.LibreOffice", True),
            ("autocad", "org.librecad.librecad", True),
            ("autocad 2026", "org.librecad.librecad", True),
            ("adobe reader", "org.gnome.Papers", True),
            ("foxit", "org.gnome.Papers", True),
            ("sumatra", "org.gnome.Papers", True),
            ("ssms", "io.dbeaver.DBeaverCommunity", True),
            ("greenshot", "org.flameshot.Flameshot", True),
            ("snipaste", "org.flameshot.Flameshot", True),
            ("origin", "net.lutris.Lutris", True),
            ("ubisoft", "net.lutris.Lutris", True),
            ("ea app", "net.lutris.Lutris", True),
            ("internet download manager", "net.agalwood.Motrix", True),
            ("foobar2000", "org.strawberrymusicplayer.strawberry", True),
            ("potplayer", "io.github.celluloid_player.Celluloid", True),
            ("everything", "io.github.cboxdoerfer.FSearch", True),
            ("navicat", "io.dbeaver.DBeaverCommunity", True),
            ("mobaxterm", "org.remmina.Remmina", True),
            ("msi afterburner", "io.github.ilya_zlobintsev.LACT", True),
            ("ccleaner", "org.bleachbit.BleachBit", True),
            ("sai2", "org.kde.krita", True),
            ("capcut", "org.kde.kdenlive", True),
            ("affinity photo", "org.gimp.GIMP", True),
            ("kindle", "com.calibre_ebook.calibre", True),
            ("notion", "md.obsidian.Obsidian", True),
            ("evernote", "net.cozic.joplin_desktop", True),
            ("1password", "com.bitwarden.desktop", True),
            ("teamviewer", "com.rustdesk.RustDesk", True),
            ("wechat", "com.tencent.WeChat", False),
            ("qq", "com.qq.QQ", False),
            ("vscode", "com.visualstudio.code", False),
            ("vs code", "com.visualstudio.code", False),
            ("steam", "com.valvesoftware.Steam", False),
        ]
        for query, expected_top_id, expected_is_alt in cases:
            payload = self._search(query)
            self.assertEqual(payload["schema_version"], 1)
            self.assertGreater(
                len(payload["results"]),
                0,
                f"Expected at least one result for query {query!r}",
            )
            top = payload["results"][0]
            self.assertEqual(
                top["app_id"],
                expected_top_id,
                f"Wrong top app_id for {query!r}: got {top!r}",
            )
            self.assertEqual(
                top["is_alternative"],
                expected_is_alt,
                f"Wrong is_alternative flag for {query!r}: got {top!r}",
            )
            self.assertTrue(top["heading"] and top["reason"])

        # Photoshop should include both GIMP and Krita, and never surface PlayOnLinux
        ps_ids = [r["app_id"] for r in self._search("photoshop")["results"]]
        self.assertIn("org.gimp.GIMP", ps_ids)
        self.assertIn("org.kde.krita", ps_ids)
        self.assertNotIn("com.playonlinux.PlayOnLinux4", ps_ids)

        # Microsoft Office / word should include both LibreOffice and ONLYOFFICE,
        # and NEVER match 1Password or Bitwarden due to mid-word 'word'
        word_ids = [r["app_id"] for r in self._search("word")["results"]]
        self.assertEqual(word_ids[:2], ["org.libreoffice.LibreOffice", "org.onlyoffice.desktopeditors"])
        self.assertNotIn("com.bitwarden.desktop", word_ids)
        self.assertNotIn("org.keepassxc.KeePassXC", word_ids)

    def test_special_characters_and_boundary_queries(self):
        empty_cases = [
            "",
            "   ",
            "a",
            "x",
            ".",
            "+++",
            "---",
            "(unclosed[",
            ".*$",
            "^foo.*bar$",
            "'; DROP TABLE apps;--",
            "--limit",
            "foo\nbar",
            "2026",
            "a 2026",
            "日本語アプリ存在しない",
            "nonexistent_windows_app_xyz_9999",
        ]
        for query in empty_cases:
            payload = self._search(query)
            self.assertEqual(payload["schema_version"], 1)
            self.assertEqual(
                payload["results"],
                [],
                f"Expected empty results for boundary query {query!r}, got {payload['results']!r}",
            )

    def test_oversized_queries_are_bounded_without_redos(self):
        stress_inputs = [
            "a" * 10000,
            "adobe " + "photoshop " * 1000,
            "win" * 3000 + ".exe",
            "cpu-" * 2000 + "z",
            "photoshop" + "!" * 5000,
        ]
        for query in stress_inputs:
            t0 = time.perf_counter()
            payload = self._search(query)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(payload["results"], [])
            self.assertLessEqual(len(payload["query"]), self.runner.MAX_QUERY_LENGTH)
            self.assertLess(
                elapsed_ms,
                5.0,
                f"Oversized query took {elapsed_ms:.2f}ms (expected < 5ms)",
            )

    def test_no_false_positives_on_generic_terms_or_web_only_rules(self):
        generic_or_non_flathub = [
            "setup",
            "installer",
            "app",
            "win",
            "exe",
            "in",
            "on",
            "pro",
            "studio",
            "player",
            "browser",
            "music",
            "video",
            "pdf",
            "vpn",
            "avast",
            "antivirus",
            "chatgpt",
            "claude",
            "perplexity",
        ]
        for query in generic_or_non_flathub:
            payload = self._search(query)
            self.assertEqual(
                payload["results"],
                [],
                f"Unexpected results for {query!r}: {payload['results']!r}",
            )

    def test_strict_flathub_id_contract_and_deduplication_across_all_rules(self):
        for rec in self.recs:
            payload = self._search(rec["target"], limit=20)
            seen = set()
            for item in payload["results"]:
                self.assertRegex(item["app_id"], APP_ID_RE)
                self.assertNotIn(item["app_id"], seen)
                seen.add(item["app_id"])
                self.assertTrue(item["app_name"])
                self.assertTrue(item["target"])
                self.assertTrue(item["heading"])
                self.assertTrue(item["reason"])
                self.assertIsInstance(item["is_alternative"], bool)
                self.assertIsInstance(item["score"], int)

    def test_alternatives_only_and_limit(self):
        res_all = self._search("wechat")
        self.assertEqual(res_all["results"][0]["app_id"], "com.tencent.WeChat")
        self.assertFalse(res_all["results"][0]["is_alternative"])

        res_alt = self._search("wechat", alternatives_only=True)
        self.assertEqual(res_alt["results"], [])

        res_limited = self._search("microsoft office", limit=1)
        self.assertEqual(len(res_limited["results"]), 1)
        self.assertEqual(res_limited["results"][0]["app_id"], "org.libreoffice.LibreOffice")

    def test_localized_search_output_in_all_locales(self):
        po_files = sorted(glob.glob(os.path.join(PO_DIR, "*.po")))
        self.assertGreaterEqual(len(po_files), 28)
        sample_queries = ("photoshop", "notepad++", "cpuz", "microsoft office")

        with tempfile.TemporaryDirectory() as tmpdir:
            for po_path in po_files:
                locale = os.path.basename(po_path)[:-3]
                mo_dir = os.path.join(tmpdir, locale, "LC_MESSAGES")
                os.makedirs(mo_dir, exist_ok=True)
                mo_path = os.path.join(mo_dir, "anduinos-exe-runner.mo")
                subprocess.run(
                    ["msgfmt", "--check", po_path, "-o", mo_path],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                trans = gettext.translation("anduinos-exe-runner", localedir=tmpdir, languages=[locale])
                for q in sample_queries:
                    payload = self._search(q, translator=trans.gettext)
                    encoded = json.dumps(payload, ensure_ascii=False)
                    parsed = json.loads(encoded)
                    self.assertGreater(len(parsed["results"]), 0, f"{locale} returned empty for {q!r}")
                    for item in parsed["results"]:
                        self.assertNotIn("{target}", item["heading"])
                        self.assertNotIn("{app}", item["heading"])
                        self.assertNotIn("{target}", item["reason"])
                        self.assertNotIn("{app}", item["reason"])

            zh = gettext.translation("anduinos-exe-runner", localedir=tmpdir, languages=["zh_CN"])
            payload = self._search("photoshop", translator=zh.gettext)
            top = payload["results"][0]
            self.assertEqual(top["app_id"], "org.gimp.GIMP")
            self.assertIn("正在寻找", top["heading"])
            self.assertIn("Adobe Photoshop", top["heading"])
            self.assertIn("GIMP", top["reason"])
            self.assertIn("原生 Linux", top["reason"])

    def test_cli_headless_performance_and_zero_regression(self):
        # Verify real subprocess runs headlessly without GTK/DISPLAY and stays fast (< 80ms)
        env = dict(os.environ)
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["LANGUAGE"] = "C"

        # Warm OS page cache once, then measure 5 runs
        subprocess.run(
            [sys.executable, RUNNER_PATH, "--search-json", "photoshop"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        timings_ms = []
        last_stdout = ""
        for query in ("photoshop", "notepad++", "cpuz", "winrar", "microsoft office"):
            t0 = time.perf_counter()
            res = subprocess.run(
                [sys.executable, RUNNER_PATH, "--search-json", query],
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            timings_ms.append((time.perf_counter() - t0) * 1000.0)
            last_stdout = res.stdout
            data = json.loads(res.stdout)
            self.assertEqual(data["schema_version"], 1)
            self.assertGreater(len(data["results"]), 0, f"CLI returned no results for {query!r}")
            self.assertEqual(res.stderr, "")

        median_ms = sorted(timings_ms)[len(timings_ms) // 2]
        self.assertLess(
            median_ms,
            80.0,
            f"Expected --search-json median latency < 80ms, got {median_ms:.1f}ms ({timings_ms})",
        )

        # Verify --search-json=value syntax and --limit / --alternatives-only flags
        res_eq = subprocess.run(
            [sys.executable, RUNNER_PATH, "--search-json=notepad++", "--limit=1", "--alternatives-only"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        parsed = json.loads(res_eq.stdout)
        self.assertEqual(len(parsed["results"]), 1)
        self.assertEqual(parsed["results"][0]["app_id"], "com.github.dail8859.NotepadNext")

        # Missing argument to --search-json exits 2
        res_bad = subprocess.run(
            [sys.executable, RUNNER_PATH, "--search-json"],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res_bad.returncode, 2)

        # Existing CLI regression: missing file exits 1, non-PE file exits 2
        res_missing = subprocess.run(
            [sys.executable, RUNNER_PATH, "/nonexistent/does-not-exist.exe"],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res_missing.returncode, 1)

        with tempfile.NamedTemporaryFile(suffix=".exe") as tmp:
            tmp.write(b"not a valid PE file")
            tmp.flush()
            res_invalid = subprocess.run(
                [sys.executable, RUNNER_PATH, tmp.name],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_invalid.returncode, 2)


class SandboxAndSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = load_runner_module()

    def test_scheme_a4_command_for_normal_app_folder(self):
        with tempfile.TemporaryDirectory() as fake_home:
            app_dir = os.path.join(fake_home, "Downloads", "MyApp")
            os.makedirs(app_dir, exist_ok=True)
            exe_path = os.path.join(app_dir, "setup.exe")
            open(exe_path, "wb").close()

            cmd = self.runner.build_bottles_run_command(exe_path, home_dir=fake_home)
            self.assertNotIn("--filesystem=host", cmd)
            self.assertNotIn("--filesystem=home", cmd)
            for xdg in (
                "--filesystem=xdg-desktop",
                "--filesystem=xdg-documents",
                "--filesystem=xdg-download",
                "--filesystem=xdg-pictures",
                "--filesystem=xdg-music",
                "--filesystem=xdg-videos",
            ):
                self.assertIn(xdg, cmd)
            self.assertIn(f"--filesystem={os.path.realpath(app_dir)}", cmd)
            self.assertEqual(cmd[-5:], ["run", "-b", "Default", "-e", os.path.realpath(exe_path)])

    def test_scheme_a4_falls_back_to_readonly_file_for_restricted_dirs(self):
        with tempfile.TemporaryDirectory() as fake_home:
            restricted_targets = [
                os.path.join(fake_home, "direct_in_home.exe"),
                os.path.join(fake_home, ".ssh", "stolen.exe"),
                os.path.join(fake_home, ".config", "chrome", "evil.exe"),
            ]
            for target in restricted_targets:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                open(target, "wb").close()
                real_target = os.path.realpath(target)
                fs_arg, is_ro = self.runner.resolve_target_filesystem_arg(target, home_dir=fake_home)
                self.assertTrue(is_ro, f"Expected read-only fallback for {target}")
                self.assertEqual(fs_arg, f"--filesystem={real_target}:ro")
                cmd = self.runner.build_bottles_run_command(target, home_dir=fake_home)
                self.assertNotIn(f"--filesystem={os.path.realpath(fake_home)}", cmd)
                self.assertNotIn("--filesystem=host", cmd)
                self.assertIn(f"--filesystem={real_target}:ro", cmd)

            # System roots must also fall back to read-only single file
            for sys_target in ("/tmp/drop.exe", "/etc/evil.exe", "/evil.exe"):
                fs_arg, is_ro = self.runner.resolve_target_filesystem_arg(sys_target, home_dir=fake_home)
                self.assertTrue(is_ro, f"Expected read-only fallback for {sys_target}")
                self.assertTrue(fs_arg.endswith(":ro"), fs_arg)

    def test_scheme_a4_resolves_symlinks(self):
        with tempfile.TemporaryDirectory() as fake_home:
            real_dir = os.path.join(fake_home, "Apps", "Tool")
            os.makedirs(real_dir, exist_ok=True)
            real_exe = os.path.join(real_dir, "tool.exe")
            open(real_exe, "wb").close()

            link_path = os.path.join(fake_home, "link.exe")
            os.symlink(real_exe, link_path)

            cmd = self.runner.build_bottles_run_command(link_path, home_dir=fake_home)
            self.assertIn(f"--filesystem={os.path.realpath(real_dir)}", cmd)
            self.assertEqual(cmd[-1], os.path.realpath(real_exe))

    def test_no_filesystem_host_in_source(self):
        with open(RUNNER_PATH, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("--filesystem=host", src)

    def test_antivirus_template_removes_malware_resistance_claim_and_keeps_sandbox_wording(self):
        av = self.runner.RECOMMENDATION_REASON_TEMPLATES["antivirus"]
        self.assertNotIn("resistant to windows malware", av.lower())
        self.assertIn("compatibility sandbox", av.lower())
        self.assertIn("trusted sources", av.lower())
        # Confirm other sandbox templates still retain sandbox phrasing
        for key in ("hardware_tool", "sdk_runtime", "media_comms", "virtualization", "vpn_network", "emulator", "password_manager"):
            self.assertIn("sandbox", self.runner.RECOMMENDATION_REASON_TEMPLATES[key].lower())

    def test_untrusted_warning_and_antivirus_translations_all_locales(self):
        po_files = sorted(glob.glob(os.path.join(PO_DIR, "*.po")))
        self.assertGreaterEqual(len(po_files), 28)

        with tempfile.TemporaryDirectory() as tmpdir:
            fake_home = os.path.join(tmpdir, "home")
            normal_exe = os.path.join(fake_home, "Downloads", "MyTool", "demo.exe")
            home_exe = os.path.join(fake_home, "demo.exe")
            os.makedirs(os.path.dirname(normal_exe), exist_ok=True)
            open(normal_exe, "wb").close()
            open(home_exe, "wb").close()

            for po_path in po_files:
                locale = os.path.basename(po_path)[:-3]
                mo_dir = os.path.join(tmpdir, "mo", locale, "LC_MESSAGES")
                os.makedirs(mo_dir, exist_ok=True)
                mo_path = os.path.join(mo_dir, "anduinos-exe-runner.mo")
                res = subprocess.run(
                    ["msgfmt", "--check", po_path, "-o", mo_path],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"msgfmt failed for {locale}: {res.stderr}")
                trans = gettext.translation("anduinos-exe-runner", localedir=os.path.join(tmpdir, "mo"), languages=[locale])

                # Check untrusted warning in each locale
                heading, body = self.runner.format_untrusted_exe_warning(
                    normal_exe, translator=trans.gettext
                )
                self.assertTrue(heading.strip(), f"Empty heading for {locale}")
                self.assertTrue(body.strip(), f"Empty body for {locale}")
                self.assertIn("demo.exe", heading, f"Missing filename in heading for {locale}")
                self.assertNotIn("{filename}", heading, f"Unexpanded filename in {locale}")

                # Check Run Anyway and antivirus string actually exist in catalog
                self.assertTrue(trans.gettext("Run Anyway").strip())
                av_text = trans.gettext(self.runner.RECOMMENDATION_REASON_TEMPLATES["antivirus"])
                self.assertTrue(av_text.strip())
                self.assertNotIn("resistant to Windows malware", av_text)
                self.assertNotIn("抵御 Windows 恶意软件", av_text)

            # Verify default translator=None works without UnboundLocalError on global _
            default_heading, default_body = self.runner.format_untrusted_exe_warning(normal_exe)
            self.assertEqual(default_heading, "Run “demo.exe”?")
            self.assertEqual(default_body, "This program can access your personal files.")


class PreinstalledRuntimeDetectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(RECS_PATH, encoding="utf-8") as f:
            cls.recs = json.load(f)
        cls.runner = load_runner_module()

    def _preinstalled_with_app_id(self):
        return [
            r for r in self.recs
            if r.get("template") == "preinstalled" and r.get("app_id")
        ]

    def test_preinstalled_installed_uses_open_button_and_keeps_copy(self):
        rules = self._preinstalled_with_app_id()
        self.assertGreaterEqual(len(rules), 3)
        for rec in rules:
            fake_desktop = f"/usr/share/applications/{rec['app_id']}.desktop"
            pres = self.runner.resolve_recommendation_presentation(
                rec,
                installed_desktop_finder=lambda app_id, p=fake_desktop: p,
            )
            self.assertEqual(pres["template"], "preinstalled")
            self.assertEqual(pres["action_kind"], "open")
            self.assertEqual(pres["action_label"], f"Open {rec['app_name']}")
            self.assertEqual(pres["desktop_file"], fake_desktop)
            self.assertIn("already includes", pres["body"])
            self.assertNotIn("Get ", pres["action_label"])

    def test_preinstalled_missing_degrades_to_native_alternative_with_get_button(self):
        rules = self._preinstalled_with_app_id()
        for rec in rules:
            pres = self.runner.resolve_recommendation_presentation(
                rec,
                installed_desktop_finder=lambda _app_id: None,
            )
            self.assertEqual(pres["template"], "native_alternative")
            self.assertEqual(pres["action_kind"], "install")
            self.assertEqual(pres["action_label"], f"Get {rec['app_name']}")
            self.assertIsNone(pres["desktop_file"])
            self.assertIn("native Linux alternative", pres["body"])
            self.assertNotIn("already includes", pres["body"])

    def test_preinstalled_without_app_id_has_no_primary_action(self):
        no_id_rules = [
            r for r in self.recs
            if r.get("template") == "preinstalled" and not r.get("app_id")
        ]
        self.assertGreater(len(no_id_rules), 0)
        for rec in no_id_rules:
            pres = self.runner.resolve_recommendation_presentation(rec)
            self.assertEqual(pres["template"], "preinstalled")
            self.assertIsNone(pres["action_kind"])
            self.assertIsNone(pres["action_label"])

    def test_desktop_detection_ignores_orphan_desktop_and_supports_flatpak_fallback(self):
        app_id = "io.github.celluloid_player.Celluloid"
        with tempfile.TemporaryDirectory() as tmpdir:
            sys_apps = os.path.join(tmpdir, "sys_apps")
            flatpak_apps = os.path.join(tmpdir, "flatpak_apps")
            bin_dir = os.path.join(tmpdir, "bin")
            os.makedirs(sys_apps)
            os.makedirs(flatpak_apps)
            os.makedirs(bin_dir)

            # Simulate noble-addon: system .desktop exists without TryExec, binary missing
            sys_desktop = os.path.join(sys_apps, f"{app_id}.desktop")
            with open(sys_desktop, "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nName=Multimedia Player\nExec=celluloid %U\n")

            found_noble = self.runner.find_installed_desktop_file(
                app_id,
                search_dirs=[sys_apps, flatpak_apps],
                which_fn=lambda cmd: None,
            )
            self.assertIsNone(found_noble)

            # Simulate 2.x native install: celluloid binary is on PATH
            found_native = self.runner.find_installed_desktop_file(
                app_id,
                search_dirs=[sys_apps, flatpak_apps],
                which_fn=lambda cmd: "/usr/bin/celluloid" if cmd == "celluloid" else None,
            )
            self.assertEqual(found_native, sys_desktop)

            # Simulate 1.x user who installed Celluloid via Flatpak despite orphan system .desktop
            fake_flatpak = os.path.join(bin_dir, "flatpak")
            with open(fake_flatpak, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nexit 0\n")
            os.chmod(fake_flatpak, 0o755)
            flatpak_desktop = os.path.join(flatpak_apps, f"{app_id}.desktop")
            with open(flatpak_desktop, "w", encoding="utf-8") as f:
                f.write(f"[Desktop Entry]\nName=Celluloid\nExec={fake_flatpak} run {app_id} @@u %U @@\n")

            found_flatpak = self.runner.find_installed_desktop_file(
                app_id,
                search_dirs=[sys_apps, flatpak_apps],
                which_fn=lambda cmd: None,
            )
            self.assertEqual(found_flatpak, flatpak_desktop)

            # Hidden=true or unsatisfied TryExec must be skipped
            hidden_id = "org.gnome.Papers"
            hidden_desktop = os.path.join(sys_apps, f"{hidden_id}.desktop")
            with open(hidden_desktop, "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nHidden=true\nExec=papers %U\n")
            self.assertIsNone(
                self.runner.find_installed_desktop_file(
                    hidden_id,
                    search_dirs=[sys_apps],
                    which_fn=lambda cmd: "/usr/bin/papers" if cmd == "papers" else None,
                )
            )
            with open(hidden_desktop, "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nTryExec=missing-papers\nExec=papers %U\n")
            self.assertIsNone(
                self.runner.find_installed_desktop_file(
                    hidden_id,
                    search_dirs=[sys_apps],
                    which_fn=lambda cmd: "/usr/bin/papers" if cmd == "papers" else None,
                )
            )

    def test_search_recommendations_honors_runtime_preinstalled_state(self):
        for query, expected_id in (
            ("potplayer", "io.github.celluloid_player.Celluloid"),
            ("adobe reader", "org.gnome.Papers"),
        ):
            installed_res = self.runner.search_recommendations(
                query,
                recommendations=self.recs,
                installed_desktop_finder=lambda app_id: f"/usr/share/applications/{app_id}.desktop",
            )
            top_installed = installed_res["results"][0]
            self.assertEqual(top_installed["app_id"], expected_id)
            self.assertEqual(top_installed["template"], "preinstalled")
            self.assertIn("already includes", top_installed["reason"])

            missing_res = self.runner.search_recommendations(
                query,
                recommendations=self.recs,
                installed_desktop_finder=lambda _app_id: None,
            )
            top_missing = missing_res["results"][0]
            self.assertEqual(top_missing["app_id"], expected_id)
            self.assertEqual(top_missing["template"], "native_alternative")
            self.assertIn("native Linux alternative", top_missing["reason"])
            self.assertNotIn("already includes", top_missing["reason"])

    def test_open_button_translations_all_locales(self):
        po_files = sorted(glob.glob(os.path.join(PO_DIR, "*.po")))
        self.assertGreaterEqual(len(po_files), 28)
        celluloid_rec = next(
            r for r in self.recs
            if r.get("app_id") == "io.github.celluloid_player.Celluloid"
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            for po_path in po_files:
                locale = os.path.basename(po_path)[:-3]
                mo_dir = os.path.join(tmpdir, "mo", locale, "LC_MESSAGES")
                os.makedirs(mo_dir, exist_ok=True)
                mo_path = os.path.join(mo_dir, "anduinos-exe-runner.mo")
                res = subprocess.run(
                    ["msgfmt", "--check", po_path, "-o", mo_path],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"msgfmt failed for {locale}: {res.stderr}")
                trans = gettext.translation("anduinos-exe-runner", localedir=os.path.join(tmpdir, "mo"), languages=[locale])

                pres = self.runner.resolve_recommendation_presentation(
                    celluloid_rec,
                    translator=trans.gettext,
                    installed_desktop_finder=lambda _app_id: "/usr/share/applications/io.github.celluloid_player.Celluloid.desktop",
                )
                self.assertEqual(pres["action_kind"], "open")
                self.assertIn("Celluloid", pres["action_label"], f"Missing app name in {locale}")
                self.assertNotIn("{}", pres["action_label"], f"Unexpanded placeholder in {locale}")
                if locale == "zh_CN":
                    self.assertEqual(pres["action_label"], "打开 Celluloid")

    def test_audit_084_regex_templates_progress_and_po_hygiene(self):
        def _match(filename: str):
            for r in self.recs:
                if re.search(r["pattern"], filename, re.IGNORECASE):
                    return r
            return None

        # False positives removed & typos fixed
        self.assertIsNone(_match("ProjectZomboid.exe"))
        self.assertIsNone(_match("jan_2025.exe"))
        self.assertIsNone(_match("lineinst.exe"))
        bleachbit = _match("bleachbit_setup.exe")
        self.assertIsNotNone(bleachbit)
        self.assertEqual(bleachbit["template"], "native_app")

        mcafee = _match("mcafee_setup.exe")
        self.assertIsNotNone(mcafee)
        self.assertEqual(mcafee["template"], "antivirus")

        izarc = _match("izarc_setup.exe")
        self.assertIsNotNone(izarc)
        self.assertEqual(izarc["app_name"], "PeaZip")

        jan_ok = _match("jan-v0.5.6.exe")
        self.assertIsNotNone(jan_ok)
        self.assertEqual(jan_ok["target"], "Jan AI")

        syncthing = next(r for r in self.recs if r.get("target") == "Syncthing")
        self.assertEqual(syncthing.get("app_name"), "Syncthing")
        self.assertEqual(syncthing.get("template"), "linux_download")

        lwks = next(r for r in self.recs if r.get("target") == "Lightworks")
        self.assertEqual(lwks.get("docs_url"), "https://app.lwks.com/downloads/lightworks")

        # No fake 25s formula; uses native pulse
        runner_src = open(os.path.join(os.path.dirname(PO_DIR), "assets", "anduinos-exe-runner"), encoding="utf-8").read()
        self.assertNotIn("math.sqrt(x)", runner_src)
        self.assertIn("self.progress_bar.pulse()", runner_src)
        self.assertIn("Bottles is installed, but its default environment needs setup.", runner_src)
        self.assertIn("Installing Windows and CJK compatibility fonts...", runner_src)

        # No glued Office translations in any .po
        for po_path in sorted(glob.glob(os.path.join(PO_DIR, "*.po"))):
            txt = open(po_path, encoding="utf-8").read()
            self.assertNotIn("ONLYOFFICE.Newer", txt, po_path)
            self.assertNotIn("办公套件。新版", txt, po_path)


if __name__ == "__main__":
    unittest.main()
