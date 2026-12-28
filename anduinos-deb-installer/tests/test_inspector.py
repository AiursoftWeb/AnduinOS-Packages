"""Unit tests for `anduinos-deb-installer` inspection engine (normal, downgrade, wrong arch, corrupt, CLI)."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

import apt

from anduinos_deb_installer.inspector import (
    format_bytes,
    format_maintainer_name,
    inspect_deb,
    normalize_deb_path,
    parse_debian_description,
)


def _build_real_deb(
    work_dir: pathlib.Path,
    filename: str,
    control_fields: dict[str, str],
) -> pathlib.Path:
    """Build a real `.deb` archive using `dpkg-deb --build` for authentic `python3-apt` testing."""
    root = work_dir / f"pkg_{filename.replace('.deb', '')}"
    debian_dir = root / "DEBIAN"
    debian_dir.mkdir(parents=True, exist_ok=True)
    root.chmod(0o755)
    debian_dir.chmod(0o755)
    # Put a tiny payload file inside so Installed-Size and data.tar are real
    doc_dir = root / "usr" / "share" / "doc" / control_fields.get("Package", "demo")
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "README").write_text("AnduinOS test payload\n", encoding="utf-8")

    lines = [f"{k}: {v}" for k, v in control_fields.items()]
    ctrl = debian_dir / "control"
    ctrl.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ctrl.chmod(0o644)

    out_deb = work_dir / filename
    res = subprocess.run(
        ["dpkg-deb", "--root-owner-group", "--build", str(root), str(out_deb)],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"dpkg-deb --build failed: {res.stderr}")
    return out_deb


class HelperTests(unittest.TestCase):
    def test_format_bytes_and_uri_normalization_and_description_parsing(self) -> None:
        self.assertEqual(format_bytes(512), "512 B")
        self.assertEqual(format_bytes(2048), "2.0 KB")
        self.assertEqual(format_bytes(156 * 1024), "156 KB")
        self.assertEqual(format_bytes(5 * 1024 * 1024), "5.0 MB")
        self.assertEqual(format_bytes(2 * 1024 * 1024 * 1024), "2.00 GB")

        self.assertEqual(format_maintainer_name("AnduinOS Team <anduin@aiursoft.com>"), "AnduinOS Team")
        self.assertEqual(format_maintainer_name('"Ubuntu Developers" <dev@ubuntu.com>'), "Ubuntu Developers")
        self.assertEqual(format_maintainer_name("Plain Maintainer"), "Plain Maintainer")

        p = normalize_deb_path("file:///tmp/my%20app_1.0_all.deb")
        self.assertEqual(str(p), "/tmp/my app_1.0_all.deb")

        summary, body = parse_debian_description(
            "Fast local package tool\n"
            " First paragraph line 1\n"
            " line 2.\n"
            " .\n"
            " Second paragraph.\n"
        )
        self.assertEqual(summary, "Fast local package tool")
        self.assertEqual(body, "First paragraph line 1\nline 2.\n\nSecond paragraph.")


class DebInspectorTests(unittest.TestCase):
    def _find_installed_sample(self) -> tuple[str, str, str]:
        """Return `(pkg_name, installed_version, arch)` for an installed leaf package with no versioned rdepends."""
        cache = apt.Cache()
        try:
            preferred = ("jq", "zip", "unzip", "bc", "less", "nano", "tree", "file", "hostname")
            # Scan preferred names first, then any installed package with zero rdepends on this runner
            rdep_targets: set[str] = set()
            for p in cache:
                if p.installed is None:
                    continue
                for group in p.installed.dependencies:
                    for dep in group:
                        if dep.relation:
                            rdep_targets.add(dep.name)
            for name in preferred:
                if name in cache and cache[name].installed is not None and name not in rdep_targets:
                    inst = cache[name].installed
                    assert inst is not None
                    return name, str(inst.version), str(inst.architecture)
            for p in cache:
                if p.installed is not None and p.name not in rdep_targets and not p.essential:
                    inst = p.installed
                    return p.name, str(inst.version), str(inst.architecture)
        finally:
            cache.close()
        raise RuntimeError("No suitable installed leaf package found in apt.Cache()")

    def test_normal_clean_deb_install_and_file_uri(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            deb = _build_real_deb(
                root,
                "anduinos-test-clean_1.2.3_all.deb",
                {
                    "Package": "anduinos-test-clean-demo",
                    "Version": "1.2.3-1",
                    "Architecture": "all",
                    "Maintainer": "AnduinOS Team <anduin@aiursoft.com>",
                    "Section": "utils",
                    "Homepage": "https://www.anduinos.com",
                    "Installed-Size": "42",
                    "Description": "Clean sample utility\n Installs cleanly with zero missing dependencies.",
                },
            )
            report = inspect_deb(deb.as_uri())
            self.assertEqual(report.status, "install")
            self.assertTrue(report.can_install)
            self.assertFalse(report.can_remove_installed)
            self.assertEqual(report.package_name, "anduinos-test-clean-demo")
            self.assertEqual(report.version, "1.2.3-1")
            self.assertEqual(report.architecture, "all")
            self.assertEqual(report.summary, "Clean sample utility")
            self.assertIn("zero missing dependencies", report.description)
            self.assertEqual(report.installed_size_bytes, 42 * 1024)
            self.assertEqual(len(report.sha256), 64)
            self.assertEqual(report.error_message, "")
            self.assertEqual(report.warning_message, "")

    def test_version_comparison_upgrade_reinstall_and_downgrade(self) -> None:
        pkg_name, inst_ver, inst_arch = self._find_installed_sample()
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)

            # 1. Downgrade (0.0.1 is strictly older than any installed base package)
            deb_old = _build_real_deb(
                root,
                f"{pkg_name}_old.deb",
                {
                    "Package": pkg_name,
                    "Version": "0.0.1~test0",
                    "Architecture": inst_arch,
                    "Maintainer": "AnduinOS Test <test@example.com>",
                    "Description": "Downgrade test package",
                },
            )
            rep_down = inspect_deb(deb_old)
            self.assertEqual(rep_down.status, "downgrade")
            self.assertTrue(rep_down.can_install)
            self.assertTrue(rep_down.can_remove_installed)
            self.assertEqual(rep_down.installed_version, inst_ver)
            self.assertIn("older version", rep_down.warning_message.lower())

            # 2. Reinstall (exact same version)
            deb_same = _build_real_deb(
                root,
                f"{pkg_name}_same.deb",
                {
                    "Package": pkg_name,
                    "Version": inst_ver,
                    "Architecture": inst_arch,
                    "Maintainer": "AnduinOS Test <test@example.com>",
                    "Description": "Reinstall test package",
                },
            )
            rep_same = inspect_deb(deb_same)
            self.assertEqual(rep_same.status, "reinstall")
            self.assertTrue(rep_same.can_install)
            self.assertEqual(rep_same.installed_version, inst_ver)

            # 3. Upgrade (epoch 99: is strictly newer than any installed version)
            deb_new = _build_real_deb(
                root,
                f"{pkg_name}_new.deb",
                {
                    "Package": pkg_name,
                    "Version": "99:99.0-1",
                    "Architecture": inst_arch,
                    "Maintainer": "AnduinOS Test <test@example.com>",
                    "Description": "Upgrade test package",
                },
            )
            rep_up = inspect_deb(deb_new)
            self.assertEqual(rep_up.status, "upgrade")
            self.assertTrue(rep_up.can_install)
            self.assertEqual(rep_up.installed_version, inst_ver)

            # 4. System-breaking downgrade (base-files -> 0.0.1~test0) MUST still be blocked by APT solver
            cache = apt.Cache()
            try:
                bf_inst = cache["base-files"].installed if "base-files" in cache else None
            finally:
                cache.close()
            if bf_inst is not None:
                deb_bf_old = _build_real_deb(
                    root,
                    "base-files_broken_old.deb",
                    {
                        "Package": "base-files",
                        "Version": "0.0.1~test0",
                        "Architecture": str(bf_inst.architecture),
                        "Maintainer": "AnduinOS Test <test@example.com>",
                        "Description": "System-breaking downgrade test",
                    },
                )
                rep_bf = inspect_deb(deb_bf_old)
                self.assertEqual(rep_bf.status, "broken_deps")
                self.assertFalse(rep_bf.can_install)

    def test_incompatible_architecture_is_blocked_clearly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            deb = _build_real_deb(
                root,
                "wrong-arch_1.0_riscv64.deb",
                {
                    "Package": "anduinos-wrong-arch-demo",
                    "Version": "1.0-1",
                    "Architecture": "riscv64",
                    "Maintainer": "AnduinOS Team <anduin@aiursoft.com>",
                    "Description": "RISC-V only build",
                },
            )
            report = inspect_deb(deb, host_arch="amd64", supported_archs=("amd64",))
            self.assertEqual(report.status, "incompatible_arch")
            self.assertFalse(report.can_install)
            self.assertEqual(report.architecture, "riscv64")
            self.assertEqual(report.host_architecture, "amd64")
            self.assertIn("riscv64", report.error_message)
            self.assertIn("amd64", report.error_message)

    def test_unsatisfiable_dependencies_are_blocked_and_reported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            deb = _build_real_deb(
                root,
                "broken-deps_1.0_all.deb",
                {
                    "Package": "anduinos-broken-deps-demo",
                    "Version": "1.0-1",
                    "Architecture": "all",
                    "Maintainer": "AnduinOS Team <anduin@aiursoft.com>",
                    "Depends": "nonexistent-anduinos-lib-xyz (>= 9.9.9), another-missing-lib-abc (>= 2.0)",
                    "Description": "Package with missing dependency",
                },
            )
            report = inspect_deb(deb)
            self.assertEqual(report.status, "broken_deps")
            self.assertFalse(report.can_install)
            self.assertTrue(report.error_message)
            self.assertEqual(
                report.missing_deps,
                ("nonexistent-anduinos-lib-xyz (>= 9.9.9)", "another-missing-lib-abc (>= 2.0)"),
            )

    def test_corrupted_truncated_non_deb_and_missing_files_return_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)

            # 1. Missing file
            r_missing = inspect_deb(root / "does-not-exist.deb")
            self.assertEqual(r_missing.status, "invalid")
            self.assertFalse(r_missing.can_install)

            # 2. Directory instead of file
            r_dir = inspect_deb(root)
            self.assertEqual(r_dir.status, "invalid")
            self.assertFalse(r_dir.can_install)

            # 3. Plain text renamed to .deb
            fake = root / "not-a-deb.deb"
            fake.write_text("hello world not an ar archive", encoding="utf-8")
            r_fake = inspect_deb(fake)
            self.assertEqual(r_fake.status, "invalid")
            self.assertFalse(r_fake.can_install)

            # 4. Valid ar magic header but truncated/corrupt archive body
            corrupt = root / "corrupt.deb"
            corrupt.write_bytes(b"!<arch>\n" + b"\x00\xffcorrupted-control-member" * 16)
            r_corrupt = inspect_deb(corrupt)
            self.assertEqual(r_corrupt.status, "invalid")
            self.assertFalse(r_corrupt.can_install)
            self.assertTrue(r_corrupt.error_message)

    def test_cli_inspect_json_is_zero_gtk_and_exits_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            deb = _build_real_deb(
                root,
                "cli-demo_2.0_all.deb",
                {
                    "Package": "anduinos-cli-demo",
                    "Version": "2.0-1",
                    "Architecture": "all",
                    "Maintainer": "AnduinOS Team <anduin@aiursoft.com>",
                    "Description": "Headless CLI inspection check",
                },
            )
            pkg_src = pathlib.Path(__file__).resolve().parents[1] / "src"
            cli = pkg_src / "anduinos-deb-installer"
            env = dict(os.environ)
            env["PYTHONPATH"] = str(pkg_src)
            env.pop("DISPLAY", None)
            env.pop("WAYLAND_DISPLAY", None)

            ver = subprocess.run([sys.executable, str(cli), "--version"], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(ver.returncode, 0)
            self.assertIn("com.anduinos.DebInstaller", ver.stdout)

            res = subprocess.run(
                [sys.executable, str(cli), "--inspect", "--json", str(deb)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"STDERR:\n{res.stderr}")
            data = json.loads(res.stdout)
            self.assertEqual(data["package_name"], "anduinos-cli-demo")
            self.assertEqual(data["status"], "install")
            self.assertTrue(data["can_install"])


if __name__ == "__main__":
    unittest.main()
