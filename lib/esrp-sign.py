#!/usr/bin/env python3
"""Reusable ESRP Sign client for AnduinOS package builds and CI pipelines.

Calls https://esrp-sign.aiursoft.com using the runner-provided environment
variables (ESRP_API_KEY, ESRP_SIGNING_KEY_ID, ESRP_SIGNING_KEY_PASSPHRASE)
without storing private keys on build hosts or in repositories.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from uuid import UUID


DEFAULT_SERVER = "https://esrp-sign.aiursoft.com"
MAX_JSON_SIGN_BYTES = 64 * 1024
MAX_FILE_SIGN_BYTES = 64 * 1024 * 1024
CODE_JOB_DONE = 2

FORMATS = {
    "detached-binary": (0, "DetachedBinary"),
    "detached-armored": (1, "DetachedArmored"),
    "clearsign": (2, "ClearSigned"),
}


class EsrpSignError(RuntimeError):
    """Raised when an ESRP Sign request or verification fails."""


def validate_server_url(server: str) -> str:
    parsed = urllib.parse.urlsplit(server.strip())
    if parsed.scheme == "https" and parsed.netloc:
        return server.strip().rstrip("/")
    if parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        return server.strip().rstrip("/")
    raise EsrpSignError("ESRP server URL must use https:// (or loopback http:// for local tests)")


def validate_uuid(value: str, label: str) -> str:
    try:
        return str(UUID(value.strip()))
    except (ValueError, AttributeError) as error:
        raise EsrpSignError(f"Invalid {label}: expected a UUID") from error


def atomic_write_bytes(destination: Path, data: bytes, mode: int = 0o644) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, destination)
    finally:
        tmp_path.unlink(missing_ok=True)


def fetch_public_key(
    key_id: str,
    expected_sha256: str,
    output: Path,
    server: str = DEFAULT_SERVER,
    timeout: int = 60,
) -> bytes:
    base_url = validate_server_url(server)
    normalized_id = validate_uuid(key_id, "key ID")
    expected = expected_sha256.strip().lower()
    if len(expected) != 64 or any(ch not in "0123456789abcdef" for ch in expected):
        raise EsrpSignError("Expected SHA-256 must be a 64-character hexadecimal string")

    url = f"{base_url}/SigningKeys/PublicKey/{normalized_id}"
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read()
    except urllib.error.HTTPError as error:
        raise EsrpSignError(f"Failed to download ESRP public key (HTTP {error.code})") from None
    except urllib.error.URLError as error:
        raise EsrpSignError(f"Failed to download ESRP public key: {error.reason}") from None

    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise EsrpSignError(
            f"ESRP public key SHA-256 mismatch: expected {expected}, got {actual}"
        )
    atomic_write_bytes(output, data, mode=0o644)
    return data


def verify_signature(
    data_path: Path,
    signature_bytes: bytes,
    pubkey_path: Path,
    signature_format: str,
) -> None:
    if not pubkey_path.is_file():
        raise EsrpSignError(f"Verification public key is missing: {pubkey_path}")
    with tempfile.TemporaryDirectory(prefix="esrp-verify-") as tmpdir:
        sig_path = Path(tmpdir) / "payload.sig"
        sig_path.write_bytes(signature_bytes)
        if signature_format == "clearsign":
            command = ["gpgv", "--keyring", str(pubkey_path), str(sig_path)]
        else:
            command = ["gpgv", "--keyring", str(pubkey_path), str(sig_path), str(data_path)]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise EsrpSignError(f"Signature self-verification failed: {detail}")


def _extract_response_field(payload: dict, *names: str):
    for name in names:
        if name in payload:
            return payload[name]
    lower = {k.lower(): v for k, v in payload.items()}
    for name in names:
        if name.lower() in lower:
            return lower[name.lower()]
    return None


def _parse_sign_response(raw_body: bytes) -> bytes:
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise EsrpSignError("ESRP Sign returned a non-JSON response") from error
    if not isinstance(parsed, dict):
        raise EsrpSignError("ESRP Sign returned an unexpected JSON structure")
    code = _extract_response_field(parsed, "Code", "code")
    message = _extract_response_field(parsed, "Message", "message") or "unknown error"
    if code != CODE_JOB_DONE:
        raise EsrpSignError(f"ESRP Sign rejected request (code={code}): {message}")
    encoded = _extract_response_field(parsed, "Signature", "signature")
    if not isinstance(encoded, str) or not encoded:
        raise EsrpSignError("ESRP Sign response did not contain a signature")
    try:
        signature = base64.b64decode(encoded, validate=True)
    except ValueError as error:
        raise EsrpSignError("ESRP Sign returned invalid base64 signature data") from error
    if not signature:
        raise EsrpSignError("ESRP Sign returned an empty signature")
    return signature


def sign_file(
    input_path: Path,
    output_path: Path,
    *,
    signature_format: str = "detached-binary",
    server: str | None = None,
    api_key: str | None = None,
    key_id: str | None = None,
    passphrase: str | None = None,
    expected_key_id: str | None = None,
    verify_pubkey: Path | None = None,
    timeout: int = 240,
) -> bytes:
    if signature_format not in FORMATS:
        raise EsrpSignError(f"Unsupported signature format: {signature_format}")
    format_int, format_name = FORMATS[signature_format]

    base_url = validate_server_url(server or os.environ.get("ESRP_SERVER") or DEFAULT_SERVER)
    resolved_api_key = (api_key if api_key is not None else os.environ.get("ESRP_API_KEY", "")).strip()
    resolved_key_id = key_id if key_id is not None else os.environ.get("ESRP_SIGNING_KEY_ID", "")
    resolved_passphrase = (
        passphrase if passphrase is not None else os.environ.get("ESRP_SIGNING_KEY_PASSPHRASE", "")
    )

    if not resolved_api_key or "\r" in resolved_api_key or "\n" in resolved_api_key:
        raise EsrpSignError("ESRP_API_KEY is missing or malformed")
    normalized_key_id = validate_uuid(resolved_key_id, "ESRP_SIGNING_KEY_ID")
    if expected_key_id is not None:
        normalized_expected = validate_uuid(expected_key_id, "expected key ID")
        if normalized_key_id != normalized_expected:
            raise EsrpSignError(
                f"ESRP_SIGNING_KEY_ID ({normalized_key_id}) does not match expected key ID ({normalized_expected})"
            )
    passphrase_bytes = resolved_passphrase.encode("utf-8")
    if len(resolved_passphrase) < 12 or len(passphrase_bytes) > 256:
        raise EsrpSignError("ESRP_SIGNING_KEY_PASSPHRASE is missing or outside 12..256 UTF-8 bytes")

    if not input_path.is_file():
        raise EsrpSignError(f"Input file does not exist: {input_path}")
    data = input_path.read_bytes()
    if not data:
        raise EsrpSignError("Input file must not be empty")
    if len(data) > MAX_FILE_SIGN_BYTES:
        raise EsrpSignError(f"Input file exceeds ESRP Sign limit ({MAX_FILE_SIGN_BYTES} bytes)")

    headers = {
        "Authorization": f"Bearer {resolved_api_key}",
        "Accept": "application/json",
    }
    if len(data) <= MAX_JSON_SIGN_BYTES:
        url = f"{base_url}/api/v1/signing-keys/{normalized_key_id}/sign"
        body = json.dumps(
            {
                "passphrase": resolved_passphrase,
                "data": base64.b64encode(data).decode("ascii"),
                "format": format_int,
            }
        ).encode("utf-8")
        headers["Content-Type"] = "application/json"
    else:
        query = f"?format={format_name}" if format_int != 0 else ""
        url = f"{base_url}/api/v1/signing-keys/{normalized_key_id}/sign-file{query}"
        boundary = f"esrp-{secrets.token_hex(16)}"
        body = (
            f"--{boundary}\r\n"
            f"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        ).encode("ascii") + passphrase_bytes + (
            f"\r\n--{boundary}\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("ascii") + data + f"\r\n--{boundary}--\r\n".encode("ascii")
        headers["Content-Type"] = f"multipart/mixed; boundary={boundary}"

    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_response = response.read()
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            err_json = json.loads(error.read().decode("utf-8"))
            if isinstance(err_json, dict):
                detail = str(_extract_response_field(err_json, "Message", "message") or "")
        except Exception:
            detail = ""
        suffix = f": {detail}" if detail else ""
        raise EsrpSignError(f"ESRP Sign HTTP {error.code}{suffix}") from None
    except urllib.error.URLError as error:
        raise EsrpSignError(f"ESRP Sign request failed: {error.reason}") from None

    signature = _parse_sign_response(raw_response)
    if verify_pubkey is not None:
        verify_signature(input_path, signature, verify_pubkey, signature_format)
    atomic_write_bytes(output_path, signature, mode=0o644)
    return signature


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ESRP Sign CLI helper for AnduinOS builds")
    subparsers = parser.add_subparsers(dest="command", required=True)

    fetch_cmd = subparsers.add_parser("fetch-pubkey", help="Fetch and pin an ESRP Sign public key")
    fetch_cmd.add_argument("--key-id", required=True)
    fetch_cmd.add_argument("--sha256", required=True)
    fetch_cmd.add_argument("--output", required=True, type=Path)
    fetch_cmd.add_argument("--server", default=os.environ.get("ESRP_SERVER") or DEFAULT_SERVER)

    sign_cmd = subparsers.add_parser("sign", help="Sign a file via ESRP Sign")
    sign_cmd.add_argument("--input", required=True, type=Path)
    sign_cmd.add_argument("--output", required=True, type=Path)
    sign_cmd.add_argument("--format", choices=sorted(FORMATS), default="detached-binary")
    sign_cmd.add_argument("--verify-pubkey", type=Path)
    sign_cmd.add_argument("--expected-key-id")
    sign_cmd.add_argument("--server", default=os.environ.get("ESRP_SERVER") or DEFAULT_SERVER)

    args = parser.parse_args(argv)
    try:
        if args.command == "fetch-pubkey":
            fetch_public_key(args.key_id, args.sha256, args.output, server=args.server)
        elif args.command == "sign":
            sign_file(
                args.input,
                args.output,
                signature_format=args.format,
                server=args.server,
                expected_key_id=args.expected_key_id,
                verify_pubkey=args.verify_pubkey,
            )
    except EsrpSignError as error:
        print(f"esrp-sign: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
