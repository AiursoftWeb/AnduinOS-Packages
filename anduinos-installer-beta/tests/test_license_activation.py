"""Unit tests for installer Pro activation handoff and target license installation."""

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
from installer_core.steps import InstallContext
from installer_core.system_config import ConfigureSystemStep
from installer_core.validation import ExecutionPolicy
from anduinos_license.client import ActivationOutcome, ActivationResult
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
    def test_executor_client_streams_verified_signed_license_over_stdin(self):
        from frontend import ExecutorClient

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_test_keypair(tmp)
            envelope = _sign_envelope(priv, tmp)
            keys = {"test-v1": pub_b64}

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

            with (
                patch("anduinos_license.crypto.PINNED_PUBLIC_KEYS", keys),
                patch("frontend.subprocess.Popen", side_effect=selective_popen),
            ):
                plan = valid_plan(include_recovery=True)
                ok, error = ExecutorClient(
                    "/test/executor", has_pro_entitlement=True
                ).run(
                    plan,
                    lambda *_: None,
                    lambda *_: None,
                    signed_license=envelope,
                )
            self.assertTrue(ok, error)
            lines = proc.stdin.getvalue().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(json.loads(lines[1]), {"signed_license": envelope})

            # Non-Pro executor refuses signed_license
            with patch("anduinos_license.crypto.PINNED_PUBLIC_KEYS", keys):
                ok_non_pro, err_non_pro = ExecutorClient(
                    "/test/executor", has_pro_entitlement=False
                ).run(
                    valid_plan(include_recovery=False),
                    lambda *_: None,
                    lambda *_: None,
                    signed_license=envelope,
                )
            self.assertFalse(ok_non_pro)
            self.assertIn("Pro", err_non_pro)

    def test_executor_cli_reads_optional_signed_license(self):
        import executor_cli

        self.assertIsNone(executor_cli.read_optional_signed_license(io.StringIO("")))

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_test_keypair(tmp)
            envelope = _sign_envelope(priv, tmp)
            keys = {"test-v1": pub_b64}

            stream = io.StringIO(json.dumps({"signed_license": envelope}) + "\n")
            with patch("anduinos_license.crypto.PINNED_PUBLIC_KEYS", keys):
                parsed = executor_cli.read_optional_signed_license(stream)
            self.assertEqual(parsed, envelope)

            # Tampered envelope raises ValueError
            bad_env = dict(envelope, signature=base64.b64encode(b"\x00" * 64).decode("ascii"))
            bad_stream = io.StringIO(json.dumps({"signed_license": bad_env}) + "\n")
            with patch("anduinos_license.crypto.PINNED_PUBLIC_KEYS", keys):
                with self.assertRaises(ValueError):
                    executor_cli.read_optional_signed_license(bad_stream)

    def test_configure_system_writes_license_only_when_online_signed_license_present(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_test_keypair(tmp)
            envelope = _sign_envelope(priv, tmp)
            keys = {"test-v1": pub_b64}

            for label, signed in (("online", envelope), ("offline", None)):
                with self.subTest(label=label):
                    target = tmp / f"target-{label}"
                    (target / "etc").mkdir(parents=True)
                    (target / "etc/gdm3").mkdir(parents=True)
                    (target / "etc/gdm3/custom.conf").write_text(
                        "[daemon]\nAutomaticLoginEnable=false\n", encoding="utf-8"
                    )
                    (target / "etc/default").mkdir(parents=True)
                    zone = target / "usr/share/zoneinfo/Asia/Singapore"
                    zone.parent.mkdir(parents=True, exist_ok=True)
                    zone.write_bytes(b"TZif2")

                    plan = valid_plan(include_recovery=True)
                    logs: list[str] = []

                    def fake_run(cmd, **_kwargs):
                        res = Mock(returncode=0, stdout="", stderr="")
                        if "getent" in cmd:
                            res.returncode = 2 if not any("useradd" in str(c) for c in calls) else 0
                            res.stdout = f"{plan.identity.username}:x:1000:1000::/home/{plan.identity.username}:/bin/bash\n"
                        elif "id" in cmd:
                            res.stdout = f"{plan.identity.username} sudo\n"
                        elif "systemd-machine-id-setup" in cmd:
                            res.stdout = "0123456789abcdef0123456789abcdef\n"
                        calls.append(cmd)
                        return res

                    calls: list[tuple[str, ...]] = []
                    runner = Mock()
                    runner.run.side_effect = fake_run

                    ctx = InstallContext(
                        plan,
                        logs.append,
                        values={"target": target},
                        execution_policy=ExecutionPolicy.PRO,
                        signed_license=signed,
                    )
                    step = ConfigureSystemStep(runner)
                    with patch("anduinos_license.crypto.PINNED_PUBLIC_KEYS", keys):
                        step.execute(ctx)
                        step.verify(ctx)

                    lic_file = target / "etc/anduinos/license.json"
                    if signed is not None:
                        self.assertTrue(lic_file.is_file())
                        self.assertEqual(stat.S_IMODE(lic_file.stat().st_mode), 0o644)
                        self.assertEqual(json.loads(lic_file.read_text(encoding="utf-8")), signed)
                        self.assertIn("AnduinOS Pro license installed", logs)
                    else:
                        self.assertFalse(lic_file.exists())

    def test_apply_and_clear_activation_state(self):
        from license_ui import apply_activation_result, clear_pro_activation

        shared: dict[str, object] = {
            "has_pro_entitlement": False,
            "pro_bypass_payment": False,
            "pro_activation_mode": "community",
            "pro_signed_license": None,
            "pro_license_suffix": "",
        }
        # Online activation sets signed license
        online = ActivationResult(
            outcome=ActivationOutcome.ONLINE_ACTIVATED,
            granted=True,
            signed_license={"payload": "p", "signature": "s"},
            license_code_suffix="1234",
        )
        self.assertTrue(apply_activation_result(shared, online))
        self.assertTrue(shared["has_pro_entitlement"])
        self.assertEqual(shared["pro_activation_mode"], "online")
        self.assertEqual(shared["pro_signed_license"], {"payload": "p", "signature": "s"})

        # Offline activation grants entitlement WITHOUT signed license
        offline = ActivationResult(
            outcome=ActivationOutcome.OFFLINE_APPROVED,
            granted=True,
            signed_license=None,
            license_code_suffix="5678",
        )
        self.assertTrue(apply_activation_result(shared, offline))
        self.assertTrue(shared["has_pro_entitlement"])
        self.assertEqual(shared["pro_activation_mode"], "offline")
        self.assertIsNone(shared["pro_signed_license"])

        # Clear returns to community
        clear_pro_activation(shared)
        self.assertFalse(shared["has_pro_entitlement"])
        self.assertEqual(shared["pro_activation_mode"], "community")
        self.assertIsNone(shared["pro_signed_license"])


if __name__ == "__main__":
    unittest.main()
