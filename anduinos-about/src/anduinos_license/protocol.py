"""Wire, archive, and cryptographic constants for AnduinOS Pro licensing.

These constants match ``Aiursoft.LicenseServer`` and
``architecture-blueprint-v1.md`` byte-for-byte.
"""

from __future__ import annotations

import json
from pathlib import Path

DEFAULT_SERVER_URL = "https://licenses.anduinos.com"
PURCHASE_URL = "https://www.anduinos.com/pro"
PORTAL_URL = "https://licenses.anduinos.com"
PORTAL_MY_LICENSES_URL = "https://licenses.anduinos.com/MyLicenses"
PORTAL_MY_SUPPORT_URL = "https://licenses.anduinos.com/MySupport"
OSS_URL = "https://github.com/AiursoftWeb/AnduinOS-2/blob/master/OSS.md"
SUPPORT_EMAIL = "leadership@aiursoft.com"

# Cloudflare blocks Python's default urllib User-Agent on licenses.anduinos.com.
USER_AGENT = "AnduinOS-LicenseClient/1.0"

PRODUCT_EDITION = "anduinos-pro-2"
HASH_DOMAIN_PREFIX = "AnduinOS-Pro-2:"
ARCHIVE_SIG_VERSION = "v1"
SCHEMA_VERSION = 1
PREVIEW_SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS: frozenset[int] = frozenset({
    SCHEMA_VERSION,
    PREVIEW_SCHEMA_VERSION,
})
PERMANENT_DISPLAY_THRESHOLD_DAYS = 30 * 365

# Static files in /etc/anduinos/ (0755 root:root) — zero daemon, zero boot service.
SYSTEM_ETC_DIR = Path("/etc/anduinos")
PRO_EDITION_MARKER_NAME = "pro-edition"
UNSIGNED_LICENSE_NAME = "license-unsigned.bin"
SIGNED_LICENSE_NAME = "license-signed.json"

PRO_EDITION_MARKER_PATH = SYSTEM_ETC_DIR / PRO_EDITION_MARKER_NAME
UNSIGNED_LICENSE_PATH = SYSTEM_ETC_DIR / UNSIGNED_LICENSE_NAME
SIGNED_LICENSE_PATH = SYSTEM_ETC_DIR / SIGNED_LICENSE_NAME
# Compatibility alias pointing to the signed offline license envelope.
SYSTEM_LICENSE_PATH = SIGNED_LICENSE_PATH

PRO_PUBLIC_KEY_PATH = Path("/usr/share/anduinos/pro-public.key")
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
PRO_PACKAGE_INSTALL_HELPER = "/usr/libexec/anduinos-license/pro-package-helper"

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
    "PREVIEW_ENDED",
    "PREVIEW_ALREADY_USED",
})


def load_pinned_public_keys(
    key_path: Path = PRO_PUBLIC_KEY_PATH,
) -> dict[str, str]:
    """Load pinned Ed25519 verifying keys from disk with built-in fallback.

    Supports both multi-key JSON maps (``{"pro-2026-v1": "<base64>"}``) and
    single-key ``{"key_id": ..., "public_key": ...}`` payloads for smooth key
    rotation without breaking previously activated offline machines.
    """
    keys = dict(PINNED_PUBLIC_KEYS)
    try:
        path = Path(key_path)
        if not path.is_file() or path.is_symlink():
            return keys
        raw = path.read_text(encoding="utf-8")
        if len(raw) > 16384:
            return keys
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            if (
                isinstance(parsed.get("key_id"), str)
                and isinstance(parsed.get("public_key"), str)
            ):
                keys[parsed["key_id"]] = parsed["public_key"]
            else:
                for key_id, value in parsed.items():
                    if isinstance(key_id, str) and isinstance(value, str) and value.strip():
                        keys[key_id] = value.strip()
    except (OSError, ValueError):
        pass
    return keys
