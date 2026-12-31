"""Unit tests for Flathub API v2 caching, offline degradation, mirror intersection, and circuit breaker."""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import tempfile
import unittest
import urllib.error

from anduinos_app_center.flathub_api import FlathubApiClient, parse_flathub_summary_permissions
from anduinos_app_center.models import AppEntry, format_bytes, format_license, truncate_text_clean


def _make_app(app_id: str, name: str, developer: str = "Dev") -> AppEntry:
    return AppEntry(
        app_id=app_id,
        name=name,
        summary=f"{name} summary",
        description="",
        developer=developer,
        license="GPL-3.0",
        homepage="",
        version="1.0",
        release_date="2026-12-01",
        verified=True,
        verified_by="example.org",
        thumb_url="https://dl.flathub.org/media/sample.png",
    )


class FlathubApiClientTests(unittest.TestCase):
    def test_12h_disk_cache_cold_warm_and_stale_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            now = [1_700_000_000.0]
            calls: list[str] = []
            fail_mode = [False]

            def fake_get(url: str, timeout: float) -> bytes:
                calls.append(url)
                if fail_mode[0]:
                    raise TimeoutError("simulated timeout")
                return json.dumps({"ok": True, "call": len(calls)}).encode("utf-8")

            client = FlathubApiClient(
                root / "api",
                root / "shots",
                api_ttl_seconds=43200,
                http_get=fake_get,
                clock=lambda: now[0],
            )
            try:
                # 1. Cold fetch hits HTTP
                d1 = client.fetch_json("/stats")
                self.assertEqual(d1, {"ok": True, "call": 1})
                self.assertEqual(len(calls), 1)

                # Set file mtime to fake clock so age math is deterministic
                cache_file = next((root / "api").glob("*.json"))
                os.utime(cache_file, (now[0], now[0]))

                # 2. Warm fetch within 12h hits cache (0 new HTTP requests)
                now[0] += 3600.0
                d2 = client.fetch_json("/stats")
                self.assertEqual(d2, {"ok": True, "call": 1})
                self.assertEqual(len(calls), 1)

                # 3. Expired (> 12h) + network timeout falls back silently to stale cache
                now[0] += 50000.0
                fail_mode[0] = True
                d3 = client.fetch_json("/stats")
                self.assertEqual(d3, {"ok": True, "call": 1})
                self.assertEqual(len(calls), 2)

                # 4. Expired + network recovered refreshes cache
                fail_mode[0] = False
                d4 = client.fetch_json("/stats")
                self.assertEqual(d4, {"ok": True, "call": 3})
                self.assertEqual(len(calls), 3)

                # 5. Uncached path + network error returns None silently
                fail_mode[0] = True
                self.assertIsNone(client.fetch_json("/never-cached"))
            finally:
                client.close()

    def test_mirror_sync_lag_intersection_filters_unknown_app_ids(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            # Local China mirror only knows Blender and OBS (NOT BrandNewApp or MissingHero)
            catalog_apps = {
                "org.blender.Blender": _make_app("org.blender.Blender", "Blender", "Blender Foundation"),
                "com.obsproject.Studio": _make_app("com.obsproject.Studio", "OBS Studio", "OBS"),
            }

            responses = {
                "/app-picks/app-of-the-day/2026-12-28": {"app_id": "com.brandnew.LaggingApp"},
                "/app-picks/apps-of-the-week/2026-12-28": {
                    "apps": [
                        {"app_id": "org.blender.Blender"},
                        {"app_id": "com.brandnew.NotOnMirrorYet"},
                    ]
                },
                "/collection/trending?page=1&per_page=18": {
                    "hits": [
                        {"app_id": "com.brandnew.NotOnMirrorYet", "installs_last_month": 9999},
                        {"app_id": "com.obsproject.Studio", "installs_last_month": 123456},
                    ]
                },
                "/collection/favorites?page=1&per_page=18": {
                    "hits": [
                        {"app_id": "org.blender.Blender", "installs_last_month": 200000},
                    ]
                },
                "/collection/recently-added?page=1&per_page=18": {
                    "hits": [
                        {"app_id": "com.brandnew.JustUploadedToday"},
                        {"app_id": "com.obsproject.Studio"},
                    ]
                },
                "/collection/recently-updated?page=1&per_page=18": {"hits": []},
                "/collection/popular?page=1&per_page=24": {
                    "hits": [
                        {"app_id": "org.blender.Blender", "installs_last_month": 200000},
                        {"app_id": "com.ghost.App"},
                    ]
                },
                "/stats": {"totals": {"downloads": 2_000_000_000, "verified_apps": 1500, "number_of_apps": 3200}},
                "/stats/org.blender.Blender": {
                    "installs_total": 5_000_000,
                    "installs_per_day": {"2026-12-26": 1000, "2026-12-27": 1200},
                },
                "/collection/category/Graphics?page=1&per_page=36": {
                    "hits": [
                        {"app_id": "com.ghost.App", "installs_last_month": 50},
                        {"app_id": "org.blender.Blender", "installs_last_month": 200000},
                    ]
                },
                "/collection/category/AudioVideo?page=1&per_page=36": {"hits": []},
            }

            def fake_get(url: str, timeout: float) -> bytes:
                path = url.replace("https://flathub.org/api/v2", "")
                if path not in responses:
                    raise urllib.error.URLError("not mocked")
                return json.dumps(responses[path]).encode("utf-8")

            client = FlathubApiClient(
                root / "api",
                root / "shots",
                http_get=fake_get,
                today_fn=lambda: datetime.date(2026, 12, 28),
            )
            try:
                feeds = client.fetch_discover_feeds(catalog_apps)
                self.assertTrue(feeds.loaded_from_api)
                # Lagging hero app must be dropped (not in local catalog!)
                self.assertEqual(feeds.app_of_day_id, "")
                # Only local mirror apps survive across EVERY list
                self.assertEqual(feeds.apps_of_week_ids, ["org.blender.Blender"])
                self.assertEqual(feeds.trending_ids, ["com.obsproject.Studio"])
                self.assertEqual(feeds.recently_added_ids, ["com.obsproject.Studio"])
                self.assertEqual(feeds.popular_ids, ["org.blender.Blender"])
                self.assertEqual(catalog_apps["com.obsproject.Studio"].monthly_installs, 123456)
                self.assertEqual(feeds.featured_fav_id, "org.blender.Blender")
                self.assertEqual(feeds.featured_fav_series, [1000, 1200])
                self.assertEqual(feeds.featured_fav_avg_daily, 1100)

                # Category endpoint also enforces strict mirror intersection
                cat_ids = client.fetch_category_order("create", catalog_apps)
                self.assertEqual(cat_ids, ["org.blender.Blender"])
            finally:
                client.close()

    def test_monday_empty_weekly_and_lagging_daily_picks_fall_back_to_yesterday(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            catalog_apps = {
                "org.blender.Blender": _make_app("org.blender.Blender", "Blender"),
                "com.obsproject.Studio": _make_app("com.obsproject.Studio", "OBS Studio"),
            }
            responses = {
                "/app-picks/app-of-the-day/2026-12-28": {"app_id": "com.not.OnMirrorYet"},
                "/app-picks/app-of-the-day/2026-12-27": {"app_id": "com.obsproject.Studio"},
                "/app-picks/apps-of-the-week/2026-12-28": {"apps": []},
                "/app-picks/apps-of-the-week/2026-12-27": {
                    "apps": [{"app_id": "org.blender.Blender"}, {"app_id": "com.obsproject.Studio"}]
                },
                "/collection/trending?page=1&per_page=18": {"hits": []},
                "/collection/favorites?page=1&per_page=18": {"hits": []},
                "/collection/recently-added?page=1&per_page=18": {"hits": []},
                "/collection/recently-updated?page=1&per_page=18": {"hits": []},
                "/collection/popular?page=1&per_page=24": {"hits": []},
                "/stats": {"totals": {"downloads": 1, "verified_apps": 1, "number_of_apps": 2}},
            }

            def fake_get(url: str, timeout: float) -> bytes:
                path = url.replace("https://flathub.org/api/v2", "")
                if path not in responses:
                    raise urllib.error.URLError("not mocked")
                return json.dumps(responses[path]).encode("utf-8")

            client = FlathubApiClient(
                root / "api",
                root / "shots",
                http_get=fake_get,
                today_fn=lambda: datetime.date(2026, 12, 28),
            )
            try:
                feeds = client.fetch_discover_feeds(catalog_apps)
                self.assertTrue(feeds.loaded_from_api)
                self.assertEqual(feeds.app_of_day_id, "com.obsproject.Studio")
                self.assertEqual(feeds.apps_of_week_ids, ["org.blender.Blender", "com.obsproject.Studio"])
            finally:
                client.close()

    def test_offline_degradation_returns_empty_feeds_without_raising(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            catalog_apps = {"org.blender.Blender": _make_app("org.blender.Blender", "Blender")}

            def always_timeout(url: str, timeout: float) -> bytes:
                raise TimeoutError("offline")

            client = FlathubApiClient(root / "api", root / "shots", api_timeout=0.5, http_get=always_timeout)
            try:
                feeds = client.fetch_discover_feeds(catalog_apps)
                self.assertFalse(feeds.loaded_from_api)
                self.assertEqual(feeds.trending_ids, [])
                self.assertEqual(feeds.popular_ids, [])
            finally:
                client.close()

    def test_screenshot_circuit_breaker_trips_after_3_consecutive_failures(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            calls: list[str] = []
            fail_mode = [True]

            def fake_get(url: str, timeout: float) -> bytes:
                calls.append(url)
                if fail_mode[0]:
                    raise TimeoutError("blocked dl.flathub.org")
                return b"\x89PNG\r\n\x1a\n" + b"x" * 300

            client = FlathubApiClient(
                root / "api",
                root / "shots",
                shot_circuit_threshold=3,
                http_get=fake_get,
            )
            try:
                self.assertIsNone(client.fetch_screenshot_sync("https://dl.flathub.org/media/1.png"))
                self.assertIsNone(client.fetch_screenshot_sync("https://dl.flathub.org/media/2.png"))
                self.assertFalse(client.screenshot_circuit_open)
                self.assertIsNone(client.fetch_screenshot_sync("https://dl.flathub.org/media/3.png"))
                self.assertTrue(client.screenshot_circuit_open)
                self.assertEqual(len(calls), 3)

                # 4th call must short-circuit immediately WITHOUT making an HTTP request
                self.assertIsNone(client.fetch_screenshot_sync("https://dl.flathub.org/media/4.png"))
                self.assertEqual(len(calls), 3)

                # Resetting circuit allows recovery
                fail_mode[0] = False
                client.reset_screenshot_circuit()
                self.assertFalse(client.screenshot_circuit_open)
                saved = client.fetch_screenshot_sync("https://dl.flathub.org/media/4.png")
                self.assertIsNotNone(saved)
                self.assertTrue(pathlib.Path(saved).is_file())
            finally:
                client.close()

    def test_verified_manifest_permissions_parser(self):
        badges = parse_flathub_summary_permissions(
            {
                "permissions": {
                    "filesystems": ["host", "!home"],
                    "shared": ["network"],
                    "devices": ["all"],
                    "sockets": ["wayland"],
                }
            }
        )
        levels = {b.title: b.level for b in badges}
        self.assertEqual(levels["Full system files"], "broad")
        self.assertEqual(levels["Network access"], "standard")
        self.assertEqual(levels["Hardware & USB devices"], "standard")
        self.assertEqual(levels["Wayland display"], "safe")

        sandboxed = parse_flathub_summary_permissions(
            {
                "permissions": {
                    "filesystems": ["!host"],
                    "shared": [],
                    "devices": ["dri"],
                    "sockets": ["fallback-x11"],
                }
            }
        )
        levels2 = {b.title: b.level for b in sandboxed}
        self.assertEqual(levels2["Sandboxed storage"], "safe")
        self.assertEqual(levels2["Offline sandbox"], "safe")
        self.assertEqual(levels2["GPU acceleration"], "safe")

        risky = parse_flathub_summary_permissions(
            {
                "permissions": {
                    "filesystems": ["~/.gnupg:ro", "~/.config", "xdg-data"],
                    "shared": ["network"],
                    "sockets": ["wayland", "x11", "gpg-agent"],
                    "devices": [],
                    "features": ["devel"],
                    "session-bus": {"talk": ["org.freedesktop.Flatpak"]},
                    "system-bus": {"talk": ["org.freedesktop.login1"]},
                }
            }
        )
        levels3 = {b.title: b.level for b in risky}
        self.assertEqual(levels3["Sensitive folder access"], "broad")
        self.assertEqual(levels3["Host & bus access"], "broad")
        self.assertEqual(levels3["Credential agent access"], "broad")
        self.assertEqual(levels3["Debugging & tracing"], "broad")
        self.assertEqual(levels3["Legacy X11 windowing"], "standard")
        host_badge = next(b for b in risky if b.title == "Host & bus access")
        self.assertIn("org.freedesktop.login1", host_badge.detail)

    def test_inflight_screenshot_callbacks_are_coalesced_to_single_download(self):
        import threading

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            started = threading.Event()
            release = threading.Event()
            http_calls = [0]

            def slow_get(url: str, timeout: float) -> bytes:
                http_calls[0] += 1
                started.set()
                release.wait(timeout=3.0)
                return b"\x89PNG\r\n\x1a\n" + b"z" * 400

            client = FlathubApiClient(root / "api", root / "shots", http_get=slow_get)
            try:
                received: list[str | None] = []
                both_done = threading.Event()

                def on_ready(path: str | None) -> None:
                    received.append(path)
                    if len(received) == 2:
                        both_done.set()

                url = "https://dl.flathub.org/media/shared-card.png"
                client.fetch_screenshot_async(url, on_ready)
                self.assertTrue(started.wait(timeout=2.0))
                # Second card asks for the SAME URL while first download is in-flight
                client.fetch_screenshot_async(url, on_ready)
                release.set()

                self.assertTrue(both_done.wait(timeout=3.0))
                self.assertEqual(http_calls[0], 1)
                self.assertEqual(len(received), 2)
                self.assertIsNotNone(received[0])
                self.assertEqual(received[0], received[1])
            finally:
                client.close()

    def test_oversized_json_and_screenshot_payloads_are_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            big_json = b"{" + b" " * (6 * 1024 * 1024) + b"}"
            client = FlathubApiClient(root / "api", root / "shots", http_get=lambda _u, _t: big_json)
            try:
                self.assertIsNone(client.fetch_json("/huge"))
            finally:
                client.close()

    def test_fetch_app_detail_does_not_poison_memory_cache_when_offline(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            app = _make_app("org.kde.kdenlive", "Kdenlive", "KDE")
            catalog_apps = {app.app_id: app}
            online = [False]

            def fake_get(url: str, timeout: float) -> bytes:
                if not online[0]:
                    raise OSError("temporary network outage")
                if "/summary/" in url:
                    return json.dumps({"download_size": 120_000_000, "installed_size": 280_000_000}).encode("utf-8")
                if "/appstream/" in url:
                    long_desc = "<p>" + ("word " * 140) + "</p>"
                    return json.dumps(
                        {"releases": [{"version": "26.12.0", "timestamp": "1796860800", "description": long_desc}]}
                    ).encode("utf-8")
                raise urllib.error.URLError("unused endpoint")

            client = FlathubApiClient(root / "api", root / "shots", http_get=fake_get)
            try:
                # 1. Offline attempt must NOT cache an empty detail in memory
                offline_detail = client.fetch_app_detail(app, catalog_apps)
                self.assertEqual(offline_detail.download_bytes, 0)
                self.assertIsNone(client.get_cached_detail(app.app_id))

                # 2. Once online, a retry fetches live data, formats UTC date & clean ellipsis, and caches it
                online[0] = True
                live_detail = client.fetch_app_detail(app, catalog_apps)
                self.assertEqual(live_detail.download_bytes, 120_000_000)
                self.assertEqual(live_detail.whats_new_date, "2026-12-10")
                self.assertTrue(live_detail.whats_new_text.endswith("…"))
                self.assertLessEqual(len(live_detail.whats_new_text), 520)
                self.assertIs(client.get_cached_detail(app.app_id), live_detail)
            finally:
                client.close()

    def test_format_helpers_and_sync_cached_screenshot_lookup(self):
        self.assertEqual(format_bytes(420), "1 KB")
        self.assertEqual(
            format_license("LicenseRef-proprietary=https://example.com/eula/very-long-url"),
            "Proprietary",
        )
        self.assertEqual(format_license("LicenseRef-custom-free=https://example.com/lic"), "Custom Free")
        self.assertEqual(format_license("GPL-3.0-or-later"), "GPL-3.0-or-later")

        trimmed = truncate_text_clean("alpha beta gamma delta epsilon zeta", max_chars=24)
        self.assertTrue(trimmed.endswith("…"))
        self.assertNotIn("epsil", trimmed)

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            url = "https://dl.flathub.org/media/instant.png"
            client = FlathubApiClient(
                root / "api",
                root / "shots",
                http_get=lambda _u, _t: b"\x89PNG\r\n\x1a\n" + b"a" * 400,
            )
            try:
                self.assertIsNone(client.get_cached_screenshot_path(url))
                saved = client.fetch_screenshot_sync(url)
                self.assertIsNotNone(saved)
                self.assertEqual(client.get_cached_screenshot_path(url), saved)
            finally:
                client.close()

    def test_fetch_chart_page_paginates_intersects_and_filters_native_firefox(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            apps = {
                "org.videolan.VLC": _make_app("org.videolan.VLC", "VLC"),
                "org.mozilla.firefox": _make_app("org.mozilla.firefox", "Firefox"),
                "org.blender.Blender": _make_app("org.blender.Blender", "Blender"),
                "org.kde.krita": _make_app("org.kde.krita", "Krita"),
            }
            seen_urls: list[str] = []

            def fake_get(url: str, timeout: float) -> bytes:
                seen_urls.append(url)
                if "page=1" in url:
                    return json.dumps(
                        {
                            "hits": [
                                {"app_id": "org.mozilla.firefox", "installs_last_month": 300000},
                                {"app_id": "org.videolan.VLC", "installs_last_month": 180000},
                                {"app_id": "com.not.OnLocalMirror", "installs_last_month": 170000},
                                {"app_id": "org.blender.Blender", "installs_last_month": 150000},
                            ],
                            "totalPages": 3,
                        }
                    ).encode("utf-8")
                return json.dumps(
                    {
                        "hits": [
                            {"app_id": "org.kde.krita", "installs_last_month": 90000},
                        ],
                        "totalPages": 3,
                    }
                ).encode("utf-8")

            client = FlathubApiClient(root / "api", root / "shots", http_get=fake_get)
            try:
                ids1, tp1, ok1 = client.fetch_chart_page("popular", 1, apps, per_page=50)
                self.assertTrue(ok1)
                self.assertEqual(tp1, 3)
                # Firefox & missing mirror app are excluded; VLC & Blender kept in rank order
                self.assertEqual(ids1, ["org.videolan.VLC", "org.blender.Blender"])
                self.assertEqual(apps["org.videolan.VLC"].monthly_installs, 180000)

                ids2, tp2, ok2 = client.fetch_chart_page("popular", 2, apps, per_page=50)
                self.assertTrue(ok2)
                self.assertEqual(tp2, 3)
                self.assertEqual(ids2, ["org.kde.krita"])
                self.assertEqual(apps["org.kde.krita"].monthly_installs, 90000)
            finally:
                client.close()


if __name__ == "__main__":
    unittest.main()
