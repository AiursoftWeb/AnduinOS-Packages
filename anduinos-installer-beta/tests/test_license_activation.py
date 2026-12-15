"""Unit tests for installer 2-step Pro activation handoff and ActivateProLicenseStep."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from helpers import valid_plan
from installer_core.pro_activation import ActivateProLicenseStep
from installer_core.steps import InstallContext, StepSkipped, StepWarning
from installer_core.validation import ExecutionPolicy
from anduinos_license.client import ActivationOutcome, ActivationResult
from anduinos_license.hardware import HardwareIdentity
from anduinos_license.protocol import PRODUCT_EDITION


def _generate_test_keypair(tmp: Path) -> tuple[Path, str]:
    priv = tmp / "priv.pem"
    pub = tmp / "pub.der"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(priv)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(priv), "-pubout", "-outform", "DER", "-out", str(pub)],
        check=True,
        capture_output=True,
    )
    return priv, base64.b64encode(pub.read_bytes()[12:]).decode("ascii")


def _sign_envelope(priv: Path, tmp: Path, *, key_id: str = "test-v1") -> dict[str, str]:
    payload_obj = {
        "schema_version": 1,
        "key_id": key_id,
        "product_edition": PRODUCT_EDITION,
        "license_id": 77,
        "license_code_suffix": "9ABC",
        "board_model_hash": "a" * 64,
        "hw_fingerprint_hash": "b" * 64,
        "activated_at": "2026-12-02T14:30:00Z",
    }
    payload_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
    msg = tmp / "msg.bin"
    sig = tmp / "sig.bin"
    msg.write_bytes(payload_bytes)
    subprocess.run(
        [
            "openssl",
            "pkeyutl",
            "-sign",
            "-inkey",
            str(priv),
            "-rawin",
            "-in",
            str(msg),
            "-out",
            str(sig),
        ],
        check=True,
        capture_output=True,
    )
    return {
        "payload": base64.b64encode(payload_bytes).decode("ascii"),
        "signature": base64.b64encode(sig.read_bytes()).decode("ascii"),
    }


class InstallerLicenseHandoffTests(unittest.TestCase):
    def test_executor_client_streams_pro_activation_code_over_stdin(self):
        from frontend import ExecutorClient

        class RecordingInput(io.StringIO):
            def close(self):
                pass

        class Process:
            def __init__(self):
                self.stdin = RecordingInput()
                self.stdout = io.StringIO('{"event":"complete","error":""}\n')
                self.stderr = io.StringIO()

            def wait(self):
                return 0

        proc = Process()
        real_popen = subprocess.Popen

        def selective_popen(cmd, *args, **kwargs):
            if any("/test/executor" in str(part) for part in cmd):
                return proc
            return real_popen(cmd, *args, **kwargs)

        with patch("frontend.subprocess.Popen", side_effect=selective_popen):
            plan = valid_plan(include_recovery=True)
            ok, error = ExecutorClient(
                "/test/executor", has_pro_entitlement=True
            ).run(
                plan,
                lambda *_: None,
                lambda *_: None,
                pro_activation_code="A1B2CD3E4F567897XYZ0",
            )
        self.assertTrue(ok, error)
        lines = proc.stdin.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[1]), {"pro_activation_code": "A1B2CD3E4F567897XYZ0"})

        # Non-Pro executor refuses Pro credentials
        ok_non_pro, err_non_pro = ExecutorClient(
            "/test/executor", has_pro_entitlement=False
        ).run(
            valid_plan(include_recovery=False),
            lambda *_: None,
            lambda *_: None,
            pro_activation_code="A1B2CD3E4F567897XYZ0",
        )
        self.assertFalse(ok_non_pro)
        self.assertIn("Pro", err_non_pro)

    def test_executor_cli_reads_optional_pro_credentials(self):
        import executor_cli

        self.assertEqual(executor_cli.read_optional_pro_activation(io.StringIO("")), (None, None))

        code_stream = io.StringIO(json.dumps({"pro_activation_code": "a1b2c-d3e4f-56789-7xyz0"}) + "\n")
        self.assertEqual(
            executor_cli.read_optional_pro_activation(code_stream),
            ("A1B2CD3E4F567897XYZ0", None),
        )

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_test_keypair(tmp)
            envelope = _sign_envelope(priv, tmp)
            keys = {"test-v1": pub_b64}

            stream = io.StringIO(json.dumps({"signed_license": envelope}) + "\n")
            with patch("anduinos_license.crypto.load_pinned_public_keys", return_value=keys):
                code, signed = executor_cli.read_optional_pro_activation(stream)
            self.assertIsNone(code)
            self.assertEqual(signed, envelope)

            # Tampered envelope raises ValueError
            bad_env = dict(envelope, signature=base64.b64encode(b"\x00" * 64).decode("ascii"))
            bad_stream = io.StringIO(json.dumps({"signed_license": bad_env}) + "\n")
            with patch("anduinos_license.crypto.load_pinned_public_keys", return_value=keys):
                with self.assertRaises(ValueError):
                    executor_cli.read_optional_pro_activation(bad_stream)

    def test_step_b_online_success_writes_pro_edition_and_signed_license_with_real_hostname(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_test_keypair(tmp)
            envelope = _sign_envelope(priv, tmp)
            keys = {"test-v1": pub_b64}
            target = tmp / "target"
            (target / "etc").mkdir(parents=True)

            plan = valid_plan(include_recovery=True)
            captured: dict[str, object] = {}

            def fake_hw(*, hostname: str) -> HardwareIdentity:
                captured["hw_hostname"] = hostname
                return HardwareIdentity(
                    motherboard_model="Test Board",
                    board_model_hash="a" * 64,
                    hw_fingerprint_hash="b" * 64,
                    hostname=hostname,
                )

            def fake_activate(code: str, hw: HardwareIdentity, *, hostname_override: str) -> ActivationResult:
                captured["code"] = code
                captured["hostname_override"] = hostname_override
                return ActivationResult(
                    outcome=ActivationOutcome.ONLINE_ACTIVATED,
                    granted=True,
                    signed_license=envelope,
                    license_code_suffix="9ABC",
                )

            logs: list[str] = []
            ctx = InstallContext(
                plan,
                logs.append,
                values={"target": target, "network_online": True},
                execution_policy=ExecutionPolicy.PRO,
                pro_activation_code="A1B2CD3E4F567897XYZ0",
            )
            step = ActivateProLicenseStep(
                activator=fake_activate,
                hardware_collector=fake_hw,
            )
            with patch("anduinos_license.crypto.load_pinned_public_keys", return_value=keys):
                step.execute(ctx)
                step.verify(ctx)

            self.assertEqual(captured["hw_hostname"], plan.identity.hostname)
            self.assertEqual(captured["hostname_override"], plan.identity.hostname)
            marker = target / "etc/anduinos/pro-edition"
            signed_file = target / "etc/anduinos/license-signed.json"
            unsigned_file = target / "etc/anduinos/license-unsigned.bin"
            self.assertTrue(marker.is_file())
            self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o644)
            self.assertTrue(signed_file.is_file())
            self.assertEqual(stat.S_IMODE(signed_file.stat().st_mode), 0o644)
            self.assertFalse(unsigned_file.exists())

    def test_step_b_offline_or_network_error_falls_back_to_0600_unsigned_without_blocking(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            plan = valid_plan(include_recovery=True)

            # 1. Offline install -> StepSkipped + writes 0600 license-unsigned.bin
            target_off = tmp / "target-offline"
            (target_off / "etc").mkdir(parents=True)
            ctx_off = InstallContext(
                plan,
                lambda _m: None,
                values={"target": target_off, "network_online": False},
                execution_policy=ExecutionPolicy.PRO,
                pro_activation_code="A1B2CD3E4F567897XYZ0",
            )
            step_off = ActivateProLicenseStep()
            with self.assertRaises(StepSkipped):
                step_off.execute(ctx_off)
            step_off.verify(ctx_off)
            self.assertEqual(stat.S_IMODE((target_off / "etc/anduinos/pro-edition").stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE((target_off / "etc/anduinos/license-unsigned.bin").stat().st_mode), 0o600)
            self.assertFalse((target_off / "etc/anduinos/license-signed.json").exists())

            # 2. Online server failure -> StepWarning + writes 0600 license-unsigned.bin (NEVER fails install!)
            target_warn = tmp / "target-warn"
            (target_warn / "etc").mkdir(parents=True)
            ctx_warn = InstallContext(
                plan,
                lambda _m: None,
                values={"target": target_warn, "network_online": True},
                execution_policy=ExecutionPolicy.PRO,
                pro_activation_code="A1B2CD3E4F567897XYZ0",
            )
            step_warn = ActivateProLicenseStep(
                hardware_collector=lambda *, hostname: HardwareIdentity("B", "a" * 64, "b" * 64, hostname),
                activator=lambda *_a, **_kw: ActivationResult(
                    outcome=ActivationOutcome.NETWORK_ERROR, granted=False, error_code="NETWORK_UNREACHABLE"
                ),
            )
            with self.assertRaises(StepWarning):
                step_warn.execute(ctx_warn)
            step_warn.verify(ctx_warn)
            self.assertEqual(stat.S_IMODE((target_warn / "etc/anduinos/license-unsigned.bin").stat().st_mode), 0o600)

    def test_apply_and_clear_activation_state(self):
        from license_ui import apply_activation_result, clear_pro_activation

        shared: dict[str, object] = {
            "has_pro_entitlement": False,
            "pro_bypass_payment": False,
            "pro_activation_mode": "community",
            "pro_activation_code": None,
            "pro_signed_license": None,
            "pro_license_suffix": "",
        }
        # Step A online precheck sets pro_activation_code without signed_license yet
        precheck_ok = ActivationResult(
            outcome=ActivationOutcome.ONLINE_ELIGIBLE,
            granted=True,
            license_code_suffix="1234",
        )
        self.assertTrue(
            apply_activation_result(shared, precheck_ok, normalized_code="A1B2CD3E4F5678901234")
        )
        self.assertTrue(shared["has_pro_entitlement"])
        self.assertEqual(shared["pro_activation_mode"], "online")
        self.assertEqual(shared["pro_activation_code"], "A1B2CD3E4F5678901234")
        self.assertIsNone(shared["pro_signed_license"])

        # Offline precheck approves install and preserves code for Step B unsigned handoff
        offline = ActivationResult(
            outcome=ActivationOutcome.OFFLINE_APPROVED,
            granted=True,
            signed_license=None,
            license_code_suffix="5678",
        )
        self.assertTrue(
            apply_activation_result(shared, offline, normalized_code="A1B2CD3E4F5678905678")
        )
        self.assertTrue(shared["has_pro_entitlement"])
        self.assertEqual(shared["pro_activation_mode"], "offline")
        self.assertEqual(shared["pro_activation_code"], "A1B2CD3E4F5678905678")

        # Preview precheck marks pro_is_preview and expires_at
        preview_ok = ActivationResult(
            outcome=ActivationOutcome.ONLINE_ELIGIBLE,
            granted=True,
            license_code_suffix="1111",
            is_preview=True,
            expires_at="2027-01-13T12:00:00Z",
        )
        self.assertTrue(
            apply_activation_result(shared, preview_ok, normalized_code="11111111111111111111")
        )
        self.assertTrue(shared["has_pro_entitlement"])
        self.assertTrue(shared["pro_is_preview"])
        self.assertEqual(shared["pro_preview_expires_at"], "2027-01-13T12:00:00Z")

        # Clear returns to community and clears preview metadata
        clear_pro_activation(shared)
        self.assertFalse(shared["has_pro_entitlement"])
        self.assertEqual(shared["pro_activation_mode"], "community")
        self.assertIsNone(shared["pro_activation_code"])
        self.assertIsNone(shared["pro_signed_license"])
        self.assertFalse(shared["pro_is_preview"])
        self.assertIsNone(shared["pro_preview_expires_at"])

    def test_preview_error_messages_localized(self):
        from license_ui import activation_error_message

        ended = ActivationResult(
            outcome=ActivationOutcome.SERVER_REJECTED,
            granted=False,
            error_code="PREVIEW_ENDED",
        )
        used = ActivationResult(
            outcome=ActivationOutcome.SERVER_REJECTED,
            granted=False,
            error_code="PREVIEW_ALREADY_USED",
        )
        en_ended = activation_error_message(ended, "en_US")
        self.assertIn("Public Preview has ended", en_ended)
        self.assertIn("www.anduinos.com/pro", en_ended)
        zh_ended = activation_error_message(ended, "zh_CN")
        self.assertIn("www.anduinos.com/pro", zh_ended)
        self.assertNotEqual(zh_ended, en_ended)

        en_used = activation_error_message(used, "en_US")
        self.assertIn("already completed", en_used)
        self.assertIn("www.anduinos.com/pro", en_used)
        zh_used = activation_error_message(used, "zh_CN")
        self.assertIn("www.anduinos.com/pro", zh_used)
        self.assertNotEqual(zh_used, en_used)


    def test_step_b_pro_without_code_writes_only_pro_edition_marker_for_state_3(self):
        from anduinos_license.state import SystemLicenseState, read_system_license
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            plan = valid_plan(include_recovery=True)
            ctx = InstallContext(
                plan=plan,
                log=lambda _m: None,
                execution_policy=ExecutionPolicy.PRO,
                pro_activation_code=None,
            )
            ctx.values["target"] = target
            step = ActivateProLicenseStep()
            step.execute(ctx)
            step.verify(ctx)

            etc_dir = target / "etc/anduinos"
            marker = etc_dir / "pro-edition"
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.stat().st_mode & 0o777, 0o644)
            self.assertFalse((etc_dir / "license-signed.json").exists())
            self.assertFalse((etc_dir / "license-unsigned.bin").exists())
            status = read_system_license(etc_dir, verify_board_model=False)
            self.assertEqual(status.state, SystemLicenseState.PRO_UNACTIVATED)
            self.assertTrue(status.is_pro_edition)
            self.assertFalse(status.licensed)
            self.assertFalse(status.has_saved_code)

    def test_install_pro_packages_step_only_in_pro_pipeline_and_tolerates_offline_or_errors(self):
        from installer_core.executor import InstallerExecutor
        from installer_core.software import InstallProPackagesStep, PRO_EXTRA_PACKAGES

        plan_community = valid_plan(include_recovery=False)
        community_steps = [
            s.id for s in InstallerExecutor(lambda _m: None, execution_policy=ExecutionPolicy.RELEASE).build_steps(plan_community)
        ]
        self.assertNotIn("activate-pro-license", community_steps)
        self.assertNotIn("install-pro-packages", community_steps)

        plan_pro = valid_plan(include_recovery=True)
        pro_steps = [
            s.id for s in InstallerExecutor(lambda _m: None, execution_policy=ExecutionPolicy.PRO).build_steps(plan_pro)
        ]
        self.assertIn("activate-pro-license", pro_steps)
        self.assertIn("install-pro-packages", pro_steps)
        self.assertEqual(
            pro_steps.index("install-pro-packages"),
            pro_steps.index("activate-pro-license") + 1,
        )

        class FakeRunner:
            def __init__(self, *, install_rc: int = 0):
                self.calls: list[tuple[str, ...]] = []
                self.installed: set[str] = set()
                self.install_rc = install_rc

            def require_commands(self, _cmds):
                return None

            def run(self, argv, *, check=True, timeout=None, env=None):
                cmd = tuple(str(x) for x in argv)
                self.calls.append(cmd)
                if "dpkg-query" in cmd:
                    pkg = cmd[-1]
                    if pkg in self.installed:
                        return subprocess.CompletedProcess(cmd, 0, "ii\n", "")
                    return subprocess.CompletedProcess(cmd, 1, "", "not installed")
                if "apt-get" in cmd and "install" in cmd:
                    if self.install_rc == 0:
                        for pkg in PRO_EXTRA_PACKAGES:
                            self.installed.add(pkg)
                    return subprocess.CompletedProcess(cmd, self.install_rc, "", "" if self.install_rc == 0 else "network fail")
                return subprocess.CompletedProcess(cmd, 0, "", "")

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            (target / "usr/bin").mkdir(parents=True)
            (target / "usr/bin/apt-get").write_text("#!/bin/sh\n", encoding="utf-8")

            # 1. Offline -> StepSkipped
            step_off = InstallProPackagesStep(FakeRunner())
            ctx_off = InstallContext(
                plan_pro, lambda _m: None,
                values={"target": target, "network_online": False, "pro_license_written": "signed"},
                execution_policy=ExecutionPolicy.PRO,
            )
            with self.assertRaises(StepSkipped):
                step_off.execute(ctx_off)

            # 2. Unsigned / unactivated -> StepSkipped
            step_unact = InstallProPackagesStep(FakeRunner())
            ctx_unact = InstallContext(
                plan_pro, lambda _m: None,
                values={"target": target, "network_online": True, "pro_license_written": "unsigned"},
                execution_policy=ExecutionPolicy.PRO,
            )
            with self.assertRaises(StepSkipped):
                step_unact.execute(ctx_unact)

            # 3. Online + signed -> installs anduinos-wallpapers-pro cleanly
            runner_ok = FakeRunner(install_rc=0)
            step_ok = InstallProPackagesStep(runner_ok)
            ctx_ok = InstallContext(
                plan_pro, lambda _m: None,
                values={"target": target, "chroot_environment_ready": True, "network_online": True, "pro_license_written": "signed"},
                execution_policy=ExecutionPolicy.PRO,
            )
            step_ok.execute(ctx_ok)
            step_ok.verify(ctx_ok)
            self.assertTrue(ctx_ok.values["pro_packages_installed"])
            self.assertTrue(any("anduinos-wallpapers-pro" in c for c in runner_ok.calls))

            # 4. Download error -> StepWarning (never aborts installation!)
            runner_fail = FakeRunner(install_rc=100)
            step_fail = InstallProPackagesStep(runner_fail)
            ctx_fail = InstallContext(
                plan_pro, lambda _m: None,
                values={"target": target, "chroot_environment_ready": True, "network_online": True, "pro_license_written": "signed"},
                execution_policy=ExecutionPolicy.PRO,
            )
            with self.assertRaises(StepWarning):
                step_fail.execute(ctx_fail)
            self.assertFalse(ctx_fail.values["pro_packages_installed"])


if __name__ == "__main__":
    unittest.main()
