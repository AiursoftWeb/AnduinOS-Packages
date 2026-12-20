"""Unit tests for ESRP Sign integration and Recovery Environment trust chain."""

from __future__ import annotations

import base64
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


esrp = load_module("esrp_sign", REPO_ROOT / "lib/esrp-sign.py")
deploy = load_module("re_deploy", ROOT / "src/deploy.py")


def generate_test_keypair(directory: Path, label: str = "test-re-key") -> tuple[Path, str, Path]:
    """Generate an ephemeral RSA-3072 OpenPGP key matching EsrpSign/OpenPgp.cs."""
    home = directory / f"gnupg-{label}"
    home.mkdir(mode=0o700, parents=True)
    common = [
        "gpg", "--homedir", str(home), "--no-options", "--batch", "--yes",
        "--no-tty", "--pinentry-mode", "loopback", "--passphrase", "",
    ]
    subprocess.run([*common, "--quick-generate-key", f"ESRP Test {label}", "rsa3072", "sign", "0"], check=True, capture_output=True)
    listing = subprocess.check_output([*common, "--with-colons", "--list-keys"], text=True)
    fingerprint = next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))
    pubkey = directory / f"{label}.gpg"
    pubkey.write_bytes(subprocess.check_output([*common, "--export", fingerprint]))
    return home, fingerprint, pubkey


def gpg_detach_sign(home: Path, fingerprint: str, data: bytes) -> bytes:
    """Produce a DetachedBinary SHA-256 signature matching EsrpSign/OpenPgp.cs."""
    return subprocess.check_output(
        [
            "gpg", "--homedir", str(home), "--no-options", "--batch", "--yes",
            "--no-tty", "--pinentry-mode", "loopback", "--passphrase", "",
            "--digest-algo", "SHA256", "--local-user", fingerprint,
            "--output", "-", "--detach-sign",
        ],
        input=data,
    )


