"""Localization helpers for anduinos-deb-installer (29 official AnduinOS languages)."""

from __future__ import annotations

import gettext
import locale
import os
import pathlib

TEXTDOMAIN = "anduinos-deb-installer"
SYSTEM_LOCALE_DIR = "/usr/share/locale"
LOCALE_DIR = SYSTEM_LOCALE_DIR

_translator: gettext.NullTranslations = gettext.NullTranslations()


def _resolve_locale_dir(locale_dir: str | pathlib.Path | None = None) -> str:
    if locale_dir is not None:
        return str(locale_dir)
    source_locale = pathlib.Path(__file__).resolve().parents[2] / "locale"
    sys_dir = pathlib.Path(SYSTEM_LOCALE_DIR)
    if (sys_dir / "zh_CN" / "LC_MESSAGES" / f"{TEXTDOMAIN}.mo").is_file():
        return SYSTEM_LOCALE_DIR
    if source_locale.is_dir():
        return str(source_locale)
    return SYSTEM_LOCALE_DIR


def detect_locale_tag(env: dict[str, str] | None = None) -> str:
    """Return the active normalized locale tag (e.g. 'zh_CN', 'de_DE', 'en_US')."""
    source = os.environ if env is None else env
    raw = ""
    for key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        val = (source.get(key) or "").strip()
        if not val:
            continue
        if key == "LANGUAGE":
            val = val.split(":", 1)[0].strip()
        if val and val.upper() not in ("C", "POSIX", "C.UTF-8", "C.UTF8"):
            raw = val
            break
    if not raw and env is None:
        try:
            raw = locale.getlocale()[0] or ""
        except Exception:
            raw = ""
    if not raw:
        return "en_US"
    raw = raw.split(".", 1)[0].split("@", 1)[0].strip()
    if raw.upper() in ("", "C", "POSIX"):
        return "en_US"
    return raw.replace("-", "_")


def _gettext_languages_for_tag(tag: str) -> list[str]:
    norm = (tag or "").strip().replace("-", "_")
    low = norm.lower()
    if not norm or low in ("c", "posix", "en", "en_us"):
        return []
    out: list[str] = [norm]
    if low == "zh_sg":
        out.append("zh_CN")
    elif low == "zh_mo":
        out.extend(["zh_HK", "zh_TW"])
    elif "_" in norm:
        base = norm.split("_", 1)[0]
        if base != "zh":
            out.append(base)
    return list(dict.fromkeys(out))


def reload_translations(
    locale_tag: str | None = None,
    locale_dir: str | pathlib.Path | None = None,
) -> gettext.NullTranslations:
    """Load/reload the active gettext catalog (safe for runtime switches and tests)."""
    global _translator, LOCALE_DIR
    LOCALE_DIR = _resolve_locale_dir(locale_dir)
    try:
        locale.bindtextdomain(TEXTDOMAIN, LOCALE_DIR)
    except Exception:
        pass
    tag = detect_locale_tag() if locale_tag is None else locale_tag
    langs = _gettext_languages_for_tag(tag)
    if not langs:
        _translator = gettext.NullTranslations()
    else:
        _translator = gettext.translation(TEXTDOMAIN, LOCALE_DIR, languages=langs, fallback=True)
    return _translator


def _(message: str) -> str:
    return _translator.gettext(message)


reload_translations()
