"""Unit tests for local AppStream XML.gz parser, locale priority, and SQLite FTS5 catalog."""

from __future__ import annotations

import gzip
import os
import pathlib
import tempfile
import time
import unittest

from anduinos_app_center.catalog import AppStreamCatalog
from anduinos_app_center.flatpak_env import AppStreamSource


SAMPLE_APPSTREAM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<components version="0.14" origin="flathub">
  <component type="desktop-application">
    <id>org.blender.Blender.desktop</id>
    <name>Blender</name>
    <name xml:lang="zh_CN">Blender 三维创作套件</name>
    <name xml:lang="de">Blender 3D-Suite</name>
    <summary>Free and open source 3D creation suite</summary>
    <summary xml:lang="zh_CN">免费开源三维创作套件</summary>
    <summary xml:lang="zh_TW">免費開源 3D 創作套件</summary>
    <description>
      <p>Blender supports the entirety of the 3D pipeline.</p>
      <ul><li>Modeling</li><li>Sculpting</li></ul>
    </description>
    <description xml:lang="zh_CN">
      <p>Blender 支持完整的三维制作流程。</p>
    </description>
    <developer><name>Blender Foundation</name></developer>
    <project_license>GPL-3.0-or-later</project_license>
    <url type="homepage">https://www.blender.org</url>
    <icon type="cached" width="128" height="128">org.blender.Blender.png</icon>
    <categories><category>Graphics</category><category>3DGraphics</category></categories>
    <keywords><keyword>3d</keyword><keyword>modeling</keyword><keyword>animation</keyword></keywords>
    <releases><release version="4.4.0" date="2026-11-12"/></releases>
    <screenshots>
      <screenshot type="default">
        <image type="thumbnail" width="752" height="423">https://dl.flathub.org/media/blender_752x423.png</image>
        <image type="source" width="1920" height="1080">https://dl.flathub.org/media/blender_orig.png</image>
      </screenshot>
    </screenshots>
    <custom>
      <value key="flathub::verification::verified">true</value>
      <value key="flathub::verification::website">blender.org</value>
    </custom>
  </component>
  <component type="desktop">
    <id>org.kde.krita</id>
    <name>Krita</name>
    <summary>Digital Painting, Creative Freedom</summary>
    <summary xml:lang="zh_CN">数字绘画与插画创作软件</summary>
    <developer_name>KDE</developer_name>
    <categories><category>Graphics</category><category>2DGraphics</category></categories>
    <keywords><keyword>painting</keyword><keyword>illustration</keyword><keyword>c++</keyword></keywords>
    <releases><release version="5.2.9" date="2026-10-01"/></releases>
  </component>
  <component type="runtime">
    <id>org.freedesktop.Platform</id>
    <name>Freedesktop Platform</name>
  </component>
