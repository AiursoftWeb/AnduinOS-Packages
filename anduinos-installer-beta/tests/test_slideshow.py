"""Unit tests for installer slideshow loading (standard vs Pro slides)."""

from __future__ import annotations

import unittest

from slideshow import PRO_SLIDE_KEYS, SLIDE_ORDER, load_slides, slideshow_root


class SlideshowTests(unittest.TestCase):
    def test_standard_install_excludes_pro_slides(self):
        slides = load_slides("en_US")
        self.assertEqual([s.key for s in slides], list(SLIDE_ORDER))
        for key in PRO_SLIDE_KEYS:
            self.assertNotIn(key, [s.key for s in slides])

    def test_pro_install_includes_four_pro_slides_after_welcome(self):
        slides = load_slides("en_US", include_pro=True)
        expected = ["welcome", *PRO_SLIDE_KEYS, *SLIDE_ORDER[1:]]
        self.assertEqual(len(PRO_SLIDE_KEYS), 4)
        self.assertEqual([s.key for s in slides], expected)
        for slide in slides:
            self.assertTrue(slide.title)
            self.assertTrue(slide.body)
            self.assertTrue(slide.image.is_file(), f"Missing image: {slide.image}")

    def test_all_localized_pro_slides_load_cleanly(self):
        l10n_dir = slideshow_root() / "l10n"
        locales = sorted(p.name for p in l10n_dir.iterdir() if p.is_dir())
        self.assertGreaterEqual(len(locales), 28)
        for lang in locales:
            slides = load_slides(lang, include_pro=True)
            self.assertEqual(len(slides), len(SLIDE_ORDER) + len(PRO_SLIDE_KEYS))
            pro_map = {s.key: s for s in slides if s.key in PRO_SLIDE_KEYS}
            self.assertEqual(set(pro_map.keys()), set(PRO_SLIDE_KEYS))
            for slide in pro_map.values():
                self.assertTrue(slide.title, f"Empty title for {lang}/{slide.key}")
                self.assertTrue(slide.body, f"Empty body for {lang}/{slide.key}")

    def test_slide_markup_preserves_hyperlinks_and_accurate_claims(self):
        slides = {s.key: s for s in load_slides("en_US")}
        support_markup = "\n".join(slides["support"].paragraphs_markup)
        self.assertIn('<a href="https://docs.anduinos.com/">', support_markup)
        self.assertIn(
            '<a href="https://github.com/Anduin2017/AnduinOS/discussions">',
            support_markup,
        )
        self.assertIn('<a href="https://discord.gg/YGBzvmyBrR">', support_markup)

        apps_markup = "\n".join(slides["apps"].paragraphs_markup)
        self.assertIn('<a href="https://flatpak.org/">', apps_markup)
        self.assertNotIn("saves disk space", slides["apps"].body.lower())
        self.assertNotIn("granted root privileges", slides["root"].body.lower())

        pro_slides = {s.key: s for s in load_slides("en_US", include_pro=True)}
        self.assertIn("once activated online", pro_slides["pro_offline"].body.lower())
        self.assertIn("online pro setup", pro_slides["pro_wallpapers"].body.lower())
        self.assertNotIn("in seconds", pro_slides["pro_recovery"].body.lower())

    def test_pro_slides_respect_encryption_and_recovery_flags(self):
        no_enc = [
            s.key
            for s in load_slides("en_US", include_pro=True, include_encryption=False, include_recovery=True)
        ]
        self.assertNotIn("pro_encryption", no_enc)
        self.assertIn("pro_recovery", no_enc)

        no_rec = [
            s.key
            for s in load_slides("en_US", include_pro=True, include_encryption=True, include_recovery=False)
        ]
        self.assertIn("pro_encryption", no_rec)
        self.assertNotIn("pro_recovery", no_rec)

        neither = [
            s.key
            for s in load_slides("en_US", include_pro=True, include_encryption=False, include_recovery=False)
        ]
        self.assertNotIn("pro_encryption", neither)
        self.assertNotIn("pro_recovery", neither)


if __name__ == "__main__":
    unittest.main()
