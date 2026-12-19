#!/usr/bin/env python3
"""Contract and behavior tests for anduinos-network-tweaks."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE_ROOT.parent


class NetworkTweaksContractTests(unittest.TestCase):
    def test_aosproj_ships_iw_regdomain_assets_and_clean_split_metadata(self):
        tree = ET.parse(PACKAGE_ROOT / "anduinos-network-tweaks.aosproj")
        self.assertEqual(tree.findtext(".//PackageName"), "anduinos-network-tweaks")
        self.assertEqual(tree.findtext(".//TargetSuites"), "noble-addon resolute-addon stonking-addon")
        self.assertEqual(tree.findtext(".//Breaks"), "anduinos-system-tweaks (<< 2.1.1-4)")
        self.assertEqual(tree.findtext(".//Replaces"), "anduinos-system-tweaks (<< 2.1.1-4)")

        targets = {
            elem.attrib["Target"]: elem.attrib["Include"]
            for elem in tree.findall(".//IncludeFile")
        }
        self.assertEqual(
            targets.get("/usr/lib/udev/rules.d/85-iw-regulatory.rules"),
            "assets/85-iw-regulatory.rules",
        )
        scripts = {
            elem.attrib["Target"]: elem.attrib["Include"]
            for elem in tree.findall(".//IncludeScript")
        }
        self.assertEqual(
            scripts.get("/usr/lib/iw-set-regdomain"),
            "assets/iw-set-regdomain",
        )
        units = {
            elem.attrib["Include"]: elem.attrib.get("AutoEnable", "true")
            for elem in tree.findall(".//SystemdUnit")
        }
        self.assertEqual(units.get("assets/iw-set-regdomain.service"), "false")
        self.assertEqual(units.get("assets/iw-set-regdomain.path"), "true")
        recommends = {elem.attrib["Include"] for elem in tree.findall(".//Recommend")}
        self.assertIn("iw", recommends)
        postinst_scripts = {elem.attrib["Include"] for elem in tree.findall(".//PostInstallScript")}
        prerm_scripts = {elem.attrib["Include"] for elem in tree.findall(".//PreRemoveScript")}
        self.assertIn("scripts/postinst.sh", postinst_scripts)
        self.assertIn("scripts/prerm.sh", prerm_scripts)

    def test_desktop_recommends_network_tweaks_and_system_tweaks_excludes_it(self):
        desktop_proj = REPO_ROOT / "anduinos-desktop/anduinos-desktop.aosproj"
        if desktop_proj.is_file():
            desktop_tree = ET.parse(desktop_proj)
            desktop_recommends = {
                elem.attrib["Include"] for elem in desktop_tree.findall(".//Recommend")
            }
            desktop_depends = {
                elem.attrib["Include"] for elem in desktop_tree.findall(".//Dependency")
            }
            self.assertIn("anduinos-network-tweaks", desktop_recommends)
            self.assertNotIn(
                "anduinos-network-tweaks",
                desktop_depends,
                "anduinos-network-tweaks must stay removable via Recommends, not hard Dependency",
            )

        sys_proj = REPO_ROOT / "anduinos-system-tweaks/anduinos-system-tweaks.aosproj"
        if sys_proj.is_file():
            sys_tree = ET.parse(sys_proj)
            for tag in ("IncludeFile", "IncludeScript", "SystemdUnit"):
                for elem in sys_tree.findall(f".//{tag}"):
                    inc = elem.attrib.get("Include", "")
                    tgt = elem.attrib.get("Target", "")
                    self.assertNotIn("iw-set-regdomain", inc + tgt)
                    self.assertNotIn("85-iw-regulatory.rules", inc + tgt)

    def test_maintainer_scripts_syntax_and_lifecycle(self):
        postinst = PACKAGE_ROOT / "scripts/postinst.sh"
        res = subprocess.run(["sh", "-n", str(postinst)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        body = postinst.read_text(encoding="utf-8")
        self.assertIn("systemctl daemon-reload", body)
        self.assertIn("systemctl enable iw-set-regdomain.path", body)
        self.assertIn("systemctl start iw-set-regdomain.path", body)
        self.assertIn("systemctl start iw-set-regdomain.service", body)
        self.assertIn("udevadm control --reload-rules", body)
        self.assertNotRegex(body, r"(?m)^\s*exit\s+0\s*$")

        prerm = PACKAGE_ROOT / "scripts/prerm.sh"
        res = subprocess.run(["sh", "-n", str(prerm)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        prerm_body = prerm.read_text(encoding="utf-8")
        self.assertIn("systemctl disable --now iw-set-regdomain.path", prerm_body)
        self.assertIn("systemctl stop iw-set-regdomain.service", prerm_body)

    def test_iw_regdomain_udev_rule_and_systemd_units_verify(self):
        rules_path = PACKAGE_ROOT / "assets/85-iw-regulatory.rules"
        active_lines = [
            line.strip()
            for line in rules_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(len(active_lines), 1)
        rule = active_lines[0]
        self.assertIn('SUBSYSTEM=="ieee80211"', rule)
        self.assertIn('ACTION=="add"', rule)
        self.assertIn('TAG+="systemd"', rule)
        self.assertIn('ENV{SYSTEMD_WANTS}+="iw-set-regdomain.service"', rule)

        if shutil.which("udevadm"):
            result = subprocess.run(
                ["udevadm", "verify", str(rules_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        service_text = (PACKAGE_ROOT / "assets/iw-set-regdomain.service").read_text(encoding="utf-8")
        self.assertIn("Type=oneshot", service_text)
        self.assertIn("ExecStart=/usr/lib/iw-set-regdomain", service_text)
        self.assertIn("ConditionPathExistsGlob=/sys/class/ieee80211/*", service_text)
        self.assertIn("Before=NetworkManager.service", service_text)

        path_text = (PACKAGE_ROOT / "assets/iw-set-regdomain.path").read_text(encoding="utf-8")
        self.assertIn("PathChanged=/etc/localtime", path_text)
        self.assertIn("PathChanged=/etc/iw-regdomain", path_text)
        self.assertIn("Unit=iw-set-regdomain.service", path_text)
        self.assertIn("WantedBy=multi-user.target", path_text)

        if shutil.which("systemd-analyze"):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                unit_dir = root / "usr/lib/systemd/system"
                unit_dir.mkdir(parents=True)
                script_dst = root / "usr/lib/iw-set-regdomain"
                script_dst.write_text(
                    (PACKAGE_ROOT / "assets/iw-set-regdomain").read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
                script_dst.chmod(0o755)
                for target_unit in (
                    "sysinit.target",
                    "basic.target",
                    "shutdown.target",
                    "local-fs.target",
                    "multi-user.target",
                    "paths.target",
                    "NetworkManager.service",
                ):
                    if target_unit.endswith(".service"):
                        (unit_dir / target_unit).write_text(
                            "[Unit]\nDescription=Stub\nDefaultDependencies=no\n"
                            "[Service]\nType=oneshot\nExecStart=/usr/lib/iw-set-regdomain\n",
                            encoding="utf-8",
                        )
                    else:
                        (unit_dir / target_unit).write_text(
                            "[Unit]\nDescription=Stub target\nDefaultDependencies=no\n",
                            encoding="utf-8",
                        )
                for name in ("iw-set-regdomain.service", "iw-set-regdomain.path"):
                    (unit_dir / name).write_text(
                        (PACKAGE_ROOT / "assets" / name).read_text(encoding="utf-8"),
                        encoding="utf-8",
                    )
                result = subprocess.run(
                    [
                        "systemd-analyze",
                        "verify",
                        f"--root={root}",
                        "iw-set-regdomain.service",
                        "iw-set-regdomain.path",
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_iw_set_regdomain_script_resolution_overrides_and_graceful_guards(self):
        script = PACKAGE_ROOT / "assets/iw-set-regdomain"
        syntax = subprocess.run(["sh", "-n", str(script)], capture_output=True, text=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        zone_tab = Path("/usr/share/zoneinfo/zone.tab")
        self.assertTrue(zone_tab.is_file(), "tzdata zone.tab is required for unit tests")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_file = root / "iw.log"
            fake_iw = root / "iw"
            fake_iw.write_text(
                f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {str(log_file)!r}\n",
                encoding="utf-8",
            )
            fake_iw.chmod(0o755)

            ieee_with_phy = root / "ieee80211_present"
            (ieee_with_phy / "phy0").mkdir(parents=True)
            ieee_empty = root / "ieee80211_empty"
            ieee_empty.mkdir()

            def run_script(
                localtime: Path,
                override: Path | None = None,
                ieee_dir: Path = ieee_with_phy,
                iw_bin: Path | None = fake_iw,
                zoneinfo_dir: Path = Path("/usr/share/zoneinfo"),
            ) -> tuple[subprocess.CompletedProcess[str], list[str]]:
                if log_file.exists():
                    log_file.unlink()
                env = {
                    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                    "INVOCATION_ID": "test-unit",
                    "IW_SET_REGDOMAIN_LOCALTIME": str(localtime),
                    "IW_SET_REGDOMAIN_OVERRIDE": str(override or (root / "missing-override")),
                    "IW_SET_REGDOMAIN_ZONEINFO_DIR": str(zoneinfo_dir),
                    "IW_SET_REGDOMAIN_ZONE_TAB": str(zone_tab),
                    "IW_SET_REGDOMAIN_IEEE80211_DIR": str(ieee_dir),
                    "IW_SET_REGDOMAIN_IW_BIN": str(iw_bin) if iw_bin is not None else str(root / "missing-iw"),
                }
                proc = subprocess.run(
                    ["/bin/sh", str(script)],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                calls = log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
                return proc, calls

            # 1. Common CN / US / EU / JP / APAC timezones
            (root / "usr/share").mkdir(parents=True)
            (root / "usr/share/zoneinfo").symlink_to("/usr/share/zoneinfo")
            cases = [
                ("/usr/share/zoneinfo/Asia/Shanghai", "CN"),
                ("../usr/share/zoneinfo/Asia/Shanghai", "CN"),
                ("/usr/share/zoneinfo/Asia/Hong_Kong", "HK"),
                ("/usr/share/zoneinfo/Asia/Taipei", "TW"),
                ("/usr/share/zoneinfo/America/New_York", "US"),
                ("/usr/share/zoneinfo/America/Los_Angeles", "US"),
                ("/usr/share/zoneinfo/Europe/London", "GB"),
                ("/usr/share/zoneinfo/Europe/Berlin", "DE"),
                ("/usr/share/zoneinfo/Europe/Paris", "FR"),
                ("/usr/share/zoneinfo/Asia/Tokyo", "JP"),
                ("/usr/share/zoneinfo/Asia/Seoul", "KR"),
                ("/usr/share/zoneinfo/Australia/Sydney", "AU"),
            ]
            if Path("/usr/share/zoneinfo/posix/Asia/Tokyo").exists():
                cases.append(("/usr/share/zoneinfo/posix/Asia/Tokyo", "JP"))

            lt = root / "localtime"
            for target, expected_cc in cases:
                if lt.is_symlink() or lt.exists():
                    lt.unlink()
                if target.startswith("../"):
                    rel_lt_dir = root / "etc"
                    rel_lt_dir.mkdir(exist_ok=True)
                    rel_lt = rel_lt_dir / "localtime"
                    if rel_lt.is_symlink() or rel_lt.exists():
                        rel_lt.unlink()
                    rel_lt.symlink_to(target)
                    proc, calls = run_script(rel_lt)
                else:
                    lt.symlink_to(target)
                    proc, calls = run_script(lt)
                self.assertEqual(proc.returncode, 0, f"{target}: {proc.stdout}{proc.stderr}")
                self.assertEqual(calls, [f"reg set {expected_cc}"], f"Mismatch for {target}")

            # 2. Cross-country tzdata symlink preserves exact country (Europe/Bratislava -> SK, not CZ)
            if Path("/usr/share/zoneinfo/Europe/Bratislava").exists():
                lt.unlink()
                lt.symlink_to("/usr/share/zoneinfo/Europe/Bratislava")
                proc, calls = run_script(lt)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(calls, ["reg set SK"])

            # 3. Legacy alias symlink falls back to canonical zone (Asia/Chongqing -> Asia/Shanghai -> CN)
            if Path("/usr/share/zoneinfo/Asia/Chongqing").exists():
                lt.unlink()
                lt.symlink_to("/usr/share/zoneinfo/Asia/Chongqing")
                proc, calls = run_script(lt)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(calls, ["reg set CN"])

            # 4. Non-geographic timezones exit 0 without calling iw
            for non_geo in (
                "/usr/share/zoneinfo/Etc/UTC",
                "/usr/share/zoneinfo/UTC",
                "/usr/share/zoneinfo/Etc/GMT+8",
                "/usr/share/zoneinfo/Etc/GMT-8",
            ):
                if not Path(non_geo).exists():
                    continue
                lt.unlink()
                lt.symlink_to(non_geo)
                proc, calls = run_script(lt)
                self.assertEqual(proc.returncode, 0, f"{non_geo}: {proc.stdout}{proc.stderr}")
                self.assertEqual(calls, [], f"{non_geo} must not invoke iw")

            # 5. Explicit /etc/iw-regdomain overrides timezone safely (no shell eval)
            lt.unlink()
            lt.symlink_to("/usr/share/zoneinfo/Asia/Shanghai")
            override = root / "iw-regdomain"

            override.write_text("# comment\nCOUNTRY=US\n", encoding="utf-8")
            proc, calls = run_script(lt, override=override)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(calls, ["reg set US"])

            override.write_text('  COUNTRY="jp" # inline comment\r\n', encoding="utf-8")
            proc, calls = run_script(lt, override=override)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(calls, ["reg set JP"])

            override.write_text("COUNTRY=00\n", encoding="utf-8")
            proc, calls = run_script(lt, override=override)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(calls, ["reg set 00"])

            override.write_text("# disabled override\nCOUNTRY=\n", encoding="utf-8")
            proc, calls = run_script(lt, override=override)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(calls, ["reg set CN"])

            pwn_marker = root / "pwned"
            override.write_text(f"COUNTRY=$(touch {pwn_marker})\n", encoding="utf-8")
            proc, calls = run_script(lt, override=override)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse(pwn_marker.exists(), "Override file must never be evaluated by shell")
            self.assertEqual(calls, [])

            # 6. No wireless hardware or missing iw exits 0 cleanly without calling iw
            proc, calls = run_script(lt, ieee_dir=ieee_empty)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(calls, [])

            proc, calls = run_script(lt, ieee_dir=root / "no-such-ieee-dir")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(calls, [])

            proc, calls = run_script(lt, iw_bin=None)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(calls, [])

            # 7. Missing or non-symlink /etc/localtime exits 0 cleanly without failing boot
            proc, calls = run_script(root / "missing-localtime")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(calls, [])

            plain_lt = root / "plain-localtime"
            plain_lt.write_bytes(b"TZif2")
            proc, calls = run_script(plain_lt)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