class MockEsrpServer:
    def __init__(self, key_id: str, api_key: str, passphrase: str, home: Path, fingerprint: str, pubkey_bytes: bytes):
        self.key_id = key_id
        self.api_key = api_key
        self.passphrase = passphrase
        self.home = home
        self.fingerprint = fingerprint
        self.pubkey_bytes = pubkey_bytes
        self.requests: list[tuple[str, str]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                outer.requests.append(("GET", self.path))
                if self.path == f"/SigningKeys/PublicKey/{outer.key_id}":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    self.wfile.write(outer.pubkey_bytes)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                outer.requests.append(("POST", self.path))
                if self.headers.get("Authorization") != f"Bearer {outer.api_key}":
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"Code": -8, "Message": "Unauthorized"}).encode())
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if self.path == f"/api/v1/signing-keys/{outer.key_id}/sign":
                    payload = json.loads(body.decode("utf-8"))
                    if payload.get("passphrase") != outer.passphrase:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(json.dumps({"Code": -1, "Message": "Wrong passphrase"}).encode())
                        return
                    raw = base64.b64decode(payload["data"])
                    sig = gpg_detach_sign(outer.home, outer.fingerprint, raw)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "Code": 2,
                        "Message": "Data signed.",
                        "Signature": base64.b64encode(sig).decode("ascii"),
                    }).encode())
                    return
                if self.path.startswith(f"/api/v1/signing-keys/{outer.key_id}/sign-file"):
                    ctype = self.headers.get("Content-Type", "")
                    boundary = ctype.split("boundary=", 1)[1].encode("ascii")
                    parts = body.split(b"--" + boundary)
                    passphrase_part = parts[1].split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
                    file_part = parts[2].split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
                    if passphrase_part.decode("utf-8") != outer.passphrase:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(json.dumps({"Code": -1, "Message": "Wrong passphrase"}).encode())
                        return
                    sig = gpg_detach_sign(outer.home, outer.fingerprint, file_part)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "Code": 2,
                        "Message": "Data signed.",
                        "Signature": base64.b64encode(sig).decode("ascii"),
                    }).encode())
                    return
                self.send_response(404)
                self.end_headers()

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class TrustChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="re-trust-tests-"))
        cls.home, cls.fpr, cls.pubkey = generate_test_keypair(cls.tmp, "primary")
        cls.other_home, cls.other_fpr, cls.other_pubkey = generate_test_keypair(cls.tmp, "other")

    @classmethod
    def tearDownClass(cls):
        for home in (cls.home, cls.other_home):
            subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"],
                           capture_output=True)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _build_signed_payload(self, directory: Path, arch: str = "amd64") -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        vmlinuz = b"fake-vmlinuz-bytes-" + os.urandom(256)
        initrd = b"\x1f\x8b\x08\x00" + os.urandom(512)
        (directory / "vmlinuz").write_bytes(vmlinuz)
        (directory / "initrd.img").write_bytes(initrd)
        hashes = {
            "vmlinuz": hashlib.sha256(vmlinuz).hexdigest(),
            "initrd.img": hashlib.sha256(initrd).hexdigest(),
        }
        (directory / "manifest.json").write_text(json.dumps({
            "schema": 1, "architecture": arch, "kernel": "6.14.0-generic", "files": hashes,
        }) + "\n")
        sums = f"{hashes['vmlinuz']}  vmlinuz\n{hashes['initrd.img']}  initrd.img\n".encode("ascii")
        (directory / "SHA256SUMS").write_bytes(sums)
        (directory / "SHA256SUMS.sig").write_bytes(gpg_detach_sign(self.home, self.fpr, sums))
        return directory

    def test_esrp_client_fetch_and_sign_small_and_large(self):
        key_id = "a9925bf1-399c-47b9-8b68-994e87a8a46d"
        api_key = "esrp_" + "a" * 64
        passphrase = "test-passphrase-valid-123"
        pubkey_bytes = self.pubkey.read_bytes()
        pubkey_sha = hashlib.sha256(pubkey_bytes).hexdigest()

        with MockEsrpServer(key_id, api_key, passphrase, self.home, self.fpr, pubkey_bytes) as server:
            with tempfile.TemporaryDirectory() as work:
                root = Path(work)
                fetched = root / "fetched.gpg"
                esrp.fetch_public_key(key_id, pubkey_sha, fetched, server=server.url)
                self.assertEqual(fetched.read_bytes(), pubkey_bytes)

                with self.assertRaises(esrp.EsrpSignError):
                    esrp.fetch_public_key(key_id, "0" * 64, root / "bad.gpg", server=server.url)

                # Small file uses JSON /sign endpoint.
                small = root / "SHA256SUMS"
                small.write_text("deadbeef" * 8 + "  vmlinuz\n", encoding="ascii")
                small_sig = root / "SHA256SUMS.sig"
                esrp.sign_file(
                    small, small_sig,
                    signature_format="detached-binary",
                    server=server.url,
                    api_key=api_key,
                    key_id=key_id,
                    passphrase=passphrase,
                    expected_key_id=key_id,
                    verify_pubkey=fetched,
                )
                self.assertTrue(small_sig.is_file())

                # Larger file (>64 KiB) uses multipart/mixed /sign-file endpoint.
                large = root / "large.bin"
                large.write_bytes(os.urandom(70 * 1024))
                large_sig = root / "large.bin.sig"
                esrp.sign_file(
                    large, large_sig,
                    signature_format="detached-binary",
                    server=server.url,
                    api_key=api_key,
                    key_id=key_id,
                    passphrase=passphrase,
                    verify_pubkey=fetched,
                )
                self.assertTrue(large_sig.is_file())

                # Wrong verification key fails closed and does not write output.
                rejected = root / "rejected.sig"
                with self.assertRaises(esrp.EsrpSignError):
                    esrp.sign_file(
                        small, rejected,
                        signature_format="detached-binary",
                        server=server.url,
                        api_key=api_key,
                        key_id=key_id,
                        passphrase=passphrase,
                        verify_pubkey=self.other_pubkey,
                    )
                self.assertFalse(rejected.exists())

                # Wrong expected key ID fails closed before making HTTP calls.
                with self.assertRaises(esrp.EsrpSignError):
                    esrp.sign_file(
                        small, rejected,
                        server=server.url,
                        api_key=api_key,
                        key_id=key_id,
                        passphrase=passphrase,
                        expected_key_id="00000000-0000-0000-0000-000000000000",
                    )

                # Non-HTTPS non-loopback server is rejected.
                with self.assertRaises(esrp.EsrpSignError):
                    esrp.validate_server_url("http://esrp-sign.aiursoft.com")

    def test_verify_payload_positive_and_negative_cases(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            valid = self._build_signed_payload(root / "valid", arch="amd64")
            manifest = deploy.verify_payload(valid, keyring=self.pubkey, expected_arch="amd64")
            self.assertEqual(manifest["architecture"], "amd64")

            # Tampered initrd.img (1 byte flipped) must fail.
            tampered_initrd = self._build_signed_payload(root / "tampered-initrd", arch="amd64")
            data = bytearray((tampered_initrd / "initrd.img").read_bytes())
            data[-1] ^= 0x01
            (tampered_initrd / "initrd.img").write_bytes(bytes(data))
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                deploy.verify_payload(tampered_initrd, keyring=self.pubkey, expected_arch="amd64")

            # Tampered vmlinuz (1 byte flipped) must fail.
            tampered_kernel = self._build_signed_payload(root / "tampered-kernel", arch="amd64")
            data = bytearray((tampered_kernel / "vmlinuz").read_bytes())
            data[0] ^= 0x01
            (tampered_kernel / "vmlinuz").write_bytes(bytes(data))
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                deploy.verify_payload(tampered_kernel, keyring=self.pubkey, expected_arch="amd64")

            # Tampered SHA256SUMS must fail signature check.
            tampered_sums = self._build_signed_payload(root / "tampered-sums", arch="amd64")
            (tampered_sums / "SHA256SUMS").write_text(
                (tampered_sums / "SHA256SUMS").read_text() + "\n"
            )
            with self.assertRaisesRegex(RuntimeError, "signature"):
                deploy.verify_payload(tampered_sums, keyring=self.pubkey, expected_arch="amd64")

            # Tampered signature must fail.
            tampered_sig = self._build_signed_payload(root / "tampered-sig", arch="amd64")
            sig = bytearray((tampered_sig / "SHA256SUMS.sig").read_bytes())
            sig[-5] ^= 0xFF
            (tampered_sig / "SHA256SUMS.sig").write_bytes(bytes(sig))
            with self.assertRaisesRegex(RuntimeError, "signature"):
                deploy.verify_payload(tampered_sig, keyring=self.pubkey, expected_arch="amd64")

            # Signed with wrong key must fail.
            with self.assertRaisesRegex(RuntimeError, "signature"):
                deploy.verify_payload(valid, keyring=self.other_pubkey, expected_arch="amd64")

            # Missing signature must fail.
            missing_sig = self._build_signed_payload(root / "missing-sig", arch="amd64")
            (missing_sig / "SHA256SUMS.sig").unlink()
            with self.assertRaisesRegex(RuntimeError, "SHA256SUMS.sig"):
                deploy.verify_payload(missing_sig, keyring=self.pubkey, expected_arch="amd64")

            # Architecture mismatch must fail.
            with self.assertRaisesRegex(RuntimeError, "architecture"):
                deploy.verify_payload(valid, keyring=self.pubkey, expected_arch="arm64")

    def test_recovery_menu_enforces_efi_verification_and_valid_grub_syntax(self):
        plain = {
            "schema": 1,
            "root_uuid": "11111111-1111-1111-1111-111111111111",
            "volume_uuid": "22222222-2222-2222-2222-222222222222",
        }
        luks = {
            **plain,
            "luks_uuid": "33333333-3333-3333-3333-333333333333",
        }
        for binding in (plain, luks):
            menu = deploy.recovery_menu(binding, "quiet splash clk_ignore_unused")
            self.assertIn('if [ "$grub_platform" = "efi" ]; then', menu)
            self.assertIn('if anduinos_verify_recovery "($recovery)/anduinos-recovery-env/current"; then', menu)
            self.assertIn("Refusing to boot unverified AnduinOS Recovery Environment.", menu)
            self.assertIn("clk_ignore_unused", menu)
            self.assertNotIn("quiet", menu)
            if shutil.which("grub-script-check"):
                with tempfile.NamedTemporaryFile(mode="w", suffix=".cfg", delete=False) as cfg:
                    cfg.write(menu)
                    cfg_path = Path(cfg.name)
                try:
                    result = subprocess.run(["grub-script-check", str(cfg_path)], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                finally:
                    cfg_path.unlink(missing_ok=True)


    def test_encrypted_root_accepts_additional_crypttab_options_and_rejects_broken_bindings(self):
        luks_uuid = "33333333-3333-4333-8333-333333333333"

        def run_encrypted_root(crypttab_text: str):
            with tempfile.TemporaryDirectory() as work:
                root = Path(work)
                crypttab = root / "crypttab"
                crypttab.write_text(crypttab_text, encoding="utf-8")
                machine_key = root / "machine.key"
                machine_key.write_bytes(b"k" * 64)
                machine_key.chmod(0o600)
                real_path = Path

                def fake_path(arg):
                    if arg == "/etc/crypttab":
                        return crypttab
                    if arg == "/etc/anduinos-luks/machine.key":
                        return machine_key
                    return real_path(arg)

                def fake_run(*args, check=True):
                    if args[0] == "lsblk":
                        return "/dev/mapper/anduinos-root crypt\n/dev/nvme0n1p3 part\n/dev/nvme0n1 disk"
                    if args[:2] == ("cryptsetup", "isLuks"):
                        return ""
                    if args[:2] == ("cryptsetup", "luksUUID"):
                        return luks_uuid
                    if args[:2] == ("cryptsetup", "open"):
                        return ""
                    raise AssertionError(f"Unexpected command: {args}")

                stat_result = machine_key.stat()
                fake_stat = os.stat_result((
                    stat_result.st_mode,
                    stat_result.st_ino,
                    stat_result.st_dev,
                    stat_result.st_nlink,
                    0,
                    stat_result.st_gid,
                    stat_result.st_size,
                    stat_result.st_atime,
                    stat_result.st_mtime,
                    stat_result.st_ctime,
                ))
                with patch.object(deploy, "run", side_effect=fake_run), \
                        patch.object(deploy, "Path", side_effect=fake_path), \
                        patch.object(type(machine_key), "stat", return_value=fake_stat):
                    return deploy.encrypted_root("/dev/mapper/anduinos-root")

        for valid_options in (
            "luks,x-initrd.attach",
            "luks,discard,x-initrd.attach",
            "luks,discard,no-read-workqueue,no-write-workqueue,x-initrd.attach",
            "luks,discard,fido2-device=auto,x-initrd.attach",
        ):
            with self.subTest(valid_options=valid_options):
                result = run_encrypted_root(f"# comment\nanduinos-root UUID={luks_uuid} none {valid_options}\n")
                self.assertEqual(result, {"luks_uuid": luks_uuid})

        for invalid_entry in (
            f"anduinos-root UUID={luks_uuid} none luks,discard\n",
            f"anduinos-root UUID={luks_uuid} none plain,discard,x-initrd.attach\n",
            f"anduinos-root UUID={luks_uuid} /etc/custom.key luks,discard,x-initrd.attach\n",
            f"anduinos-root UUID=44444444-4444-4444-8444-444444444444 none luks,discard,x-initrd.attach\n",
            f"anduinos-root UUID={luks_uuid} none luks,discard,x-initrd.attach extra\n",
            (
                f"anduinos-root UUID={luks_uuid} none luks,discard,x-initrd.attach\n"
                f"anduinos-root UUID={luks_uuid} none luks,x-initrd.attach\n"
            ),
        ):
            with self.subTest(invalid_entry=invalid_entry):
                with self.assertRaisesRegex(RuntimeError, "installer's root binding"):
                    run_encrypted_root(invalid_entry)


if __name__ == "__main__":
    unittest.main()
