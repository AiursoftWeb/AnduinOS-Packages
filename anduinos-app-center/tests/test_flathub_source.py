"""Unit, security, rollback, and Polkit contract tests for App Center Flathub source."""

from __future__ import annotations

import gzip
import hashlib
import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import threading
import unittest
import urllib.error
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from gi.repository import GLib

from anduinos_app_center.flathub_source import (
    FLATHUB_HELPER,
    FLATHUB_OFFICIAL_REPO,
    FLATHUB_REMOTE,
    FLATHUB_SOURCES,
    _validate_redirect_url,
    current_flathub,
    measure_flathub_mirrors,
    probe_flathub,
    safe_subprocess_env,
    system_architecture,
    validate_flathub_uri,
)

PKG_ROOT = pathlib.Path(__file__).resolve().parents[1]
HELPER_PATH = PKG_ROOT / "scripts" / "flathub-source-helper"
POLICY_PATH = PKG_ROOT / "data" / "com.anduinos.AppCenter.policy"


def _load_helper():
    loader = importlib.machinery.SourceFileLoader("flathub_source_helper", str(HELPER_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


helper = _load_helper()


class FakeResponse:
    status = 200
    headers: dict[str, str] = {"Content-Type": "application/octet-stream"}

    def __init__(self, content: bytes = b"x" * 131072, *, content_type: str = "application/octet-stream"):
        self.content = content
        self.offset = 0
        self.headers = {"Content-Type": content_type}

    def read(self, size: int) -> bytes:
        chunk = self.content[self.offset : self.offset + size]
        self.offset += len(chunk)
        return chunk

    def close(self) -> None:
        return None


class AdvancingClock:
    def __init__(self) -> None:
        self.value = 0.0
        self.lock = threading.Lock()

    def __call__(self) -> float:
        with self.lock:
            self.value += 0.01
            return self.value


class FlathubSourceUnitAndSecurityTests(unittest.TestCase):
    @staticmethod
    def mirror_files(architecture: str = "amd64", payload: bytes = b"x" * 131072):
        """Construct a valid content-addressed OSTree AppStream repository layout."""
        arch = {"amd64": "x86_64", "arm64": "aarch64"}[architecture]
        files: dict[str, bytes] = {"config": b"[core]\ncollection-id=org.flathub.Stable\n"}

        def store(value, signature: str, suffix: str) -> list[int]:
            data = GLib.Variant(signature, value).get_data_as_bytes().get_data()
            checksum = hashlib.sha256(data).hexdigest()
            files[f"objects/{checksum[:2]}/{checksum[2:]}.{suffix}"] = data
            return list(bytes.fromhex(checksum))

        digest = list(hashlib.sha256(payload).digest())
        sample = f"objects/{bytes(digest).hex()[:2]}/{bytes(digest).hex()[2:]}.filez"
        files[sample] = payload
        tree = store(([("appstream.xml", digest)], []), "(a(say)a(sayay))", "dirtree")
        commit = store(
            ({}, [], [], "AppStream", "", 0, tree, [0] * 32),
            "(a{sv}aya(say)sstayay)",
            "commit",
        )
        data = (
            GLib.Variant("(a(s(taya{sv}))a{sv})", ([(f"appstream2/{arch}", (0, commit, {}))], {}))
            .get_data_as_bytes()
            .get_data()
        )
        summary = hashlib.sha256(data).digest()
        files[f"summaries/{summary.hex()}.gz"] = gzip.compress(data)
        files["summary.idx"] = (
            GLib.Variant("(a{s(ayaaya{sv})}a{sv})", ({arch: (list(summary), [], {})}, {}))
            .get_data_as_bytes()
            .get_data()
        )
        return files, sample

    def test_system_architecture_supports_amd64_and_arm64_only(self) -> None:
        self.assertEqual(system_architecture("x86_64"), "amd64")
        self.assertEqual(system_architecture("aarch64"), "arm64")
        with self.assertRaises(RuntimeError):
            system_architecture("riscv64")

    def test_builtins_and_strict_uri_validation(self) -> None:
        self.assertEqual(tuple(FLATHUB_SOURCES), ("official", "sjtu", "ustc"))
        self.assertEqual(
            validate_flathub_uri("https://custom.example/repo/"),
            "https://custom.example/repo",
        )
        self.assertEqual(
            validate_flathub_uri("http://mirror.corp.local:8080/flathub/"),
            "http://mirror.corp.local:8080/flathub",
        )
        for invalid in (
            "",
            "   ",
            "file:///tmp/repo",
            "ftp://example.org/repo",
            "https://user:pass@example/repo",
            "https://example/repo?key=x",
            "https://example/repo#frag",
            "https://example/../other",
            "https://example/repo\n--no-gpg-verify",
            "--no-gpg-verify",
            "https://example.org:0/repo",
            "https://example.org:bad/repo",
            "https://example.org/repo\u00a0",
            "https://example.org/" + "a" * 2048,
        ):
            with self.subTest(uri=invalid), self.assertRaises(ValueError):
                validate_flathub_uri(invalid)

    def test_redirect_validator_blocks_scheme_smuggling_and_https_downgrade(self) -> None:
        self.assertEqual(
            _validate_redirect_url("https://a.example/repo/config", "https://cdn.example/repo/config"),
            "https://cdn.example/repo/config",
        )
        self.assertEqual(
            _validate_redirect_url("http://a.example/repo/config", "https://a.example/repo/config"),
            "https://a.example/repo/config",
        )
        for orig, target in (
            ("https://a.example/repo/config", "http://a.example/repo/config"),
            ("https://a.example/repo/config", "file:///etc/passwd"),
            ("https://a.example/repo/config", "ftp://a.example/config"),
            ("https://a.example/repo/config", "https://user:pass@a.example/config"),
            ("https://a.example/repo/config", "https://a.example/../secret"),
            ("https://a.example/repo/config", "https://a.example/repo\u00a0/config"),
        ):
            with self.subTest(orig=orig, target=target), self.assertRaises(ValueError):
                _validate_redirect_url(orig, target)

    def test_safe_subprocess_env_strips_dangerous_variables(self) -> None:
        dirty = {
            "LD_PRELOAD": "/tmp/evil.so",
            "PYTHONPATH": "/tmp/hijack",
            "FLATPAK_SYSTEM_DIR": "/tmp/fake-flatpak",
            "FLATPAK_USER_DIR": "/tmp/fake-user",
            "XDG_DATA_HOME": "/tmp/fake-xdg",
            "PATH": "/tmp/evil:/usr/bin",
            "https_proxy": "http://proxy.corp:3128",
        }
        with patch.dict(os.environ, dirty, clear=True):
            env = safe_subprocess_env()
        self.assertEqual(env["PATH"], "/usr/sbin:/usr/bin:/sbin:/bin")
        self.assertEqual(env["LC_ALL"], "C")
        self.assertEqual(env["https_proxy"], "http://proxy.corp:3128")
        for forbidden in ("LD_PRELOAD", "PYTHONPATH", "FLATPAK_SYSTEM_DIR", "FLATPAK_USER_DIR", "XDG_DATA_HOME"):
            self.assertNotIn(forbidden, env)

    def test_read_is_system_only_includes_disabled_and_preserves_custom_url(self) -> None:
        runner = Mock(
            return_value=subprocess.CompletedProcess(
                [],
                0,
                "other\thttps://other.example\nflathub\thttps://custom.example/repo/\n",
                "",
            )
        )
        self.assertEqual(current_flathub(runner), "https://custom.example/repo/")
        command = runner.call_args.args[0]
        self.assertEqual(command[0], "/usr/bin/flatpak")
        self.assertIn("--system", command)
        self.assertIn("--show-disabled", command)
        self.assertNotIn("--user", command)

        runner.return_value = subprocess.CompletedProcess([], 1, "", "read failed")
        with self.assertRaisesRegex(RuntimeError, "read failed"):
            current_flathub(runner)

        runner.return_value = subprocess.CompletedProcess([], 0, "other\thttps://other.example\n", "")
        self.assertEqual(current_flathub(runner), "")

    def test_speed_measurement_resolves_live_architecture_objects_and_tests_same_file(self) -> None:
        for architecture in ("amd64", "arm64"):
            with self.subTest(architecture=architecture):
                files, sample = self.mirror_files(architecture)
                requested: list[str] = []

                def opener(request, timeout):
                    requested.append(request.full_url)
                    path = request.full_url.split("/repo/", 1)[1]
                    return FakeResponse(files[path])

                measurements = measure_flathub_mirrors(
                    architecture,
                    candidates=("https://one.example/repo", "https://two.example/repo"),
                    opener=opener,
                    clock=AdvancingClock(),
                )
                self.assertEqual(len(measurements), 2)
                self.assertTrue(all(item.bandwidth_mbps > 0 for item in measurements))
                self.assertIn("https://one.example/repo/" + sample, requested)
                self.assertIn("https://two.example/repo/" + sample, requested)

    def test_custom_speed_test_only_queries_selected_repository(self) -> None:
        files, _sample = self.mirror_files()
        requested: list[str] = []

        def opener(request, timeout):
            requested.append(request.full_url)
            return FakeResponse(files[request.full_url.split("/repo/", 1)[1]])

        result = measure_flathub_mirrors(
            "amd64",
            candidates=("https://custom.example/repo/",),
            opener=opener,
            clock=AdvancingClock(),
        )
        self.assertEqual(result[0].uri, "https://custom.example/repo")
        self.assertTrue(all(uri.startswith("https://custom.example/repo/") for uri in requested))

    def test_wrong_repository_or_architecture_is_rejected(self) -> None:
        files, _sample = self.mirror_files("arm64")

        def opener(request, timeout):
            return FakeResponse(files[request.full_url.split("/repo/", 1)[1]])

        with self.assertRaisesRegex(ValueError, "current architecture"):
            probe_flathub("https://custom.example/repo", "amd64", opener)
        files["config"] = b"[core]\ncollection-id=another.repository\n"
        with self.assertRaisesRegex(ValueError, "not a Flathub"):
            probe_flathub("https://custom.example/repo", "arm64", opener)

    def test_corrupt_metadata_html_error_and_failed_payload_never_succeed(self) -> None:
        for failure in ("checksum", "truncated", "compression", "payload", "html"):
            with self.subTest(failure=failure):
                files, sample = self.mirror_files()
                if failure in ("checksum", "truncated", "compression"):
                    key = next(k for k in files if k.startswith("summaries/"))
                    if failure == "checksum":
                        files[key] = gzip.compress(b"wrong summary")
                    elif failure == "truncated":
                        files[key] = files[key][:6]
                    else:
                        damaged = bytearray(files[key])
                        damaged[10] ^= 0xFF
                        files[key] = bytes(damaged)

                def opener(request, timeout):
                    path = request.full_url.split("/repo/", 1)[1]
                    if path == sample:
                        if failure == "html":
                            return FakeResponse(b"<html>404</html>", content_type="text/html")
                        raise OSError("download offline")
                    return FakeResponse(files[path])

                with self.assertRaises(RuntimeError):
                    measure_flathub_mirrors(
                        "amd64",
                        candidates=("https://custom.example/repo",),
                        opener=opener,
                        clock=AdvancingClock(),
                    )


class FlathubHelperSecurityAndRollbackTests(unittest.TestCase):
    def test_helper_uses_isolated_python_shebang_and_executable_mode(self) -> None:
        first_line = HELPER_PATH.read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(first_line, "#!/usr/bin/python3 -I")
        self.assertTrue(os.access(HELPER_PATH, os.X_OK), "flathub-source-helper must be executable")

    def test_helper_requires_root_and_enforces_strict_action_allowlist(self) -> None:
        with patch.object(helper.os, "geteuid", return_value=1000), patch.object(helper, "_flatpak") as run:
            self.assertEqual(helper.main(["switch-flathub", "official"]), 77)
            run.assert_not_called()

        with patch.object(helper.os, "geteuid", return_value=0), patch.object(helper, "_flatpak") as run:
            for bad_args in (
                [],
                ["switch-flathub"],
                ["switch-flathub", "official", "--extra"],
                ["switch-mirror", "https://archive.ubuntu.com/ubuntu/"],
                ["refresh"],
                ["upgrade"],
                ["shell", "id"],
            ):
                with self.subTest(args=bad_args):
                    self.assertEqual(helper.main(bad_args), 64)
            run.assert_not_called()

    def test_invalid_target_is_rejected_before_any_command(self) -> None:
        with patch.object(helper, "_flatpak") as run, patch.object(helper, "current_flathub") as read:
            for value in (
                "file:///tmp/repo",
                "--no-gpg-verify",
                "user",
                "",
                "https://user:password@example/repo",
            ):
                with self.assertRaises(ValueError):
                    helper.switch_flathub(value)
            run.assert_not_called()
            read.assert_not_called()

    def test_custom_switch_retains_gpg_verify_and_modifies_existing_remote_only(self) -> None:
        uri = "https://custom.example/repo"
        with (
            patch.object(helper, "probe_flathub") as probe,
            patch.object(helper, "current_flathub", side_effect=["https://dl.flathub.org/repo", uri]),
            patch.object(helper, "_flatpak") as run,
        ):
            helper.switch_flathub(uri + "/")
        probe.assert_called_once_with(uri)
        self.assertEqual(
            run.call_args_list[0].args,
            ("remote-modify", FLATHUB_REMOTE, "--enable", "--gpg-verify", "--url=" + uri),
        )
        self.assertNotIn("remote-add", str(run.call_args_list))
        self.assertNotIn("remote-delete", str(run.call_args_list))
        self.assertNotIn("gpg-import", str(run.call_args_list))
        self.assertNotIn("no-gpg-verify", str(run.call_args_list))

    def test_new_remote_bootstraps_official_descriptor_before_switch(self) -> None:
        with (
            patch.object(helper, "probe_flathub"),
            patch.object(helper, "current_flathub", side_effect=["", FLATHUB_SOURCES["official"]]),
            patch.object(helper, "_flatpak") as run,
        ):
            helper.switch_flathub("official")
        self.assertEqual(
            run.call_args_list[0].args,
            ("remote-add", "--if-not-exists", FLATHUB_REMOTE, FLATHUB_OFFICIAL_REPO),
        )
        self.assertEqual(
            run.call_args_list[1].args,
            (
                "remote-modify",
                FLATHUB_REMOTE,
                "--enable",
                "--gpg-verify",
                "--url=" + FLATHUB_SOURCES["official"],
            ),
        )

    def test_failed_switch_readback_restores_original_url_with_gpg_verify(self) -> None:
        original = "https://old.example/repo"
        with (
            patch.object(helper, "probe_flathub"),
            patch.object(
                helper,
                "current_flathub",
                side_effect=[original, "https://wrong.example/repo", original],
            ),
            patch.object(helper, "_flatpak") as run,
        ):
            with self.assertRaisesRegex(RuntimeError, "original source was restored"):
                helper.switch_flathub("sjtu")
        self.assertEqual(
            run.call_args_list[-1].args,
            ("remote-modify", FLATHUB_REMOTE, "--gpg-verify", "--url=" + original),
        )

    def test_failed_first_switch_retains_official_bootstrap(self) -> None:
        official = FLATHUB_SOURCES["official"]
        with (
            patch.object(helper, "probe_flathub"),
            patch.object(
                helper,
                "current_flathub",
                side_effect=["", "https://wrong.example/repo", official],
            ),
            patch.object(helper, "_flatpak") as run,
        ):
            with self.assertRaisesRegex(RuntimeError, "official Flathub remains configured"):
                helper.switch_flathub("sjtu")
        self.assertEqual(run.call_args_list[0].args[0], "remote-add")
        self.assertEqual(
            run.call_args_list[-1].args,
            ("remote-modify", FLATHUB_REMOTE, "--gpg-verify", "--url=" + official),
        )
        self.assertNotIn("remote-delete", str(run.call_args_list))

    def test_unreachable_mirror_does_not_modify_remote(self) -> None:
        with patch.object(helper, "probe_flathub", side_effect=OSError("offline")), patch.object(
            helper, "_flatpak"
        ) as run:
            with self.assertRaises(OSError):
                helper.switch_flathub("ustc")
            run.assert_not_called()

    def test_appstream_refresh_failure_does_not_fail_completed_switch(self) -> None:
        with (
            patch.object(helper, "current_flathub", return_value=FLATHUB_SOURCES["ustc"]),
            patch.object(helper, "probe_flathub") as probe,
            patch.object(helper, "_flatpak", side_effect=[None, RuntimeError("catalog offline")]) as run,
        ):
            helper.switch_flathub("ustc")
        probe.assert_called_once_with(FLATHUB_SOURCES["ustc"])
        self.assertEqual(
            run.call_args_list[0].args,
            (
                "remote-modify",
                FLATHUB_REMOTE,
                "--enable",
                "--gpg-verify",
                "--url=" + FLATHUB_SOURCES["ustc"],
            ),
        )

    def test_flatpak_invocation_targets_system_only_with_sanitized_env(self) -> None:
        with patch.object(
            helper.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
        ) as run:
            helper._flatpak("remote-modify", FLATHUB_REMOTE, "--enable", "--url=https://dl.flathub.org/repo")
        self.assertEqual(run.call_args.args[0][:2], ["/usr/bin/flatpak", "--system"])
        env = run.call_args.kwargs.get("env", {})
        self.assertEqual(env.get("PATH"), "/usr/sbin:/usr/bin:/sbin:/bin")
        self.assertEqual(env.get("LC_ALL"), "C")


class PolkitPolicyContractTests(unittest.TestCase):
    def test_polkit_policy_defaults_exec_path_and_28_locales(self) -> None:
        tree = ET.parse(POLICY_PATH)
        actions = tree.findall(".//action")
        self.assertEqual(len(actions), 1)
        action = actions[0]
        self.assertEqual(action.attrib.get("id"), "com.anduinos.AppCenter.manage-flathub-source")
        self.assertEqual(action.findtext("icon_name"), "com.anduinos.AppCenter")
        self.assertEqual(action.findtext("defaults/allow_any"), "auth_admin")
        self.assertEqual(action.findtext("defaults/allow_inactive"), "auth_admin")
        self.assertEqual(action.findtext("defaults/allow_active"), "auth_admin_keep")
        exec_ann = action.find("annotate[@key='org.freedesktop.policykit.exec.path']")
        self.assertIsNotNone(exec_ann)
        assert exec_ann is not None
        self.assertEqual(exec_ann.text, FLATHUB_HELPER)

        lang_attr = "{http://www.w3.org/XML/1998/namespace}lang"
        for tag in ("description", "message"):
            nodes = action.findall(tag)
            default_nodes = [n for n in nodes if lang_attr not in n.attrib]
            localized_nodes = [n for n in nodes if lang_attr in n.attrib]
            self.assertEqual(len(default_nodes), 1, f"Expected 1 default <{tag}>")
            self.assertEqual(len(localized_nodes), 28, f"Expected 28 localized <{tag}> entries")
            self.assertTrue(all((n.text or "").strip() for n in nodes))


if __name__ == "__main__":
    unittest.main()
