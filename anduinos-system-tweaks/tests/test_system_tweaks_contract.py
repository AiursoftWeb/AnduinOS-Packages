#!/usr/bin/env python3
"""Contract tests for anduinos-system-tweaks packaging and policy assets."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE_ROOT.parent


def _parse_sysctl_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip()
    return values


class SystemTweaksContractTests(unittest.TestCase):
    def test_aosproj_ships_expected_dropins_and_keeps_system_conf_untouched(self):
        tree = ET.parse(PACKAGE_ROOT / "anduinos-system-tweaks.aosproj")
        targets = {
            elem.attrib["Target"]: elem.attrib["Include"]
            for elem in tree.findall(".//IncludeFile")
        }
        self.assertEqual(
            targets.get("/etc/sysctl.d/60-anduinos-tweaks.conf"),
            "assets/60-anduinos-tweaks.conf",
        )
        self.assertNotIn("assets/20-anduinos-tweaks.conf", targets.values())
        self.assertEqual(
            targets.get("/usr/lib/udev/rules.d/60-anduinos-io-scheduler.rules"),
            "assets/60-anduinos-io-scheduler.rules",
        )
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
        prerm_scripts = {elem.attrib["Include"] for elem in tree.findall(".//PreRemoveScript")}
        self.assertIn("scripts/prerm.sh", prerm_scripts)
        self.assertEqual(
            targets.get("/usr/lib/modules-load.d/anduinos-ntsync.conf"),
            "assets/anduinos-ntsync.conf",
        )
        ntsync_elem = next(
            elem
            for elem in tree.findall(".//IncludeFile")
            if elem.attrib["Target"] == "/usr/lib/modules-load.d/anduinos-ntsync.conf"
        )
        ntsync_cond = ntsync_elem.attrib.get("Condition", "")
        self.assertIn("resolute-addon", ntsync_cond)
        self.assertIn("stonking-addon", ntsync_cond)
        self.assertNotIn("noble-addon", ntsync_cond)
        self.assertEqual(
            targets.get("/usr/lib/systemd/journald.conf.d/20-anduinos.conf"),
            "assets/20-anduinos-journald.conf",
        )
        self.assertEqual(
            targets.get("/usr/lib/systemd/user.conf.d/20-anduinos-shutdown-timeout.conf"),
            "assets/20-anduinos-shutdown-timeout.conf",
        )
        self.assertEqual(
            targets.get("/usr/lib/systemd/system/spice-vdagentd.service.d/20-anduinos-shutdown-timeout.conf"),
            "assets/20-anduinos-spice-vdagent-shutdown-timeout.conf",
        )
        for unit in ("apt-daily.service", "apt-daily-upgrade.service", "dpkg-db-backup.service"):
            self.assertEqual(
                targets.get(f"/usr/lib/systemd/system/{unit}.d/20-anduinos-low-priority.conf"),
                "assets/20-anduinos-low-priority.conf",
            )
        self.assertEqual(
            targets.get("/usr/lib/systemd/system/man-db.service.d/20-anduinos-low-priority.conf"),
            "assets/20-anduinos-man-db-low-priority.conf",
        )
        self.assertEqual(
            targets.get("/usr/lib/tmpfiles.d/20-anduinos-btrfs-nocow.conf"),
            "assets/20-anduinos-btrfs-nocow.conf",
        )
        self.assertEqual(
            tree.findtext(".//Breaks"),
            "anduinos-swap-config (<< 2.0.2-2)",
        )
        for target in targets:
            self.assertNotIn(
                "/systemd/system.conf.d/",
                target,
                "PID 1 system.conf stop timeout must stay at upstream 90s",
            )

    def test_server_package_excludes_desktop_user_shutdown_timeout(self):
        server_proj = REPO_ROOT / "anduinos-system-tweaks-server/anduinos-system-tweaks-server.aosproj"
        if not server_proj.is_file():
            self.skipTest("Sibling server package not present in standalone tree")
        tree = ET.parse(server_proj)
        includes = {
            elem.attrib["Include"]: elem.attrib["Target"]
            for elem in tree.findall(".//IncludeFile")
        }
        self.assertEqual(
            includes.get("assets/60-anduinos-tweaks-server.conf"),
            "/etc/sysctl.d/60-anduinos-tweaks-server.conf",
        )
        self.assertNotIn("assets/20-anduinos-tweaks-server.conf", includes)
        self.assertEqual(
            tree.findtext(".//Breaks"),
            "anduinos-swap-config (<< 2.0.2-2)",
        )
        for target in includes.values():
            self.assertNotIn("20-anduinos-shutdown-timeout.conf", target)
            self.assertNotIn("/systemd/system.conf.d/", target)

    def test_sysctl_dropin_priority_beats_upstream_and_preserves_swap_layering(self):
        # Upstream Ubuntu/GNOME packages ship 30-localsearch.conf (max_user_watches=65536),
        # 50-default.conf (default_qdisc=fq_codel), and 55-bufferbloat.conf (default_qdisc=fq_codel).
        # systemd-sysctl sorts across /etc/sysctl.d and /usr/lib/sysctl.d by filename.
        desktop_name = "60-anduinos-tweaks.conf"
        server_name = "60-anduinos-tweaks-server.conf"
        swap_name = "70-anduinos-swap.conf"
        gui_swap_name = "90-anduinos-swapcontrol.conf"

        for upstream in ("30-localsearch.conf", "50-default.conf", "55-bufferbloat.conf"):
            self.assertGreater(desktop_name, upstream)
            self.assertGreater(server_name, upstream)

        self.assertGreater(swap_name, desktop_name)
        self.assertGreater(swap_name, server_name)
        self.assertGreater(gui_swap_name, swap_name)

        desktop_values = _parse_sysctl_file(PACKAGE_ROOT / "assets" / desktop_name)
        for key in (
            "fs.inotify.max_user_instances",
            "fs.inotify.max_user_watches",
            "fs.inotify.max_queued_events",
        ):
            self.assertEqual(desktop_values.get(key), "524288")
        self.assertEqual(desktop_values.get("net.core.default_qdisc"), "fq")
        self.assertEqual(desktop_values.get("net.ipv4.tcp_congestion_control"), "bbr")
        self.assertEqual(desktop_values.get("vm.swappiness"), "10")
        self.assertEqual(desktop_values.get("vm.dirty_background_bytes"), "67108864")
        self.assertEqual(desktop_values.get("vm.dirty_bytes"), "268435456")
        self.assertNotIn("vm.dirty_background_ratio", desktop_values)
        self.assertNotIn("vm.dirty_ratio", desktop_values)
        self.assertEqual(desktop_values.get("vm.watermark_boost_factor"), "0")
        self.assertEqual(desktop_values.get("vm.watermark_scale_factor"), "125")
        self.assertEqual(desktop_values.get("vm.max_map_count"), "2147483642")

        server_conf = REPO_ROOT / "anduinos-system-tweaks-server/assets" / server_name
        if server_conf.is_file():
            server_values = _parse_sysctl_file(server_conf)
            for key in (
                "fs.inotify.max_user_instances",
                "fs.inotify.max_user_watches",
                "fs.inotify.max_queued_events",
            ):
                self.assertEqual(server_values.get(key), "524288")
            self.assertEqual(server_values.get("net.core.default_qdisc"), "fq")
            self.assertEqual(server_values.get("net.ipv4.tcp_congestion_control"), "bbr")

        swap_proj = REPO_ROOT / "anduinos-swap-config/anduinos-swap-config.aosproj"
        if swap_proj.is_file():
            swap_tree = ET.parse(swap_proj)
            swap_includes = {
                elem.attrib["Include"]: elem.attrib["Target"]
                for elem in swap_tree.findall(".//IncludeFile")
            }
            self.assertEqual(
                swap_includes.get(f"data/{swap_name}"),
                f"/etc/sysctl.d/{swap_name}",
            )
            self.assertNotIn("data/30-anduinos-swap.conf", swap_includes)
            swap_values = _parse_sysctl_file(REPO_ROOT / "anduinos-swap-config/data" / swap_name)
            self.assertEqual(swap_values.get("vm.swappiness"), "100")
            self.assertEqual(swap_values.get("vm.page-cluster"), "0")

    def test_user_shutdown_timeout_dropin_sets_10s(self):
        dropin = PACKAGE_ROOT / "assets/20-anduinos-shutdown-timeout.conf"
        lines = [
            line.strip()
            for line in dropin.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(lines, ["[Manager]", "DefaultTimeoutStopSec=10s"])

    def test_spice_vdagent_shutdown_timeout_dropin_sets_15s(self):
        dropin = PACKAGE_ROOT / "assets/20-anduinos-spice-vdagent-shutdown-timeout.conf"
        lines = [
            line.strip()
            for line in dropin.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(lines, ["[Service]", "TimeoutStopSec=15s"])

    def test_btrfs_nocow_tmpfiles_uses_non_creating_h_rules_only(self):
        conf = PACKAGE_ROOT / "assets/20-anduinos-btrfs-nocow.conf"
        active_lines = [
            line.strip()
            for line in conf.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        expected_paths = [
            "/var/lib/libvirt/images",
            "/var/tmp",
            "/var/lib/postgresql",
            "/var/lib/mariadb",
            "/var/lib/mysql",
        ]
        self.assertEqual(len(active_lines), len(expected_paths))
        observed_paths: list[str] = []
        for line in active_lines:
            match = re.fullmatch(
                r"h\s+(/\S+)\s+-\s+-\s+-\s+-\s+\+C",
                line,
            )
            self.assertIsNotNone(
                match,
                f"tmpfiles rule must be non-creating 'h <path> - - - - +C': {line!r}",
            )
            assert match is not None
            observed_paths.append(match.group(1))
        self.assertEqual(observed_paths, expected_paths)
        for excluded in ("/var/lib/containers", "/var/lib/docker", "/home"):
            self.assertFalse(
                any(path == excluded or path.startswith(f"{excluded}/") for path in observed_paths),
                f"Excluded path must not be marked NoCOW: {excluded}",
            )

    def test_postinst_syntax_and_safe_tmpfiles_invocation(self):
        postinst = PACKAGE_ROOT / "scripts/postinst.sh"
        result = subprocess.run(
            ["sh", "-n", str(postinst)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        body = postinst.read_text(encoding="utf-8")
        self.assertIn(
            "systemd-tmpfiles --create /usr/lib/tmpfiles.d/20-anduinos-btrfs-nocow.conf",
            body,
        )
        self.assertIn("command -v systemd-tmpfiles", body)
        self.assertIn("[ -d /run/systemd/system ]", body)
        self.assertIn("command -v systemctl", body)
        self.assertIn("systemctl daemon-reload", body)
        self.assertIn("systemctl try-restart systemd-journald.service", body)
        self.assertIn("/usr/lib/modules-load.d/anduinos-ntsync.conf", body)
        self.assertIn("modprobe ntsync", body)
        self.assertIn("[ -S /run/udev/control ]", body)
        self.assertIn("udevadm control --reload-rules", body)
        self.assertIn("systemctl enable iw-set-regdomain.path", body)
        self.assertIn("systemctl start iw-set-regdomain.path", body)
        self.assertIn("systemctl start iw-set-regdomain.service", body)
        self.assertNotRegex(body, r"(?m)^\s*exit\s+0\s*$")
        self.assertNotIn("mkdir", body)
        self.assertNotIn("chattr", body)

        prerm = PACKAGE_ROOT / "scripts/prerm.sh"
        prerm_syntax = subprocess.run(
            ["sh", "-n", str(prerm)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(prerm_syntax.returncode, 0, prerm_syntax.stderr)
        prerm_body = prerm.read_text(encoding="utf-8")
        self.assertIn("systemctl disable --now iw-set-regdomain.path", prerm_body)
        self.assertIn("systemctl stop iw-set-regdomain.service", prerm_body)

    def test_ntsync_modules_load_conf_loads_only_ntsync(self):
        conf = PACKAGE_ROOT / "assets/anduinos-ntsync.conf"
        active_lines = [
            line.strip()
            for line in conf.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(active_lines, ["ntsync"])

    def test_journald_dropin_caps_persistent_disk_usage(self):
        conf = PACKAGE_ROOT / "assets/20-anduinos-journald.conf"
        active_lines = [
            line.strip()
            for line in conf.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(active_lines, ["[Journal]", "SystemMaxUse=1000M"])

    def test_io_scheduler_udev_rules_cover_nvme_ssd_hdd_and_pass_udevadm_verify(self):
        rules_path = PACKAGE_ROOT / "assets/60-anduinos-io-scheduler.rules"
        active_lines = [
            line.strip()
            for line in rules_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(len(active_lines), 3)
        for line in active_lines:
            self.assertIn('SUBSYSTEM=="block"', line)
            self.assertIn('ENV{DEVTYPE}=="disk"', line)
            self.assertIn('TEST=="queue/scheduler"', line)
        self.assertTrue(
            any('KERNEL=="nvme[0-9]*n[0-9]*"' in l and 'ATTR{queue/scheduler}="none"' in l for l in active_lines)
        )
        self.assertTrue(
            any('ATTR{queue/rotational}=="0"' in l and 'ATTR{queue/scheduler}="mq-deadline"' in l for l in active_lines)
        )
        self.assertTrue(
            any('ATTR{queue/rotational}=="1"' in l and 'ATTR{queue/scheduler}="bfq"' in l for l in active_lines)
        )
        if shutil.which("udevadm"):
            result = subprocess.run(
                ["udevadm", "verify", str(rules_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_background_maintenance_low_priority_dropins_and_systemd_verify(self):
        generic = PACKAGE_ROOT / "assets/20-anduinos-low-priority.conf"
        generic_lines = [
            line.strip()
            for line in generic.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            generic_lines,
            ["[Service]", "CPUWeight=20", "IOWeight=20", "Nice=10"],
        )

        mandb = PACKAGE_ROOT / "assets/20-anduinos-man-db-low-priority.conf"
        mandb_lines = [
            line.strip()
            for line in mandb.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            mandb_lines,
            ["[Service]", "CPUWeight=20", "IOWeight=20"],
        )

        if shutil.which("systemd-analyze"):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                unit_dir = root / "usr/lib/systemd/system"
                unit_dir.mkdir(parents=True)
                bin_dir = root / "bin"
                bin_dir.mkdir()
                stub_exec = bin_dir / "true"
                stub_exec.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                stub_exec.chmod(0o755)
                for unit, dropin in (
                    ("apt-daily.service", generic),
                    ("apt-daily-upgrade.service", generic),
                    ("dpkg-db-backup.service", generic),
                    ("man-db.service", mandb),
                ):
                    (unit_dir / unit).write_text(
                        "[Unit]\n"
                        "Description=Test unit\n"
                        "DefaultDependencies=no\n"
                        "[Service]\n"
                        "Type=oneshot\n"
                        "ExecStart=/bin/true\n",
                        encoding="utf-8",
                    )
                    dropin_dir = unit_dir / f"{unit}.d"
                    dropin_dir.mkdir()
                    (dropin_dir / "20-anduinos-low-priority.conf").write_text(
                        dropin.read_text(encoding="utf-8"),
                        encoding="utf-8",
                    )
                result = subprocess.run(
                    [
                        "systemd-analyze",
                        "verify",
                        f"--root={root}",
                        "apt-daily.service",
                        "apt-daily-upgrade.service",
                        "dpkg-db-backup.service",
                        "man-db.service",
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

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
                script_dir = root / "usr/lib"
                script_dst = script_dir / "iw-set-regdomain"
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
                # Create a realistic target for relative symlinks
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

            # Empty / comment-only override falls back to timezone
            override.write_text("# disabled override\nCOUNTRY=\n", encoding="utf-8")
            proc, calls = run_script(lt, override=override)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(calls, ["reg set CN"])

            # Invalid / shell-injection payload must NOT execute or invoke iw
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
