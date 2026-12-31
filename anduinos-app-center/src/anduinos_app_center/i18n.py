"""Localization and AppStream language preference helpers for anduinos-app-center."""

from __future__ import annotations

import gettext
import locale
import os
import pathlib
from collections.abc import Sequence

TEXTDOMAIN = "anduinos-app-center"
SYSTEM_LOCALE_DIR = "/usr/share/locale"
LOCALE_DIR = SYSTEM_LOCALE_DIR

_translator: gettext.NullTranslations = gettext.NullTranslations()


def _resolve_locale_dir(locale_dir: str | pathlib.Path | None = None) -> str:
    if locale_dir is not None:
        return str(locale_dir)
    # Prefer packaged system locale dir when installed, fall back to source-tree `locale/`
    source_locale = pathlib.Path(__file__).resolve().parents[2] / "locale"
    sys_dir = pathlib.Path(SYSTEM_LOCALE_DIR)
    if (sys_dir / "zh_CN" / "LC_MESSAGES" / f"{TEXTDOMAIN}.mo").is_file():
        return SYSTEM_LOCALE_DIR
    if source_locale.is_dir():
        return str(source_locale)
    return SYSTEM_LOCALE_DIR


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
    """Load/reload the active gettext catalog (safe for runtime switches and multi-locale tests)."""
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


def N_(message: str) -> str:
    """Mark a string literal for gettext extraction without eager translation."""
    return message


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
    # Strip encoding / modifier suffixes like '.UTF-8' or '@euro'
    raw = raw.split(".", 1)[0].split("@", 1)[0].strip()
    if raw.upper() in ("", "C", "POSIX"):
        return "en_US"
    return raw.replace("-", "_")


def locale_preference_chain(locale_tag: str | None = None) -> tuple[str, ...]:
    """Return ordered xml:lang preference tags (most specific -> generic -> default '')."""
    tag = (locale_tag or detect_locale_tag()).strip()
    norm = tag.replace("-", "_")
    lower = norm.lower()
    chain: list[str] = []

    def _add(candidate: str) -> None:
        c = candidate.lower()
        if c not in chain:
            chain.append(c)

    if lower and lower not in ("c", "posix", "en", "en_us"):
        _add(lower)
        _add(lower.replace("_", "-"))
        if lower in ("zh_cn", "zh_sg", "zh_hans"):
            for variant in ("zh_cn", "zh-cn", "zh_hans", "zh-hans", "zh"):
                _add(variant)
        elif lower in ("zh_tw", "zh_hk", "zh_mo", "zh_hant"):
            for variant in ("zh_tw", "zh-tw", "zh_hant", "zh-hant", "zh_hk", "zh-hk", "zh"):
                _add(variant)
        elif "_" in lower:
            _add(lower.split("_", 1)[0])
    elif lower.startswith("en_"):
        _add(lower)
        _add(lower.replace("_", "-"))
        _add("en")

    _add("")
    return tuple(chain)


def is_zh_locale(locale_tag: str | None = None) -> bool:
    tag = (locale_tag or detect_locale_tag()).lower()
    return tag.startswith("zh")


def rank_xml_lang(xml_lang: str, chain: Sequence[str]) -> int | None:
    """Return priority index (lower is better) for an xml:lang value, or None if unmatched."""
    key = (xml_lang or "").strip().lower()
    for idx, candidate in enumerate(chain):
        if key == candidate or key.replace("-", "_") == candidate:
            return idx
    return None


reload_translations()
