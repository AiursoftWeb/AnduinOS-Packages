"""Zero-dependency Ed25519 verification via OpenSSL 3.x."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import tempfile

from .protocol import (
    PRODUCT_EDITION,
    SCHEMA_VERSION,
    load_pinned_public_keys,
)

# ASN.1 SubjectPublicKeyInfo prefix for a raw 32-byte Ed25519 public key.
_ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
_ED25519_PUBKEY_LEN = 32
_ED25519_SIG_LEN = 64


class LicenseVerificationError(ValueError):
    """Raised when a signed license envelope or archive signature is invalid."""


@dataclass(frozen=True)
class LicenseEnvelope:
    """Verified, immutable representation of a server-issued Pro license."""

    payload_b64: str
    signature_b64: str
    schema_version: int
    key_id: str
    product_edition: str
    license_id: int
    license_code_suffix: str
    board_model_hash: str
    hw_fingerprint_hash: str
    activated_at: str

    @property
    def short_device_id(self) -> str:
        """Return the 8-character short Device ID shown in aosver and MyLicenses."""
        return self.hw_fingerprint_hash[:8].upper()

    def to_dict(self) -> dict[str, str]:
        return {
            "payload": self.payload_b64,
            "signature": self.signature_b64,
        }


def raw_pubkey_to_pem(public_key_b64: str) -> bytes:
    """Wrap a base64-encoded 32-byte raw Ed25519 public key in SPKI PEM."""
    try:
        raw = base64.b64decode(public_key_b64, validate=True)
    except Exception as error:
        raise LicenseVerificationError("Invalid public key encoding") from error
    if len(raw) != _ED25519_PUBKEY_LEN:
        raise LicenseVerificationError("Invalid Ed25519 public key length")
    der = _ED25519_SPKI_PREFIX + raw
    b64 = base64.b64encode(der).decode("ascii")
    return (
        "-----BEGIN PUBLIC KEY-----\n"
        f"{b64}\n"
        "-----END PUBLIC KEY-----\n"
    ).encode("ascii")


def verify_ed25519(
    message: bytes,
    signature_b64: str,
    public_key_b64: str,
    *,
    openssl_bin: str = "openssl",
) -> bool:
    """Verify an Ed25519 signature over ``message`` using ``openssl pkeyutl``."""
    if not isinstance(message, (bytes, bytearray)) or not isinstance(signature_b64, str):
        return False
    try:
        sig_bytes = base64.b64decode(signature_b64, validate=True)
        pem_bytes = raw_pubkey_to_pem(public_key_b64)
    except Exception:
        return False
    if len(sig_bytes) != _ED25519_SIG_LEN:
        return False

    with tempfile.TemporaryDirectory(prefix="anduinos-lic-") as tmp:
        tmp_dir = Path(tmp)
        os.chmod(tmp_dir, 0o700)
        pub_path = tmp_dir / "pub.pem"
        msg_path = tmp_dir / "msg.bin"
        sig_path = tmp_dir / "sig.bin"
        pub_path.write_bytes(pem_bytes)
        msg_path.write_bytes(bytes(message))
        sig_path.write_bytes(sig_bytes)
        try:
            result = subprocess.run(
                [
                    openssl_bin,
                    "pkeyutl",
                    "-verify",
                    "-pubin",
                    "-inkey",
                    str(pub_path),
                    "-rawin",
                    "-in",
                    str(msg_path),
                    "-sigfile",
                    str(sig_path),
                ],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0


def verify_signed_license(
    envelope: dict[str, object],
    *,
    public_keys: dict[str, str] | None = None,
    expected_edition: str = PRODUCT_EDITION,
    openssl_bin: str = "openssl",
) -> LicenseEnvelope:
    """Verify a server-issued signed license envelope offline.

    Checks structural integrity, schema version, product edition, pinned
    ``key_id``, and the Ed25519 signature over the decoded payload UTF-8 bytes.
    """
    if not isinstance(envelope, dict):
        raise LicenseVerificationError("License envelope must be a JSON object")
    payload_b64 = envelope.get("payload")
    signature_b64 = envelope.get("signature")
    if (
        not isinstance(payload_b64, str)
        or not isinstance(signature_b64, str)
        or not payload_b64
        or not signature_b64
    ):
        raise LicenseVerificationError("License envelope is missing payload or signature")
    if len(payload_b64) > 8192 or len(signature_b64) > 256:
        raise LicenseVerificationError("License envelope exceeds maximum size")

    try:
        payload_bytes = base64.b64decode(payload_b64, validate=True)
    except Exception as error:
        raise LicenseVerificationError("License payload is not valid base64") from error

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception as error:
        raise LicenseVerificationError("License payload is not valid UTF-8 JSON") from error

    if not isinstance(payload, dict):
        raise LicenseVerificationError("License payload must be a JSON object")

    schema_version = payload.get("schema_version")
    if schema_version != SCHEMA_VERSION or isinstance(schema_version, bool):
        raise LicenseVerificationError("Unsupported license schema version")

    product_edition = payload.get("product_edition")
    if product_edition != expected_edition:
        raise LicenseVerificationError("License product edition does not match")

    key_id = payload.get("key_id")
    keys = public_keys if public_keys is not None else load_pinned_public_keys()
    if not isinstance(key_id, str) or key_id not in keys:
        raise LicenseVerificationError("Unknown license signing key")

    license_id = payload.get("license_id")
    if not isinstance(license_id, int) or isinstance(license_id, bool) or license_id <= 0:
        raise LicenseVerificationError("Invalid license identifier")

    suffix = payload.get("license_code_suffix")
    board_hash = payload.get("board_model_hash")
    hw_hash = payload.get("hw_fingerprint_hash")
    activated_at = payload.get("activated_at")
    for field_name, value in (
        ("license_code_suffix", suffix),
        ("board_model_hash", board_hash),
        ("hw_fingerprint_hash", hw_hash),
        ("activated_at", activated_at),
    ):
        if not isinstance(value, str) or not value.strip():
            raise LicenseVerificationError(f"Missing required license field: {field_name}")

    if not verify_ed25519(
        payload_bytes,
        signature_b64,
        keys[key_id],
        openssl_bin=openssl_bin,
    ):
        raise LicenseVerificationError("License signature verification failed")

    return LicenseEnvelope(
        payload_b64=payload_b64,
        signature_b64=signature_b64,
        schema_version=schema_version,
        key_id=key_id,
        product_edition=product_edition,
        license_id=license_id,
        license_code_suffix=suffix,
        board_model_hash=board_hash,
        hw_fingerprint_hash=hw_hash,
        activated_at=activated_at,
    )
