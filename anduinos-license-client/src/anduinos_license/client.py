"""Online activation client and installer 4-case decision engine."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
import urllib.error
import urllib.request
from typing import Callable

from .archive import lookup_code_in_archive
from .code import code_suffix, try_normalize_code
from .crypto import LicenseVerificationError, verify_signed_license
from .hardware import HardwareIdentity, probe_hardware_identity
from .protocol import (
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_SERVER_URL,
    USER_AGENT,
)
from .state import install_license_privileged


class ActivationOutcome(str, Enum):
    """Canonical outcome for installer and installed-OS activation."""

    ONLINE_ACTIVATED = "online-activated"
    OFFLINE_APPROVED = "offline-approved"
    INVALID_FORMAT = "invalid-format"
    NOT_IN_ARCHIVE = "not-in-archive"
    SERVER_REJECTED = "server-rejected"
    NETWORK_ERROR = "network-error"
    ARCHIVE_UNAVAILABLE = "archive-unavailable"


@dataclass(frozen=True)
class ActivationResult:
    """Structured result of an activation attempt."""

    outcome: ActivationOutcome
    granted: bool
    error_code: str = ""
    server_message: str = ""
    signed_license: dict[str, str] | None = None
    license_id: int | None = None
    license_code_suffix: str | None = None
    active_devices: int | None = None
    max_active_devices: int | None = None


def _parse_json_bytes(raw: bytes) -> dict[str, object] | None:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _default_open(request: urllib.request.Request, timeout: float):
    return urllib.request.urlopen(request, timeout=timeout)


def activate_online(
    code: str,
    hardware: HardwareIdentity,
    *,
    server_url: str = DEFAULT_SERVER_URL,
    timeout: float = 15.0,
    hostname_override: str | None = None,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
    opener: Callable[[urllib.request.Request, float], object] | None = None,
) -> ActivationResult:
    """Contact ``POST /api/pro/activate`` and verify the returned license offline.

    Explicitly distinguishes authoritative server rejection (HTTP 400/403/409)
    from genuine transport / server-outage errors (URLError, timeout, 5xx).
    """
    normalized = try_normalize_code(code)
    if normalized is None:
        return ActivationResult(
            outcome=ActivationOutcome.INVALID_FORMAT,
            granted=False,
            error_code="INVALID_FORMAT",
        )

    endpoint = server_url.rstrip("/") + "/api/pro/activate"
    body = json.dumps({
        "code": normalized,
        "hw_fingerprint_hash": hardware.hw_fingerprint_hash,
        "board_model_hash": hardware.board_model_hash,
        "motherboard_model": hardware.motherboard_model,
        "hostname": (hostname_override or hardware.hostname or "anduinos")[:256],
    }).encode("utf-8")

    request = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    open_fn = opener or _default_open

    try:
        response = open_fn(request, timeout)
        try:
            status = getattr(response, "status", 200)
            raw = response.read()
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
    except urllib.error.HTTPError as http_error:
        status = int(getattr(http_error, "code", 0) or 0)
        try:
            raw = http_error.read()
        except Exception:
            raw = b""
        finally:
            try:
                http_error.close()
            except Exception:
                pass
        data = _parse_json_bytes(raw)

        # Authoritative server rejection (Case 3).
        # Note: a Cloudflare HTML 403 block without JSON body is treated as a
        # transport/proxy error rather than claiming the user's code is revoked.
        if status in (400, 403, 409) and data is not None:
            error_code = str(data.get("error_code") or f"HTTP_{status}")
            message = str(data.get("message") or "")
            return ActivationResult(
                outcome=ActivationOutcome.SERVER_REJECTED,
                granted=False,
                error_code=error_code,
                server_message=message,
                active_devices=data.get("active_devices") if isinstance(data.get("active_devices"), int) else None,
                max_active_devices=data.get("max_active_devices") if isinstance(data.get("max_active_devices"), int) else None,
            )

        return ActivationResult(
            outcome=ActivationOutcome.NETWORK_ERROR,
            granted=False,
            error_code=f"HTTP_{status}" if status else "NETWORK_UNREACHABLE",
            server_message=str(data.get("message") or "") if data else "",
        )
    except (urllib.error.URLError, TimeoutError, OSError):
        return ActivationResult(
            outcome=ActivationOutcome.NETWORK_ERROR,
            granted=False,
            error_code="NETWORK_UNREACHABLE",
        )

    if status != 200:
        return ActivationResult(
            outcome=ActivationOutcome.NETWORK_ERROR,
            granted=False,
            error_code=f"HTTP_{status}",
        )

    data = _parse_json_bytes(raw)
    if data is None or data.get("success") is not True:
        return ActivationResult(
            outcome=ActivationOutcome.NETWORK_ERROR,
            granted=False,
            error_code="INVALID_SERVER_RESPONSE",
        )

    signed = data.get("license_signed")
    if not isinstance(signed, dict):
        return ActivationResult(
            outcome=ActivationOutcome.NETWORK_ERROR,
            granted=False,
            error_code="MISSING_SIGNED_LICENSE",
        )

    try:
        verified = verify_signed_license(
            signed,
            public_keys=public_keys,
            openssl_bin=openssl_bin,
        )
    except LicenseVerificationError:
        return ActivationResult(
            outcome=ActivationOutcome.NETWORK_ERROR,
            granted=False,
            error_code="UNVERIFIED_SERVER_RESPONSE",
        )

    return ActivationResult(
        outcome=ActivationOutcome.ONLINE_ACTIVATED,
        granted=True,
        error_code="",
        server_message=str(data.get("message") or ""),
        signed_license=verified.to_dict(),
        license_id=verified.license_id,
        license_code_suffix=verified.license_code_suffix,
        active_devices=data.get("active_devices") if isinstance(data.get("active_devices"), int) else None,
        max_active_devices=data.get("max_active_devices") if isinstance(data.get("max_active_devices"), int) else None,
    )


def activate_for_installer(
    code: str,
    *,
    archive_dir: Path = DEFAULT_ARCHIVE_DIR,
    server_url: str = DEFAULT_SERVER_URL,
    timeout: float = 12.0,
    hardware: HardwareIdentity | None = None,
    hostname_override: str | None = None,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
    opener: Callable[[urllib.request.Request, float], object] | None = None,
) -> ActivationResult:
    """Execute the installer's exact 4-case Pro activation policy.

    - Case 1: Invalid format or absent from the verified ISO ``licenses.bin`` ->
      rejected immediately (online or offline).
    - Case 2: Local check passes + server accepts -> ``ONLINE_ACTIVATED`` with
      verified ``signed_license`` to write into ``/target/etc/anduinos/license.json``.
    - Case 3: Local check passes + server explicitly rejects (400/403/409) ->
      ``SERVER_REJECTED`` immediately; NEVER falls back to offline pass.
    - Case 4: Local check passes + genuinely offline / server unreachable ->
      ``OFFLINE_APPROVED`` with ``signed_license=None`` (Pro installation
      unlocked; user activates online later inside Driver Center).
    """
    normalized = try_normalize_code(code)
    if normalized is None:
        return ActivationResult(
            outcome=ActivationOutcome.INVALID_FORMAT,
            granted=False,
            error_code="INVALID_FORMAT",
        )

    in_archive = lookup_code_in_archive(
        normalized,
        archive_dir=archive_dir,
        verify_signature=True,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
    )
    if in_archive is False:
        return ActivationResult(
            outcome=ActivationOutcome.NOT_IN_ARCHIVE,
            granted=False,
            error_code="INVALID_CODE",
        )

    hw = hardware or probe_hardware_identity(hostname_override=hostname_override)
    online = activate_online(
        normalized,
        hw,
        server_url=server_url,
        timeout=timeout,
        hostname_override=hostname_override,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
        opener=opener,
    )

    if online.outcome is ActivationOutcome.ONLINE_ACTIVATED:
        return online

    if online.outcome is ActivationOutcome.SERVER_REJECTED:
        # Case 3: explicit rejection from server NEVER falls back to offline.
        return online

    # Transport / server outage: allow offline pass ONLY if the verified ISO
    # archive positively matched the code.
    if in_archive is True:
        return ActivationResult(
            outcome=ActivationOutcome.OFFLINE_APPROVED,
            granted=True,
            error_code="",
            signed_license=None,
            license_code_suffix=code_suffix(normalized),
        )

    return ActivationResult(
        outcome=ActivationOutcome.ARCHIVE_UNAVAILABLE,
        granted=False,
        error_code="ARCHIVE_UNAVAILABLE",
    )


def activate_installed_system(
    code: str,
    *,
    server_url: str = DEFAULT_SERVER_URL,
    timeout: float = 15.0,
    hardware: HardwareIdentity | None = None,
    hostname_override: str | None = None,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
    opener: Callable[[urllib.request.Request, float], object] | None = None,
    persist: bool = True,
) -> ActivationResult:
    """Activate an already-installed AnduinOS system online and save the license."""
    normalized = try_normalize_code(code)
    if normalized is None:
        return ActivationResult(
            outcome=ActivationOutcome.INVALID_FORMAT,
            granted=False,
            error_code="INVALID_FORMAT",
        )

    hw = hardware or probe_hardware_identity(hostname_override=hostname_override)
    result = activate_online(
        normalized,
        hw,
        server_url=server_url,
        timeout=timeout,
        hostname_override=hostname_override,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
        opener=opener,
    )
    if result.outcome is ActivationOutcome.ONLINE_ACTIVATED and persist and result.signed_license:
        install_license_privileged(
            result.signed_license,
            public_keys=public_keys,
            openssl_bin=openssl_bin,
        )
    return result
