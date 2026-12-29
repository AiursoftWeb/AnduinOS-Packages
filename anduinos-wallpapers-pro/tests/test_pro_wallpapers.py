"""Unit tests for anduinos-wallpapers-pro asset hygiene and license-gated sync."""

from __future__ import annotations

import base64
import contextlib
from datetime import datetime, timedelta, timezone
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

from anduinos_license.protocol import PRODUCT_EDITION
from anduinos_license.state import write_verified_license

ROOT = Path(__file__).resolve().parents[1]
SYNC_SCRIPT = ROOT / "scripts" / "sync-wallpapers"


def _inspect_image_stdlib(path: Path) -> tuple[str, int, int, bool]:
    """Return ``(fmt, width, height, has_exif_or_mpo)`` using Python stdlib only."""
    data = path.read_bytes()
    # PNG signature
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(data) < 24 or data[12:16] != b"IHDR":
            raise AssertionError(f"{path.name}: malformed PNG header")
        w, h = struct.unpack(">II", data[16:24])
        has_exif = False
        pos = 8
        while pos + 8 <= len(data):
            length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
            if ctype == b"eXIf":
                has_exif = True
            pos += 12 + length
            if ctype == b"IEND":
                break
        return "PNG", w, h, has_exif

    # JPEG SOI
    if data.startswith(b"\xff\xd8"):
        pos = 2
        w = h = 0
        has_exif_or_mpo = False
        n = len(data)
        while pos + 4 <= n:
            if data[pos] != 0xFF:
                break
            while pos < n and data[pos] == 0xFF:
                pos += 1
            if pos >= n:
                break
            marker = data[pos]
            pos += 1
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            if marker == 0xDA:  # Start of Scan
                break
            if pos + 2 > n:
                break
            seg_len = struct.unpack(">H", data[pos:pos + 2])[0]
            seg = data[pos + 2:pos + seg_len]
            if marker == 0xE1 and (seg.startswith(b"Exif\x00\x00") or b"http://ns.adobe.com/xap" in seg[:64]):
                has_exif_or_mpo = True
            if marker == 0xE2 and seg.startswith(b"MPF\x00"):
                has_exif_or_mpo = True
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if len(seg) >= 5:
                    h, w = struct.unpack(">HH", seg[1:5])
            pos += seg_len
        return "JPEG", w, h, has_exif_or_mpo

    raise AssertionError(f"{path.name}: unsupported image format")


def _load_sync_module():
    loader = importlib.machinery.SourceFileLoader("sync_wallpapers", str(SYNC_SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _generate_keypair(tmp: Path) -> tuple[Path, str]:
    priv = tmp / "priv.pem"
    pub = tmp / "pub.der"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(priv)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(priv), "-pubout", "-outform", "DER", "-out", str(pub)], check=True, capture_output=True)
    return priv, base64.b64encode(pub.read_bytes()[12:]).decode("ascii")


def _make_signed(priv: Path, tmp: Path, *, schema_version: int = 1, expires_at: str | None = None, license_type: str = "standard", board_hash: str = "a" * 64) -> dict[str, str]:
    payload: dict[str, object] = {
        "schema_version": schema_version,
        "key_id": "test-key-v1",
        "product_edition": PRODUCT_EDITION,
        "license_id": 7,
        "license_code_suffix": "1111",
        "board_model_hash": board_hash,
        "hw_fingerprint_hash": "b" * 64,
        "activated_at": "2026-12-15T00:00:00Z",
        "license_type": license_type,
    }
    if expires_at is not None:
        payload["expires_at"] = expires_at
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    msg = tmp / "msg.bin"
    sig = tmp / "sig.bin"
    msg.write_bytes(raw)
    subprocess.run(
        ["openssl", "pkeyutl", "-sign", "-inkey", str(priv), "-rawin", "-in", str(msg), "-out", str(sig)],
        check=True,
        capture_output=True,
    )
    return {
        "payload": base64.b64encode(raw).decode("ascii"),
        "signature": base64.b64encode(sig.read_bytes()).decode("ascii"),
    }


