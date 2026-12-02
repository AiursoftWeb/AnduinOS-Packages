"""Wire, archive, and cryptographic constants for AnduinOS Pro licensing.

These constants match ``Aiursoft.LicenseServer`` byte-for-byte.
"""

from __future__ import annotations

from pathlib import Path

DEFAULT_SERVER_URL = "https://licenses.anduinos.com"
PURCHASE_URL = "https://www.anduinos.com/pro"
PORTAL_URL = "https://licenses.anduinos.com"

# Cloudflare blocks Python's default urllib User-Agent on licenses.anduinos.com.
USER_AGENT = "AnduinOS-LicenseClient/1.0"

PRODUCT_EDITION = "anduinos-pro-2"
HASH_DOMAIN_PREFIX = "AnduinOS-Pro-2:"
ARCHIVE_SIG_VERSION = "v1"
SCHEMA_VERSION = 1

SYSTEM_LICENSE_PATH = Path("/etc/anduinos/license.json")
DEFAULT_ARCHIVE_DIR = Path("/usr/share/anduinos-license")
ARCHIVE_FILENAME = "licenses.bin"
ARCHIVE_SIG_FILENAME = "licenses.bin.sig"
ARCHIVE_RECORD_SIZE = 8
ARCHIVE_EXPECTED_COUNT = 2_097_152
ARCHIVE_EXPECTED_SIZE = ARCHIVE_EXPECTED_COUNT * ARCHIVE_RECORD_SIZE

# Pinned Ed25519 verifying keys (raw 32-byte keys encoded in standard base64).
# Source of truth: https://licenses.anduinos.com/archive/pro-public.key
PINNED_PUBLIC_KEYS: dict[str, str] = {
    "pro-2026-v1": "lW6YU7/bH14hFw0nTkq98eSPAoRXocxHbCuFNyNBzZQ=",
}

HARDWARE_PROBE_HELPER = "/usr/libexec/anduinos-license/hardware-probe"
LICENSE_INSTALL_HELPER = "/usr/libexec/anduinos-license/license-helper"

# Error codes that represent an explicit, authoritative server rejection.
# Installer flows MUST NEVER fall back to offline approval on these errors.
EXPLICIT_REJECTION_CODES: frozenset[str] = frozenset({
    "INVALID_CODE",
    "INVALID_REQUEST",
    "NOT_ISSUED",
    "REVOKED",
    "REFUNDED",
    "ACTIVE_LIMIT_REACHED",
    "LIFETIME_LIMIT_REACHED",
})
