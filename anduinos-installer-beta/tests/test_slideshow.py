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


if __name__ == "__main__":
    unittest.main()
