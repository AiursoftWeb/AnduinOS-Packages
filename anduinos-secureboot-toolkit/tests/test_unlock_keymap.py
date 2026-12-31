import tempfile
from pathlib import Path
import unittest

from anduinos_secureboot import unlock_keymap as uk


ALL_24_INSTALLER_LAYOUTS = (
    ("us", ""),
    ("de", ""),
    ("de", "nodeadkeys"),
    ("ch", ""),
    ("fr", ""),
    ("be", ""),
    ("gb", ""),
    ("es", ""),
    ("it", ""),
    ("pt", ""),
    ("br", ""),
    ("nl", ""),
    ("dk", ""),
    ("se", ""),
    ("fi", ""),
    ("pl", ""),
    ("ro", ""),
    ("hr", ""),
    ("tr", ""),
    ("jp", ""),
    ("kr", ""),
    ("ru", ""),
    ("ara", ""),
    ("gr", ""),
)


class UnlockKeymapTests(unittest.TestCase):
    def test_recovery_alphabet_is_layout_invariant_across_all_24_layouts(self):
        sample = uk.RECOVERY_KEY_ALPHABET * 3
        for layout, variant in ALL_24_INSTALLER_LAYOUTS:
            with self.subTest(layout=layout, variant=variant):
                analysis = uk.inspect_passphrase_keymap(sample, layout, variant)
                self.assertEqual(analysis.unmappable_chars, ())
                self.assertEqual(analysis.us_equivalent, sample)
                self.assertFalse(analysis.needs_keymap_slot)

    def test_generate_recovery_key_matches_modern_regex_and_alphabet(self):
        keys = {uk.generate_recovery_key() for _ in range(16)}
        self.assertEqual(len(keys), 16)
        for key in keys:
            self.assertEqual(len(key), 48)
            self.assertRegex(key, uk.MODERN_RECOVERY_KEY_RE)
            self.assertRegex(key, uk.ANY_RECOVERY_KEY_RE)
            self.assertTrue(set(key) <= set(uk.RECOVERY_KEY_ALPHABET))
        self.assertRegex("0123456789abcdef" * 3, uk.LEGACY_RECOVERY_KEY_RE)
        self.assertRegex("0123456789abcdef" * 3, uk.ANY_RECOVERY_KEY_RE)

    def test_european_and_japanese_exact_conversions(self):
        cases = [
            ("de", "", "Yolo-Zebra1!", "Zolo/Yebra1!", True),
            ("fr", "", "azerty123!", "qwerty!@#/", True),
            ("fr", "", "Maison99", ":qison((", True),
            ("gb", "", 'Pass"Hash#', 'Pass@Hash\\', True),
            ("jp", "", 'Pass"Amp&', "Pass@Amp^", True),
            ("us", "", "Anduin2026!", "Anduin2026!", False),
            ("de", "", "bcdefghj", "bcdefghj", False),
        ]
        for layout, variant, pw, expected, needs_slot in cases:
            with self.subTest(layout=layout, pw=pw):
                analysis = uk.inspect_passphrase_keymap(pw, layout, variant)
                self.assertEqual(analysis.unmappable_chars, ())
                self.assertEqual(analysis.us_equivalent, expected)
                self.assertEqual(analysis.needs_keymap_slot, needs_slot)

    def test_altgr_dead_keys_and_iso_102_lsgt_are_rejected_with_exact_chars(self):
        # German: '@' and '{' require AltGr, '^' is dead key, '<' and '>' are ISO 102nd key (keycode 94)
        de = uk.inspect_passphrase_keymap("Pass@1{^}<>@", "de")
        self.assertIsNone(de.us_equivalent)
        self.assertFalse(de.needs_keymap_slot)
        self.assertEqual(de.unmappable_chars, ("@", "{", "^", "}", "<", ">"))

        # French: '@' and '{' require AltGr, '<' is LSGT
        fr = uk.inspect_passphrase_keymap("azerty@{<", "fr")
        self.assertIsNone(fr.us_equivalent)
        self.assertEqual(fr.unmappable_chars, ("@", "{", "<"))

        # UK: '<' and '>' are on main keys (Shift+, / Shift+.), while '\\' is on LSGT (keycode 94)
        gb = uk.inspect_passphrase_keymap("Pass\\1234", "gb")
        self.assertIsNone(gb.us_equivalent)
        self.assertEqual(gb.unmappable_chars, ("\\",))

    def test_non_latin_layouts_use_identity_mapping(self):
        for layout in ("ru", "ara", "gr"):
            with self.subTest(layout=layout):
                analysis = uk.inspect_passphrase_keymap("Anduin2026!@#", layout)
                self.assertEqual(analysis.unmappable_chars, ())
                self.assertEqual(analysis.us_equivalent, "Anduin2026!@#")
                self.assertFalse(analysis.needs_keymap_slot)
                self.assertFalse(uk.layout_differs_from_us(layout))

    def test_layout_differs_from_us(self):
        self.assertFalse(uk.layout_differs_from_us("us"))
        self.assertFalse(uk.layout_differs_from_us(""))
        for layout in ("de", "fr", "gb", "it", "es", "tr", "jp", "ch"):
            self.assertTrue(uk.layout_differs_from_us(layout), layout)

    def test_detect_system_xkb_layout_parses_single_and_multi_layouts(self):
        with tempfile.TemporaryDirectory() as directory:
            kbd = Path(directory) / "keyboard"
            self.assertEqual(uk.detect_system_xkb_layout(kbd), ("us", ""))

            kbd.write_text('XKBMODEL="pc105"\nXKBLAYOUT="de,us"\nXKBVARIANT="nodeadkeys,"\n', encoding="utf-8")
            self.assertEqual(uk.detect_system_xkb_layout(kbd), ("de", "nodeadkeys"))
            self.assertEqual(uk.format_layout_id(*uk.detect_system_xkb_layout(kbd)), "de(nodeadkeys)")
            self.assertEqual(uk.parse_layout_id("de(nodeadkeys)"), ("de", "nodeadkeys"))
            self.assertEqual(uk.parse_layout_id("fr"), ("fr", ""))

            kbd.write_text("XKBLAYOUT='fr'\nXKBVARIANT=''\n", encoding="utf-8")
            self.assertEqual(uk.detect_system_xkb_layout(kbd), ("fr", ""))
            self.assertEqual(uk.format_layout_id("fr", ""), "fr")

    def test_invalid_layout_fails_closed(self):
        with self.assertRaises(ValueError):
            uk.inspect_passphrase_keymap("Anduin2026!", "nonexistent_layout_xyz")


if __name__ == "__main__":
    unittest.main()
