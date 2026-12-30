"""Comprehensive unit tests for anduinos-about (Blueprint v1.3)."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
import urllib.error
import xml.etree.ElementTree as ET
from unittest.mock import patch

from anduinos_license.archive import lookup_code_in_archive, verify_archive_integrity
from anduinos_license.cli import main as cli_main
from anduinos_license.aosver_app import (
    aosver_error_message,
    format_expiration_display,
)
from anduinos_license.client import (
    ActivationOutcome,
    ActivationResult,
    activate_for_installer,
    activate_online,
    activate_saved_code_as_root,
    precheck_for_installer,
    precheck_online,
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
    parse_utc_timestamp,
    verify_ed25519,
    verify_signed_license,
)
from anduinos_license.entitlements import (
    ProEntitlements,
    detect_pro_entitlements,
    install_pro_package_as_root,
)
from anduinos_license.hardware import (
    HardwareIdentity,
    collect_board_model_identity,
    collect_hardware_identity_privileged,
)
from anduinos_license.protocol import (
    PRODUCT_EDITION,
    USER_AGENT,
    load_pinned_public_keys,
)
from anduinos_license.state import (
    LicenseInstallError,
    SystemLicenseState,
    is_system_licensed,
    read_system_license,
    read_unsigned_license,
    remove_unsigned_license,
    write_pro_edition_marker,
    write_unsigned_license,
    write_verified_license,
)


ROOT = Path(__file__).resolve().parents[1]


def _generate_ed25519_keypair(tmp: Path) -> tuple[Path, str]:
    """Generate a real Ed25519 keypair with OpenSSL and return (priv_pem, raw_pub_b64)."""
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
    der = pub.read_bytes()
    assert len(der) == 44
    return priv, base64.b64encode(der[12:]).decode("ascii")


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
    board_model_hash: str = "a" * 64,
    hw_fingerprint_hash: str = "b" * 64,
    activated_at: str = "2026-12-02T14:00:00Z",
    expires_at: str | None = None,
    license_type: str | None = None,
) -> dict[str, str]:
    payload_obj: dict[str, object] = {
        "schema_version": schema_version,
        "key_id": key_id,
        "product_edition": edition,
        "license_id": license_id,
        "license_code_suffix": suffix,
        "board_model_hash": board_model_hash,
        "hw_fingerprint_hash": hw_fingerprint_hash,
        "activated_at": activated_at,
    }
    if expires_at is not None:
        payload_obj["expires_at"] = expires_at
    if license_type is not None:
        payload_obj["license_type"] = license_type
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


class PackageContractTests(unittest.TestCase):
    def test_appstream_desktop_entry_hidden_from_app_grid_and_core_assets_packaged(self):
        project = ET.parse(ROOT / "anduinos-about.aosproj")
        includes = {
            node.attrib.get("Include", "")
            for node in project.findall(".//*[@Include]")
        }
        # Shipped via AppStreamApplication with NoDisplay=true so it provides
        # icon, StartupWMClass, and GNOME Software previews without cluttering
        # the app grid; Start Menu search reaches it via Control Panel.
        desktop_rel = "data/com.anduinos.AboutAnduinOS.desktop"
        self.assertIn(desktop_rel, includes)
        desktop_text = (ROOT / desktop_rel).read_text(encoding="utf-8")
        self.assertIn("NoDisplay=true", desktop_text)
        appstream_apps = project.findall(".//AppStreamApplication")
        self.assertEqual(len(appstream_apps), 1)
        self.assertEqual(appstream_apps[0].attrib.get("Icon"), "data/com.anduinos.AboutAnduinOS.svg")
        self.assertIn("screenshots/about-anduinos.png", includes)
        self.assertIn("screenshots/about-anduinos-community.png", includes)
        self.assertIn("scripts/aosver", includes)
        self.assertIn("scripts/license-helper", includes)
        self.assertIn("scripts/hardware-probe", includes)
        self.assertIn("data/pro-public.key", includes)
        self.assertIn("resources/anduinos-logo.svg", includes)

    def test_public_key_file_loads_cleanly(self):
        keys = load_pinned_public_keys(ROOT / "data" / "pro-public.key")
        self.assertIn("pro-2026-v1", keys)
        self.assertEqual(len(base64.b64decode(keys["pro-2026-v1"])), 32)


class CodeFormattingTests(unittest.TestCase):
    def test_normalization_maps_ambiguous_characters_and_strips_separators(self):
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
        from anduinos_license.aosver_app import format_masked_code

        self.assertEqual(format_code_partial("ab12i"), "AB121")
        self.assertEqual(format_code_partial("ab12io34l"), "AB121-0341")
        self.assertEqual(
            format_code_partial("a1b2c-d3e4f-56789-abcde-extra"),
            "A1B2C-D3E4F-56789-ABCDE",
        )
        self.assertEqual(format_masked_code("1111"), "•••••-•••••-•••••-•1111")
        self.assertEqual(format_masked_code("7XYZ"), "•••••-•••••-•••••-•7XYZ")
        self.assertEqual(format_masked_code("A7XYZ"), "•••••-•••••-•••••-A7XYZ")
        self.assertEqual(format_masked_code(""), "•••••-•••••-•••••-•••••")

    def test_hash64_matches_license_server_formula(self):
        code = "0123456789ABCDEFGHJK"
        expected_digest = hashlib.sha256(f"AnduinOS-Pro-2:{code}".encode("utf-8")).digest()
        expected = int.from_bytes(expected_digest[24:32], "big", signed=False)
        self.assertEqual(compute_hash64("01234-56789-ABCDE-FGHJK"), expected)


class CryptoAndFourStateTests(unittest.TestCase):
    def test_ed25519_verification_tamper_detection_and_short_device_id(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_ed25519_keypair(tmp)
            keys = {"test-key-v1": pub_b64}

            envelope = _make_signed_envelope(
                priv, tmp, hw_fingerprint_hash="ab12cd34" + "0" * 56
            )
            verified = verify_signed_license(envelope, public_keys=keys)
            self.assertEqual(verified.license_id, 42)
            self.assertEqual(verified.license_code_suffix, "7XYZ")
            self.assertEqual(verified.short_device_id, "AB12CD34")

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

            # Unknown key_id / wrong edition fails
            with self.assertRaises(LicenseVerificationError):
                verify_signed_license(envelope, public_keys={"other-key": pub_b64})
            wrong_ed = _make_signed_envelope(priv, tmp, edition="other-product")
            with self.assertRaises(LicenseVerificationError):
                verify_signed_license(wrong_ed, public_keys=keys)
            self.assertFalse(verify_ed25519(b"hello", "not-base64", pub_b64))

    def test_four_canonical_states_and_dual_layer_hardware_checks(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_ed25519_keypair(tmp)
            keys = {"test-key-v1": pub_b64}
            etc_dir = tmp / "etc" / "anduinos"
            board_h = "a" * 64
            exact_h = "b" * 64
            envelope = _make_signed_envelope(
                priv, tmp, board_model_hash=board_h, hw_fingerprint_hash=exact_h
            )

            # State 1: COMMUNITY (empty directory)
            st1 = read_system_license(etc_dir, board_model_hash=board_h, public_keys=keys)
            self.assertEqual(st1.state, SystemLicenseState.COMMUNITY)
            self.assertFalse(st1.licensed)
            self.assertFalse(st1.is_pro_edition)
            self.assertFalse(st1.has_saved_code)

            # State 2: PRO_OFFLINE_UNSIGNED (pro-edition + 0600 license-unsigned.bin)
            write_pro_edition_marker(etc_dir)
            unsigned_path = write_unsigned_license("a1b2c-d3e4f-56789-7xyz0", etc_dir)
            self.assertEqual(stat.S_IMODE(unsigned_path.stat().st_mode), 0o600)
            self.assertEqual(read_unsigned_license(etc_dir), "A1B2CD3E4F567897XYZ0")
            st2 = read_system_license(etc_dir, board_model_hash=board_h, public_keys=keys)
            self.assertEqual(st2.state, SystemLicenseState.PRO_OFFLINE_UNSIGNED)
            self.assertFalse(st2.licensed)
            self.assertTrue(st2.is_pro_edition)
            self.assertTrue(st2.has_saved_code)

            # State 3: PRO_UNACTIVATED (pro-edition only, no saved code)
            remove_unsigned_license(etc_dir)
            st3 = read_system_license(etc_dir, board_model_hash=board_h, public_keys=keys)
            self.assertEqual(st3.state, SystemLicenseState.PRO_UNACTIVATED)
            self.assertFalse(st3.licensed)
            self.assertTrue(st3.is_pro_edition)
            self.assertFalse(st3.has_saved_code)

            # State 4: PRO_ACTIVATED (write_verified_license creates pro-edition, 0644 signed json, deletes unsigned)
            write_unsigned_license("A1B2C-D3E4F-56789-7XYZ0", etc_dir)
            written = write_verified_license(envelope, etc_dir, public_keys=keys)
            self.assertEqual(written.license_id, 42)
            signed_path = etc_dir / "license-signed.json"
            self.assertEqual(stat.S_IMODE(signed_path.stat().st_mode), 0o644)
            self.assertFalse((etc_dir / "license-unsigned.bin").exists())

            st4_l1 = read_system_license(etc_dir, board_model_hash=board_h, public_keys=keys)
            self.assertEqual(st4_l1.state, SystemLicenseState.PRO_ACTIVATED)
            self.assertTrue(st4_l1.licensed)
            self.assertEqual(st4_l1.short_device_id, "BBBBBBBB")
            self.assertTrue(is_system_licensed(etc_dir, board_model_hash=board_h, public_keys=keys))

            # Layer 1 board_model_hash mismatch downgrades to PRO_UNACTIVATED with hardware_mismatch=True
            st_board_mismatch = read_system_license(
                etc_dir, board_model_hash="c" * 64, public_keys=keys
            )
            self.assertEqual(st_board_mismatch.state, SystemLicenseState.PRO_UNACTIVATED)
            self.assertFalse(st_board_mismatch.licensed)
            self.assertTrue(st_board_mismatch.hardware_mismatch)

            # Layer 2 exact hw_fingerprint_hash verification (root driver-helper gate)
            st4_l2_ok = read_system_license(
                etc_dir,
                require_exact_hardware=True,
                board_model_hash=board_h,
                hw_fingerprint_hash=exact_h,
                public_keys=keys,
            )
            self.assertEqual(st4_l2_ok.state, SystemLicenseState.PRO_ACTIVATED)
            self.assertTrue(st4_l2_ok.licensed)

            st4_l2_bad = read_system_license(
                etc_dir,
                require_exact_hardware=True,
                board_model_hash=board_h,
                hw_fingerprint_hash="d" * 64,
                public_keys=keys,
            )
            self.assertEqual(st4_l2_bad.state, SystemLicenseState.PRO_UNACTIVATED)
            self.assertFalse(st4_l2_bad.licensed)
            self.assertTrue(st4_l2_bad.hardware_mismatch)

            # Corrupt signed JSON safely reports PRO_UNACTIVATED without raising
            signed_path.write_text("{corrupt", encoding="utf-8")
            st_corrupt = read_system_license(etc_dir, board_model_hash=board_h, public_keys=keys)
            self.assertEqual(st_corrupt.state, SystemLicenseState.PRO_UNACTIVATED)
            self.assertFalse(st_corrupt.licensed)

            # Symlink target is refused for atomic writes
            real_file = tmp / "real.json"
            real_file.write_text("{}", encoding="utf-8")
            sym = tmp / "symlink.json"
            sym.symlink_to(real_file)
            with self.assertRaises(LicenseInstallError):
                write_verified_license(envelope, sym, public_keys=keys)

    def test_preview_schema_v2_expiry_permanent_display_and_clean_community_fallback(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_ed25519_keypair(tmp)
            keys = {"test-key-v1": pub_b64}
            etc_dir = tmp / "etc" / "anduinos"
            board_h = "a" * 64
            exact_h = "b" * 64

            # .NET 7-digit fractional seconds ISO-8601 UTC timestamp parses cleanly
            parsed_dotnet = parse_utc_timestamp("2027-01-13T10:15:30.1234567Z")
            self.assertEqual(parsed_dotnet.year, 2027)
            self.assertEqual(parsed_dotnet.month, 1)
            self.assertEqual(parsed_dotnet.day, 13)
            self.assertEqual(parsed_dotnet.tzinfo, timezone.utc)

            now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
            hundred_years_later = "2126-12-14T12:00:00.0000000Z"
            thirty_days_later = (now + timedelta(days=30) - timedelta(seconds=1)).strftime(
                "%Y-%m-%dT%H:%M:%S.1234567Z"
            )

            # Standard 100-year schema v1 displays as permanently activated
            std_env = _make_signed_envelope(
                priv,
                tmp,
                schema_version=1,
                board_model_hash=board_h,
                hw_fingerprint_hash=exact_h,
                expires_at=hundred_years_later,
                license_type="standard",
            )
            std_verified = verify_signed_license(std_env, public_keys=keys)
            self.assertFalse(std_verified.is_preview)
            self.assertFalse(std_verified.is_expired(now=now))
            self.assertTrue(std_verified.is_permanent_display(now=now))
            self.assertEqual(format_expiration_display(std_verified, now=now), "Permanently activated")

            # Preview schema v2 requires expires_at
            bad_v2 = _make_signed_envelope(
                priv,
                tmp,
                schema_version=2,
                board_model_hash=board_h,
                hw_fingerprint_hash=exact_h,
                expires_at=None,
                license_type="preview",
            )
            with self.assertRaises(LicenseVerificationError):
                verify_signed_license(bad_v2, public_keys=keys)

            # Unsupported schema v3 is rejected
            bad_v3 = _make_signed_envelope(
                priv,
                tmp,
                schema_version=3,
                board_model_hash=board_h,
                hw_fingerprint_hash=exact_h,
                expires_at=thirty_days_later,
            )
            with self.assertRaises(LicenseVerificationError):
                verify_signed_license(bad_v3, public_keys=keys)

            # Valid 30-day Preview schema v2 license
            preview_env = _make_signed_envelope(
                priv,
                tmp,
                schema_version=2,
                suffix="1111",
                board_model_hash=board_h,
                hw_fingerprint_hash=exact_h,
                expires_at=thirty_days_later,
                license_type="preview",
            )
            preview_verified = verify_signed_license(preview_env, public_keys=keys)
            self.assertTrue(preview_verified.is_preview)
            self.assertFalse(preview_verified.is_permanent_display(now=now))
            self.assertEqual(preview_verified.remaining_days(now=now), 30)
            self.assertEqual(
                format_expiration_display(preview_verified, now=now),
                "2027-01-13 (30 days left)",
            )

            one_day_later = (now + timedelta(days=1) - timedelta(seconds=1)).strftime(
                "%Y-%m-%dT%H:%M:%S.1234567Z"
            )
            one_day_env = _make_signed_envelope(
                priv,
                tmp,
                schema_version=2,
                suffix="1111",
                board_model_hash=board_h,
                hw_fingerprint_hash=exact_h,
                expires_at=one_day_later,
                license_type="preview",
            )
            one_day_verified = verify_signed_license(one_day_env, public_keys=keys)
            self.assertEqual(one_day_verified.remaining_days(now=now), 1)
            self.assertEqual(
                format_expiration_display(one_day_verified, now=now),
                "2026-12-15 (1 day left)",
            )

            # Persist preview license (use future expiry relative to real wall clock)
            real_future = (datetime.now(timezone.utc) + timedelta(days=30)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            live_preview_env = _make_signed_envelope(
                priv,
                tmp,
                schema_version=2,
                suffix="1111",
                board_model_hash=board_h,
                hw_fingerprint_hash=exact_h,
                expires_at=real_future,
                license_type="preview",
            )
            write_verified_license(live_preview_env, etc_dir, public_keys=keys)
            self.assertTrue((etc_dir / "pro-edition").is_file())

            # Before expiry -> PRO_ACTIVATED with is_preview=True
            st_active = read_system_license(
                etc_dir,
                board_model_hash=board_h,
                public_keys=keys,
                now=datetime.now(timezone.utc) + timedelta(days=5),
            )
            self.assertEqual(st_active.state, SystemLicenseState.PRO_ACTIVATED)
            self.assertTrue(st_active.licensed)
            self.assertTrue(st_active.is_pro_edition)
            self.assertIsNotNone(st_active.envelope)
            self.assertTrue(st_active.envelope.is_preview)

            # After expiry -> cleanly behaves as COMMUNITY (identical to never activated!)
            after_expiry = datetime.now(timezone.utc) + timedelta(days=31)
            st_expired = read_system_license(
                etc_dir,
                board_model_hash=board_h,
                public_keys=keys,
                now=after_expiry,
            )
            self.assertEqual(st_expired.state, SystemLicenseState.COMMUNITY)
            self.assertFalse(st_expired.licensed)
            self.assertFalse(st_expired.is_pro_edition)
            self.assertIsNone(st_expired.envelope)
            self.assertIsNone(st_expired.error)
            self.assertFalse(
                is_system_licensed(
                    etc_dir,
                    board_model_hash=board_h,
                    public_keys=keys,
                    now=after_expiry,
                )
            )

            # Even on a different motherboard after expiry, cleanly returns COMMUNITY (no hw_mismatch nag!)
            st_expired_other_board = read_system_license(
                etc_dir,
                board_model_hash="f" * 64,
                public_keys=keys,
                now=after_expiry,
            )
            self.assertEqual(st_expired_other_board.state, SystemLicenseState.COMMUNITY)
            self.assertFalse(st_expired_other_board.licensed)
            self.assertFalse(st_expired_other_board.hardware_mismatch)

            # Writing an already-expired envelope is refused and never clobbers the live license
            past_env = _make_signed_envelope(
                priv,
                tmp,
                schema_version=2,
                suffix="1111",
                board_model_hash=board_h,
                hw_fingerprint_hash=exact_h,
                expires_at="2020-01-01T00:00:00Z",
                license_type="preview",
            )
            with self.assertRaises(LicenseVerificationError):
                write_verified_license(past_env, etc_dir, public_keys=keys)
            st_still_active = read_system_license(
                etc_dir,
                board_model_hash=board_h,
                public_keys=keys,
                now=datetime.now(timezone.utc) + timedelta(days=5),
            )
            self.assertEqual(st_still_active.state, SystemLicenseState.PRO_ACTIVATED)
            self.assertEqual(st_still_active.envelope.license_code_suffix, "1111")

            # Replacing a live preview license with a verified permanent license succeeds atomically
            perm_future = (datetime.now(timezone.utc) + timedelta(days=36500)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            perm_env = _make_signed_envelope(
                priv,
                tmp,
                schema_version=1,
                suffix="7XYZ",
                board_model_hash=board_h,
                hw_fingerprint_hash=exact_h,
                expires_at=perm_future,
                license_type="standard",
            )
            write_verified_license(perm_env, etc_dir, public_keys=keys)
            st_replaced = read_system_license(
                etc_dir,
                board_model_hash=board_h,
                public_keys=keys,
            )
            self.assertEqual(st_replaced.state, SystemLicenseState.PRO_ACTIVATED)
            self.assertIsNotNone(st_replaced.envelope)
            self.assertEqual(st_replaced.envelope.license_code_suffix, "7XYZ")
            self.assertFalse(st_replaced.envelope.is_preview)
            self.assertTrue(st_replaced.envelope.is_permanent_display())
            self.assertEqual((etc_dir / "license-signed.json").stat().st_mode & 0o777, 0o644)


class InstallerPrecheckAndActivationTests(unittest.TestCase):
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
        self.assertFalse(verify_archive_integrity(self.archive_dir, public_keys=self.keys).valid)
        self.assertIsNone(
            lookup_code_in_archive(
                self.valid_codes[0],
                archive_dir=self.archive_dir,
                public_keys=self.keys,
            )
        )

    def test_step_a_online_precheck_is_authoritative_and_does_not_need_archive(self):
        captured: dict[str, object] = {}

        def ok_precheck(req, _timeout):
            captured["url"] = req.full_url
            captured["ua"] = req.get_header("User-agent")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResponse(
                200,
                {
                    "valid": True,
                    "eligible": True,
                    "message": "Eligible",
                    "active_devices": 2,
                    "max_active_devices": 7,
                    "already_activated": False,
                    "license_id": 42,
                    "license_code_suffix": "XYZ0",
                },
            )

        # Even if archive is missing (e.g. brand-new code sold after ISO release!), online precheck approves!
        res = precheck_for_installer(
            "a1b2c-d3e4f-56789-7xyz0",
            archive_dir=self.tmp / "nonexistent-archive",
            hardware=self.hw,
            public_keys=self.keys,
            opener=ok_precheck,
        )
        self.assertEqual(res.outcome, ActivationOutcome.ONLINE_ELIGIBLE)
        self.assertTrue(res.granted)
        self.assertEqual(res.active_devices, 2)
        self.assertEqual(res.license_code_suffix, "XYZ0")
        self.assertTrue(str(captured["url"]).endswith("/api/pro/precheck"))
        self.assertEqual(captured["ua"], USER_AGENT)
        self.assertEqual(captured["body"], {
            "code": "A1B2CD3E4F567897XYZ0",
            "hw_fingerprint_hash": self.hw.hw_fingerprint_hash,
        })

    def test_step_a_server_rejection_never_falls_back_to_offline(self):
        for status, error_code in (
            (400, "INVALID_CODE"),
            (403, "NOT_ISSUED"),
            (403, "REVOKED"),
            (403, "REFUNDED"),
            (403, "PREVIEW_ENDED"),
            (403, "PREVIEW_ALREADY_USED"),
            (409, "ACTIVE_LIMIT_REACHED"),
            (409, "LIFETIME_LIMIT_REACHED"),
        ):
            with self.subTest(status=status, error_code=error_code):
                def reject_open(_req, _timeout):
                    payload = json.dumps({
                        "valid": False,
                        "eligible": False,
                        "error_code": error_code,
                        "message": f"Rejected: {error_code}",
                    }).encode("utf-8")
                    raise urllib.error.HTTPError(
                        "https://licenses.anduinos.com/api/pro/precheck",
                        status,
                        "Rejected",
                        hdrs={},
                        fp=io.BytesIO(payload),
                    )

                res = precheck_for_installer(
                    self.valid_codes[1],
                    archive_dir=self.archive_dir,
                    hardware=self.hw,
                    public_keys=self.keys,
                    opener=reject_open,
                )
                self.assertEqual(res.outcome, ActivationOutcome.SERVER_REJECTED)
                self.assertFalse(res.granted)
                self.assertEqual(res.error_code, error_code)

    def test_step_a_genuinely_offline_uses_verified_archive_and_rejects_unknown_codes(self):
        def offline_err(_req, _timeout):
            raise urllib.error.URLError("Temporary failure in name resolution")

        def server_503(_req, _timeout):
            raise urllib.error.HTTPError(
                "https://licenses.anduinos.com/api/pro/precheck",
                503,
                "Service Unavailable",
                hdrs={},
                fp=io.BytesIO(b'{"error_code":"POOL_NOT_INITIATED"}'),
            )

        def proxy_html_403(_req, _timeout):
            raise urllib.error.HTTPError(
                "https://licenses.anduinos.com/api/pro/precheck",
                403,
                "Forbidden",
                hdrs={},
                fp=io.BytesIO(b"<html>Proxy block</html>"),
            )

        for label, opener in (
            ("dns-offline", offline_err),
            ("http-503", server_503),
            ("proxy-html-403", proxy_html_403),
        ):
            with self.subTest(label=label):
                ok = precheck_for_installer(
                    self.valid_codes[1],
                    archive_dir=self.archive_dir,
                    hardware=self.hw,
                    public_keys=self.keys,
                    opener=opener,
                )
                self.assertEqual(ok.outcome, ActivationOutcome.OFFLINE_APPROVED)
                self.assertTrue(ok.granted)
                self.assertEqual(ok.license_code_suffix, "XYZ0")

                # Unknown code rejected offline
                bad = precheck_for_installer(
                    "99999-99999-99999-99999",
                    archive_dir=self.archive_dir,
                    hardware=self.hw,
                    public_keys=self.keys,
                    opener=opener,
                )
                self.assertEqual(bad.outcome, ActivationOutcome.NOT_IN_ARCHIVE)
                self.assertFalse(bad.granted)

        # Missing archive fails closed offline
        missing = precheck_for_installer(
            self.valid_codes[1],
            archive_dir=self.tmp / "missing",
            hardware=self.hw,
            public_keys=self.keys,
            opener=offline_err,
        )
        self.assertEqual(missing.outcome, ActivationOutcome.ARCHIVE_UNAVAILABLE)
        self.assertFalse(missing.granted)

    def test_invalid_format_rejected_without_network(self):
        def fail_if_called(_req, _timeout):
            raise AssertionError("Network must not be called for invalid format")

        res = precheck_for_installer(
            "NOT-VALID",
            archive_dir=self.archive_dir,
            hardware=self.hw,
            public_keys=self.keys,
            opener=fail_if_called,
        )
        self.assertEqual(res.outcome, ActivationOutcome.INVALID_FORMAT)
        self.assertFalse(res.granted)

    def test_activate_online_and_activate_saved_code_as_root(self):
        etc_dir = self.tmp / "etc" / "anduinos"
        write_pro_edition_marker(etc_dir)
        write_unsigned_license(self.valid_codes[1], etc_dir)
        signed = _make_signed_envelope(
            self.priv,
            self.tmp,
            suffix="XYZ0",
            board_model_hash=self.hw.board_model_hash,
            hw_fingerprint_hash=self.hw.hw_fingerprint_hash,
        )

        # 1. ACTIVE_LIMIT_REACHED preserves license-unsigned.bin for one-click retry
        def limit_open(_req, _timeout):
            payload = json.dumps({
                "success": False,
                "error_code": "ACTIVE_LIMIT_REACHED",
                "message": "Limit reached",
            }).encode("utf-8")
            raise urllib.error.HTTPError(
                "https://licenses.anduinos.com/api/pro/activate",
                409,
                "Conflict",
                hdrs={},
                fp=io.BytesIO(payload),
            )

        res_limit = activate_saved_code_as_root(
            etc_dir=etc_dir,
            hardware=self.hw,
            public_keys=self.keys,
            opener=limit_open,
        )
        self.assertEqual(res_limit.outcome, ActivationOutcome.SERVER_REJECTED)
        self.assertEqual(res_limit.error_code, "ACTIVE_LIMIT_REACHED")
        self.assertTrue((etc_dir / "license-unsigned.bin").exists())

        # 2. Online success writes license-signed.json AND deletes license-unsigned.bin!
        captured: dict[str, object] = {}

        def ok_open(req, _timeout):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResponse(
                200,
                {
                    "success": True,
                    "message": "Activated",
                    "active_devices": 1,
                    "max_active_devices": 7,
                    "license_id": 42,
                    "license_code_suffix": "XYZ0",
                    "license_signed": signed,
                },
            )

        res_ok = activate_saved_code_as_root(
            etc_dir=etc_dir,
            hardware=self.hw,
            public_keys=self.keys,
            opener=ok_open,
        )
        self.assertEqual(res_ok.outcome, ActivationOutcome.ONLINE_ACTIVATED)
        self.assertTrue(res_ok.granted)
        self.assertEqual(captured["body"]["hostname"], "test-host")
        self.assertFalse((etc_dir / "license-unsigned.bin").exists())
        self.assertTrue((etc_dir / "license-signed.json").is_file())
        status = read_system_license(
            etc_dir,
            require_exact_hardware=True,
            board_model_hash=self.hw.board_model_hash,
            hw_fingerprint_hash=self.hw.hw_fingerprint_hash,
            public_keys=self.keys,
        )
        self.assertEqual(status.state, SystemLicenseState.PRO_ACTIVATED)
        self.assertTrue(status.licensed)

        # 3. Legacy activate_for_installer wrapper remains compatible
        res_legacy = activate_for_installer(
            self.valid_codes[1],
            archive_dir=self.archive_dir,
            hardware=self.hw,
            public_keys=self.keys,
            opener=ok_open,
        )
        self.assertEqual(res_legacy.outcome, ActivationOutcome.ONLINE_ACTIVATED)

    def test_preview_precheck_and_error_messages(self):
        def preview_ok(_req, _timeout):
            return FakeResponse(
                200,
                {
                    "valid": True,
                    "eligible": True,
                    "message": "30-day preview",
                    "active_devices": 0,
                    "max_active_devices": 1,
                    "already_activated": False,
                    "license_id": None,
                    "license_code_suffix": "1111",
                    "is_preview": True,
                    "expires_at": "2027-01-13T12:00:00Z",
                },
            )

        res = precheck_for_installer(
            "11111-11111-11111-11111",
            archive_dir=self.archive_dir,
            hardware=self.hw,
            public_keys=self.keys,
            opener=preview_ok,
        )
        self.assertEqual(res.outcome, ActivationOutcome.ONLINE_ELIGIBLE)
        self.assertTrue(res.granted)
        self.assertTrue(res.is_preview)
        self.assertEqual(res.expires_at, "2027-01-13T12:00:00Z")

        ended_msg = aosver_error_message(
            ActivationResult(
                outcome=ActivationOutcome.SERVER_REJECTED,
                granted=False,
                error_code="PREVIEW_ENDED",
            )
        )
        self.assertIn("Public Preview has ended", ended_msg)
        self.assertIn("www.anduinos.com/pro", ended_msg)

        used_msg = aosver_error_message(
            ActivationResult(
                outcome=ActivationOutcome.SERVER_REJECTED,
                granted=False,
                error_code="PREVIEW_ALREADY_USED",
            )
        )
        self.assertIn("already completed", used_msg)
        self.assertIn("www.anduinos.com/pro", used_msg)


class HardwareIdentityTests(unittest.TestCase):
    def test_layer1_and_layer2_never_depend_on_machine_id_and_hide_raw_serials(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            dmi = tmp / "dmi"
            dmi.mkdir()
            (dmi / "board_vendor").write_text("ASUS\n", encoding="utf-8")
            (dmi / "board_name").write_text("ROG STRIX Z790-E\n", encoding="utf-8")
            (dmi / "product_uuid").write_text("12345678-aaaa-bbbb-cccc-1234567890ab\n", encoding="utf-8")
            (dmi / "board_serial").write_text("SECRET-SERIAL-999\n", encoding="utf-8")

            l1 = collect_board_model_identity(dmi_dir=dmi, dt_dir=tmp / "dt")
            id1 = collect_hardware_identity_privileged(
                dmi_dir=dmi, dt_dir=tmp / "dt", net_dir=tmp / "net", hostname="pc-a"
            )
            id2 = collect_hardware_identity_privileged(
                dmi_dir=dmi, dt_dir=tmp / "dt", net_dir=tmp / "net", hostname="pc-b"
            )

            self.assertEqual(l1.motherboard_model, "ASUS ROG STRIX Z790-E")
            self.assertEqual(l1.board_model_hash, id1.board_model_hash)
            self.assertEqual(id1.hw_fingerprint_hash, id2.hw_fingerprint_hash)
            serialized = json.dumps(id1.to_dict())
            self.assertNotIn("SECRET-SERIAL-999", serialized)
            self.assertNotIn("12345678-aaaa", serialized)

    def test_fallback_chain_pci_nic_mac_and_ignores_virtual_and_usb_nics(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            dmi = tmp / "dmi"
            dmi.mkdir()
            (dmi / "board_vendor").write_text("To Be Filled By O.E.M.\n", encoding="utf-8")
            (dmi / "board_name").write_text("Default string\n", encoding="utf-8")
            (dmi / "product_name").write_text("ThinkPad X1 Carbon\n", encoding="utf-8")
            (dmi / "sys_vendor").write_text("LENOVO\n", encoding="utf-8")

            net = tmp / "net"
            # Onboard PCI NIC -> included
            pci_dev = tmp / "sys" / "devices" / "pci0000:00" / "0000:00:1f.6"
            pci_dev.mkdir(parents=True)
            nic_pci = net / "enp0s31f6"
            nic_pci.mkdir(parents=True)
            (nic_pci / "device").symlink_to(pci_dev)
            (nic_pci / "type").write_text("1\n", encoding="utf-8")
            (nic_pci / "addr_assign_type").write_text("0\n", encoding="utf-8")
            (nic_pci / "address").write_text("aa:bb:cc:dd:ee:ff\n", encoding="utf-8")

            # USB NIC -> ignored
            usb_dev = tmp / "sys" / "devices" / "pci0000:00" / "usb1" / "1-2"
            usb_dev.mkdir(parents=True)
            nic_usb = net / "enx001122334455"
            nic_usb.mkdir(parents=True)
            (nic_usb / "device").symlink_to(usb_dev)
            (nic_usb / "type").write_text("1\n", encoding="utf-8")
            (nic_usb / "addr_assign_type").write_text("0\n", encoding="utf-8")
            (nic_usb / "address").write_text("00:11:22:33:44:55\n", encoding="utf-8")

            hw1 = collect_hardware_identity_privileged(
                dmi_dir=dmi, dt_dir=tmp / "dt", net_dir=net, hostname="x1"
            )
            # Removing USB NIC does NOT change hw_fingerprint_hash!
            (nic_usb / "address").write_text("66:77:88:99:aa:bb\n", encoding="utf-8")
            hw2 = collect_hardware_identity_privileged(
                dmi_dir=dmi, dt_dir=tmp / "dt", net_dir=net, hostname="x1"
            )
            self.assertEqual(hw1.motherboard_model, "LENOVO ThinkPad X1 Carbon")
            self.assertEqual(hw1.hw_fingerprint_hash, hw2.hw_fingerprint_hash)
            # Hash uses the PCI NIC MAC (different from pure board_model_hash fallback)
            self.assertNotEqual(hw1.hw_fingerprint_hash, hw1.board_model_hash)


class CliTests(unittest.TestCase):
    def test_status_and_verify_cli(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            missing = tmp / "missing"
            self.assertEqual(cli_main(["status", "--path", str(missing), "--json"]), 0)
            self.assertEqual(cli_main(["check-archive", "A1B2C-D3E4F-56789-7XYZ0", "--archive-dir", str(missing)]), 2)


class ProEntitlementsTests(unittest.TestCase):
    def test_detect_pro_entitlements_all_missing_and_all_ready(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            xml_path = tmp / "anduinos-pro.xml"
            wp_dir = tmp / "wallpapers"
            upd_bin = tmp / "anduinos-offline-updater"

            def empty_runner(argv, _timeout):
                if argv[0] == "dpkg-query":
                    return subprocess.CompletedProcess(list(argv), 1, "", "not installed")
                if argv[0] == "lsblk":
                    return subprocess.CompletedProcess(
                        list(argv),
                        0,
                        json.dumps({
                            "blockdevices": [
                                {"name": "/dev/nvme0n1", "type": "disk", "fstype": None, "label": None, "uuid": None, "pkname": None},
                                {"name": "/dev/nvme0n1p2", "type": "part", "fstype": "btrfs", "label": None, "uuid": "root-uuid-1", "pkname": "nvme0n1"},
                            ]
                        }),
                        "",
                    )
                if argv[0] == "findmnt":
                    return subprocess.CompletedProcess(
                        list(argv),
                        0,
                        json.dumps({
                            "filesystems": [
                                {"source": "/dev/nvme0n1p2[/@]", "fstype": "btrfs", "uuid": "root-uuid-1"}
                            ]
                        }),
                        "",
                    )
                return subprocess.CompletedProcess(list(argv), 1, "", "")

            missing = detect_pro_entitlements(
                runner=empty_runner,
                wallpapers_xml=xml_path,
                wallpapers_dir=wp_dir,
                offline_updater_bin=upd_bin,
            )
            self.assertEqual(
                missing,
                ProEntitlements(
                    wallpapers_ready=False,
                    offline_updater_installed=False,
                    recovery_ready=False,
                    disk_encrypted=False,
                ),
            )

            # Now populate all 4 Pro capabilities
            wp_dir.mkdir()
            (wp_dir / "aurora.jpg").write_bytes(b"fake-jpg")
            xml_path.write_text("<wallpapers/>\n", encoding="utf-8")
            upd_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            def ready_runner(argv, _timeout):
                if argv[0] == "dpkg-query":
                    return subprocess.CompletedProcess(list(argv), 0, "ii \n", "")
                if argv[0] == "lsblk":
                    return subprocess.CompletedProcess(
                        list(argv),
                        0,
                        json.dumps({
                            "blockdevices": [
                                {"name": "/dev/nvme0n1", "type": "disk", "fstype": None, "label": None, "uuid": None, "pkname": None},
                                {"name": "/dev/nvme0n1p2", "type": "part", "fstype": "ext4", "label": "AOS_RECOVERY", "uuid": "rec-uuid", "pkname": "nvme0n1"},
                                {"name": "/dev/nvme0n1p3", "type": "part", "fstype": "crypto_LUKS", "label": None, "uuid": "luks-uuid", "pkname": "nvme0n1"},
                                {"name": "/dev/mapper/cryptroot", "type": "crypt", "fstype": "btrfs", "label": None, "uuid": "root-uuid-enc", "pkname": "nvme0n1p3"},
                            ]
                        }),
                        "",
                    )
                if argv[0] == "findmnt":
                    return subprocess.CompletedProcess(
                        list(argv),
                        0,
                        json.dumps({
                            "filesystems": [
                                {"source": "/dev/mapper/cryptroot[/@]", "fstype": "btrfs", "uuid": "root-uuid-enc"}
                            ]
                        }),
                        "",
                    )
                return subprocess.CompletedProcess(list(argv), 0, "", "")

            ready = detect_pro_entitlements(
                runner=ready_runner,
                wallpapers_xml=xml_path,
                wallpapers_dir=wp_dir,
                offline_updater_bin=upd_bin,
                kiosk_bin=tmp / "anduinos-kiosk",
            )
            self.assertEqual(
                ready,
                ProEntitlements(
                    wallpapers_ready=True,
                    offline_updater_installed=True,
                    recovery_ready=True,
                    disk_encrypted=True,
                    kiosk_installed=True,
                ),
            )

    def test_install_pro_package_as_root_allowlist_license_gate_and_sync(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            sync_helper = tmp / "sync-wallpapers"
            sync_helper.write_text("#!/bin/sh\n", encoding="utf-8")
            sync_helper.chmod(0o755)
            calls: list[list[str]] = []

            def fake_runner(argv, _timeout):
                calls.append(list(argv))
                return subprocess.CompletedProcess(list(argv), 0, "", "")

            # 1. Arbitrary package name rejected before touching APT
            bad = install_pro_package_as_root(
                "bash",
                sync_helper=sync_helper,
                runner=fake_runner,
                license_checker=lambda _p: True,
            )
            self.assertFalse(bad.ok)
            self.assertEqual(bad.error, "PACKAGE_NOT_ALLOWED")
            self.assertEqual(calls, [])

            # 2. Unlicensed system rejected before touching APT
            unlicensed = install_pro_package_as_root(
                "anduinos-wallpapers-pro",
                sync_helper=sync_helper,
                runner=fake_runner,
                license_checker=lambda _p: False,
            )
            self.assertFalse(unlicensed.ok)
            self.assertEqual(unlicensed.error, "NOT_ACTIVATED")
            self.assertEqual(calls, [])

            # 3. Licensed system installs anduinos-wallpapers-pro and runs sync helper
            ok = install_pro_package_as_root(
                "anduinos-wallpapers-pro",
                sync_helper=sync_helper,
                runner=fake_runner,
                license_checker=lambda _p: True,
            )
            self.assertTrue(ok.ok)
            self.assertTrue(any("apt-get" in c and "anduinos-wallpapers-pro" in c for c in calls))
            self.assertIn([str(sync_helper)], calls)

    def test_audit_080_copy_error_classification_and_split_polkit_action(self):
        from anduinos_license.aosver_app import (
            PRIVACY_DISCLOSURE_TEXT,
            _ERROR_MESSAGES,
            format_install_failure_message,
        )

        # Redline 2: concise "It is never sold" without "or shared" or defensive clauses
        self.assertIn("It is never sold,", PRIVACY_DISCLOSURE_TEXT)
        self.assertNotIn("never sold or shared", PRIVACY_DISCLOSURE_TEXT)
        # Hardcoded "7" removed from ACTIVE_LIMIT_REACHED
        self.assertNotIn("7 active devices", _ERROR_MESSAGES["ACTIVE_LIMIT_REACHED"])
        # Install errors distinguish local / license / disk / lock vs network
        self.assertNotIn(
            "internet connection",
            format_install_failure_message("Exclusive Wallpapers", "NOT_ACTIVATED").lower(),
        )
        self.assertIn(
            "disk space",
            format_install_failure_message("Exclusive Wallpapers", "No space left on device").lower(),
        )
        self.assertIn(
            "dpkg",
            format_install_failure_message("Exclusive Wallpapers", "Could not get lock /var/lib/dpkg/lock").lower(),
        )
        self.assertIn(
            "internet connection",
            format_install_failure_message("Exclusive Wallpapers", "Failed to fetch http://mirror").lower(),
        )
        self.assertNotIn(
            "internet connection",
            format_install_failure_message("Exclusive Wallpapers", "Unknown exit code 1").lower(),
        )
        # Split Polkit policy includes dedicated pro-package action
        pkg_root = Path(__file__).resolve().parents[1]
        policy = (pkg_root / "data" / "com.anduinos.LicenseClient.policy").read_text(encoding="utf-8")
        self.assertIn('id="com.anduinos.license.install-pro-package"', policy)
        self.assertIn("/usr/libexec/anduinos-license/pro-package-helper", policy)
        # zh_CN / zh_TW / zh_HK no longer say "匿名购买"
        for loc in ("zh_CN.po", "zh_TW.po", "zh_HK.po"):
            po_txt = (pkg_root / "po" / loc).read_text(encoding="utf-8")
            self.assertNotIn("匿名购买", po_txt)
            self.assertNotIn("匿名購買", po_txt)

    def test_parse_install_stream_line_handles_apt_dlstatus_pmstatus_and_logs(self):
        from anduinos_license.entitlements import (
            INSTALL_APT_TIMEOUT_SECONDS,
            parse_install_stream_line,
        )

        self.assertGreaterEqual(INSTALL_APT_TIMEOUT_SECONDS, 1800)

        ev_upd = parse_install_stream_line("@@PHASE:update")
        self.assertIsNotNone(ev_upd)
        self.assertEqual(ev_upd.phase, "update")
        self.assertIsNone(ev_upd.fraction)

        ev_dl = parse_install_stream_line(
            "dlstatus:1:50.0000:正在下载第 1 个文件，共 1 个"
        )
        self.assertIsNotNone(ev_dl)
        self.assertEqual(ev_dl.phase, "download")
        self.assertAlmostEqual(ev_dl.fraction, 0.44, places=2)
        self.assertEqual(ev_dl.status, "正在下载第 1 个文件，共 1 个")
        self.assertEqual(ev_dl.log_line, "")

        ev_pm = parse_install_stream_line(
            "pmstatus:anduinos-wallpapers-pro:100.0000:Installed anduinos-wallpapers-pro"
        )
        self.assertIsNotNone(ev_pm)
        self.assertEqual(ev_pm.phase, "install")
        self.assertAlmostEqual(ev_pm.fraction, 0.95, places=2)
        self.assertEqual(ev_pm.status, "Installed anduinos-wallpapers-pro")
        self.assertEqual(ev_pm.log_line, "")

        ev_sync = parse_install_stream_line("@@PHASE:sync")
        self.assertIsNotNone(ev_sync)
        self.assertEqual(ev_sync.phase, "sync")
        self.assertAlmostEqual(ev_sync.fraction, 0.96, places=2)

        ev_log = parse_install_stream_line(
            "Get:1 https://packages.anduinos.com anduinos-wallpapers-pro [40.3 MB]"
        )
        self.assertIsNotNone(ev_log)
        self.assertEqual(
            ev_log.log_line,
            "Get:1 https://packages.anduinos.com anduinos-wallpapers-pro [40.3 MB]",
        )
        self.assertIsNone(parse_install_stream_line("   "))

    def test_install_pro_package_privileged_streams_live_progress_and_json_result(self):
        from anduinos_license.entitlements import (
            InstallProgressEvent,
            install_pro_package_privileged,
        )

        with tempfile.TemporaryDirectory() as tmp_str:
            helper = Path(tmp_str) / "fake-helper"
            helper.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "print('@@PHASE:update', file=sys.stderr, flush=True)\n"
                "print('Hit:1 https://packages.anduinos.com noble InRelease', file=sys.stderr, flush=True)\n"
                "print('@@PHASE:install', file=sys.stderr, flush=True)\n"
                "print('dlstatus:1:50.0000:Retrieving file 1 of 1', file=sys.stderr, flush=True)\n"
                "print('Get:1 https://packages.anduinos.com anduinos-wallpapers-pro [40.3 MB]', file=sys.stderr, flush=True)\n"
                "print('pmstatus:anduinos-wallpapers-pro:100.0000:Configured', file=sys.stderr, flush=True)\n"
                "print('@@PHASE:sync', file=sys.stderr, flush=True)\n"
                "print('anduinos-wallpapers-pro: Installed 12 wallpapers.', file=sys.stderr, flush=True)\n"
                "print(json.dumps({'ok': True, 'package': 'anduinos-wallpapers-pro', 'error': ''}), flush=True)\n",
                encoding="utf-8",
            )
            helper.chmod(0o755)

            events: list[InstallProgressEvent] = []
            with patch("anduinos_license.entitlements.os.geteuid", return_value=1000):
                # Bypass pkexec wrapper in test by patching subprocess.Popen argv.
                real_popen = subprocess.Popen

                def fake_popen(argv, **kwargs):
                    self.assertEqual(argv[0], "pkexec")
                    return real_popen(argv[1:], **kwargs)

                with patch("anduinos_license.entitlements.subprocess.Popen", side_effect=fake_popen):
                    res = install_pro_package_privileged(
                        "anduinos-wallpapers-pro",
                        helper_path=str(helper),
                        on_progress=events.append,
                    )

            self.assertTrue(res.ok, res.error)
            phases = [e.phase for e in events if e.phase]
            self.assertIn("update", phases)
            self.assertIn("download", phases)
            self.assertIn("install", phases)
            self.assertIn("sync", phases)
            logs = [e.log_line for e in events if e.log_line]
            self.assertTrue(any("40.3 MB" in line for line in logs))
            self.assertTrue(any("Installed 12 wallpapers." in line for line in logs))

    def test_gui_license_status_force_edition_standard_is_downgrade_only(self):
        import os
        from anduinos_license import aosver_app
        from anduinos_license.state import LicenseStatus

        pro_status = LicenseStatus(
            state=SystemLicenseState.PRO_ACTIVATED,
            licensed=True,
            is_pro_edition=True,
        )
        community_status = LicenseStatus(
            state=SystemLicenseState.COMMUNITY,
            licensed=False,
            is_pro_edition=False,
        )

        with patch.object(aosver_app, "read_system_license", return_value=pro_status):
            for val in ("standard", "STANDARD", " community "):
                with patch.dict(os.environ, {"ANDUINOS_FORCE_EDITION": val}, clear=False):
                    got = aosver_app._read_gui_license_status(Path("/etc/anduinos"))
                    self.assertEqual(got.state, SystemLicenseState.COMMUNITY)
                    self.assertFalse(got.licensed)
                    self.assertFalse(got.is_pro_edition)

            with patch.dict(os.environ, {"ANDUINOS_FORCE_EDITION": ""}, clear=False):
                got = aosver_app._read_gui_license_status(Path("/etc/anduinos"))
                self.assertEqual(got.state, SystemLicenseState.PRO_ACTIVATED)
                self.assertTrue(got.licensed)

        # Security guard: ANDUINOS_FORCE_EDITION=pro must NEVER spoof Pro entitlement
        with (
            patch.object(aosver_app, "read_system_license", return_value=community_status),
            patch.dict(os.environ, {"ANDUINOS_FORCE_EDITION": "pro"}, clear=False),
        ):
            got = aosver_app._read_gui_license_status(Path("/etc/anduinos"))
            self.assertEqual(got.state, SystemLicenseState.COMMUNITY)
            self.assertFalse(got.licensed)
            self.assertFalse(got.is_pro_edition)


if __name__ == "__main__":
    unittest.main()
