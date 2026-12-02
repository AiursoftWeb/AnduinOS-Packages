"""System license file persistence and offline verification."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import tempfile

from .crypto import LicenseEnvelope, LicenseVerificationError, verify_signed_license
from .protocol import LICENSE_INSTALL_HELPER, SYSTEM_LICENSE_PATH


class LicenseInstallError(RuntimeError):
    """Raised when installing a verified license file fails or is cancelled."""

    def __init__(self, message: str, *, cancelled: bool = False):
        super().__init__(message)
        self.cancelled = cancelled


@dataclass(frozen=True)
class LicenseStatus:
    """Result of verifying the local system license file offline."""

    licensed: bool
    envelope: LicenseEnvelope | None = None
    error: str | None = None


def read_system_license(
    path: Path = SYSTEM_LICENSE_PATH,
    *,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
) -> LicenseStatus:
    """Verify ``/etc/anduinos/license.json`` offline without ever raising.

    A missing, malformed, or tampered license file never crashes the caller
    and never blocks OS boot or data access; it simply reports ``licensed=False``.
    """
    license_path = Path(path)
    try:
        if not license_path.exists() or license_path.is_symlink() or not license_path.is_file():
            return LicenseStatus(False, None, None)
        raw = license_path.read_text(encoding="utf-8")
        if len(raw) > 16384:
            return LicenseStatus(False, None, "License file exceeds maximum size")
        data = json.loads(raw)
        envelope = verify_signed_license(
            data,
            public_keys=public_keys,
            openssl_bin=openssl_bin,
        )
        return LicenseStatus(True, envelope, None)
    except (OSError, ValueError, LicenseVerificationError) as error:
        return LicenseStatus(False, None, str(error))


def is_system_licensed(
    path: Path = SYSTEM_LICENSE_PATH,
    *,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
) -> bool:
    """Return ``True`` if the local system holds a valid verified Pro license."""
    return read_system_license(
        path,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
    ).licensed


def write_verified_license(
    envelope: dict[str, object],
    target_path: Path = SYSTEM_LICENSE_PATH,
    *,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
) -> LicenseEnvelope:
    """Verify ``envelope`` with pinned keys, then atomically write mode ``0644``.

    Refuses to write any unsigned, tampered, or unrecognized license envelope,
    and refuses to follow symlinks at ``target_path`` or its immediate parent.
    """
    verified = verify_signed_license(
        envelope,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
    )
    destination = Path(target_path)
    parent = destination.parent
    if parent.is_symlink():
        raise LicenseInstallError("Refusing to write license through a symlink directory")
    parent.mkdir(parents=True, exist_ok=True)
    os.chmod(parent, 0o755)
    if destination.is_symlink():
        raise LicenseInstallError("Refusing to overwrite a symlink license file")

    serialized = json.dumps(verified.to_dict(), indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=".license-",
        suffix=".tmp",
        dir=str(parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, destination)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return verified


def install_license_privileged(
    envelope: dict[str, object],
    *,
    helper_path: str = LICENSE_INSTALL_HELPER,
    target_path: Path = SYSTEM_LICENSE_PATH,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
) -> LicenseEnvelope:
    """Persist a verified license to ``/etc/anduinos/license.json`` via Polkit helper."""
    verified = verify_signed_license(
        envelope,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
    )
    if os.geteuid() == 0:
        return write_verified_license(
            verified.to_dict(),
            target_path=target_path,
            public_keys=public_keys,
            openssl_bin=openssl_bin,
        )

    payload = json.dumps(verified.to_dict()) + "\n"
    try:
        result = subprocess.run(
            ["pkexec", helper_path, "install"],
            input=payload,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise LicenseInstallError(f"Could not start license helper: {error}") from error

    if result.returncode in (126, 127):
        raise LicenseInstallError(
            "Administrator authorization was cancelled.",
            cancelled=True,
        )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise LicenseInstallError(detail or "Could not save activation license.")
    return verified
