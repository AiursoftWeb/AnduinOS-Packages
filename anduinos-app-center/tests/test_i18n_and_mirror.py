"""Unit tests for Step 08: 29-language localization matrix & China-mirror / blocked Flathub circuit breakers."""

from __future__ import annotations

import pathlib
import subprocess
import tempfile
import unittest

from anduinos_app_center import APP_NAME
from anduinos_app_center.flathub_api import FlathubApiClient
from anduinos_app_center.i18n import _, detect_locale_tag, reload_translations


PKG_ROOT = pathlib.Path(__file__).resolve().parents[1]


class ApiAndScreenshotCircuitBreakerTests(unittest.TestCase):
    def test_api_circuit_breaker_trips_and_recovers_after_backoff(self) -> None:
        calls = 0
        now = 1000.0

        def fake_get(url: str, _timeout: float) -> bytes:
            nonlocal calls
            calls += 1
            if now < 1400.0:
                raise OSError("network blocked")
            return b'{"hits": []}'

        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td)
            client = FlathubApiClient(
                api_cache_dir=p / "api",
                shot_cache_dir=p / "shots",
                api_circuit_threshold=3,
                api_backoff_seconds=300.0,
                http_get=fake_get,
                clock=lambda: now,
            )
            try:
                self.assertFalse(client.api_circuit_open)
                for i in range(5):
                    self.assertIsNone(client.fetch_json(f"/collection/test-{i}"))
                # Tripped after 3 consecutive failures -> calls 4 & 5 did NOT touch the network!
                self.assertEqual(calls, 3)
                self.assertTrue(client.api_circuit_open)

                # Once backoff expires, network probing resumes and resets circuit on success
                now = 1500.0
                self.assertFalse(client.api_circuit_open)
                res = client.fetch_json("/collection/recovered")
                self.assertEqual(res, {"hits": []})
                self.assertEqual(calls, 4)
                self.assertFalse(client.api_circuit_open)
            finally:
                client.close()

    def test_screenshot_async_short_circuits_immediately_when_breaker_open(self) -> None:
        calls = 0

        def fake_get(_url: str, _timeout: float) -> bytes:
            nonlocal calls
            calls += 1
            raise OSError("dl.flathub.org blocked")

        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td)
            client = FlathubApiClient(
                api_cache_dir=p / "api",
                shot_cache_dir=p / "shots",
                shot_circuit_threshold=3,
                http_get=fake_get,
            )
            try:
                for i in range(3):
                    self.assertIsNone(client.fetch_screenshot_sync(f"https://dl.flathub.org/s{i}.png"))
                self.assertTrue(client.screenshot_circuit_open)
                self.assertEqual(calls, 3)

                # Subsequent async call returns None synchronously with zero extra HTTP attempts
                got: list[str | None] = []
                client.fetch_screenshot_async("https://dl.flathub.org/s99.png", got.append)
                self.assertEqual(got, [None])
                self.assertEqual(calls, 3)
            finally:
                client.close()


class LocalizationMatrixTests(unittest.TestCase):
    def test_all_28_non_source_catalogs_compile_and_translate_core_ui(self) -> None:
        po_dir = PKG_ROOT / "po"
        pot = po_dir / "anduinos-app-center.pot"
        self.assertTrue(pot.is_file(), "Missing po/anduinos-app-center.pot")
        po_files = sorted(po_dir.glob("*.po"))
        self.assertEqual(len(po_files), 28, f"Expected 28 official non-source .po files, got {len(po_files)}")

        with tempfile.TemporaryDirectory() as td:
            loc_root = pathlib.Path(td)
            for po in po_files:
                lang = po.stem
                mo_dir = loc_root / lang / "LC_MESSAGES"
                mo_dir.mkdir(parents=True, exist_ok=True)
                mo_path = mo_dir / "anduinos-app-center.mo"
                res = subprocess.run(
                    ["msgfmt", "--check", "--check-format", str(po), "-o", str(mo_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, f"msgfmt failed for {po.name}: {res.stderr}")
                self.assertTrue(mo_path.is_file() and mo_path.stat().st_size > 200)

            try:
                # Verify Chinese, German, Arabic (including regional ar_EG -> ar fallback!), and British English
                reload_translations("zh_CN", loc_root)
                self.assertEqual(_(APP_NAME), "应用中心")
                self.assertEqual(_("Not specified"), "未注明")
                self.assertNotEqual(_("Check Updates"), "Check Updates")

                reload_translations("de_AT", loc_root)
                self.assertNotEqual(_("Discover"), "Discover")

                reload_translations("ar_EG", loc_root)
                self.assertNotEqual(_("Discover"), "Discover")
                self.assertNotEqual(_(APP_NAME), "App Center")

                reload_translations("en_US", loc_root)
                self.assertEqual(_(APP_NAME), "App Center")
                self.assertEqual(_("Discover"), "Discover")
                self.assertEqual(_("Not specified"), "Not specified")
            finally:
                reload_translations("C", loc_root)

    def test_missing_license_does_not_fallback_to_open_source(self) -> None:
        src = (PKG_ROOT / "src" / "anduinos_app_center" / "detail_drawer.py").read_text(encoding="utf-8")
        self.assertNotIn('_("Open Source")', src)
        self.assertIn('format_license(app.license) or _("Not specified")', src)

    def test_detect_locale_tag_strips_utf8_and_handles_c(self) -> None:
        self.assertEqual(detect_locale_tag({"LC_ALL": "zh_CN.UTF-8"}), "zh_CN")
        self.assertEqual(detect_locale_tag({"LANGUAGE": "de_DE:de", "LANG": "en_US.UTF-8"}), "de_DE")
        self.assertEqual(detect_locale_tag({"LC_ALL": "C"}), "en_US")

    def test_updates_page_checks_flatpak_state_and_reports_errors(self) -> None:
        upd_src = (PKG_ROOT / "src" / "anduinos_app_center" / "updates_page.py").read_text(encoding="utf-8")
        win_src = (PKG_ROOT / "src" / "anduinos_app_center" / "window.py").read_text(encoding="utf-8")
        self.assertIn("System is up to date. Check for Flatpak app updates.", upd_src)
        self.assertIn("Could not check for Flatpak updates.", upd_src)
        self.assertIn("self._has_checked_fp()", upd_src)
        self.assertIn("self._has_fp_error()", upd_src)
        self.assertIn("report_errors=True", win_src)
        self.assertIn("Could not check for Flatpak updates.", win_src)


if __name__ == "__main__":
    unittest.main()
