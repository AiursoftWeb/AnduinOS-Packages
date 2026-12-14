"""4-state static file persistence and dual-layer offline verification.

Static files under ``/etc/anduinos/`` (directory mode ``0755 root:root``):
- ``pro-edition`` (``0644``): marks a Pro installation or in-place upgrade.
- ``license-unsigned.bin`` (``0600 root:root``): saved plaintext activation
  code from an offline Pro install or end-of-install network fallback; deleted
  immediately once online activation succeeds.
- ``license-signed.json`` (``0644``): permanent Ed25519-signed offline license.

Zero daemon, zero boot service, zero setuid binary, zero ``/run`` cache.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import json
import os
from pathlib import Path
import stat as stat_module
import subprocess
import tempfile

from .code import try_normalize_code
from .crypto import LicenseEnvelope, LicenseVerificationError, verify_signed_license
from .hardware import (
    collect_board_model_identity,
    collect_hardware_identity_privileged,
)
from .protocol import (
    LICENSE_INSTALL_HELPER,
    PRO_EDITION_MARKER_NAME,
    PRODUCT_EDITION,
    SIGNED_LICENSE_NAME,
    SIGNED_LICENSE_PATH,
    SYSTEM_ETC_DIR,
    UNSIGNED_LICENSE_NAME,
)


class LicenseInstallError(RuntimeError):
    """Raised when installing or updating local license files fails or is cancelled."""

    def __init__(self, message: str, *, cancelled: bool = False):
        super().__init__(message)
        self.cancelled = cancelled


class SystemLicenseState(str, Enum):
    """The 4 canonical local states from ``architecture-blueprint-v1.md`` §4."""

    COMMUNITY = "community"
    PRO_OFFLINE_UNSIGNED = "pro-offline-unsigned"
    PRO_UNACTIVATED = "pro-unactivated"
    PRO_ACTIVATED = "pro-activated"


@dataclass(frozen=True)
class LicenseStatus:
    """Result of inspecting ``/etc/anduinos/`` offline without ever raising."""

    state: SystemLicenseState
    licensed: bool
    is_pro_edition: bool
    has_saved_code: bool = False
    envelope: LicenseEnvelope | None = None
    error: str | None = None
    hardware_mismatch: bool = False

    @property
    def short_device_id(self) -> str | None:
        if self.envelope is None:
            return None
        return self.envelope.short_device_id


def _is_regular_non_symlink(path: Path) -> bool:
    """Return True if ``path`` exists as a regular file and is not a symlink.

    Uses ``os.lstat`` so ``0600 root:root`` files inside ``0755 /etc/anduinos``
    are accurately detected by unprivileged users without opening them.
    """
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat_module.S_ISREG(st.st_mode)


def _resolve_etc_paths(path: Path) -> tuple[Path, Path, Path, Path]:
    """Return ``(etc_dir, marker_path, unsigned_path, signed_path)``."""
    target = Path(path)
    if target.suffix == ".json":
        etc_dir = target.parent
        signed_path = target
    else:
        etc_dir = target
        signed_path = etc_dir / SIGNED_LICENSE_NAME
    return (
        etc_dir,
        etc_dir / PRO_EDITION_MARKER_NAME,
        etc_dir / UNSIGNED_LICENSE_NAME,
        signed_path,
    )


def read_system_license(
    path: Path = SYSTEM_ETC_DIR,
    *,
    require_exact_hardware: bool = False,
    verify_board_model: bool = True,
    board_model_hash: str | None = None,
    hw_fingerprint_hash: str | None = None,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
    now: datetime | None = None,
) -> LicenseStatus:
    """Inspect ``/etc/anduinos/`` offline and classify into the 4 canonical states.

    - Layer 1 (default, unprivileged): verifies Ed25519 signature,
      ``product_edition``, and world-readable (``0444``) ``board_model_hash``.
      NEVER spawns ``pkexec`` or touches the network.
    - Layer 2 (``require_exact_hardware=True``, root helpers): additionally
      recomputes and verifies exact ``hw_fingerprint_hash`` 100% offline.

    Never raises and never blocks OS boot or LUKS decryption.
    """
    _etc_dir, marker_path, unsigned_path, signed_path = _resolve_etc_paths(path)
    marker_exists = _is_regular_non_symlink(marker_path)
    unsigned_exists = _is_regular_non_symlink(unsigned_path)
    signed_exists = _is_regular_non_symlink(signed_path)

    error_detail: str | None = None
    hardware_mismatch = False

    if signed_exists:
        try:
            raw = signed_path.read_text(encoding="utf-8")
            if len(raw) > 16384:
                raise LicenseVerificationError("License file exceeds maximum size")
            data = json.loads(raw)
            envelope = verify_signed_license(
                data,
                public_keys=public_keys,
                openssl_bin=openssl_bin,
            )

            # Check expiration before hardware checks so an expired time-limited
            # license always returns cleanly to COMMUNITY even after hardware swaps.
            if envelope.is_expired(now=now):
                if unsigned_exists:
                    return LicenseStatus(
                        state=SystemLicenseState.PRO_OFFLINE_UNSIGNED,
                        licensed=False,
                        is_pro_edition=True,
                        has_saved_code=True,
                        envelope=None,
                        error="License has expired",
                        hardware_mismatch=False,
                    )
                return LicenseStatus(
                    state=SystemLicenseState.COMMUNITY,
                    licensed=False,
                    is_pro_edition=False,
                    has_saved_code=False,
                    envelope=None,
                    error=None,
                    hardware_mismatch=False,
                )

            if verify_board_model:
                local_board_hash = (
                    board_model_hash
                    if board_model_hash is not None
                    else collect_board_model_identity().board_model_hash
                )
                if envelope.board_model_hash.lower() != local_board_hash.lower():
                    hardware_mismatch = True
                    raise LicenseVerificationError("Motherboard model does not match license")

            if require_exact_hardware:
                local_hw_hash = (
                    hw_fingerprint_hash
                    if hw_fingerprint_hash is not None
                    else collect_hardware_identity_privileged().hw_fingerprint_hash
                )
                if envelope.hw_fingerprint_hash.lower() != local_hw_hash.lower():
                    hardware_mismatch = True
                    raise LicenseVerificationError("Hardware fingerprint does not match license")

            return LicenseStatus(
                state=SystemLicenseState.PRO_ACTIVATED,
                licensed=True,
                is_pro_edition=True,
                has_saved_code=unsigned_exists,
                envelope=envelope,
                error=None,
                hardware_mismatch=False,
            )
        except (OSError, ValueError, LicenseVerificationError) as error:
            error_detail = str(error)

    if unsigned_exists:
        return LicenseStatus(
            state=SystemLicenseState.PRO_OFFLINE_UNSIGNED,
            licensed=False,
            is_pro_edition=True,
            has_saved_code=True,
            envelope=None,
            error=error_detail,
            hardware_mismatch=hardware_mismatch,
        )

    if marker_exists or signed_exists:
        return LicenseStatus(
            state=SystemLicenseState.PRO_UNACTIVATED,
            licensed=False,
            is_pro_edition=True,
            has_saved_code=False,
            envelope=None,
            error=error_detail,
            hardware_mismatch=hardware_mismatch,
        )

    return LicenseStatus(
        state=SystemLicenseState.COMMUNITY,
        licensed=False,
        is_pro_edition=False,
        has_saved_code=False,
        envelope=None,
        error=None,
        hardware_mismatch=False,
    )


def is_system_licensed(
    path: Path = SYSTEM_ETC_DIR,
    *,
    require_exact_hardware: bool = False,
    verify_board_model: bool = True,
    board_model_hash: str | None = None,
    hw_fingerprint_hash: str | None = None,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
    now: datetime | None = None,
) -> bool:
    """Return ``True`` if the local system is in State 4 (Pro · Activated)."""
    return read_system_license(
        path,
        require_exact_hardware=require_exact_hardware,
        verify_board_model=verify_board_model,
        board_model_hash=board_model_hash,
        hw_fingerprint_hash=hw_fingerprint_hash,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
        now=now,
    ).licensed


def _ensure_etc_dir(etc_dir: Path) -> Path:
    parent = Path(etc_dir)
    if parent.is_symlink():
        raise LicenseInstallError("Refusing to write license through a symlink directory")
    parent.mkdir(parents=True, exist_ok=True)
    os.chmod(parent, 0o755)
    return parent


def _atomic_write_text(destination: Path, content: str, mode: int) -> None:
    parent = _ensure_etc_dir(destination.parent)
    if destination.is_symlink():
        raise LicenseInstallError(f"Refusing to overwrite symlink: {destination.name}")
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{destination.name}-",
        suffix=".tmp",
        dir=str(parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, destination)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_pro_edition_marker(etc_dir: Path = SYSTEM_ETC_DIR) -> Path:
    """Write ``/etc/anduinos/pro-edition`` (mode ``0644``)."""
    marker_path = Path(etc_dir) / PRO_EDITION_MARKER_NAME
    _atomic_write_text(marker_path, f"{PRODUCT_EDITION}\n", 0o644)
    return marker_path


def write_unsigned_license(
    code: str,
    etc_dir: Path = SYSTEM_ETC_DIR,
) -> Path:
    """Write ``pro-edition`` (``0644``) and ``license-unsigned.bin`` (``0600``).

    Used when Pro is installed offline or when end-of-install online activation
    cannot reach ``licenses.anduinos.com`` so State 2 allows one-click online
    activation inside ``aosver`` after reboot.
    """
    normalized = try_normalize_code(code)
    if normalized is None:
        raise LicenseInstallError("Invalid activation code format")
    write_pro_edition_marker(etc_dir)
    unsigned_path = Path(etc_dir) / UNSIGNED_LICENSE_NAME
    _atomic_write_text(unsigned_path, normalized + "\n", 0o600)
    return unsigned_path


def read_unsigned_license(etc_dir: Path = SYSTEM_ETC_DIR) -> str | None:
    """Read and normalize ``/etc/anduinos/license-unsigned.bin`` (root only)."""
    unsigned_path = Path(etc_dir) / UNSIGNED_LICENSE_NAME
    if not _is_regular_non_symlink(unsigned_path):
        return None
    try:
        raw = unsigned_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return try_normalize_code(raw)


def remove_unsigned_license(etc_dir: Path = SYSTEM_ETC_DIR) -> None:
    """Delete ``/etc/anduinos/license-unsigned.bin`` after successful activation."""
    unsigned_path = Path(etc_dir) / UNSIGNED_LICENSE_NAME
    try:
        if unsigned_path.is_symlink() or unsigned_path.exists():
            unsigned_path.unlink()
    except OSError:
        pass


def write_verified_license(
    envelope: dict[str, object],
    target_path: Path = SIGNED_LICENSE_PATH,
    *,
    remove_unsigned: bool = True,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
) -> LicenseEnvelope:
    """Verify ``envelope`` with pinned keys, then atomically write ``license-signed.json``.

    Also ensures ``pro-edition`` (``0644``) exists and removes any obsolete
    ``license-unsigned.bin`` once activation is persisted.
    """
    verified = verify_signed_license(
        envelope,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
    )
    if verified.is_expired():
        raise LicenseVerificationError("License has already expired")
    destination = Path(target_path)
    if destination.suffix != ".json":
        destination = destination / SIGNED_LICENSE_NAME
    etc_dir = destination.parent
    write_pro_edition_marker(etc_dir)
    serialized = json.dumps(verified.to_dict(), indent=2, sort_keys=True) + "\n"
    _atomic_write_text(destination, serialized, 0o644)
    if remove_unsigned:
        remove_unsigned_license(etc_dir)
    return verified


def install_license_privileged(
    envelope: dict[str, object],
    *,
    helper_path: str = LICENSE_INSTALL_HELPER,
    target_path: Path = SIGNED_LICENSE_PATH,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
) -> LicenseEnvelope:
    """Persist a verified license to ``/etc/anduinos/license-signed.json`` via Polkit helper."""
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