class ProWallpapersPackageTests(unittest.TestCase):
    def test_assets_are_exif_free_standard_images_matching_xml(self):
        wallpapers_dir = ROOT / "assets" / "wallpapers"
        xml_path = ROOT / "assets" / "anduinos-pro.xml"
        files = sorted(p for p in wallpapers_dir.iterdir() if p.is_file())
        self.assertEqual(len(files), 15)

        tree = ET.parse(xml_path)
        xml_filenames = {
            Path(node.text.strip()).name
            for node in tree.findall(".//wallpaper/filename")
            if node.text
        }
        self.assertEqual(xml_filenames, {p.name for p in files})

        for path in files:
            fmt, w, h, has_exif_or_mpo = _inspect_image_stdlib(path)
            self.assertIn(fmt, ("JPEG", "PNG"), f"{path.name} must be standard JPEG/PNG, not {fmt}")
            self.assertFalse(has_exif_or_mpo, f"{path.name} must not contain EXIF/GPS or MPO metadata")
            self.assertGreaterEqual(w, 2560, f"{path.name} width too small ({w})")
            self.assertGreater(w, h, f"{path.name} must be landscape ({w}x{h})")

    def test_sync_publishes_only_when_licensed_preserves_after_expiry_and_prunes_on_upgrade(self):
        sync_mod = _load_sync_module()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            priv, pub_b64 = _generate_keypair(tmp)
            keys = {"test-key-v1": pub_b64}
            etc_dir = tmp / "etc" / "anduinos"
            staging_dir = tmp / "staging"
            (staging_dir / "wallpapers").mkdir(parents=True)
            (staging_dir / "wallpapers" / "wall-a.jpg").write_bytes(b"IMG-A-V1")
            (staging_dir / "wallpapers" / "wall-b.png").write_bytes(b"IMG-B-V1")
            (staging_dir / "anduinos-pro.xml").write_text("<wallpapers>v1</wallpapers>\n", encoding="utf-8")

            target_dir = tmp / "backgrounds" / "anduinos-pro"
            xml_target = tmp / "gnome-bg" / "anduinos-pro.xml"
            board_h = "a" * 64

            # 1. Community (unlicensed): nothing published!
            synced, count = sync_mod.sync_wallpapers(
                staging_dir=staging_dir,
                target_dir=target_dir,
                xml_target=xml_target,
                etc_dir=etc_dir,
                board_model_hash=board_h,
                public_keys=keys,
            )
            self.assertFalse(synced)
            self.assertEqual(count, 0)
            self.assertFalse(target_dir.exists())
            self.assertFalse(xml_target.exists())

            # 2. Active 30-day Preview: publishes all staged wallpapers + XML
            exp = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
            env = _make_signed(priv, tmp, schema_version=2, expires_at=exp, license_type="preview", board_hash=board_h)
            write_verified_license(env, etc_dir, public_keys=keys)

            synced, count = sync_mod.sync_wallpapers(
                staging_dir=staging_dir,
                target_dir=target_dir,
                xml_target=xml_target,
                etc_dir=etc_dir,
                board_model_hash=board_h,
                public_keys=keys,
            )
            self.assertTrue(synced)
            self.assertEqual(count, 2)
            self.assertEqual((target_dir / "wall-a.jpg").read_bytes(), b"IMG-A-V1")
            self.assertEqual((target_dir / "wall-b.png").read_bytes(), b"IMG-B-V1")
            self.assertEqual(xml_target.read_text(encoding="utf-8"), "<wallpapers>v1</wallpapers>\n")

            # 3. Package upgrade while licensed: adds wall-c, updates wall-a, prunes removed wall-b
            (staging_dir / "wallpapers" / "wall-b.png").unlink()
            (staging_dir / "wallpapers" / "wall-a.jpg").write_bytes(b"IMG-A-V2")
            (staging_dir / "wallpapers" / "wall-c.jpg").write_bytes(b"IMG-C-V2")
            (staging_dir / "anduinos-pro.xml").write_text("<wallpapers>v2</wallpapers>\n", encoding="utf-8")

            synced, count = sync_mod.sync_wallpapers(
                staging_dir=staging_dir,
                target_dir=target_dir,
                xml_target=xml_target,
                etc_dir=etc_dir,
                board_model_hash=board_h,
                public_keys=keys,
            )
            self.assertTrue(synced)
            self.assertEqual(count, 2)
            self.assertEqual((target_dir / "wall-a.jpg").read_bytes(), b"IMG-A-V2")
            self.assertEqual((target_dir / "wall-c.jpg").read_bytes(), b"IMG-C-V2")
            self.assertFalse((target_dir / "wall-b.png").exists())
            self.assertEqual(xml_target.read_text(encoding="utf-8"), "<wallpapers>v2</wallpapers>\n")

            # 4. Day 31 Preview expired: sync returns False AND NEVER deletes published wallpapers!
            synced, count = sync_mod.sync_wallpapers(
                staging_dir=staging_dir,
                target_dir=target_dir,
                xml_target=xml_target,
                etc_dir=etc_dir,
                board_model_hash=board_h,
                public_keys=keys,
                now=datetime.now(timezone.utc) + timedelta(days=31),
            )
            self.assertFalse(synced)
            self.assertEqual(count, 0)
            self.assertTrue((target_dir / "wall-a.jpg").is_file())
            self.assertTrue((target_dir / "wall-c.jpg").is_file())
            self.assertTrue(xml_target.is_file())

            # 5. Package uninstall (--remove) cleans up cleanly
            sync_mod.remove_published_wallpapers(target_dir=target_dir, xml_target=xml_target)
            self.assertFalse(target_dir.exists())
            self.assertFalse(xml_target.exists())

    def test_cli_prints_friendly_activation_notice_for_non_pro_and_exits_zero(self):
        sync_mod = _load_sync_module()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            staging_dir = tmp / "staging"
            (staging_dir / "wallpapers").mkdir(parents=True)
            (staging_dir / "wallpapers" / "wall-a.jpg").write_bytes(b"IMG-A")
            (staging_dir / "anduinos-pro.xml").write_text("<wallpapers/>\n", encoding="utf-8")
            target_dir = tmp / "backgrounds" / "anduinos-pro"
            xml_target = tmp / "gnome-bg" / "anduinos-pro.xml"
            etc_dir = tmp / "etc" / "anduinos"

            # 1. Unactivated / non-Pro install: exits 0 cleanly and instructs user to activate & reinstall
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = sync_mod.main([
                    "--staging-dir", str(staging_dir),
                    "--target-dir", str(target_dir),
                    "--xml-target", str(xml_target),
                    "--etc-dir", str(etc_dir),
                ])
            self.assertEqual(rc, 0)
            msg = err.getvalue()
            self.assertIn("not activated", msg)
            self.assertIn("www.anduinos.com/pro", msg)
            self.assertIn("sudo apt install --reinstall anduinos-wallpapers-pro", msg)
            self.assertFalse(target_dir.exists())

            # 2. Previously published (e.g. expired Preview): exits 0, preserves files, and notes kept wallpapers
            xml_target.parent.mkdir(parents=True, exist_ok=True)
            xml_target.write_text("<wallpapers/>\n", encoding="utf-8")
            err2 = io.StringIO()
            with contextlib.redirect_stderr(err2):
                rc2 = sync_mod.main([
                    "--staging-dir", str(staging_dir),
                    "--target-dir", str(target_dir),
                    "--xml-target", str(xml_target),
                    "--etc-dir", str(etc_dir),
                ])
            self.assertEqual(rc2, 0)
            self.assertIn("previously installed Pro wallpapers have been kept", err2.getvalue())
            self.assertTrue(xml_target.is_file())

    def test_copyright_and_license_metadata_split_scripts_from_wallpapers(self):
        copyright_path = ROOT / "COPYRIGHT"
        aosproj_path = ROOT / "anduinos-wallpapers-pro.aosproj"
        self.assertTrue(copyright_path.is_file(), "COPYRIGHT file must exist")

        copyright_text = copyright_path.read_text(encoding="utf-8")
        aosproj_tree = ET.parse(aosproj_path)

        license_node = aosproj_tree.find(".//LicenseType")
        self.assertIsNotNone(license_node)
        license_type = (license_node.text or "").strip()
        self.assertNotIn(license_type, ("GPL-3.0", "GPL-3.0-only", "GPL-3.0-or-later"))
        self.assertIn("GPL-3.0-only", license_type)
        self.assertIn("LicenseRef-AnduinOS-Wallpapers-Pro", license_type)

        include_files = {
            (node.attrib.get("Include"), node.attrib.get("Target"))
            for node in aosproj_tree.findall(".//IncludeFile")
        }
        self.assertIn(
            ("COPYRIGHT", "/usr/share/doc/anduinos-wallpapers-pro/copyright"),
            include_files,
            "COPYRIGHT must be installed to /usr/share/doc/anduinos-wallpapers-pro/copyright",
        )

        # Every bundled wallpaper file must be explicitly accounted for in COPYRIGHT.
        for path in sorted((ROOT / "assets" / "wallpapers").iterdir()):
            if path.is_file():
                self.assertIn(
                    f"assets/wallpapers/{path.name}",
                    copyright_text,
                    f"{path.name} missing from COPYRIGHT",
                )

        # Photographer attribution and non-open-source redistribution restriction must stay intact.
        self.assertIn("Copyright: 2026 aimeeking", copyright_text)
        self.assertIn("NOT licensed under the GNU GPL", copyright_text)
        self.assertIn("third-party commercial redistribution", copyright_text)

    def test_sync_wallpapers_bypass_payment_emits_gpl_notice_and_publishes(self):
        mod = _load_sync_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            staging = tmp / "staging"
            (staging / "wallpapers").mkdir(parents=True)
            (staging / "wallpapers" / "sample.jpg").write_bytes(b"fake-jpg-data")
            (staging / "anduinos-pro.xml").write_text("<wallpapers/>\n", encoding="utf-8")
            target = tmp / "target"
            xml_target = tmp / "anduinos-pro.xml"
            etc_dir = tmp / "empty-etc"
            etc_dir.mkdir()

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = mod.main([
                    "--staging-dir", str(staging),
                    "--target-dir", str(target),
                    "--xml-target", str(xml_target),
                    "--etc-dir", str(etc_dir),
                    "--bypass-payment",
                ])
            self.assertEqual(rc, 0)
            self.assertIn("https://www.anduinos.com/pro", err.getvalue())
            self.assertIn("GPL", err.getvalue())
            self.assertTrue((target / "sample.jpg").is_file())
            self.assertTrue(xml_target.is_file())


if __name__ == "__main__":
    unittest.main()
