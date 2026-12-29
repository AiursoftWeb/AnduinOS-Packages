"""29-language gettext localization helpers for `anduinos-system-updater`."""

from __future__ import annotations

import gettext
import locale
import os
import pathlib

DOMAIN = "anduinos-system-updater"
_TRANSLATION: gettext.NullTranslations = gettext.NullTranslations()


def detect_locale_tag() -> str:
    """Detect active POSIX locale tag (`LANGUAGE` > `LC_ALL` > `LC_MESSAGES` > `LANG`)."""
    for env_key in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        raw = (os.environ.get(env_key) or "").strip()
        if not raw:
            continue
        first = raw.split(":", 1)[0].strip()
        if first and first.upper() not in ("C", "POSIX", "C.UTF-8", "C.UTF8"):
            return first.split(".", 1)[0].split("@", 1)[0]
    try:
        loc = locale.getlocale()[0] or ""
        if loc and loc.upper() not in ("C", "POSIX"):
            return loc
    except Exception:
        pass
    return "en_US"


def locale_preference_chain(locale_tag: str) -> list[str]:
    """Expand a locale tag like `zh_HK` or `ar_EG` into fallback candidates."""
    cleaned = (locale_tag or "").strip().replace("-", "_")
    if not cleaned or cleaned.upper() in ("C", "POSIX", "EN", "EN_US"):
        return []
    parts = cleaned.split("_")
    chain: list[str] = [cleaned]
    if len(parts) > 1 and parts[0]:
        chain.append(parts[0])
    return chain


def _default_locale_dirs() -> list[pathlib.Path]:
    pkg_root = pathlib.Path(__file__).resolve().parents[2]
    return [pkg_root / "locale", pathlib.Path("/usr/share/locale")]


def reload_translations(
    *,
    locale_tag: str | None = None,
    locale_dir: str | pathlib.Path | None = None,
) -> None:
    """Reload gettext catalog for the requested (or active environment) locale."""
    global _TRANSLATION
    tag = locale_tag if locale_tag is not None else detect_locale_tag()
    candidates = locale_preference_chain(tag)
    if not candidates:
        _TRANSLATION = gettext.NullTranslations()
        return

    search_dirs = [pathlib.Path(locale_dir)] if locale_dir is not None else _default_locale_dirs()
    for base in search_dirs:
        if not base.is_dir():
            continue
        try:
            trans = gettext.translation(DOMAIN, localedir=str(base), languages=candidates, fallback=False)
            _TRANSLATION = trans
            return
        except OSError:
            continue
    _TRANSLATION = gettext.NullTranslations()


def _(message: str) -> str:
    return _TRANSLATION.gettext(message)


def N_(message: str) -> str:
    """Mark a string literal for xgettext extraction without translating at import time."""
    return message


reload_translations()
