"""Gettext localization helper for anduinos-about and aosver."""

from __future__ import annotations

import gettext
from pathlib import Path

DOMAIN = "anduinos-about"
_SYSTEM_LOCALE_DIR = Path("/usr/share/locale")
_REPO_LOCALE_DIR = Path(__file__).resolve().parents[2] / "locale"


def _locale_dir() -> str | None:
    if _REPO_LOCALE_DIR.is_dir():
        return str(_REPO_LOCALE_DIR)
    if _SYSTEM_LOCALE_DIR.is_dir():
        return str(_SYSTEM_LOCALE_DIR)
    return None


def _translation() -> gettext.NullTranslations:
    localedir = _locale_dir()
    if localedir is None:
        return gettext.NullTranslations()
    return gettext.translation(DOMAIN, localedir=localedir, fallback=True)


def _(message: str) -> str:
    """Translate ``message`` using the active system locale."""
    return _translation().gettext(message)


def ngettext(singular: str, plural: str, n: int) -> str:
    """Translate a pluralized message using the active system locale."""
    return _translation().ngettext(singular, plural, n)


def N_(message: str) -> str:
    """Mark a string for extraction without translating immediately."""
    return message
