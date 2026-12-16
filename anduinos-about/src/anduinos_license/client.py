"""Online precheck, activation client, and installer decision engine."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
import os
from pathlib import Path
import subprocess
import urllib.error
import urllib.request
from typing import Callable

from .archive import lookup_code_in_archive
from .code import code_suffix, try_normalize_code
from .crypto import LicenseVerificationError, verify_signed_license
from .hardware import (
    HardwareIdentity,
    collect_hardware_identity_privileged,
    probe_hardware_identity,
)
from .protocol import (
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_SERVER_URL,
    LICENSE_INSTALL_HELPER,
    SYSTEM_ETC_DIR,
    USER_AGENT,
)
from .state import (
    LicenseInstallError,
    install_license_privileged,
    read_unsigned_license,
    write_verified_license,
)


class ActivationOutcome(str, Enum):
    """Canonical outcome for installer precheck, installer activation, and aosver."""

    ONLINE_ELIGIBLE = "online-eligible"
    ONLINE_ACTIVATED = "online-activated"
    OFFLINE_APPROVED = "offline-approved"
    INVALID_FORMAT = "invalid-format"
    NOT_IN_ARCHIVE = "not-in-archive"
    SERVER_REJECTED = "server-rejected"
    NETWORK_ERROR = "network-error"
    ARCHIVE_UNAVAILABLE = "archive-unavailable"
    CANCELLED = "cancelled"
    NO_SAVED_CODE = "no-saved-code"


@dataclass(frozen=True)
class ActivationResult:
    """Structured result of a precheck or activation attempt."""

    outcome: ActivationOutcome
    granted: bool
    error_code: str = ""
    server_message: str = ""
    signed_license: dict[str, str] | None = None
    license_id: int | None = None
    license_code_suffix: str | None = None
    active_devices: int | None = None
    max_active_devices: int | None = None
    already_activated: bool = False
    is_preview: bool = False
    expires_at: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "outcome": self.outcome.value,
            "granted": self.granted,
            "error_code": self.error_code,
            "server_message": self.server_message,
            "signed_license": self.signed_license,
            "license_id": self.license_id,
            "license_code_suffix": self.license_code_suffix,
            "active_devices": self.active_devices,
            "max_active_devices": self.max_active_devices,
            "already_activated": self.already_activated,
            "is_preview": self.is_preview,
            "expires_at": self.expires_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "ActivationResult":
        outcome = ActivationOutcome(str(data["outcome"]))
        signed = data.get("signed_license")
        return cls(
            outcome=outcome,
            granted=bool(data.get("granted")),
            error_code=str(data.get("error_code") or ""),
            server_message=str(data.get("server_message") or ""),
            signed_license=signed if isinstance(signed, dict) else None,
            license_id=data.get("license_id") if isinstance(data.get("license_id"), int) else None,
            license_code_suffix=(
                str(data["license_code_suffix"])
                if isinstance(data.get("license_code_suffix"), str)
                else None
            ),
            active_devices=(
                data.get("active_devices") if isinstance(data.get("active_devices"), int) else None
            ),
            max_active_devices=(
                data.get("max_active_devices")
                if isinstance(data.get("max_active_devices"), int)
                else None
            ),
            already_activated=bool(data.get("already_activated", False)),
            is_preview=bool(data.get("is_preview", False)),
            expires_at=(
                str(data["expires_at"])
                if isinstance(data.get("expires_at"), str) and data.get("expires_at")
                else None
            ),
        )


def _parse_json_bytes(raw: bytes) -> dict[str, object] | None:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _default_open(request: urllib.request.Request, timeout: float):
    return urllib.request.urlopen(request, timeout=timeout)


def _post_json(
    endpoint: str,
    payload: dict[str, object],
    *,
    timeout: float,
    opener: Callable[[urllib.request.Request, float], object] | None = None,
) -> tuple[int, dict[str, object] | None, bool]:
    """POST JSON and return ``(http_status, parsed_json_or_none, transport_error)``."""
    body = json.dumps(payload).encode("utf-8")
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
            status = int(getattr(response, "status", 200))
            raw = response.read()
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
        return status, _parse_json_bytes(raw), False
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
        return status, _parse_json_bytes(raw), False
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, None, True


def precheck_online(
    code: str,
    hw_fingerprint_hash: str | None = None,
    *,
    server_url: str = DEFAULT_SERVER_URL,
    timeout: float = 12.0,
    opener: Callable[[urllib.request.Request, float], object] | None = None,
) -> ActivationResult:
    """Contact read-only ``POST /api/pro/precheck`` without consuming a device slot."""
    normalized = try_normalize_code(code)
    if normalized is None:
        return ActivationResult(
            outcome=ActivationOutcome.INVALID_FORMAT,
            granted=False,
            error_code="INVALID_FORMAT",
        )

    endpoint = server_url.rstrip("/") + "/api/pro/precheck"
    payload: dict[str, object] = {"code": normalized}
    if hw_fingerprint_hash:
        payload["hw_fingerprint_hash"] = hw_fingerprint_hash

    status, data, transport_error = _post_json(
        endpoint,
        payload,
        timeout=timeout,
        opener=opener,
    )
    if transport_error:
        return ActivationResult(
            outcome=ActivationOutcome.NETWORK_ERROR,
            granted=False,
            error_code="NETWORK_UNREACHABLE",
        )

    if status == 200 and data is not None:
        valid = data.get("valid") is True
        eligible = data.get("eligible") is True
        active_devices = data.get("active_devices") if isinstance(data.get("active_devices"), int) else None
        max_active = data.get("max_active_devices") if isinstance(data.get("max_active_devices"), int) else None
        license_id = data.get("license_id") if isinstance(data.get("license_id"), int) else None
        suffix = data.get("license_code_suffix") if isinstance(data.get("license_code_suffix"), str) else code_suffix(normalized)
        message = str(data.get("message") or "")
        already = bool(data.get("already_activated", False))
        is_preview = bool(data.get("is_preview", False))
        expires_at = (
            str(data["expires_at"])
            if isinstance(data.get("expires_at"), str) and data.get("expires_at")
            else None
        )

        if valid and eligible:
            return ActivationResult(
                outcome=ActivationOutcome.ONLINE_ELIGIBLE,
                granted=True,
                error_code="",
                server_message=message,
                license_id=license_id,
                license_code_suffix=suffix,
                active_devices=active_devices,
                max_active_devices=max_active,
                already_activated=already,
                is_preview=is_preview,
                expires_at=expires_at,
            )

        error_code = str(data.get("error_code") or "INVALID_CODE")
        return ActivationResult(
            outcome=ActivationOutcome.SERVER_REJECTED,
            granted=False,
            error_code=error_code,
            server_message=message,
            license_id=license_id,
            license_code_suffix=suffix,
            active_devices=active_devices,
            max_active_devices=max_active,
            already_activated=already,
            is_preview=is_preview,
            expires_at=expires_at,
        )

    if status in (400, 403, 409) and data is not None:
        return ActivationResult(
            outcome=ActivationOutcome.SERVER_REJECTED,
            granted=False,
            error_code=str(data.get("error_code") or f"HTTP_{status}"),
            server_message=str(data.get("message") or ""),
            active_devices=data.get("active_devices") if isinstance(data.get("active_devices"), int) else None,
            max_active_devices=data.get("max_active_devices") if isinstance(data.get("max_active_devices"), int) else None,
            is_preview=bool(data.get("is_preview", False)),
            expires_at=(
                str(data["expires_at"])
                if isinstance(data.get("expires_at"), str) and data.get("expires_at")
                else None
            ),
        )

    return ActivationResult(
        outcome=ActivationOutcome.NETWORK_ERROR,
        granted=False,
        error_code=f"HTTP_{status}" if status else "NETWORK_UNREACHABLE",
        server_message=str(data.get("message") or "") if data else "",
    )


def precheck_for_installer(
    code: str,
    *,
    archive_dir: Path = DEFAULT_ARCHIVE_DIR,
    server_url: str = DEFAULT_SERVER_URL,
    timeout: float = 12.0,
    hardware: HardwareIdentity | None = None,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
    opener: Callable[[urllib.request.Request, float], object] | None = None,
) -> ActivationResult:
    """Execute ``architecture-blueprint-v1.md`` §5 Step A (read-only precheck).

    - Format invalid -> rejected immediately.
    - Online -> ``POST /api/pro/precheck`` is authoritative (does NOT consume
      a slot, and accepts newer code batches not yet in an older ISO archive).
      If the server explicitly rejects (invalid/not-issued/revoked/refunded/
      7-active-limit/45-lifetime-limit), reject immediately and NEVER fall back
      to offline approval.
    - Genuinely offline / server unreachable -> strictly check the signed ISO
      ``licenses.bin`` archive. Present -> ``OFFLINE_APPROVED``; absent ->
      ``NOT_IN_ARCHIVE``.
    """
    normalized = try_normalize_code(code)
    if normalized is None:
        return ActivationResult(
            outcome=ActivationOutcome.INVALID_FORMAT,
            granted=False,
            error_code="INVALID_FORMAT",
        )

    hw_fp = hardware.hw_fingerprint_hash if hardware is not None else None
    if hw_fp is None:
        try:
            hw_fp = probe_hardware_identity().hw_fingerprint_hash
        except Exception:
            hw_fp = None

    online = precheck_online(
        normalized,
        hw_fp,
        server_url=server_url,
        timeout=timeout,
        opener=opener,
    )
    if online.outcome in (
        ActivationOutcome.ONLINE_ELIGIBLE,
        ActivationOutcome.SERVER_REJECTED,
    ):
        return online

    # Genuinely offline or server unreachable: strictly verify ISO licenses.bin.
    in_archive = lookup_code_in_archive(
        normalized,
        archive_dir=archive_dir,
        verify_signature=True,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
    )
    if in_archive is True:
        return ActivationResult(
            outcome=ActivationOutcome.OFFLINE_APPROVED,
            granted=True,
            error_code="",
            license_code_suffix=code_suffix(normalized),
        )
    if in_archive is False:
        return ActivationResult(
            outcome=ActivationOutcome.NOT_IN_ARCHIVE,
            granted=False,
            error_code="INVALID_CODE",
        )
    return ActivationResult(
        outcome=ActivationOutcome.ARCHIVE_UNAVAILABLE,
        granted=False,
        error_code="ARCHIVE_UNAVAILABLE",
    )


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
    status, data, transport_error = _post_json(
        endpoint,
        {
            "code": normalized,
            "hw_fingerprint_hash": hardware.hw_fingerprint_hash,
            "board_model_hash": hardware.board_model_hash,
            "motherboard_model": hardware.motherboard_model,
            "hostname": (hostname_override or hardware.hostname or "anduinos")[:256],
        },
        timeout=timeout,
        opener=opener,
    )
    if transport_error:
        return ActivationResult(
            outcome=ActivationOutcome.NETWORK_ERROR,
            granted=False,
            error_code="NETWORK_UNREACHABLE",
        )

    # Authoritative server rejection (400/403/409 JSON).
    # Cloudflare HTML blocks without JSON are treated as transport errors.
    if status in (400, 403, 409) and data is not None:
        return ActivationResult(
            outcome=ActivationOutcome.SERVER_REJECTED,
            granted=False,
            error_code=str(data.get("error_code") or f"HTTP_{status}"),
            server_message=str(data.get("message") or ""),
            active_devices=data.get("active_devices") if isinstance(data.get("active_devices"), int) else None,
            max_active_devices=data.get("max_active_devices") if isinstance(data.get("max_active_devices"), int) else None,
            is_preview=bool(data.get("is_preview", False)),
            expires_at=(
                str(data["expires_at"])
                if isinstance(data.get("expires_at"), str) and data.get("expires_at")
                else None
            ),
        )

    if status != 200:
        return ActivationResult(
            outcome=ActivationOutcome.NETWORK_ERROR,
            granted=False,
            error_code=f"HTTP_{status}" if status else "NETWORK_UNREACHABLE",
            server_message=str(data.get("message") or "") if data else "",
        )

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
        is_preview=verified.is_preview,
        expires_at=verified.expires_at,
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
    """Direct activate-or-offline-approve helper (retained for CLI/tests)."""
    normalized = try_normalize_code(code)
    if normalized is None:
        return ActivationResult(
            outcome=ActivationOutcome.INVALID_FORMAT,
            granted=False,
            error_code="INVALID_FORMAT",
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
    if online.outcome in (
        ActivationOutcome.ONLINE_ACTIVATED,
        ActivationOutcome.SERVER_REJECTED,
    ):
        return online

    in_archive = lookup_code_in_archive(
        normalized,
        archive_dir=archive_dir,
        verify_signature=True,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
    )
    if in_archive is True:
        return ActivationResult(
            outcome=ActivationOutcome.OFFLINE_APPROVED,
            granted=True,
            error_code="",
            signed_license=None,
            license_code_suffix=code_suffix(normalized),
        )
    if in_archive is False:
        return ActivationResult(
            outcome=ActivationOutcome.NOT_IN_ARCHIVE,
            granted=False,
            error_code="INVALID_CODE",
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
    etc_dir: Path = SYSTEM_ETC_DIR,
) -> ActivationResult:
    """Activate an already-installed AnduinOS system online and save the license."""
    normalized = try_normalize_code(code)
    if normalized is None:
        return ActivationResult(
            outcome=ActivationOutcome.INVALID_FORMAT,
            granted=False,
            error_code="INVALID_FORMAT",
        )

    if persist and os.geteuid() != 0 and hardware is None and opener is None:
        return activate_code_privileged(
            normalized,
            server_url=server_url,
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
        if os.geteuid() == 0:
            write_verified_license(
                result.signed_license,
                target_path=etc_dir,
                remove_unsigned=True,
                public_keys=public_keys,
                openssl_bin=openssl_bin,
            )
        else:
            install_license_privileged(
                result.signed_license,
                public_keys=public_keys,
                openssl_bin=openssl_bin,
            )
    return result


def activate_saved_code_as_root(
    *,
    etc_dir: Path = SYSTEM_ETC_DIR,
    server_url: str = DEFAULT_SERVER_URL,
    timeout: float = 15.0,
    hardware: HardwareIdentity | None = None,
    public_keys: dict[str, str] | None = None,
    openssl_bin: str = "openssl",
    opener: Callable[[urllib.request.Request, float], object] | None = None,
) -> ActivationResult:
    """Read ``license-unsigned.bin`` as root, activate online, and exchange for signed license.

    Deletes ``license-unsigned.bin`` ONLY on success. Preserves it on 7-device
    limit or network errors so the user can free a slot and retry without
    re-typing their activation code.
    """
    saved_code = read_unsigned_license(etc_dir)
    if saved_code is None:
        return ActivationResult(
            outcome=ActivationOutcome.NO_SAVED_CODE,
            granted=False,
            error_code="NO_SAVED_CODE",
        )

    hw = hardware or collect_hardware_identity_privileged()
    result = activate_online(
        saved_code,
        hw,
        server_url=server_url,
        timeout=timeout,
        public_keys=public_keys,
        openssl_bin=openssl_bin,
        opener=opener,
    )
    if result.outcome is ActivationOutcome.ONLINE_ACTIVATED and result.signed_license:
        write_verified_license(
            result.signed_license,
            target_path=etc_dir,
            remove_unsigned=True,
            public_keys=public_keys,
            openssl_bin=openssl_bin,
        )
    return result


def _run_privileged_helper(
    subcommand: str,
    *,
    stdin_payload: str = "",
    server_url: str = DEFAULT_SERVER_URL,
    helper_path: str = LICENSE_INSTALL_HELPER,
) -> ActivationResult:
    cmd = ["pkexec", helper_path, subcommand]
    if server_url and server_url != DEFAULT_SERVER_URL:
        cmd.extend(["--server-url", server_url])
    try:
        proc = subprocess.run(
            cmd,
            input=stdin_payload,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise LicenseInstallError(f"Could not start license helper: {error}") from error

    if proc.returncode in (126, 127):
        return ActivationResult(
            outcome=ActivationOutcome.CANCELLED,
            granted=False,
            error_code="CANCELLED",
        )

    stdout = (proc.stdout or "").strip()
    if stdout:
        try:
            parsed = json.loads(stdout)
            if isinstance(parsed, dict) and "outcome" in parsed:
                return ActivationResult.from_dict(parsed)
        except ValueError:
            pass

    detail = (proc.stderr or stdout or "Could not complete activation.").strip()
    raise LicenseInstallError(detail)


def activate_saved_privileged(
    *,
    server_url: str = DEFAULT_SERVER_URL,
    helper_path: str = LICENSE_INSTALL_HELPER,
    etc_dir: Path = SYSTEM_ETC_DIR,
) -> ActivationResult:
    """One-click State 2 activation using ``/etc/anduinos/license-unsigned.bin``."""
    if os.geteuid() == 0:
        return activate_saved_code_as_root(etc_dir=etc_dir, server_url=server_url)
    return _run_privileged_helper(
        "activate-saved",
        server_url=server_url,
        helper_path=helper_path,
    )


def activate_code_privileged(
    code: str,
    *,
    server_url: str = DEFAULT_SERVER_URL,
    helper_path: str = LICENSE_INSTALL_HELPER,
    etc_dir: Path = SYSTEM_ETC_DIR,
) -> ActivationResult:
    """Single-prompt privileged activation for State 1 / State 3 / code switch."""
    normalized = try_normalize_code(code)
    if normalized is None:
        return ActivationResult(
            outcome=ActivationOutcome.INVALID_FORMAT,
            granted=False,
            error_code="INVALID_FORMAT",
        )
    if os.geteuid() == 0:
        return activate_installed_system(
            normalized,
            server_url=server_url,
            etc_dir=etc_dir,
            persist=True,
        )
    return _run_privileged_helper(
        "activate-code",
        stdin_payload=json.dumps({"code": normalized}) + "\n",
        server_url=server_url,
        helper_path=helper_path,
    )
