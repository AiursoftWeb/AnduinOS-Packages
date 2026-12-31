"""XKB keymap equivalence and layout-invariant recovery keys for GRUB unlock.

GRUB reads boot passphrases through the UEFI firmware's US-101 keyboard table.
Rather than shipping fragile pre-boot keyboard drivers, AnduinOS computes the
US-101 key-position equivalent of a user's passphrase for their XKB layout so
typing the familiar physical keys at boot unlocks the disk directly.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import secrets


# 17 lowercase letters that occupy identical unshifted physical key positions
# across all 24 default Latin/European/Turkish/Japanese/Korean XKB layouts:
# excludes a/q/w/z/y/m (layout swaps), i (Turkish dotless ı), l/o (visual
# ambiguity), digits (AZERTY requires Shift), and '-' (moves on de/fr/it/nordic).
# 48 characters -> log2(17^48) = 196.2 bits of entropy (> 192 bits).
RECOVERY_KEY_ALPHABET = "bcdefghjknprstuvx"
LEGACY_RECOVERY_KEY_RE = re.compile(r"^[0-9a-f]{48}$")
MODERN_RECOVERY_KEY_RE = re.compile(r"^[bcdefghjknprstuvx]{48}$")
ANY_RECOVERY_KEY_RE = re.compile(r"^(?:[0-9a-f]{48}|[bcdefghjknprstuvx]{48})$")

# Standard US-101 main typing area evdev+8 keycodes. Deliberately excludes
# keycode 94 (LSGT, ISO 102nd key '< >') because many UEFI firmwares drop HID 0x64.
MAIN_KEYCODES: tuple[int, ...] = (
    49,
    *range(10, 22),
    *range(24, 36),
    51,
    *range(38, 49),
    *range(52, 62),
    65,
)

_DEAD_KEYSYM_MIN = 0xFE50
_DEAD_KEYSYM_MAX = 0xFE9F
_KBD_ASSIGN_RE = re.compile(
    r"^\s*(?:export\s+)?(?P<key>XKBLAYOUT|XKBVARIANT)\s*=\s*"
    r"(?P<quote>['\"]?)(?P<value>[^'\"#]*?)(?P=quote)\s*(?:#.*)?$"
)


class _XkbRuleNames(ctypes.Structure):
    _fields_ = [
        ("rules", ctypes.c_char_p),
        ("model", ctypes.c_char_p),
        ("layout", ctypes.c_char_p),
        ("variant", ctypes.c_char_p),
        ("options", ctypes.c_char_p),
    ]


@dataclass(frozen=True)
class KeymapAnalysis:
    layout: str
    variant: str
    us_equivalent: str | None
    unmappable_chars: tuple[str, ...]
    needs_keymap_slot: bool


def generate_recovery_key() -> str:
    """Return a 48-character layout-invariant recovery key (196.2 bits entropy)."""
    return "".join(secrets.choice(RECOVERY_KEY_ALPHABET) for _ in range(48))


def _normalize_layout_variant(layout: str, variant: str = "") -> tuple[str, str]:
    raw_layout = (layout or "").split(",", 1)[0].strip()
    raw_variant = (variant or "").split(",", 1)[0].strip()
    if not raw_layout:
        return "us", ""
    return raw_layout, raw_variant


def format_layout_id(layout: str, variant: str = "") -> str:
    """Format a normalized XKB layout identifier such as 'de' or 'de(nodeadkeys)'."""
    norm_layout, norm_variant = _normalize_layout_variant(layout, variant)
    return f"{norm_layout}({norm_variant})" if norm_variant else norm_layout


def parse_layout_id(layout_id: str) -> tuple[str, str]:
    """Parse a formatted XKB layout identifier back into (layout, variant)."""
    text = (layout_id or "").strip()
    if not text:
        return "us", ""
    match = re.fullmatch(r"([A-Za-z0-9_+-]+)(?:\(([A-Za-z0-9_+-]*)\))?", text)
    if not match:
        return _normalize_layout_variant(text, "")
    return _normalize_layout_variant(match.group(1), match.group(2) or "")


def detect_system_xkb_layout(
    etc_default_keyboard: Path = Path("/etc/default/keyboard"),
) -> tuple[str, str]:
    """Read the primary system XKB (layout, variant) without executing shell code."""
    layout = ""
    variant = ""
    try:
        lines = etc_default_keyboard.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return "us", ""
    for line in lines:
        match = _KBD_ASSIGN_RE.fullmatch(line)
        if not match:
            continue
        if match.group("key") == "XKBLAYOUT":
            layout = match.group("value")
        elif match.group("key") == "XKBVARIANT":
            variant = match.group("value")
    return _normalize_layout_variant(layout, variant)


@lru_cache(maxsize=1)
def _load_xkbcommon() -> ctypes.CDLL:
    lib = ctypes.CDLL("libxkbcommon.so.0")
    lib.xkb_context_new.argtypes = [ctypes.c_int]
    lib.xkb_context_new.restype = ctypes.c_void_p
    lib.xkb_context_unref.argtypes = [ctypes.c_void_p]
    lib.xkb_context_unref.restype = None
    lib.xkb_keymap_new_from_names.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_XkbRuleNames),
        ctypes.c_int,
    ]
    lib.xkb_keymap_new_from_names.restype = ctypes.c_void_p
    lib.xkb_keymap_unref.argtypes = [ctypes.c_void_p]
    lib.xkb_keymap_unref.restype = None
    lib.xkb_state_new.argtypes = [ctypes.c_void_p]
    lib.xkb_state_new.restype = ctypes.c_void_p
    lib.xkb_state_unref.argtypes = [ctypes.c_void_p]
    lib.xkb_state_unref.restype = None
    lib.xkb_state_update_mask.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
    ]
    lib.xkb_state_update_mask.restype = ctypes.c_uint32
    lib.xkb_state_key_get_one_sym.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.xkb_state_key_get_one_sym.restype = ctypes.c_uint32
    lib.xkb_state_key_get_utf8.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_size_t,
    ]
    lib.xkb_state_key_get_utf8.restype = ctypes.c_int
    lib.xkb_keymap_mod_get_index.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.xkb_keymap_mod_get_index.restype = ctypes.c_uint32
    return lib


@lru_cache(maxsize=64)
def _build_layout_to_us_table(layout: str, variant: str) -> tuple[bool, tuple[tuple[str, str], ...]]:
    """Return (is_latin, ((user_char, us_char), ...)) for a normalized XKB layout.

    Non-Latin layouts (fewer than 18 unshifted ASCII lowercase letters, e.g. ru,
    ara, gr, ua, th) return (False, ()) so callers treat ASCII passphrases as
    direct US identity.
    """
    lib = _load_xkbcommon()
    ctx = lib.xkb_context_new(0)
    if not ctx:
        raise RuntimeError("Failed to initialize libxkbcommon context")
    keymap = None
    us_keymap = None
    state = None
    us_state = None
    try:
        names = _XkbRuleNames(
            b"evdev",
            b"pc105",
            layout.encode("utf-8"),
            variant.encode("utf-8"),
            b"",
        )
        us_names = _XkbRuleNames(b"evdev", b"pc105", b"us", b"", b"")
        keymap = lib.xkb_keymap_new_from_names(ctx, ctypes.byref(names), 0)
        if not keymap:
            raise ValueError(f"Unsupported XKB keyboard layout: {format_layout_id(layout, variant)}")
        us_keymap = lib.xkb_keymap_new_from_names(ctx, ctypes.byref(us_names), 0)
        if not us_keymap:
            raise RuntimeError("Failed to compile baseline US XKB keymap")
        state = lib.xkb_state_new(keymap)
        us_state = lib.xkb_state_new(us_keymap)
        if not state or not us_state:
            raise RuntimeError("Failed to allocate XKB keyboard state")

        shift_index = lib.xkb_keymap_mod_get_index(keymap, b"Shift")
        us_shift_index = lib.xkb_keymap_mod_get_index(us_keymap, b"Shift")
        shift_mask = 1 << shift_index if shift_index < 32 else 0
        us_shift_mask = 1 << us_shift_index if us_shift_index < 32 else 0

        def _read_ascii(xkb_state: int, keycode: int) -> str:
            sym = lib.xkb_state_key_get_one_sym(xkb_state, keycode)
            if sym == 0 or _DEAD_KEYSYM_MIN <= sym <= _DEAD_KEYSYM_MAX:
                return ""
            buf = ctypes.create_string_buffer(16)
            length = lib.xkb_state_key_get_utf8(xkb_state, keycode, buf, len(buf))
            if length <= 0:
                return ""
            text = buf.value.decode("utf-8", errors="ignore")
            if len(text) == 1 and 0x20 <= ord(text) <= 0x7E:
                return text
            return ""

        unshifted_lower = 0
        mapping: dict[str, str] = {}
        for shifted in (0, 1):
            lib.xkb_state_update_mask(state, shift_mask if shifted else 0, 0, 0, 0, 0, 0)
            lib.xkb_state_update_mask(us_state, us_shift_mask if shifted else 0, 0, 0, 0, 0, 0)
            for keycode in MAIN_KEYCODES:
                user_char = _read_ascii(state, keycode)
                us_char = _read_ascii(us_state, keycode)
                if not shifted and "a" <= user_char <= "z":
                    unshifted_lower += 1
                if user_char and us_char and user_char not in mapping:
                    mapping[user_char] = us_char

        if unshifted_lower < 18:
            return False, ()
        return True, tuple(mapping.items())
    finally:
        if state:
            lib.xkb_state_unref(state)
        if us_state:
            lib.xkb_state_unref(us_state)
        if keymap:
            lib.xkb_keymap_unref(keymap)
        if us_keymap:
            lib.xkb_keymap_unref(us_keymap)
        lib.xkb_context_unref(ctx)


def layout_differs_from_us(layout: str, variant: str = "") -> bool:
    """Return True iff the normalized layout is Latin and differs from US-101."""
    norm_layout, norm_variant = _normalize_layout_variant(layout, variant)
    if norm_layout == "us" and not norm_variant:
        return False
    is_latin, pairs = _build_layout_to_us_table(norm_layout, norm_variant)
    if not is_latin:
        return False
    return any(user_char != us_char for user_char, us_char in pairs)


def inspect_passphrase_keymap(
    passphrase: str,
    layout: str,
    variant: str = "",
) -> KeymapAnalysis:
    """Analyze how passphrase maps between (layout, variant) and UEFI US-101."""
    norm_layout, norm_variant = _normalize_layout_variant(layout, variant)
    is_latin, pairs = _build_layout_to_us_table(norm_layout, norm_variant)
    if not is_latin:
        return KeymapAnalysis(
            layout=norm_layout,
            variant=norm_variant,
            us_equivalent=passphrase,
            unmappable_chars=(),
            needs_keymap_slot=False,
        )

    char_to_us = dict(pairs)
    unmappable: list[str] = []
    seen_unmappable: set[str] = set()
    mapped: list[str] = []

    for ch in passphrase:
        us_ch = char_to_us.get(ch)
        if us_ch is None:
            if ch not in seen_unmappable:
                seen_unmappable.add(ch)
                unmappable.append(ch)
        else:
            mapped.append(us_ch)

    if unmappable:
        return KeymapAnalysis(
            layout=norm_layout,
            variant=norm_variant,
            us_equivalent=None,
            unmappable_chars=tuple(unmappable),
            needs_keymap_slot=False,
        )

    us_equivalent = "".join(mapped)
    return KeymapAnalysis(
        layout=norm_layout,
        variant=norm_variant,
        us_equivalent=us_equivalent,
        unmappable_chars=(),
        needs_keymap_slot=(us_equivalent != passphrase),
    )
