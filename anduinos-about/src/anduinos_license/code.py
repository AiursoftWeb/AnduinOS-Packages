"""Crockford Base32 activation code parsing, formatting, and offline hashing.

Matches ``LicenseCodeFormatter`` in ``Aiursoft.LicenseServer`` byte-for-byte.
"""

from __future__ import annotations

import hashlib

from .protocol import HASH_DOMAIN_PREFIX

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ALPHABET_SET = frozenset(ALPHABET)
CODE_LENGTH = 20
GROUP_SIZE = 5

_CHAR_MAP = {
    "I": "1",
    "L": "1",
    "O": "0",
}


def normalize_code(raw: str) -> str:
    """Normalize a user-entered code to 20 uppercase Crockford Base32 chars.

    Strips hyphens and whitespace, uppercases, maps ``I``/``L`` to ``1`` and
    ``O`` to ``0``. Raises ``ValueError`` if the result is not exactly 20 valid
    Crockford Base32 characters.
    """
    if not isinstance(raw, str):
        raise ValueError("Activation code must be a string")
    chars: list[str] = []
    for ch in raw:
        if ch in ("-", " ", "\t", "\r", "\n"):
            continue
        upper = ch.upper()
        mapped = _CHAR_MAP.get(upper, upper)
        if mapped not in ALPHABET_SET:
            raise ValueError("Activation code contains an invalid character")
        chars.append(mapped)
    if len(chars) != CODE_LENGTH:
        raise ValueError(
            f"Activation code must contain exactly {CODE_LENGTH} characters"
        )
    return "".join(chars)


def try_normalize_code(raw: str) -> str | None:
    """Return the normalized 20-character code, or ``None`` if invalid."""
    try:
        return normalize_code(raw)
    except ValueError:
        return None


def format_code(raw_or_normalized: str) -> str:
    """Format a valid activation code as ``XXXXX-XXXXX-XXXXX-XXXXX``."""
    normalized = normalize_code(raw_or_normalized)
    return "-".join(
        normalized[i : i + GROUP_SIZE]
        for i in range(0, CODE_LENGTH, GROUP_SIZE)
    )


def format_code_partial(raw: str) -> str:
    """Format in-progress user input cleanly with automatic hyphens.

    Keeps only valid Crockford characters (applying ``I``/``L``->``1`` and
    ``O``->``0``), truncates to 20 characters, and groups by 5 with hyphens.
    """
    if not isinstance(raw, str):
        return ""
    chars: list[str] = []
    for ch in raw:
        upper = ch.upper()
        mapped = _CHAR_MAP.get(upper, upper)
        if mapped in ALPHABET_SET:
            chars.append(mapped)
            if len(chars) == CODE_LENGTH:
                break
    cleaned = "".join(chars)
    return "-".join(
        cleaned[i : i + GROUP_SIZE]
        for i in range(0, len(cleaned), GROUP_SIZE)
    )


def code_suffix(raw_or_normalized: str) -> str:
    """Return the last 4 characters of a valid activation code."""
    return normalize_code(raw_or_normalized)[-4:]


def count_code_chars(raw: str) -> int:
    """Count non-separator characters in a raw user-entered activation code."""
    if not isinstance(raw, str):
        return 0
    return sum(1 for ch in raw if ch not in ("-", " ", "\t", "\r", "\n"))


def compute_hash64(raw_or_normalized: str) -> int:
    """Compute the 64-bit unsigned offline lookup hash matching the server.

    Formula: ``uint64_be(SHA256(UTF8("AnduinOS-Pro-2:" + normalized))[24:32])``
    """
    normalized = normalize_code(raw_or_normalized)
    digest = hashlib.sha256(
        (HASH_DOMAIN_PREFIX + normalized).encode("utf-8")
    ).digest()
    return int.from_bytes(digest[24:32], "big", signed=False)
