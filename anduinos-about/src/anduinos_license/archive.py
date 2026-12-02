"""Offline ISO license archive (licenses.bin + licenses.bin.sig) lookup."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from .code import compute_hash64, try_normalize_code
from .crypto import verify_ed25519
from .protocol import (
    ARCHIVE_FILENAME,
    ARCHIVE_RECORD_SIZE,
    ARCHIVE_SIG_FILENAME,
    ARCHIVE_SIG_VERSION,
    DEFAULT_ARCHIVE_DIR,
    PINNED_PUBLIC_KEYS,
    PRODUCT_EDITION,
)

_VERIFIED_ARCHIVE_CACHE: dict[tuple[str, int, int, int, int], bool] = {}


@dataclass(frozen=True)
class ArchiveVerificationResult:
    valid: bool
    reason: str = ""
    total_codes: int = 0
    archive_sha256: str = ""
    key_id: str = ""


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def verify_archive_integrity(
    archive_dir: Path = DEFAULT_ARCHIVE_DIR,
    *,
    public_keys: dict[str, str] | None = None,
    expected_edition: str = PRODUCT_EDITION,
    openssl_bin: str = "openssl",
) -> ArchiveVerificationResult:
    """Verify ``licenses.bin`` and ``licenses.bin.sig`` against pinned Ed25519 keys."""
    bin_path = Path(archive_dir) / ARCHIVE_FILENAME
    sig_path = Path(archive_dir) / ARCHIVE_SIG_FILENAME
    if not bin_path.is_file() or bin_path.is_symlink():
        return ArchiveVerificationResult(False, "License archive file is missing")
    if not sig_path.is_file() or sig_path.is_symlink():
        return ArchiveVerificationResult(False, "License archive signature is missing")

    try:
        sig_doc = json.loads(sig_path.read_text(encoding="utf-8"))
    except Exception:
        return ArchiveVerificationResult(False, "License archive signature is unreadable")
    if not isinstance(sig_doc, dict):
        return ArchiveVerificationResult(False, "License archive signature has invalid structure")

    edition = sig_doc.get("product_edition")
    key_id = sig_doc.get("key_id")
    archive_sha256 = sig_doc.get("sha256") or sig_doc.get("archive_sha256")
    total_codes = sig_doc.get("total_codes")
    signature = sig_doc.get("signature")

    if edition != expected_edition:
        return ArchiveVerificationResult(False, "License archive edition mismatch")
    keys = public_keys if public_keys is not None else PINNED_PUBLIC_KEYS
    if not isinstance(key_id, str) or key_id not in keys:
        return ArchiveVerificationResult(False, "License archive uses an untrusted signing key")
    if not isinstance(archive_sha256, str) or len(archive_sha256) != 64:
        return ArchiveVerificationResult(False, "License archive checksum metadata is invalid")
    if not isinstance(total_codes, int) or isinstance(total_codes, bool) or total_codes <= 0:
        return ArchiveVerificationResult(False, "License archive count metadata is invalid")
    if not isinstance(signature, str) or not signature:
        return ArchiveVerificationResult(False, "License archive signature value is missing")

    bin_size = bin_path.stat().st_size
    if bin_size != total_codes * ARCHIVE_RECORD_SIZE:
        return ArchiveVerificationResult(False, "License archive size does not match metadata")

    actual_sha256 = _sha256_file(bin_path)
    if actual_sha256 != archive_sha256.lower():
        return ArchiveVerificationResult(False, "License archive checksum mismatch")

    signing_message = f"{edition}:{ARCHIVE_SIG_VERSION}:{actual_sha256}".encode("utf-8")
    if not verify_ed25519(
        signing_message,
        signature,
        keys[key_id],
        openssl_bin=openssl_bin,
    ):
        return ArchiveVerificationResult(False, "License archive signature verification failed")

    return ArchiveVerificationResult(
        valid=True,
        total_codes=total_codes,
        archive_sha256=actual_sha256,
        key_id=key_id,
    )


def _archive_is_verified(
    archive_dir: Path,
    *,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
) -> bool:
    bin_path = Path(archive_dir) / ARCHIVE_FILENAME
    sig_path = Path(archive_dir) / ARCHIVE_SIG_FILENAME
    try:
        bin_stat = bin_path.stat()
        sig_stat = sig_path.stat()
    except OSError:
        return False

    cache_key = (
        str(Path(archive_dir).resolve()),
        bin_stat.st_mtime_ns,
        bin_stat.st_size,
        sig_stat.st_mtime_ns,
        sig_stat.st_size,
    )
    if public_keys is None and openssl_bin == "openssl":
        cached = _VERIFIED_ARCHIVE_CACHE.get(cache_key)
        if cached is not None:
            return cached

    result = verify_archive_integrity(
        archive_dir,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
    )
    if public_keys is None and openssl_bin == "openssl":
        _VERIFIED_ARCHIVE_CACHE[cache_key] = result.valid
    return result.valid


def lookup_code_in_archive(
    code: str,
    *,
    archive_dir: Path = DEFAULT_ARCHIVE_DIR,
    verify_signature: bool = True,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
) -> bool | None:
    """Binary-search ``licenses.bin`` for ``code``.

    Returns:
        - ``True`` if ``code`` is present in a valid archive.
        - ``False`` if ``code`` has invalid format or is absent from a valid archive.
        - ``None`` if the archive is missing or fails signature verification.
    """
    normalized = try_normalize_code(code)
    if normalized is None:
        return False

    bin_path = Path(archive_dir) / ARCHIVE_FILENAME
    if verify_signature:
        if not _archive_is_verified(
            archive_dir,
            public_keys=public_keys,
            openssl_bin=openssl_bin,
        ):
            return None
    elif not bin_path.is_file() or bin_path.is_symlink():
        return None

    try:
        file_size = bin_path.stat().st_size
    except OSError:
        return None
    if file_size <= 0 or file_size % ARCHIVE_RECORD_SIZE != 0:
        return None

    target = compute_hash64(normalized)
    count = file_size // ARCHIVE_RECORD_SIZE
    low = 0
    high = count - 1
    with bin_path.open("rb") as stream:
        while low <= high:
            mid = (low + high) // 2
            stream.seek(mid * ARCHIVE_RECORD_SIZE)
            raw = stream.read(ARCHIVE_RECORD_SIZE)
            if len(raw) != ARCHIVE_RECORD_SIZE:
                return None
            value = int.from_bytes(raw, "big", signed=False)
            if value == target:
                return True
            if value < target:
                low = mid + 1
            else:
                high = mid - 1
    return False
