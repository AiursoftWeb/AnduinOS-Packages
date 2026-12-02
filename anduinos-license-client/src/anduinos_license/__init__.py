"""Shared AnduinOS Pro activation and offline verification toolkit."""

from .archive import (
    ArchiveVerificationResult,
    lookup_code_in_archive,
    verify_archive_integrity,
)
from .client import (
    ActivationOutcome,
    ActivationResult,
    activate_for_installer,
    activate_installed_system,
    activate_online,
)
from .code import (
    ALPHABET,
    CODE_LENGTH,
    code_suffix,
    compute_hash64,
    format_code,
    format_code_partial,
    normalize_code,
    try_normalize_code,
)
from .crypto import (
    LicenseEnvelope,
    LicenseVerificationError,
    verify_ed25519,
    verify_signed_license,
)
from .hardware import (
    HardwareIdentity,
    collect_hardware_identity_privileged,
    probe_hardware_identity,
)
from .protocol import (
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_SERVER_URL,
    PINNED_PUBLIC_KEYS,
    PORTAL_URL,
    PRODUCT_EDITION,
    PURCHASE_URL,
    SYSTEM_LICENSE_PATH,
)
from .state import (
    LicenseInstallError,
    LicenseStatus,
    install_license_privileged,
    is_system_licensed,
    read_system_license,
    write_verified_license,
)

__all__ = [
    "ALPHABET",
    "CODE_LENGTH",
    "DEFAULT_ARCHIVE_DIR",
    "DEFAULT_SERVER_URL",
    "PINNED_PUBLIC_KEYS",
    "PORTAL_URL",
    "PRODUCT_EDITION",
    "PURCHASE_URL",
    "SYSTEM_LICENSE_PATH",
    "ActivationOutcome",
    "ActivationResult",
    "ArchiveVerificationResult",
    "HardwareIdentity",
    "LicenseEnvelope",
    "LicenseInstallError",
    "LicenseStatus",
    "LicenseVerificationError",
    "activate_for_installer",
    "activate_installed_system",
    "activate_online",
    "code_suffix",
    "collect_hardware_identity_privileged",
    "compute_hash64",
    "format_code",
    "format_code_partial",
    "install_license_privileged",
    "is_system_licensed",
    "lookup_code_in_archive",
    "normalize_code",
    "probe_hardware_identity",
    "read_system_license",
    "try_normalize_code",
    "verify_archive_integrity",
    "verify_ed25519",
    "verify_signed_license",
    "write_verified_license",
]