</components>
"""


def _write_appstream_gz(directory: pathlib.Path, xml_text: str, remote: str = "flathub") -> AppStreamSource:
    xml_path = directory / f"{remote}-appstream.xml.gz"
    with gzip.open(xml_path, "wb") as gz:
        gz.write(xml_text.encode("utf-8"))
    icons_dir = directory / "icons"
    (icons_dir / "128x128").mkdir(parents=True, exist_ok=True)
    (icons_dir / "128x128" / "org.blender.Blender.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    return AppStreamSource(remote_name=remote, scope="system", xml_path=xml_path, icons_dir=icons_dir)


class AppStreamCatalogTests(unittest.TestCase):
    def test_parses_desktop_apps_and_prefers_zh_cn_locale(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            src = _write_appstream_gz(root, SAMPLE_APPSTREAM_XML)
            cat = AppStreamCatalog(root / "catalog.db", locale_tag="zh_CN")

            count = cat.ensure_loaded([src])
            self.assertEqual(count, 2)
            self.assertTrue(cat.last_rebuilt)
            self.assertNotIn("org.freedesktop.Platform", cat.apps)

            blender = cat.apps["org.blender.Blender"]
            self.assertEqual(blender.name, "Blender 三维创作套件")
            self.assertEqual(blender.summary, "免费开源三维创作套件")
            self.assertIn("三维制作流程", blender.description)
            self.assertEqual(blender.developer, "Blender Foundation")
            self.assertTrue(blender.verified)
            self.assertEqual(blender.verified_by, "blender.org")
            self.assertEqual(blender.version, "4.4.0")
            self.assertTrue(blender.icon_path.endswith("org.blender.Blender.png"))
            self.assertEqual(blender.thumb_url, "https://dl.flathub.org/media/blender_752x423.png")
            self.assertEqual(blender.remote_name, "flathub")

            # Krita has no zh_CN <name>, so it falls back to English name while using zh_CN summary
            krita = cat.apps["org.kde.krita"]
            self.assertEqual(krita.name, "Krita")
            self.assertEqual(krita.summary, "数字绘画与插画创作软件")
            self.assertFalse(krita.verified)

    def test_locale_preference_zh_tw_and_de_and_en(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            src = _write_appstream_gz(root, SAMPLE_APPSTREAM_XML)

            cat_tw = AppStreamCatalog(root / "tw.db", locale_tag="zh_TW")
            cat_tw.ensure_loaded([src])
            self.assertEqual(cat_tw.apps["org.blender.Blender"].summary, "免費開源 3D 創作套件")

            cat_de = AppStreamCatalog(root / "de.db", locale_tag="de_DE")
            cat_de.ensure_loaded([src])
            self.assertEqual(cat_de.apps["org.blender.Blender"].name, "Blender 3D-Suite")
            self.assertEqual(cat_de.apps["org.blender.Blender"].summary, "Free and open source 3D creation suite")

            cat_en = AppStreamCatalog(root / "en.db", locale_tag="en_US")
            cat_en.ensure_loaded([src])
            self.assertEqual(cat_en.apps["org.blender.Blender"].name, "Blender")
            self.assertIn("• Modeling", cat_en.apps["org.blender.Blender"].description)

    def test_incremental_signature_skips_rebuild_when_unchanged_and_rebuilds_on_change(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            src = _write_appstream_gz(root, SAMPLE_APPSTREAM_XML)
            db = root / "catalog.db"

            cat1 = AppStreamCatalog(db, locale_tag="en_US")
            self.assertEqual(cat1.ensure_loaded([src]), 2)
            self.assertTrue(cat1.last_rebuilt)

            # Second instance with same file & locale skips XML parse completely
            cat2 = AppStreamCatalog(db, locale_tag="en_US")
            self.assertEqual(cat2.ensure_loaded([src]), 2)
            self.assertFalse(cat2.last_rebuilt)

            # Changing locale invalidates signature and rebuilds
            cat3 = AppStreamCatalog(db, locale_tag="zh_CN")
            self.assertEqual(cat3.ensure_loaded([src]), 2)
            self.assertTrue(cat3.last_rebuilt)
            self.assertEqual(cat3.apps["org.blender.Blender"].name, "Blender 三维创作套件")

            # Touching AppStream mtime invalidates signature
            future = time.time() + 10
            os.utime(src.xml_path, (future, future))
            cat4 = AppStreamCatalog(db, locale_tag="zh_CN")
            self.assertEqual(cat4.ensure_loaded([src]), 2)
            self.assertTrue(cat4.last_rebuilt)

    def test_fts5_search_bilingual_and_special_operators(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            src = _write_appstream_gz(root, SAMPLE_APPSTREAM_XML)
            cat = AppStreamCatalog(root / "catalog.db", locale_tag="zh_CN")
            cat.ensure_loaded([src])

            # Search English name even when catalog is zh_CN
            res_en = cat.search("blender")
            self.assertEqual([a.app_id for a in res_en], ["org.blender.Blender"])

            # Search Chinese summary
            res_zh = cat.search("数字绘画")
            self.assertEqual([a.app_id for a in res_zh], ["org.kde.krita"])

            # Search developer
            res_dev = cat.search("Blender Foundation")
            self.assertEqual([a.app_id for a in res_dev], ["org.blender.Blender"])

            # FTS5 reserved operators / punctuation must NEVER raise sqlite3.OperationalError
            for tricky in ("AND", "OR", "NOT", "NEAR", 'foo "bar"', "c++", "***", ""):
                out = cat.search(tricky)
                self.assertIsInstance(out, list)

    def test_cached_catalog_load_is_fast_under_200ms_for_500_apps(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            comps = []
            for i in range(500):
                comps.append(
                    f'<component type="desktop-application">'
                    f'<id>org.example.App{i}</id>'
                    f'<name>Example App {i}</name>'
                    f'<summary>Fast tool number {i}</summary>'
                    f'<categories><category>Utility</category></categories>'
                    f'</component>'
                )
            xml_text = '<?xml version="1.0" encoding="UTF-8"?><components>' + "".join(comps) + "</components>"
            src = _write_appstream_gz(root, xml_text)
            db = root / "perf.db"

            # Cold build
            cat_cold = AppStreamCatalog(db, locale_tag="en_US")
            self.assertEqual(cat_cold.ensure_loaded([src]), 500)

            # Warm SQLite index load must be well under 200ms
            cat_warm = AppStreamCatalog(db, locale_tag="en_US")
            t0 = time.perf_counter()
            loaded = cat_warm.ensure_loaded([src])
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(loaded, 500)
            self.assertFalse(cat_warm.last_rebuilt)
            self.assertLess(elapsed_ms, 200.0, f"Expected warm SQLite load < 200ms, got {elapsed_ms:.1f}ms")

    def test_locale_scoped_keywords_not_truncated_by_other_languages(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            # Simulate Flathub XML where 30+ other languages precede zh_CN <keywords>
            other_langs = "".join(
                f'<keywords xml:lang="l{i:02d}"><keyword>kw{i}a</keyword><keyword>kw{i}b</keyword></keywords>'
                for i in range(25)
            )
            xml_text = (
                '<?xml version="1.0" encoding="UTF-8"?><components>'
                '<component type="desktop-application">'
                "<id>org.kde.kdenlive</id>"
                "<name>Kdenlive</name>"
                "<summary>Video Editor</summary>"
                "<keywords><keyword>video</keyword><keyword>editing</keyword></keywords>"
                f"{other_langs}"
                '<keywords xml:lang="zh_CN"><keyword>剪辑；视频编辑</keyword><keyword>非编</keyword></keywords>'
                "</component>"
                '<component type="desktop-application">'
                "<id>org.flameshot.Flameshot</id>"
                "<name>Flameshot</name>"
                "<summary>Screenshot software</summary>"
                '<keywords xml:lang="zh_CN"><keyword>截图</keyword><keyword>屏幕</keyword></keywords>'
                "</component></components>"
            )
            src = _write_appstream_gz(root, xml_text)
            cat = AppStreamCatalog(root / "kw.db", locale_tag="zh_CN")
            self.assertEqual(cat.ensure_loaded([src]), 2)

            self.assertEqual([a.app_id for a in cat.search("剪辑")], ["org.kde.kdenlive"])
            self.assertEqual([a.app_id for a in cat.search("非编")], ["org.kde.kdenlive"])
            self.assertEqual([a.app_id for a in cat.search("截图")], ["org.flameshot.Flameshot"])
            # Unrelated language keywords (l00..l24) were NOT polluted into zh_CN catalog
            self.assertEqual(cat.search("kw00a"), [])

    def test_corrupted_sqlite_cache_self_heals_automatically(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            src = _write_appstream_gz(root, SAMPLE_APPSTREAM_XML)
            db = root / "corrupt.db"
            db.write_bytes(b"THIS IS NOT A VALID SQLITE DATABASE" * 100)

            cat = AppStreamCatalog(db, locale_tag="en_US")
            count = cat.ensure_loaded([src])
            self.assertEqual(count, 2)
            self.assertTrue(cat.last_rebuilt)
            self.assertIn("org.blender.Blender", cat.apps)


if __name__ == "__main__":
    unittest.main()
