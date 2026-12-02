"""Comprehensive unit tests for anduinos-license-client."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from anduinos_license.archive import lookup_code_in_archive, verify_archive_integrity
from anduinos_license.cli import main as cli_main
from anduinos_license.client import (
    ActivationOutcome,
    activate_for_installer,
    activate_installed_system,
    activate_online,
)
from anduinos_license.code import (
    code_suffix,
    compute_hash64,
    format_code,
    format_code_partial,
    normalize_code,
    try_normalize_code,
)
from anduinos_license.crypto import (
    LicenseVerificationError,
    verify_ed25519,
    verify_signed_license,
)
from anduinos_license.hardware import (
    HardwareIdentity,
    collect_hardware_identity_privileged,
)
from anduinos_license.protocol import PRODUCT_EDITION, USER_AGENT
from anduinos_license.state import (
    LicenseInstallError,
    is_system_licensed,
    read_system_license,
    write_verified_license,
)


def _generate_ed25519_keypair(tmp: Path) -> tuple[Path, str]:
    """Generate a real Ed25519 keypair with OpenSSL and return (priv_pem, raw_pub_b64)."""
    priv = tmp / "priv.pem"
    pub = tmp / "pub.pem"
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
    der = pub.read_bytes()
    # SPKI DER for Ed25519 is 12-byte header + 32-byte raw key = 44 bytes.
    assert len(der) == 44
    raw_pub = der[12:]
    return priv, base64.b64encode(raw_pub).decode("ascii")


def _sign_ed25519(priv_pem: Path, message: bytes, tmp: Path) -> str:
    msg_path = tmp / "sign-msg.bin"
    sig_path = tmp / "sign-sig.bin"
    msg_path.write_bytes(message)
    subprocess.run(
        [
            "openssl",
            "pkeyutl",
            "-sign",
            "-inkey",
            str(priv_pem),
            "-rawin",
            "-in",
            str(msg_path),
            "-out",
            str(sig_path),
        ],
        check=True,
        capture_output=True,
    )
    return base64.b64encode(sig_path.read_bytes()).decode("ascii")


def _make_signed_envelope(
    priv_pem: Path,
    tmp: Path,
    *,
    key_id: str = "test-key-v1",
    edition: str = PRODUCT_EDITION,
    schema_version: int = 1,
    license_id: int = 42,
    suffix: str = "7XYZ",
) -> dict[str, str]:
    payload_obj = {
        "schema_version": schema_version,
        "key_id": key_id,
        "product_edition": edition,
        "license_id": license_id,
        "license_code_suffix": suffix,
        "board_model_hash": "a" * 64,
        "hw_fingerprint_hash": "b" * 64,
        "activated_at": "2026-12-02T14:00:00Z",
    }
    payload_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
    sig_b64 = _sign_ed25519(priv_pem, payload_bytes, tmp)
    return {
        "payload": base64.b64encode(payload_bytes).decode("ascii"),
        "signature": sig_b64,
    }


def _build_archive(
    archive_dir: Path,
    codes: list[str],
    priv_pem: Path,
    tmp: Path,
    *,
    key_id: str = "test-key-v1",
) -> None:
    archive_dir.mkdir(parents=True, exist_ok=True)
    hashes = sorted(compute_hash64(c) for c in codes)
    blob = b"".join(h.to_bytes(8, "big", signed=False) for h in hashes)
    bin_path = archive_dir / "licenses.bin"
    bin_path.write_bytes(blob)
    sha256 = hashlib.sha256(blob).hexdigest()
    msg = f"{PRODUCT_EDITION}:v1:{sha256}".encode("utf-8")
    sig = _sign_ed25519(priv_pem, msg, tmp)
    (archive_dir / "licenses.bin.sig").write_text(
        json.dumps({
            "product_edition": PRODUCT_EDITION,
            "key_id": key_id,
            "sha256": sha256,
            "total_codes": len(hashes),
            "signature": sig,
        }),
        encoding="utf-8",
    )


class FakeResponse:
    def __init__(self, status: int, body: dict[str, object]):
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def close(self) -> None:
        return None


class CodeFormattingTests(unittest.TestCase):
    def test_normalization_maps_ambiguous_characters_and_strips_separators(self):
        # I/L -> 1, O -> 0, lowercase -> uppercase, spaces/hyphens ignored
        self.assertEqual(
            normalize_code("a1b2c-d3e4f-il0o1-2345z"),
            "A1B2CD3E4F110012345Z",
        )
        self.assertEqual(
            format_code("a1b2cd3e4f110012345z"),
            "A1B2C-D3E4F-11001-2345Z",
        )
        self.assertEqual(code_suffix("a1b2cd3e4f110012345z"), "345Z")

    def test_invalid_codes_rejected(self):
        for bad in ("", "SHORT", "A1B2C-D3E4F-11001-2345U", "A" * 21, "A" * 19):
            with self.subTest(bad=bad):
                self.assertIsNone(try_normalize_code(bad))
                with self.assertRaises(ValueError):
                    normalize_code(bad)

    def test_partial_formatting_for_live_entry(self):
        self.assertEqual(format_code_partial("ab12i"), "AB121")
        self.assertEqual(format_code_partial("ab12io34l"), "AB121-0341")
        self.assertEqual(
            format_code_partial("a1b2c-d3e4f-56789-abcde-extra"),
            "A1B2C-D3E4F-56789-ABCDE",
        )

    def test_hash64_matches_license_server_formula(self):
        code = "0123456789ABCDEFGHJK"
        expected_digest = hashlib.sha256(f"AnduinOS-Pro-2:{code}".encode("utf-8")).digest()
        expected = int.from_bytes(expected_digest[24:32], "big", signed=False)
        self.assertEqual(compute_hash64("01234-56789-ABCDE-FGHJK"), expected)


class CryptoAndStateTests(unittest.TestCase):
    def test_ed25519_verification_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_ed25519_keypair(tmp)
            keys = {"test-key-v1": pub_b64}

            envelope = _make_signed_envelope(priv, tmp)
            verified = verify_signed_license(envelope, public_keys=keys)
            self.assertEqual(verified.license_id, 42)
            self.assertEqual(verified.license_code_suffix, "7XYZ")

            # Tampered signature fails
            bad_sig = dict(envelope)
            sig_bytes = bytearray(base64.b64decode(envelope["signature"]))
            sig_bytes[0] ^= 0xFF
            bad_sig["signature"] = base64.b64encode(bytes(sig_bytes)).decode("ascii")
            with self.assertRaises(LicenseVerificationError):
                verify_signed_license(bad_sig, public_keys=keys)

            # Tampered payload fails
            payload_obj = json.loads(base64.b64decode(envelope["payload"]).decode("utf-8"))
            payload_obj["license_id"] = 999
            bad_payload = {
                "payload": base64.b64encode(json.dumps(payload_obj).encode("utf-8")).decode("ascii"),
                "signature": envelope["signature"],
            }
            with self.assertRaises(LicenseVerificationError):
                verify_signed_license(bad_payload, public_keys=keys)

            # Unknown key_id fails
            with self.assertRaises(LicenseVerificationError):
                verify_signed_license(envelope, public_keys={"other-key": pub_b64})

            # Wrong product edition fails
            wrong_ed = _make_signed_envelope(priv, tmp, edition="other-product")
            with self.assertRaises(LicenseVerificationError):
                verify_signed_license(wrong_ed, public_keys=keys)

            self.assertFalse(verify_ed25519(b"hello", "not-base64", pub_b64))

    def test_atomic_write_and_offline_read(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_ed25519_keypair(tmp)
            keys = {"test-key-v1": pub_b64}
            envelope = _make_signed_envelope(priv, tmp)
            target = tmp / "etc" / "anduinos" / "license.json"

            self.assertFalse(is_system_licensed(target, public_keys=keys))

            written = write_verified_license(envelope, target, public_keys=keys)
            self.assertEqual(written.license_id, 42)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
            self.assertTrue(is_system_licensed(target, public_keys=keys))
            status = read_system_license(target, public_keys=keys)
            self.assertTrue(status.licensed)
            self.assertEqual(status.envelope.license_code_suffix, "7XYZ")

            # Corrupt file safely returns licensed=False without raising
            target.write_text("{corrupt", encoding="utf-8")
            self.assertFalse(is_system_licensed(target, public_keys=keys))

            # Symlink target is refused
            real_file = tmp / "real.json"
            real_file.write_text("{}", encoding="utf-8")
            sym = tmp / "symlink.json"
            sym.symlink_to(real_file)
            with self.assertRaises(LicenseInstallError):
                write_verified_license(envelope, sym, public_keys=keys)


class ArchiveAndInstallerFourCaseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.priv, self.pub_b64 = _generate_ed25519_keypair(self.tmp)
        self.keys = {"test-key-v1": self.pub_b64}
        self.valid_codes = [
            "00000-00000-00000-00001",
            "A1B2C-D3E4F-56789-7XYZ0",
            "ZZZZZ-ZZZZZ-ZZZZZ-ZZZZZ",
        ]
        self.archive_dir = self.tmp / "archive"
        _build_archive(self.archive_dir, self.valid_codes, self.priv, self.tmp)
        self.hw = HardwareIdentity(
            motherboard_model="Test Board X1",
            board_model_hash="1" * 64,
            hw_fingerprint_hash="2" * 64,
            hostname="test-host",
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_archive_integrity_and_binary_search(self):
        res = verify_archive_integrity(self.archive_dir, public_keys=self.keys)
        self.assertTrue(res.valid, res.reason)
        self.assertEqual(res.total_codes, 3)

        for code in self.valid_codes:
            self.assertTrue(
                lookup_code_in_archive(code, archive_dir=self.archive_dir, public_keys=self.keys)
            )
        self.assertFalse(
            lookup_code_in_archive(
                "99999-99999-99999-99999",
                archive_dir=self.archive_dir,
                public_keys=self.keys,
            )
        )

        # Tampering 1 byte in licenses.bin invalidates the archive
        bin_path = self.archive_dir / "licenses.bin"
        data = bytearray(bin_path.read_bytes())
        data[0] ^= 0x01
        bin_path.write_bytes(bytes(data))
        bad = verify_archive_integrity(self.archive_dir, public_keys=self.keys)
        self.assertFalse(bad.valid)
        self.assertIsNone(
            lookup_code_in_archive(
                self.valid_codes[0],
                archive_dir=self.archive_dir,
                public_keys=self.keys,
            )
        )

    def test_case_1_invalid_or_unknown_code_rejected_without_network(self):
        network_called = False

        def fail_if_called(_req, _timeout):
            nonlocal network_called
            network_called = True
            raise AssertionError("Network must not be contacted for Case 1")

        # Case 1a: bad format
        r1 = activate_for_installer(
            "NOT-A-VALID-CODE",
            archive_dir=self.archive_dir,
            hardware=self.hw,
            public_keys=self.keys,
            opener=fail_if_called,
        )
        self.assertEqual(r1.outcome, ActivationOutcome.INVALID_FORMAT)
        self.assertFalse(r1.granted)
        self.assertFalse(network_called)

        # Case 1b: valid format, not in licenses.bin
        r2 = activate_for_installer(
            "99999-99999-99999-99999",
            archive_dir=self.archive_dir,
            hardware=self.hw,
            public_keys=self.keys,
            opener=fail_if_called,
        )
        self.assertEqual(r2.outcome, ActivationOutcome.NOT_IN_ARCHIVE)
        self.assertFalse(r2.granted)
        self.assertFalse(network_called)

    def test_case_2_online_activation_returns_verified_signed_license(self):
        signed = _make_signed_envelope(self.priv, self.tmp, suffix="XYZ0")
        captured_request = {}

        def fake_open(req, timeout):
            captured_request["url"] = req.full_url
            captured_request["ua"] = req.get_header("User-agent")
            captured_request["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResponse(
                200,
                {
                    "success": True,
                    "message": "License activated.",
                    "active_devices": 1,
                    "max_active_devices": 7,
                    "license_id": 42,
                    "license_code_suffix": "XYZ0",
                    "license_signed": signed,
                },
            )

        res = activate_for_installer(
            "a1b2c-d3e4f-56789-7xyz0",
            archive_dir=self.archive_dir,
            hardware=self.hw,
            hostname_override="my-laptop",
            public_keys=self.keys,
            opener=fake_open,
        )
        self.assertEqual(res.outcome, ActivationOutcome.ONLINE_ACTIVATED)
        self.assertTrue(res.granted)
        self.assertEqual(res.signed_license, signed)
        self.assertEqual(res.license_id, 42)
        self.assertEqual(res.active_devices, 1)
        self.assertEqual(captured_request["ua"], USER_AGENT)
        self.assertEqual(captured_request["body"]["code"], "A1B2CD3E4F567897XYZ0")
        self.assertEqual(captured_request["body"]["hostname"], "my-laptop")

    def test_case_3_server_explicit_rejection_never_falls_back_to_offline(self):
        for status, error_code in (
            (400, "INVALID_CODE"),
            (403, "NOT_ISSUED"),
            (403, "REVOKED"),
            (403, "REFUNDED"),
            (409, "ACTIVE_LIMIT_REACHED"),
            (409, "LIFETIME_LIMIT_REACHED"),
        ):
            with self.subTest(status=status, error_code=error_code):
                def reject_open(_req, _timeout):
                    payload = json.dumps({
                        "success": False,
                        "error_code": error_code,
                        "message": f"Rejected: {error_code}",
                    }).encode("utf-8")
                    raise urllib.error.HTTPError(
                        "https://licenses.anduinos.com/api/pro/activate",
                        status,
                        "Rejected",
                        hdrs={},
                        fp=io.BytesIO(payload),
                    )

                res = activate_for_installer(
                    self.valid_codes[1],
                    archive_dir=self.archive_dir,
                    hardware=self.hw,
                    public_keys=self.keys,
                    opener=reject_open,
                )
                self.assertEqual(res.outcome, ActivationOutcome.SERVER_REJECTED)
                self.assertFalse(res.granted)
                self.assertEqual(res.error_code, error_code)
                self.assertIsNone(res.signed_license)

    def test_case_4_genuinely_offline_allows_pro_install_without_signed_license(self):
        def offline_url_error(_req, _timeout):
            raise urllib.error.URLError("Temporary failure in name resolution")

        def server_503(_req, _timeout):
            raise urllib.error.HTTPError(
                "https://licenses.anduinos.com/api/pro/activate",
                503,
                "Service Unavailable",
                hdrs={},
                fp=io.BytesIO(b'{"error_code":"POOL_NOT_INITIATED"}'),
            )

        def cloudflare_html_403(_req, _timeout):
            raise urllib.error.HTTPError(
                "https://licenses.anduinos.com/api/pro/activate",
                403,
                "Forbidden",
                hdrs={},
                fp=io.BytesIO(b"<html>Cloudflare block</html>"),
            )

        for label, opener in (
            ("dns-offline", offline_url_error),
            ("http-503", server_503),
            ("proxy-html-403", cloudflare_html_403),
        ):
            with self.subTest(label=label):
                res = activate_for_installer(
                    self.valid_codes[1],
                    archive_dir=self.archive_dir,
                    hardware=self.hw,
                    public_keys=self.keys,
                    opener=opener,
                )
                self.assertEqual(res.outcome, ActivationOutcome.OFFLINE_APPROVED)
                self.assertTrue(res.granted)
                self.assertIsNone(res.signed_license)
                self.assertEqual(res.license_code_suffix, "XYZ0")

    def test_missing_archive_fails_closed_when_offline(self):
        missing = self.tmp / "does-not-exist"

        def offline(_req, _timeout):
            raise urllib.error.URLError("offline")

        res = activate_for_installer(
            self.valid_codes[1],
            archive_dir=missing,
            hardware=self.hw,
            public_keys=self.keys,
            opener=offline,
        )
        self.assertEqual(res.outcome, ActivationOutcome.ARCHIVE_UNAVAILABLE)
        self.assertFalse(res.granted)

    def test_installed_system_activation_requires_online_and_persists(self):
        signed = _make_signed_envelope(self.priv, self.tmp, suffix="XYZ0")

        def ok_open(_req, _timeout):
            return FakeResponse(
                200,
                {
                    "success": True,
                    "message": "Activated",
                    "license_signed": signed,
                },
            )

        with patch("anduinos_license.client.install_license_privileged") as install_mock:
            res = activate_installed_system(
                self.valid_codes[1],
                hardware=self.hw,
                public_keys=self.keys,
                opener=ok_open,
            )
            self.assertEqual(res.outcome, ActivationOutcome.ONLINE_ACTIVATED)
            self.assertTrue(res.granted)
            install_mock.assert_called_once()

        # Offline on installed system is NOT granted
        def offline(_req, _timeout):
            raise urllib.error.URLError("offline")

        res_off = activate_installed_system(
            self.valid_codes[1],
            hardware=self.hw,
            public_keys=self.keys,
            opener=offline,
        )
        self.assertEqual(res_off.outcome, ActivationOutcome.NETWORK_ERROR)
        self.assertFalse(res_off.granted)


class HardwareIdentityTests(unittest.TestCase):
    def test_fingerprint_is_stable_across_machine_id_reinstalls_and_hides_raw_serials(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            dmi = tmp / "dmi"
            dmi.mkdir()
            (dmi / "board_vendor").write_text("ASUS\n", encoding="utf-8")
            (dmi / "board_name").write_text("ROG STRIX Z790-E\n", encoding="utf-8")
            (dmi / "product_uuid").write_text("12345678-aaaa-bbbb-cccc-1234567890ab\n", encoding="utf-8")
            (dmi / "board_serial").write_text("SECRET-SERIAL-999\n", encoding="utf-8")

            mid1 = tmp / "machine-id-1"
            mid1.write_text("11111111111111111111111111111111\n", encoding="utf-8")
            mid2 = tmp / "machine-id-2"
            mid2.write_text("22222222222222222222222222222222\n", encoding="utf-8")

            id1 = collect_hardware_identity_privileged(
                dmi_dir=dmi, dt_dir=tmp / "dt", machine_id_path=mid1, hostname="pc-a"
            )
            id2 = collect_hardware_identity_privileged(
                dmi_dir=dmi, dt_dir=tmp / "dt", machine_id_path=mid2, hostname="pc-b"
            )

            self.assertEqual(id1.motherboard_model, "ASUS ROG STRIX Z790-E")
            self.assertEqual(id1.board_model_hash, id2.board_model_hash)
            self.assertEqual(id1.hw_fingerprint_hash, id2.hw_fingerprint_hash)
            serialized = json.dumps(id1.to_dict())
            self.assertNotIn("SECRET-SERIAL-999", serialized)
            self.assertNotIn("12345678-aaaa", serialized)

    def test_placeholder_dmi_values_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            dmi = tmp / "dmi"
            dmi.mkdir()
            (dmi / "board_vendor").write_text("To Be Filled By O.E.M.\n", encoding="utf-8")
            (dmi / "board_name").write_text("Default string\n", encoding="utf-8")
            (dmi / "product_name").write_text("ThinkPad X1 Carbon\n", encoding="utf-8")
            (dmi / "sys_vendor").write_text("LENOVO\n", encoding="utf-8")
            mid = tmp / "machine-id"
            mid.write_text("abcdef0123456789abcdef0123456789\n", encoding="utf-8")

            hw = collect_hardware_identity_privileged(
                dmi_dir=dmi, dt_dir=tmp / "dt", machine_id_path=mid, hostname="x1"
            )
            self.assertEqual(hw.motherboard_model, "LENOVO ThinkPad X1 Carbon")
            self.assertEqual(len(hw.hw_fingerprint_hash), 64)


class CliTests(unittest.TestCase):
    def test_status_and_verify_cli(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            missing = tmp / "missing.json"
            self.assertEqual(cli_main(["status", "--path", str(missing)]), 1)
            self.assertEqual(cli_main(["verify", str(missing)]), 1)


if __name__ == "__main__":
    unittest.main()
