"""Zero-dependency Ed25519 verification via OpenSSL 3.x."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .protocol import (
    PERMANENT_DISPLAY_THRESHOLD_DAYS,
    PREVIEW_SCHEMA_VERSION,
    PRODUCT_EDITION,
    SUPPORTED_SCHEMA_VERSIONS,
    load_pinned_public_keys,
)

# ASN.1 SubjectPublicKeyInfo prefix for a raw 32-byte Ed25519 public key.
_ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
_ED25519_PUBKEY_LEN = 32
_ED25519_SIG_LEN = 64
_FRACTIONAL_RE = re.compile(r"(\.\d{6})\d+")


class LicenseVerificationError(ValueError):
    """Raised when a signed license envelope or archive signature is invalid."""


def parse_utc_timestamp(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC ``datetime``."""
    if not isinstance(raw, str) or not raw.strip():
        raise LicenseVerificationError("Timestamp must be a non-empty string")
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    # .NET's round-trip "O" format emits 7 fractional digits; truncate to microseconds.
    text = _FRACTIONAL_RE.sub(r"\1", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise LicenseVerificationError(f"Invalid ISO-8601 timestamp: {raw}") from error
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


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
    expires_at: str | None = None
    license_type: str | None = None

    @property
    def short_device_id(self) -> str:
        """Return the 8-character short Device ID shown in aosver and MyLicenses."""
        return self.hw_fingerprint_hash[:8].upper()

    @property
    def expires_at_dt(self) -> datetime | None:
        if not self.expires_at:
            return None
        return parse_utc_timestamp(self.expires_at)

    @property
    def is_preview(self) -> bool:
        if self.license_type is not None:
            return self.license_type.strip().lower() == "preview"
        return self.schema_version == PREVIEW_SCHEMA_VERSION

    def is_expired(self, now: datetime | None = None) -> bool:
        exp = self.expires_at_dt
        if exp is None:
            return False
        current = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
        return current >= exp

    def is_permanent_display(self, now: datetime | None = None) -> bool:
        """Show as permanent when no expiry exists or expiry is >30 years away."""
        exp = self.expires_at_dt
        if exp is None:
            return True
        current = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
        return (exp - current) > timedelta(days=PERMANENT_DISPLAY_THRESHOLD_DAYS)

    def remaining_days(self, now: datetime | None = None) -> int | None:
        exp = self.expires_at_dt
        if exp is None:
            return None
        current = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
        delta_seconds = (exp - current).total_seconds()
        if delta_seconds <= 0:
            return 0
        return int(math.ceil(delta_seconds / 86400.0))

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
    if isinstance(schema_version, bool) or schema_version not in SUPPORTED_SCHEMA_VERSIONS:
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

    raw_expires_at = payload.get("expires_at")
    expires_at: str | None = None
    if schema_version == PREVIEW_SCHEMA_VERSION:
        if not isinstance(raw_expires_at, str) or not raw_expires_at.strip():
            raise LicenseVerificationError("Missing required license field: expires_at")
        parse_utc_timestamp(raw_expires_at)
        expires_at = raw_expires_at.strip()
    elif raw_expires_at is not None:
        if not isinstance(raw_expires_at, str) or not raw_expires_at.strip():
            raise LicenseVerificationError("Invalid license field: expires_at")
        parse_utc_timestamp(raw_expires_at)
        expires_at = raw_expires_at.strip()

    raw_license_type = payload.get("license_type")
    license_type: str | None = None
    if raw_license_type is not None:
        if not isinstance(raw_license_type, str) or not raw_license_type.strip():
            raise LicenseVerificationError("Invalid license field: license_type")
        license_type = raw_license_type.strip()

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
        expires_at=expires_at,
        license_type=license_type,
    )
