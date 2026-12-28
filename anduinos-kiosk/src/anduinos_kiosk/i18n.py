"""Gettext localization helper for anduinos-kiosk."""

from __future__ import annotations

import gettext
from pathlib import Path

from . import GETTEXT_DOMAIN

_LOCAL_LOCALE_DIR = Path(__file__).resolve().parents[2] / "locale"
_SYSTEM_LOCALE_DIR = Path("/usr/share/locale")


def _resolve_locale_dir() -> str | None:
    if _LOCAL_LOCALE_DIR.is_dir():
        return str(_LOCAL_LOCALE_DIR)
    if _SYSTEM_LOCALE_DIR.is_dir():
        return str(_SYSTEM_LOCALE_DIR)
    return None


try:
    _translation: gettext.NullTranslations = gettext.translation(
        GETTEXT_DOMAIN,
        localedir=_resolve_locale_dir(),
        fallback=True,
    )
except OSError:
    _translation = gettext.NullTranslations()


def _(message: str) -> str:
    return _translation.gettext(message)


def N_(message: str) -> str:
    """No-op marker so xgettext extracts constant strings translated later via _()."""
    return message
