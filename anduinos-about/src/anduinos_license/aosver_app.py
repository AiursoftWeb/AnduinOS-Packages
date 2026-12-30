"""About AnduinOS (`aosver`) — GTK4/libadwaita system version & Pro activation tool.

Packaged as ``anduinos-about``; deliberately NOT listed in the Start Menu /
application launcher. Launched from Control Panel's top-right menu
("About AnduinOS"), from Driver Center's Pro cards, or via ``aosver``.

Designed with a compact horizontal ``winver``-style layout:
- Main window stays uncluttered and landscape-proportioned across all 4 states.
- Action buttons at the bottom ("Switch to Pro…", "Activate Online…",
  "Manage Devices", "OK") open a focused modal activation dialog only when the
  user explicitly chooses to activate or upgrade.

Zero background daemon, zero network calls on open, zero cryptographic jargon.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import inspect
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
from typing import Callable, Sequence

from .client import (
    ActivationOutcome,
    ActivationResult,
    activate_code_privileged,
    activate_saved_privileged,
)
from .code import (
    GROUP_SIZE,
    format_code,
    format_code_partial,
    try_normalize_code,
)
from .crypto import LicenseEnvelope, LicenseVerificationError, parse_utc_timestamp
from .entitlements import (
    InstallProgressEvent,
    PackageInstallResult,
    ProEntitlements,
    detect_pro_entitlements,
    install_pro_package_privileged,
)
from .hardware import BoardModelIdentity, collect_board_model_identity
from .i18n import N_, _, ngettext
from .protocol import (
    OSS_URL,
    PORTAL_MY_LICENSES_URL,
    PORTAL_MY_SUPPORT_URL,
    PURCHASE_URL,
    SYSTEM_ETC_DIR,
)
from .state import (
    LicenseStatus,
    SystemLicenseState,
    read_system_license,
)

APP_ID = "com.anduinos.AboutAnduinOS"
_SYSTEM_ICON_PATH = Path("/usr/share/anduinos-license/icons/anduinos-logo.svg")
_REPO_ICON_PATH = Path(__file__).resolve().parents[2] / "resources" / "anduinos-logo.svg"
_SYSTEM_PRO_ICON_PATH = Path("/usr/share/anduinos-license/icons/welcome-pro.svg")
_REPO_PRO_ICON_PATH = Path(__file__).resolve().parents[3] / "lib" / "icons" / "welcome-pro.svg"


_ERROR_MESSAGES: dict[str, str] = {
    "INVALID_FORMAT": N_(
        "This activation code is not valid. Please check it and try again."
    ),
    "INVALID_CODE": N_(
        "This activation code is not valid. Please check it and try again."
    ),
    "INVALID_REQUEST": N_(
        "This activation code is not valid. Please check it and try again."
    ),
    "NOT_ISSUED": N_(
        "This activation code is not active yet. Please check your purchase confirmation."
    ),
    "REVOKED": N_(
        "This activation code has been revoked and cannot be used."
    ),
    "REFUNDED": N_(
        "This activation code was refunded and is no longer active."
    ),
    "ACTIVE_LIMIT_REACHED": N_(
        "This activation code has reached its active device limit. Visit licenses.anduinos.com to remove an older device and try again (if you purchased without an account, redeem your code first)."
    ),
    "LIFETIME_LIMIT_REACHED": N_(
        "This activation code has reached its device activation limit. Please contact official support at leadership@aiursoft.com or use a new activation code."
    ),
    "PREVIEW_ENDED": N_(
        "The AnduinOS 2 Pro Public Preview has ended. Visit www.anduinos.com/pro to get a license."
    ),
    "PREVIEW_ALREADY_USED": N_(
        "This device has already completed its free AnduinOS 2 Pro Preview. Visit www.anduinos.com/pro to get a license."
    ),
    "NETWORK_UNREACHABLE": N_(
        "Could not reach licenses.anduinos.com. Please check your internet connection and try again."
    ),
    "NO_SAVED_CODE": N_(
        "No saved activation code was found on this device. Enter an activation code below."
    ),
    "NOT_IN_ARCHIVE": N_(
        "Could not reach licenses.anduinos.com, and this code was not found in the offline archive. Check your internet connection and try again (preview codes require internet access)."
    ),
    "LOCAL_ERROR": N_(
        "Activation could not be completed due to a local error. Please try again."
    ),
}

_FALLBACK_ERROR_MESSAGE = N_(
    "Activation could not be completed. Please try again or visit licenses.anduinos.com."
)

PRIVACY_DISCLOSURE_TEXT = N_(
    "To activate AnduinOS 2 Pro online, AIURSOFT LIMITED receives your activation code, connection IP address, motherboard model, computer name, and a local one-way hashed hardware identifier. This information is used solely to verify your license, manage bound devices, and prevent abuse. It is never sold, and includes no background telemetry. AnduinOS Community collects none of this information."
)

PRIVACY_CONSENT_LABEL = N_(
    "I authorize AIURSOFT LIMITED to process the above activation details to activate AnduinOS 2 Pro"
)


@dataclass(frozen=True)
class SystemOverview:
    """Read-only system metadata displayed in About AnduinOS."""

    os_name: str
    os_version: str
    kernel: str
    hardware_model: str
    os_major: str = ""


def format_banner_brand(overview: SystemOverview) -> str:
    """Build the winver-style brand wordmark with major version, e.g. ``AnduinOS 2``."""
    major = overview.os_major.strip()
    if not major:
        match = re.search(r"\b(\d+)(?:\.\d+)*\b", overview.os_version)
        if match:
            major = match.group(1)
    if major and not re.search(rf"\b{re.escape(major)}\b", overview.os_name):
        return f"{overview.os_name} {major}"
    return overview.os_name


def read_os_release(os_release_path: Path = Path("/etc/os-release")) -> dict[str, str]:
    """Parse key=value entries from ``/etc/os-release`` without raising."""
    values: dict[str, str] = {}
    try:
        for raw_line in os_release_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, raw_value = line.split("=", 1)
            value = raw_value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            values[key.strip()] = value
    except OSError:
        pass
    return values


def collect_system_overview(
    *,
    os_release_path: Path = Path("/etc/os-release"),
    board: BoardModelIdentity | None = None,
) -> SystemOverview:
    """Collect lightweight unprivileged OS & hardware facts for About AnduinOS."""
    release = read_os_release(os_release_path)
    os_name = release.get("NAME") or "AnduinOS"
    version_id = release.get("VERSION_ID") or release.get("VERSION") or "2"
    pretty = release.get("PRETTY_NAME") or f"{os_name} {version_id}"
    board_info = board or collect_board_model_identity()
    kernel = f"Linux {platform.release()}"
    major_match = re.match(r"(\d+)", version_id.strip())
    os_major = major_match.group(1) if major_match else ""
    return SystemOverview(
        os_name=os_name,
        os_version=pretty,
        kernel=kernel,
        hardware_model=board_info.motherboard_model,
        os_major=os_major,
    )


def format_activated_timestamp(raw_iso: str) -> str:
    """Format an ISO 8601 UTC activation timestamp for display."""
    text = (raw_iso or "").strip()
    if not text:
        return ""
    try:
        parsed = parse_utc_timestamp(text)
        return parsed.strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, LicenseVerificationError):
        return text


def format_expiration_display(
    envelope: LicenseEnvelope,
    *,
    now: datetime | None = None,
) -> str:
    """Format license expiration for ``aosver``.

    Licenses with no expiry or an expiry more than 30 years away display as
    permanently activated. Shorter licenses display their UTC expiration date
    and remaining days.
    """
    if envelope.is_permanent_display(now=now):
        return _("Permanently activated")
    exp_dt = envelope.expires_at_dt
    if exp_dt is None:
        return _("Permanently activated")
    date_str = exp_dt.strftime("%Y-%m-%d")
    days = envelope.remaining_days(now=now)
    if days is not None:
        return ngettext(
            "{date} ({days} day left)",
            "{date} ({days} days left)",
            days,
        ).format(date=date_str, days=days)
    return date_str


def format_masked_code(suffix: str) -> str:
    """Format a masked license suffix cleanly as ``•••••-•••••-•••••-•WXYZ``."""
    clean = (suffix or "").strip()
    tail = clean.split("-")[-1] if clean else ""
    if tail:
        if len(tail) >= GROUP_SIZE:
            last_group = tail[-GROUP_SIZE:]
        else:
            last_group = "•" * (GROUP_SIZE - len(tail)) + tail
        return f"•••••-•••••-•••••-{last_group}"
    return "•••••-•••••-•••••-•••••"


def format_install_failure_message(feature_name: str, error: str) -> str:
    """Return an accurate consumer-facing error message for a failed Pro package install."""
    err = (error or "").strip()
    err_low = err.lower()
    if err == "NOT_ACTIVATED":
        return _(
            "Could not install {feature}. This device's Pro license could not be verified — check your activation status or reactivate."
        ).format(feature=feature_name)
    if any(tok in err_low for tok in ("no space left", "not enough free space", "enospc")):
        return _(
            "Could not install {feature}. Not enough free disk space."
        ).format(feature=feature_name)
    if any(
        tok in err_low
        for tok in (
            "could not get lock",
            "unable to acquire the dpkg",
            "unable to lock",
            "dpkg was interrupted",
        )
    ):
        return _(
            "Could not install {feature}. Another package manager is busy or dpkg needs repair."
        ).format(feature=feature_name)
    if any(
        tok in err_low
        for tok in (
            "failed to fetch",
            "temporary failure resolving",
            "could not resolve",
            "unable to fetch",
            "connection timed out",
            "network is unreachable",
            "could not connect",
        )
    ):
        return _(
            "Could not install {feature}. Please check your internet connection."
        ).format(feature=feature_name)
    return _(
        "Could not install {feature}. Open details to see the error."
    ).format(feature=feature_name)


def aosver_error_message(result: ActivationResult) -> str:
    """Return a clear consumer-facing error message for an activation failure."""
    if result.outcome is ActivationOutcome.CANCELLED:
        return _("Administrator authorization was cancelled.")
    if result.outcome is ActivationOutcome.INVALID_FORMAT:
        return _(_ERROR_MESSAGES["INVALID_CODE"])
    if result.outcome is ActivationOutcome.NOT_IN_ARCHIVE:
        return _(_ERROR_MESSAGES["NOT_IN_ARCHIVE"])
    if result.outcome is ActivationOutcome.NETWORK_ERROR:
        return _(_ERROR_MESSAGES["NETWORK_UNREACHABLE"])
    template = _ERROR_MESSAGES.get(result.error_code, _FALLBACK_ERROR_MESSAGE)
    return _(template)


def _icon_path() -> Path | None:
    if _SYSTEM_ICON_PATH.is_file():
        return _SYSTEM_ICON_PATH
    if _REPO_ICON_PATH.is_file():
        return _REPO_ICON_PATH
    return None


def _pro_icon_path() -> Path | None:
    if _SYSTEM_PRO_ICON_PATH.is_file():
        return _SYSTEM_PRO_ICON_PATH
    if _REPO_PRO_ICON_PATH.is_file():
        return _REPO_PRO_ICON_PATH
    return _icon_path()


_STANDARD_EDITION_OVERRIDES = frozenset({"standard", "community"})


def _default_etc_dir() -> Path:
    override = os.environ.get("AOSVER_ETC_DIR", "").strip()
    return Path(override) if override else SYSTEM_ETC_DIR


def _read_gui_license_status(etc_dir: Path) -> LicenseStatus:
    """Read license status for GUI display, honoring downgrade-only standard preview."""
    override = os.environ.get("ANDUINOS_FORCE_EDITION", "").strip().lower()
    if override in _STANDARD_EDITION_OVERRIDES:
        return LicenseStatus(
            state=SystemLicenseState.COMMUNITY,
            licensed=False,
            is_pro_edition=False,
        )
    return read_system_license(etc_dir)


def _print_cli_status(etc_dir: Path, *, as_json: bool) -> int:
    status = read_system_license(etc_dir)
    overview = collect_system_overview()
    if as_json:
        payload: dict[str, object] = {
            "state": status.state.value,
            "licensed": status.licensed,
            "is_pro_edition": status.is_pro_edition,
            "has_saved_code": status.has_saved_code,
            "hardware_mismatch": status.hardware_mismatch,
            "os_version": overview.os_version,
            "kernel": overview.kernel,
            "hardware_model": overview.hardware_model,
        }
        if status.envelope is not None:
            payload.update({
                "product_edition": status.envelope.product_edition,
                "license_id": status.envelope.license_id,
                "license_code_suffix": status.envelope.license_code_suffix,
                "short_device_id": status.envelope.short_device_id,
                "activated_at": status.envelope.activated_at,
                "expires_at": status.envelope.expires_at,
                "license_type": status.envelope.license_type,
                "is_preview": status.envelope.is_preview,
                "permanent_display": status.envelope.is_permanent_display(),
            })
        print(json.dumps(payload, indent=2))
        return 0

    if status.state is SystemLicenseState.PRO_ACTIVATED and status.envelope:
        env = status.envelope
        if env.is_permanent_display():
            print("AnduinOS 2 Pro — Activated (Permanent Offline License)")
        else:
            print(f"AnduinOS 2 Pro — Activated ({format_expiration_display(env)})")
        print(f"License: {format_masked_code(env.license_code_suffix)}")
        print(f"Device ID: {env.short_device_id}")
        print(f"Activated: {format_activated_timestamp(env.activated_at)}")
        print(f"Valid Until: {format_expiration_display(env)}")
    elif status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
        print("AnduinOS 2 Pro — Not Activated (Activation Code Saved)")
    elif status.state is SystemLicenseState.PRO_UNACTIVATED:
        print("AnduinOS 2 Pro — Not Activated (Valid License Required)")
    else:
        print("AnduinOS 2")
    print(f"Version: {overview.os_version}")
    print(f"Kernel: {overview.kernel}")
    print(f"Hardware: {overview.hardware_model}")
    return 0


def _build_gtk_app():
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk

    _CSS = """
    .aosver-window {
        --aosver-accent: var(--accent-bg-color);
        --headerbar-bg-color: transparent;
        --headerbar-backdrop-color: transparent;
        --headerbar-shade-color: transparent;
        --headerbar-border-color: transparent;
        --view-bg-color: transparent;
        --card-shade-color: transparent;
    }

    /* Standard edition: restrained sapphire-slate velvet */
    .aosver-window.aosver-dark {
        background-image:
            linear-gradient(225deg, color-mix(in srgb, #3d69a1 24%, transparent) 0%, transparent 56%),
            linear-gradient(45deg, color-mix(in srgb, #0b1019 48%, transparent) 0%, transparent 60%),
            linear-gradient(155deg, #182334 0%, #121a28 56%, #0f1521 100%);
        /* Shared Glass Card Surface Tokens (Dark) */
        --aosver-surface: rgb(255 255 255 / 5%);
        --aosver-surface-hover: rgb(255 255 255 / 9%);
        --aosver-border: rgb(255 255 255 / 9%);
        --aosver-glint: inset 0 1px 0 rgb(255 255 255 / 18%);
        --aosver-border-hover: rgba(98, 160, 234, 0.38);
    }
    .aosver-window.aosver-light {
        background-image:
            linear-gradient(225deg, color-mix(in srgb, #bfd6f6 22%, transparent) 0%, transparent 56%),
            linear-gradient(155deg, #eef2f8 0%, #f5f7fb 100%);
        /* Shared Glass Card Surface Tokens (Light) */
        --aosver-surface: rgb(255 255 255 / 78%);
        --aosver-surface-hover: rgb(255 255 255 / 94%);
        --aosver-border: rgb(15 23 42 / 8%);
        --aosver-glint: 0 1px 3px rgb(15 23 42 / 4%), inset 0 1px 0 rgb(255 255 255 / 92%);
        --aosver-border-hover: rgba(28, 113, 216, 0.34);
    }

    /* Pro edition: obsidian velvet + restrained champagne-gold accents */
    .aosver-window.aosver-pro.aosver-dark {
        background-image:
            radial-gradient(ellipse 68% 52% at 62% 24%, color-mix(in srgb, #c8a252 13%, transparent) 0%, transparent 72%),
            linear-gradient(220deg, color-mix(in srgb, #446292 26%, transparent) 0%, transparent 56%),
            linear-gradient(155deg, #171d2a 0%, #111621 56%, #0c1018 100%);
        --aosver-glint: inset 0 1px 0 rgb(255 255 255 / 25%);
        --aosver-border-hover: rgba(212, 178, 106, 0.36);
    }
    .aosver-window.aosver-pro.aosver-light {
        background-image:
            radial-gradient(ellipse 68% 52% at 62% 22%, color-mix(in srgb, #d4b26a 15%, transparent) 0%, transparent 72%),
            linear-gradient(220deg, color-mix(in srgb, #cbd6e8 22%, transparent) 0%, transparent 56%),
            linear-gradient(155deg, #f3f1ec 0%, #f6f6f8 100%);
        --aosver-glint: 0 1px 3px rgb(15 23 42 / 14%), inset 0 1px 0 rgb(255 255 255 / 92%);
        --aosver-border-hover: rgba(158, 117, 35, 0.38);
    }

    .aosver-window headerbar {
        background: transparent;
        box-shadow: none;
    }

    .aosver-brand {
        font-size: 26px;
        font-weight: 800;
        letter-spacing: -0.45px;
    }
    .aosver-pro-tag {
        font-size: 11px;
        font-weight: 800;
        letter-spacing: 0.07em;
        padding: 3px 9px;
        border-radius: 999px;
        background-color: rgba(212, 178, 106, 0.18);
        border: 1px solid rgba(212, 178, 106, 0.44);
        color: #e9cf93;
    }
    .aosver-light .aosver-pro-tag {
        background-color: rgba(176, 132, 42, 0.14);
        border-color: rgba(154, 117, 42, 0.42);
        color: #7c5b16;
    }
    .aosver-pill {
        border-radius: 999px;
        padding: 3px 10px;
        font-size: 11px;
        font-weight: 700;
    }
    .aosver-pill-success {
        background: rgba(46, 194, 126, 0.16);
        color: #57e389;
    }
    .aosver-light .aosver-pill-success {
        background: rgba(38, 162, 105, 0.14);
        color: #1b8a57;
    }
    .aosver-pill-accent {
        background: alpha(@accent_color, 0.16);
        color: @accent_color;
    }
    .aosver-pill-warning {
        background: alpha(@warning_color, 0.18);
        color: @warning_color;
    }

    .aosver-section-title {
        font-size: 11.5px;
        font-weight: 700;
        opacity: 0.64;
        letter-spacing: 0.04em;
    }

    /* Pro 2x2 interactive feature cards */
    button.aosver-entitlement-card,
    .aosver-entitlement-tile {
        background-color: var(--aosver-surface);
        border: 1px solid var(--aosver-border);
        border-radius: 14px;
        padding: 11px 13px;
        box-shadow: var(--aosver-glint);
        font-weight: 400;
        transition: background-color 140ms ease, border-color 140ms ease;
    }
    button.aosver-entitlement-card:hover {
        background-color: var(--aosver-surface-hover);
        border-color: var(--aosver-border-hover);
    }
    .aosver-feature-badge {
        min-width: 36px;
        min-height: 36px;
        border-radius: 10px;
        background-color: alpha(@window_fg_color, 0.07);
        color: alpha(@window_fg_color, 0.72);
    }
    .aosver-feature-badge.is-ready {
        background-color: rgba(46, 194, 126, 0.15);
        color: #57e389;
    }
    .aosver-light .aosver-feature-badge.is-ready {
        background-color: rgba(38, 162, 105, 0.13);
        color: #1b8a57;
    }
    .aosver-feature-badge.is-warning {
        background-color: alpha(@warning_color, 0.16);
        color: @warning_color;
    }
    .aosver-feature-badge.is-pro-gold {
        background-color: rgba(212, 178, 106, 0.15);
        color: #e9cf93;
    }
    .aosver-light .aosver-feature-badge.is-pro-gold {
        background-color: rgba(176, 132, 42, 0.13);
        color: #8a6418;
    }
    .aosver-entitlement-title {
        font-size: 13.5px;
        font-weight: 700;
    }
    .aosver-entitlement-sub {
        font-size: 11.5px;
        opacity: 0.70;
    }
    .aosver-entitlement-ready {
        font-size: 11.5px;
        color: #57e389;
        opacity: 0.92;
    }
    .aosver-light .aosver-entitlement-ready {
        color: #1b8a57;
    }
    .aosver-entitlement-warn {
        font-size: 11.5px;
        color: @warning_color;
    }
    .aosver-entitlement-btn {
        min-height: 28px;
        padding: 2px 11px;
        font-size: 12px;
        font-weight: 600;
        border-radius: 999px;
    }

    /* Collapsible 1-line license summary + details card */
    .aosver-license-card {
        background-color: var(--aosver-surface);
        border: 1px solid var(--aosver-border);
        box-shadow: var(--aosver-glint);
        border-radius: 14px;
        padding: 6px 12px;
    }
    .aosver-license-summary {
        font-size: 12px;
        opacity: 0.78;
    }
    button.aosver-license-action {
        min-height: 26px;
        padding: 2px 10px;
        font-size: 12px;
        font-weight: 600;
        border-radius: 999px;
        background-color: alpha(@window_fg_color, 0.06);
        border: 1px solid var(--aosver-border);
    }
    button.aosver-license-action:hover {
        background-color: var(--aosver-surface-hover);
        border-color: var(--aosver-border-hover);
    }
    .aosver-meta-key {
        font-size: 11px;
        opacity: 0.62;
    }
    .aosver-meta-val {
        font-size: 12.5px;
        font-weight: 600;
    }

    /* Notice / community Pro highlight strip */
    .aosver-notice-card {
        background-color: var(--aosver-surface);
        border: 1px solid var(--aosver-border);
        box-shadow: var(--aosver-glint);
        border-radius: 14px;
        padding: 12px 14px;
    }
    .aosver-notice-card.is-warning {
        border-color: alpha(@warning_color, 0.34);
    }

    /* Bottom bar buttons (outer margins live on the Gtk.Box for zero-CSS safety) */
    .aosver-footer {
        border-top: 1px solid var(--aosver-border);
        padding-top: 14px;
    }
    button.aosver-footer-link {
        font-size: 12.5px;
        font-weight: 600;
        padding: 4px 10px;
        border-radius: 8px;
        opacity: 0.84;
    }
    button.aosver-footer-link:hover {
        opacity: 1.0;
        background-color: var(--aosver-surface-hover);
    }
    button.aosver-pill-btn {
        border-radius: 999px;
        min-height: 36px;
        padding: 0 20px;
        font-weight: 700;
    }
    button.aosver-pro-cta {
        background-color: #d4b26a;
        color: #11151d;
    }
    button.aosver-pro-cta:hover {
        background-color: #dfc17f;
    }
    .aosver-light button.aosver-pro-cta {
        background-color: #9e7523;
        color: #ffffff;
    }
    .aosver-light button.aosver-pro-cta:hover {
        background-color: #896319;
    }

    .aosver-code-entry {
        font-family: monospace;
        font-size: 15px;
        letter-spacing: 0.06em;
    }
    .aosver-meta-bar {
        background: alpha(@window_fg_color, 0.045);
        border: 1px solid alpha(@window_fg_color, 0.09);
        border-radius: 10px;
        padding: 10px 12px;
    }
    .aosver-privacy-box {
        background: alpha(@window_fg_color, 0.045);
        border: 1px solid alpha(@window_fg_color, 0.08);
        border-radius: 10px;
        padding: 12px 14px;
    }
    .aosver-status-error {
        background: alpha(@error_color, 0.10);
        border: 1px solid alpha(@error_color, 0.28);
        border-radius: 10px;
        padding: 10px 12px;
        color: @error_color;
    }
    .aosver-status-success {
        background: alpha(@success_color, 0.10);
        border: 1px solid alpha(@success_color, 0.28);
        border-radius: 10px;
        padding: 10px 12px;
        color: @success_color;
    }
    .aosver-install-dialog.aosver-dark {
        background-color: #161b24;
    }
    .aosver-install-progress trough,
    .aosver-install-progress progress {
        min-height: 6px;
        border-radius: 999px;
    }
    .aosver-install-progress progress {
        background-color: #3584e4;
    }
    .aosver-install-pct {
        font-size: 12px;
        font-weight: 700;
        opacity: 0.78;
    }
    .aosver-log-frame {
        background: alpha(@window_fg_color, 0.045);
        border: 1px solid alpha(@window_fg_color, 0.09);
        border-radius: 10px;
    }
    .aosver-log-view {
        background: transparent;
        font-family: monospace;
        font-size: 11.5px;
    }
    """

    def _install_css() -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def _open_url(window: Gtk.Window, url: str) -> None:
        try:
            Gtk.show_uri(window, url, Gdk.CURRENT_TIME)
        except Exception:
            pass

    def _default_launch_app(argv: Sequence[str]) -> bool:
        try:
            subprocess.Popen(
                list(argv),
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except OSError:
            return False

    def _make_pill(text: str, css_class: str) -> Gtk.Label:
        label = Gtk.Label(label=text)
        label.add_css_class("aosver-pill")
        label.add_css_class(css_class)
        label.set_valign(Gtk.Align.CENTER)
        return label

    def _centered_badge(
        icon_name: str, pixel_size: int, box_size: int, *css_classes: str
    ) -> Gtk.CenterBox:
        box = Gtk.CenterBox(
            width_request=box_size,
            height_request=box_size,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            hexpand=False,
            vexpand=False,
        )
        for cls in css_classes:
            box.add_css_class(cls)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(pixel_size)
        icon.set_halign(Gtk.Align.CENTER)
        icon.set_valign(Gtk.Align.CENTER)
        box.set_center_widget(icon)
        return box

    def _make_logo(pixel_size: int = 56, *, is_pro: bool = False) -> Gtk.Widget:
        logo_path = _pro_icon_path() if is_pro else _icon_path()
        if logo_path is not None:
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    str(logo_path), pixel_size, pixel_size, True
                )
                img = Gtk.Image.new_from_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
                img.set_pixel_size(pixel_size)
                img.set_valign(Gtk.Align.CENTER)
                return img
            except Exception:
                img = Gtk.Image.new_from_file(str(logo_path))
                img.set_pixel_size(pixel_size)
                img.set_valign(Gtk.Align.CENTER)
                return img
        img = Gtk.Image.new_from_icon_name("computer-symbolic")
        img.set_pixel_size(pixel_size)
        return img

    class ActivationForm(Gtk.Box):
        """Reusable online activation widget with X-Plane 12 style privacy consent."""

        def __init__(
            self,
            *,
            parent_window: Gtk.Window,
            on_activated: Callable[[ActivationResult], None],
            on_cancel: Callable[[], None] | None = None,
            activate_code_fn: Callable[[str], ActivationResult] = activate_code_privileged,
            activate_saved_fn: Callable[[], ActivationResult] = activate_saved_privileged,
            button_label: str,
            saved_code_mode: bool = False,
            show_purchase_link: bool = False,
            notice_text: str | None = None,
        ) -> None:
            super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            self._parent_window = parent_window
            self._on_activated = on_activated
            self._on_cancel = on_cancel
            self._activate_code_fn = activate_code_fn
            self._activate_saved_fn = activate_saved_fn
            self._saved_code_mode = saved_code_mode
            self._use_different_code = False
            self._busy = False
            self._formatting = False

            # Optional saved-code notice (State 2)
            self.saved_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                valign=Gtk.Align.CENTER,
            )
            self.saved_box.add_css_class("aosver-meta-bar")
            saved_icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
            saved_icon.set_pixel_size(18)
            saved_icon.add_css_class("success")
            self.saved_box.append(saved_icon)
            saved_note = Gtk.Label(
                label=_(
                    "Your activation code from installation is already saved on this device."
                ),
                xalign=0,
                wrap=True,
                hexpand=True,
            )
            saved_note.add_css_class("caption")
            self.saved_box.append(saved_note)
            self.different_code_button = Gtk.Button(
                label=_("Use another code"),
                valign=Gtk.Align.CENTER,
            )
            self.different_code_button.add_css_class("flat")
            self.different_code_button.connect("clicked", self._toggle_different_code)
            self.saved_box.append(self.different_code_button)
            self.saved_box.set_visible(saved_code_mode)
            self.append(self.saved_box)

            # Code entry box (always visible in States 1 & 3, toggled in State 2)
            self.code_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            code_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            code_label = Gtk.Label(
                label=_("Activation Code"),
                xalign=0,
                hexpand=True,
            )
            code_label.add_css_class("heading")
            code_header.append(code_label)
            if show_purchase_link:
                buy_link = Gtk.Button(label=_("Purchase a license"))
                buy_link.add_css_class("flat")
                buy_link.add_css_class("accent")
                buy_link.connect(
                    "clicked", lambda _b: _open_url(self._parent_window, PURCHASE_URL)
                )
                code_header.append(buy_link)
            self.code_box.append(code_header)

            self.code_entry = Gtk.Entry(
                placeholder_text="XXXXX-XXXXX-XXXXX-XXXXX",
                max_length=23,
                hexpand=True,
            )
            self.code_entry.add_css_class("aosver-code-entry")
            self.code_entry.connect("changed", self._on_code_changed)
            self.code_entry.connect("activate", lambda _e: self._start_activation())
            self.code_box.append(self.code_entry)
            self.notice_label: Gtk.Label | None = None
            if notice_text:
                self.notice_label = Gtk.Label(
                    label=notice_text,
                    xalign=0,
                    wrap=True,
                    margin_top=2,
                )
                self.notice_label.add_css_class("caption")
                self.notice_label.add_css_class("dim-label")
                self.code_box.append(self.notice_label)
            self.code_box.set_visible(not saved_code_mode)
            self.append(self.code_box)

            # X-Plane 12 style transparent privacy disclosure (unchecked by default!)
            privacy_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            privacy_box.add_css_class("aosver-privacy-box")
            privacy_title = Gtk.Label(
                label=_("Online Activation & Privacy"),
                xalign=0,
            )
            privacy_title.add_css_class("heading")
            privacy_box.append(privacy_title)

            privacy_body = Gtk.Label(
                label=_(PRIVACY_DISCLOSURE_TEXT),
                xalign=0,
                wrap=True,
            )
            privacy_body.add_css_class("caption")
            privacy_body.add_css_class("dim-label")
            privacy_box.append(privacy_body)

            self.consent_check = Gtk.CheckButton()
            consent_label = Gtk.Label(
                label=_(PRIVACY_CONSENT_LABEL),
                xalign=0,
                wrap=True,
            )
            self.consent_check.set_child(consent_label)
            self.consent_check.set_active(False)
            self.consent_check.connect("toggled", lambda _b: self._sync_button_state())
            privacy_box.append(self.consent_check)
            self.append(privacy_box)

            # Inline status / error box
            self.status_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=8,
            )
            self.status_box.set_visible(False)
            self.status_label = Gtk.Label(xalign=0, wrap=True, hexpand=True)
            self.status_box.append(self.status_label)
            self.append(self.status_box)

            # Horizontal action bar at bottom of dialog
            action_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                margin_top=4,
            )
            self.spinner = Gtk.Spinner()
            self.spinner.set_visible(False)
            action_row.append(self.spinner)
            action_row.append(Gtk.Box(hexpand=True))

            if on_cancel is not None:
                self.cancel_button = Gtk.Button(label=_("Cancel"))
                self.cancel_button.connect("clicked", lambda _b: on_cancel())
                action_row.append(self.cancel_button)
            else:
                self.cancel_button = None

            self.activate_button = Gtk.Button(label=button_label)
            self.activate_button.add_css_class("suggested-action")
            self.activate_button.connect("clicked", lambda _b: self._start_activation())
            action_row.append(self.activate_button)
            self.append(action_row)

            self._sync_button_state()

        def _toggle_different_code(self, _btn: Gtk.Button) -> None:
            self._use_different_code = not self._use_different_code
            self.code_box.set_visible(self._use_different_code)
            if self._use_different_code:
                self.different_code_button.set_label(_("Use saved code"))
                self.code_entry.grab_focus()
            else:
                self.different_code_button.set_label(_("Use another code"))
            self._sync_button_state()

        def _on_code_changed(self, entry: Gtk.Entry) -> None:
            if self._formatting:
                return
            raw = entry.get_text()
            formatted = format_code_partial(raw)
            if formatted != raw:
                self._formatting = True
                entry.set_text(formatted)
                entry.set_position(len(formatted))
                self._formatting = False
            self._clear_status()
            self._sync_button_state()

        def _using_saved_code(self) -> bool:
            return self._saved_code_mode and not self._use_different_code

        def _sync_button_state(self) -> None:
            if self._busy:
                self.activate_button.set_sensitive(False)
                return
            consented = self.consent_check.get_active()
            if self._using_saved_code():
                ready = consented
            else:
                ready = consented and try_normalize_code(self.code_entry.get_text()) is not None
            self.activate_button.set_sensitive(ready)

        def _clear_status(self) -> None:
            self.status_box.set_visible(False)
            self.status_box.remove_css_class("aosver-status-error")
            self.status_box.remove_css_class("aosver-status-success")

        def _show_error(self, message: str) -> None:
            self._clear_status()
            self.status_box.add_css_class("aosver-status-error")
            self.status_label.set_label(message)
            self.status_box.set_visible(True)

        def _show_success(self, message: str) -> None:
            self._clear_status()
            self.status_box.add_css_class("aosver-status-success")
            self.status_label.set_label(message)
            self.status_box.set_visible(True)

        def _set_busy(self, busy: bool) -> None:
            self._busy = busy
            self.code_entry.set_sensitive(not busy)
            self.consent_check.set_sensitive(not busy)
            self.different_code_button.set_sensitive(not busy)
            if self.cancel_button is not None:
                self.cancel_button.set_sensitive(not busy)
            self.spinner.set_visible(busy)
            if busy:
                self.spinner.start()
            else:
                self.spinner.stop()
            self._sync_button_state()

        def _start_activation(self) -> None:
            if self._busy or not self.activate_button.get_sensitive():
                return
            use_saved = self._using_saved_code()
            normalized = "" if use_saved else (try_normalize_code(self.code_entry.get_text()) or "")
            if not use_saved and not normalized:
                self._show_error(_(_ERROR_MESSAGES["INVALID_FORMAT"]))
                return
            self._clear_status()
            self._set_busy(True)

            def _worker() -> None:
                try:
                    if use_saved:
                        result = self._activate_saved_fn()
                    else:
                        result = self._activate_code_fn(format_code(normalized))
                except Exception as exc:
                    import urllib.error

                    is_network = isinstance(
                        exc, (TimeoutError, ConnectionError, urllib.error.URLError)
                    )
                    result = ActivationResult(
                        outcome=(
                            ActivationOutcome.NETWORK_ERROR
                            if is_network
                            else ActivationOutcome.SERVER_REJECTED
                        ),
                        granted=False,
                        error_code="NETWORK_UNREACHABLE" if is_network else "LOCAL_ERROR",
                        server_message=str(exc),
                    )
                GLib.idle_add(self._finish_activation, result)

            threading.Thread(target=_worker, daemon=True).start()

        def _finish_activation(self, result: ActivationResult) -> bool:
            self._set_busy(False)
            if result.granted and result.outcome is ActivationOutcome.ONLINE_ACTIVATED:
                self._show_success(_("AnduinOS 2 Pro is now activated on this device."))
                self._on_activated(result)
            else:
                self._show_error(aosver_error_message(result))
                if result.error_code == "NO_SAVED_CODE" and self._saved_code_mode:
                    self._use_different_code = True
                    self.code_box.set_visible(True)
                    self.saved_box.set_visible(False)
                    self._sync_button_state()
            return False

    class ActivationDialog(Adw.Window):
        """Focused modal dialog for online Pro activation or Community -> Pro upgrade."""

        def __init__(
            self,
            parent: Gtk.Window,
            *,
            title: str,
            button_label: str,
            saved_code_mode: bool,
            show_purchase_link: bool,
            on_activated: Callable[[ActivationResult], None],
            activate_code_fn: Callable[[str], ActivationResult],
            activate_saved_fn: Callable[[], ActivationResult],
            notice_text: str | None = None,
        ) -> None:
            super().__init__(
                transient_for=parent,
                modal=True,
                title=title,
                default_width=520,
                resizable=False,
            )
            toolbar = Adw.ToolbarView()
            self.set_content(toolbar)
            header = Adw.HeaderBar()
            header.set_title_widget(Adw.WindowTitle.new(title, ""))
            toolbar.add_top_bar(header)

            body = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=12,
                margin_start=24,
                margin_end=24,
                margin_top=14,
                margin_bottom=20,
            )
            self.activation_form = ActivationForm(
                parent_window=self,
                on_activated=self._handle_activated,
                on_cancel=self.close,
                activate_code_fn=activate_code_fn,
                activate_saved_fn=activate_saved_fn,
                button_label=button_label,
                saved_code_mode=saved_code_mode,
                show_purchase_link=show_purchase_link,
                notice_text=notice_text,
            )
            self._on_activated_cb = on_activated
            body.append(self.activation_form)
            toolbar.set_content(body)

        def _handle_activated(self, result: ActivationResult) -> None:
            self._on_activated_cb(result)
            self.close()

    class PackageInstallDialog(Adw.Window):
        """Minimal, restrained progress sheet with collapsible live APT output."""

        def __init__(self, parent: Gtk.Window, *, feature_name: str) -> None:
            title = _("Installing {feature}").format(feature=feature_name)
            super().__init__(
                transient_for=parent,
                modal=True,
                title=title,
                default_width=440,
                default_height=-1,
                resizable=False,
            )
            self.add_css_class("aosver-install-dialog")
            if Adw.StyleManager.get_default().get_dark():
                self.add_css_class("aosver-dark")
            else:
                self.add_css_class("aosver-light")
            self._running = True
            self._pulse_source_id: int | None = None
            self.connect("close-request", lambda _w: self._running)

            toolbar = Adw.ToolbarView()
            self.set_content(toolbar)
            self._header = Adw.HeaderBar()
            self._header.set_show_end_title_buttons(False)
            self._header.set_show_start_title_buttons(False)
            self._header.set_title_widget(Adw.WindowTitle.new(title, ""))
            toolbar.add_top_bar(self._header)

            body = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=12,
                margin_start=22,
                margin_end=22,
                margin_top=10,
                margin_bottom=20,
            )

            status_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                valign=Gtk.Align.CENTER,
            )
            self.status_label = Gtk.Label(
                label=_("Updating package lists…"),
                xalign=0,
                hexpand=True,
                ellipsize=3,
            )
            self.status_label.add_css_class("dim-label")
            self.percent_label = Gtk.Label(label="", xalign=1)
            self.percent_label.add_css_class("aosver-install-pct")
            self.percent_label.add_css_class("numeric")
            status_row.append(self.status_label)
            status_row.append(self.percent_label)
            body.append(status_row)

            self.progress_bar = Gtk.ProgressBar()
            self.progress_bar.add_css_class("aosver-install-progress")
            self.progress_bar.set_pulse_step(0.12)
            body.append(self.progress_bar)

            self.error_label = Gtk.Label(
                xalign=0,
                wrap=True,
                visible=False,
            )
            self.error_label.add_css_class("aosver-status-error")
            body.append(self.error_label)

            self.expander = Gtk.Expander(
                label=_("Advanced Output"),
                expanded=False,
            )
            self.log_view = Gtk.TextView(
                editable=False,
                cursor_visible=False,
                monospace=True,
                wrap_mode=Gtk.WrapMode.WORD_CHAR,
                left_margin=10,
                right_margin=10,
                top_margin=8,
                bottom_margin=8,
            )
            self.log_view.add_css_class("aosver-log-view")
            scrolled = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                min_content_height=168,
                max_content_height=220,
                margin_top=8,
            )
            scrolled.add_css_class("aosver-log-frame")
            scrolled.set_child(self.log_view)
            self.expander.set_child(scrolled)
            body.append(self.expander)

            self.close_button = Gtk.Button(
                label=_("Close"),
                halign=Gtk.Align.END,
                visible=False,
            )
            self.close_button.add_css_class("aosver-pill-btn")
            self.close_button.connect("clicked", lambda _b: self.close())
            body.append(self.close_button)

            toolbar.set_content(body)
            self._start_pulse()
            self.connect("destroy", lambda _w: self._stop_pulse())

        def _start_pulse(self) -> None:
            if self._pulse_source_id is not None:
                return

            def _tick() -> bool:
                if not self._running:
                    self._pulse_source_id = None
                    return False
                self.progress_bar.pulse()
                return True

            self._pulse_source_id = GLib.timeout_add(140, _tick)

        def _stop_pulse(self) -> None:
            if self._pulse_source_id is not None:
                GLib.source_remove(self._pulse_source_id)
                self._pulse_source_id = None

        def apply_event(self, event: InstallProgressEvent) -> bool:
            if event.phase == "update":
                self.status_label.set_label(_("Updating package lists…"))
                self.percent_label.set_label("")
                self._start_pulse()
            elif event.phase == "install" and not event.status:
                self.status_label.set_label(_("Downloading and installing…"))
            elif event.phase == "sync":
                self.status_label.set_label(_("Applying exclusive wallpapers…"))

            if event.status:
                self.status_label.set_label(event.status)

            if event.fraction is not None:
                self._stop_pulse()
                clamped = max(0.0, min(1.0, float(event.fraction)))
                self.progress_bar.set_fraction(clamped)
                self.percent_label.set_label(f"{int(round(clamped * 100))}%")

            if event.log_line:
                buf = self.log_view.get_buffer()
                end_iter = buf.get_end_iter()
                prefix = "\n" if buf.get_char_count() > 0 else ""
                buf.insert(end_iter, prefix + event.log_line)
                mark = buf.get_insert()
                buf.place_cursor(buf.get_end_iter())
                self.log_view.scroll_mark_onscreen(mark)
            return False

        def mark_failed(self, summary: str, detail: str = "") -> None:
            self._running = False
            self._stop_pulse()
            self._header.set_show_end_title_buttons(True)
            self._header.set_show_start_title_buttons(True)
            self.error_label.set_label(summary)
            self.error_label.set_visible(True)
            if detail:
                buf = self.log_view.get_buffer()
                existing = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
                if detail not in existing:
                    self.apply_event(InstallProgressEvent(log_line=detail))
            self.expander.set_expanded(True)
            self.close_button.set_visible(True)

        def finish_and_close(self) -> None:
            self._running = False
            self._stop_pulse()
            self.close()

    class AboutAnduinOSWindow(Adw.ApplicationWindow):
        """Compact horizontal ``winver``-style About AnduinOS window (`aosver`)."""

        def __init__(
            self,
            app: Adw.Application,
            *,
            etc_dir: Path | None = None,
            status_reader: Callable[[], LicenseStatus] | None = None,
            overview_reader: Callable[[], SystemOverview] | None = None,
            entitlements_reader: Callable[[], ProEntitlements] | None = None,
            activate_code_fn: Callable[[str], ActivationResult] = activate_code_privileged,
            activate_saved_fn: Callable[[], ActivationResult] = activate_saved_privileged,
            install_package_fn: Callable[[str], PackageInstallResult] = install_pro_package_privileged,
            launch_app_fn: Callable[[Sequence[str]], bool] | None = None,
        ) -> None:
            super().__init__(
                application=app,
                title=_("About AnduinOS"),
                default_width=640,
                default_height=-1,
                resizable=False,
            )
            _install_css()
            self.add_css_class("aosver-window")
            style_manager = Adw.StyleManager.get_default()

            def _sync_color_scheme(*_args) -> None:
                if style_manager.get_dark():
                    self.add_css_class("aosver-dark")
                    self.remove_css_class("aosver-light")
                else:
                    self.add_css_class("aosver-light")
                    self.remove_css_class("aosver-dark")

            _sync_color_scheme()
            dark_handler_id = style_manager.connect("notify::dark", _sync_color_scheme)
            self.connect("destroy", lambda _w: style_manager.disconnect(dark_handler_id))

            self._etc_dir = etc_dir or _default_etc_dir()
            self._status_reader = status_reader or (
                lambda: _read_gui_license_status(self._etc_dir)
            )
            self._overview_reader = overview_reader or collect_system_overview
            self._entitlements_reader = entitlements_reader or detect_pro_entitlements
            self._activate_code_fn = activate_code_fn
            self._activate_saved_fn = activate_saved_fn
            self._install_package_fn = install_package_fn
            self._launch_app_fn = launch_app_fn or _default_launch_app
            self._active_dialog: ActivationDialog | None = None
            self._active_install_dialog: PackageInstallDialog | None = None
            self._installing_pkg: str | None = None
            self.current_status: LicenseStatus | None = None
            self.current_entitlements: ProEntitlements | None = None

            # Public widget references for clean inspection & tests
            self.upgrade_button: Gtk.Button | None = None
            self.activate_button: Gtk.Button | None = None
            self.manage_button: Gtk.Button | None = None
            self.support_button: Gtk.Button | None = None
            self.learn_button: Gtk.Button | None = None
            self.oss_button: Gtk.Button | None = None
            self.license_revealer: Gtk.Revealer | None = None
            self.license_toggle_button: Gtk.Button | None = None
            self.change_code_button: Gtk.Button | None = None
            self.ok_button: Gtk.Button | None = None
            self.entitlement_buttons: dict[str, Gtk.Button] = {}
            self._install_buttons: dict[str, tuple[Gtk.Button, Gtk.Spinner, str]] = {}

            self.toast_overlay = Adw.ToastOverlay()
            self.set_content(self.toast_overlay)

            toolbar = Adw.ToolbarView()
            self.toast_overlay.set_child(toolbar)

            header = Adw.HeaderBar()
            header.set_title_widget(Adw.WindowTitle.new(_("About AnduinOS"), ""))
            toolbar.add_top_bar(header)

            self.content_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=0,
            )
            clamp = Adw.Clamp(
                maximum_size=680,
                tightening_threshold=680,
                child=self.content_box,
            )
            toolbar.set_content(clamp)
            self.refresh()

        def _clear_content(self) -> None:
            self.set_default_widget(None)
            child = self.content_box.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                self.content_box.remove(child)
                child = nxt
            self.upgrade_button = None
            self.activate_button = None
            self.manage_button = None
            self.support_button = None
            self.learn_button = None
            self.oss_button = None
            self.license_revealer = None
            self.license_toggle_button = None
            self.change_code_button = None
            self.ok_button = None
            self.entitlement_buttons = {}
            self._install_buttons = {}

        def open_activation_dialog(self) -> ActivationDialog:
            """Open the focused modal activation/upgrade dialog for the current state."""
            status = self.current_status or self._status_reader()
            notice_text: str | None = None
            toast_title: str | None = None
            if status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
                title = _("Activate AnduinOS 2 Pro")
                button_label = _("Activate Online")
                saved_code_mode = status.has_saved_code
                show_purchase_link = False
            elif status.state is SystemLicenseState.PRO_UNACTIVATED:
                title = _("Activate AnduinOS 2 Pro")
                button_label = _("Activate Online")
                saved_code_mode = False
                show_purchase_link = True
            elif status.state is SystemLicenseState.PRO_ACTIVATED:
                title = _("Change Activation Code")
                button_label = _("Activate New Code")
                saved_code_mode = False
                show_purchase_link = True
                notice_text = _(
                    "Your current license stays active until the new code is verified."
                )
                toast_title = _("Activation code updated")
            else:
                title = _("Upgrade to AnduinOS 2 Pro")
                button_label = _("Activate & Upgrade")
                saved_code_mode = False
                show_purchase_link = True

            dialog = ActivationDialog(
                self,
                title=title,
                button_label=button_label,
                saved_code_mode=saved_code_mode,
                show_purchase_link=show_purchase_link,
                on_activated=lambda result, msg=toast_title: self._handle_activated(
                    result, toast_title=msg
                ),
                activate_code_fn=self._activate_code_fn,
                activate_saved_fn=self._activate_saved_fn,
                notice_text=notice_text,
            )
            self._active_dialog = dialog
            dialog.present()
            return dialog

        def _copy_device_id(self, short_id: str) -> None:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(short_id)
                self.toast_overlay.add_toast(Adw.Toast(title=_("Device ID copied")))

        def _handle_activated(
            self,
            _result: ActivationResult,
            *,
            toast_title: str | None = None,
        ) -> None:
            self.refresh()
            self.toast_overlay.add_toast(
                Adw.Toast(title=toast_title or _("AnduinOS 2 Pro activated"))
            )

        def _launch_feature_app(self, argv: Sequence[str], feature_name: str) -> None:
            if not self._launch_app_fn(argv):
                self.toast_overlay.add_toast(
                    Adw.Toast(
                        title=_("Could not open {feature}.").format(feature=feature_name)
                    )
                )

        def _start_package_install(self, package: str, feature_name: str) -> None:
            if self._installing_pkg is not None:
                return
            self._installing_pkg = package
            for pkg_name, (btn, spinner, _fname) in self._install_buttons.items():
                btn.set_sensitive(False)
                if pkg_name == package:
                    btn.set_label(_("Installing…"))
                    spinner.set_visible(True)
                    spinner.start()

            dialog = PackageInstallDialog(self, feature_name=feature_name)
            self._active_install_dialog = dialog
            dialog.present()

            def _on_progress(event: InstallProgressEvent) -> None:
                GLib.idle_add(dialog.apply_event, event)

            def _invoke_install() -> PackageInstallResult:
                try:
                    sig = inspect.signature(self._install_package_fn)
                    accepts_progress = (
                        "on_progress" in sig.parameters
                        or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD
                            for p in sig.parameters.values()
                        )
                    )
                except (TypeError, ValueError):
                    accepts_progress = False
                if accepts_progress:
                    return self._install_package_fn(package, on_progress=_on_progress)
                return self._install_package_fn(package)

            def _worker() -> None:
                try:
                    result = _invoke_install()
                except Exception as exc:
                    result = PackageInstallResult(ok=False, package=package, error=str(exc))
                GLib.idle_add(self._finish_package_install, result, feature_name, dialog)

            threading.Thread(target=_worker, daemon=True).start()

        def _finish_package_install(
            self,
            result: PackageInstallResult,
            feature_name: str,
            dialog: PackageInstallDialog | None = None,
        ) -> bool:
            self._installing_pkg = None
            if result.ok:
                if dialog is not None:
                    dialog.finish_and_close()
                if self._active_install_dialog is dialog:
                    self._active_install_dialog = None
                self.refresh()
                self.toast_overlay.add_toast(
                    Adw.Toast(
                        title=_("{feature} installed").format(feature=feature_name)
                    )
                )
                return False

            for _pkg_name, (btn, spinner, _fname) in self._install_buttons.items():
                btn.set_sensitive(True)
                btn.set_label(_("Install…"))
                spinner.stop()
                spinner.set_visible(False)

            if result.cancelled:
                if dialog is not None:
                    dialog.finish_and_close()
                if self._active_install_dialog is dialog:
                    self._active_install_dialog = None
                msg = _("Administrator authorization was cancelled.")
                self.toast_overlay.add_toast(Adw.Toast(title=msg))
                return False

            msg = format_install_failure_message(feature_name, result.error)
            if dialog is not None:
                dialog.mark_failed(msg, result.error)
            else:
                self.toast_overlay.add_toast(Adw.Toast(title=msg))
            return False

        def _build_entitlements_section(
            self, entitlements: ProEntitlements
        ) -> Gtk.Box:
            section = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=8,
            )
            title = Gtk.Label(label=_("Pro Features"), xalign=0)
            title.add_css_class("aosver-section-title")
            section.append(title)

            grid = Gtk.Grid(
                column_spacing=10,
                row_spacing=10,
                column_homogeneous=True,
            )

            def _add_card(
                col: int,
                row_idx: int,
                key: str,
                *,
                feature_icon: str,
                badge_class: str,
                label: str,
                subtitle: str,
                status_kind: str = "muted",
                on_click: Callable[[], None] | None = None,
                action_label: str | None = None,
                install_package: str | None = None,
                tooltip: str | None = None,
                width: int = 1,
            ) -> None:
                row_box = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL,
                    spacing=11,
                    valign=Gtk.Align.CENTER,
                    hexpand=True,
                )
                badge = _centered_badge(
                    feature_icon,
                    17,
                    36,
                    "aosver-feature-badge",
                    badge_class,
                )
                row_box.append(badge)

                text_col = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL,
                    spacing=2,
                    hexpand=True,
                    valign=Gtk.Align.CENTER,
                )
                t_lbl = Gtk.Label(
                    label=label,
                    xalign=0,
                    hexpand=True,
                    ellipsize=3,
                )
                t_lbl.add_css_class("aosver-entitlement-title")
                text_col.append(t_lbl)

                sub_row = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL,
                    spacing=5,
                    valign=Gtk.Align.CENTER,
                )
                if status_kind == "warning":
                    warn_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
                    warn_icon.set_pixel_size(12)
                    warn_icon.add_css_class("warning")
                    sub_row.append(warn_icon)
                s_lbl = Gtk.Label(
                    label=subtitle,
                    xalign=0,
                    hexpand=True,
                    wrap=True,
                    max_width_chars=24,
                )
                if status_kind == "ready":
                    s_lbl.add_css_class("aosver-entitlement-ready")
                elif status_kind == "warning":
                    s_lbl.add_css_class("aosver-entitlement-warn")
                else:
                    s_lbl.add_css_class("aosver-entitlement-sub")
                sub_row.append(s_lbl)
                text_col.append(sub_row)
                row_box.append(text_col)

                # Ready items become clean full-card clickable buttons with trailing chevron.
                if on_click is not None and action_label is None:
                    chevron = Gtk.Image.new_from_icon_name("go-next-symbolic")
                    chevron.set_pixel_size(14)
                    chevron.add_css_class("dim-label")
                    chevron.set_valign(Gtk.Align.CENTER)
                    row_box.append(chevron)

                    card_btn = Gtk.Button(hexpand=True)
                    card_btn.add_css_class("flat")
                    card_btn.add_css_class("aosver-entitlement-card")
                    card_btn.set_child(row_box)
                    if tooltip:
                        card_btn.set_tooltip_text(tooltip)
                    card_btn.connect("clicked", lambda _b, cb=on_click: cb())
                    self.entitlement_buttons[key] = card_btn
                    grid.attach(card_btn, col, row_idx, 1, 1)
                    return

                tile = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL,
                    spacing=8,
                    hexpand=True,
                    valign=Gtk.Align.FILL,
                )
                tile.add_css_class("aosver-entitlement-tile")
                tile.append(row_box)

                if action_label and on_click is not None:
                    spinner: Gtk.Spinner | None = None
                    if install_package is not None:
                        spinner = Gtk.Spinner()
                        spinner.set_visible(False)
                        tile.append(spinner)

                    btn = Gtk.Button(label=action_label, valign=Gtk.Align.CENTER)
                    btn.add_css_class("aosver-entitlement-btn")
                    btn.connect("clicked", lambda _b, cb=on_click: cb())
                    tile.append(btn)
                    self.entitlement_buttons[key] = btn
                    if install_package is not None and spinner is not None:
                        self._install_buttons[install_package] = (btn, spinner, label)

                grid.attach(tile, col, row_idx, width, 1)

            wp_name = _("Exclusive Wallpapers")
            if entitlements.wallpapers_ready:
                _add_card(
                    0,
                    0,
                    "wallpapers",
                    feature_icon="preferences-desktop-wallpaper-symbolic",
                    badge_class="is-ready",
                    label=wp_name,
                    subtitle=_("Installed"),
                    status_kind="ready",
                    tooltip=_("Open Settings"),
                    on_click=lambda: self._launch_feature_app(
                        ["gnome-control-center", "background"], wp_name
                    ),
                )
            else:
                _add_card(
                    0,
                    0,
                    "wallpapers",
                    feature_icon="preferences-desktop-wallpaper-symbolic",
                    badge_class="is-pro-gold",
                    label=wp_name,
                    subtitle=_("Not installed"),
                    action_label=_("Install…"),
                    on_click=lambda: self._start_package_install(
                        "anduinos-wallpapers-pro", wp_name
                    ),
                    install_package="anduinos-wallpapers-pro",
                )

            upd_name = _("Offline Updater")
            if entitlements.offline_updater_installed:
                _add_card(
                    1,
                    0,
                    "offline-updater",
                    feature_icon="software-update-available-symbolic",
                    badge_class="is-ready",
                    label=upd_name,
                    subtitle=_("Installed"),
                    status_kind="ready",
                    tooltip=_("Open"),
                    on_click=lambda: self._launch_feature_app(
                        ["anduinos-offline-updater"], upd_name
                    ),
                )
            else:
                _add_card(
                    1,
                    0,
                    "offline-updater",
                    feature_icon="software-update-available-symbolic",
                    badge_class="is-pro-gold",
                    label=upd_name,
                    subtitle=_("Not installed"),
                    action_label=_("Install…"),
                    on_click=lambda: self._start_package_install(
                        "anduinos-offline-updater", upd_name
                    ),
                    install_package="anduinos-offline-updater",
                )

            rec_name = _("Recovery Environment")
            if entitlements.recovery_ready:
                _add_card(
                    0,
                    1,
                    "recovery",
                    feature_icon="drive-harddisk-symbolic",
                    badge_class="is-ready",
                    label=rec_name,
                    subtitle=_("Ready"),
                    status_kind="ready",
                    tooltip=_("Manage…"),
                    on_click=lambda: self._launch_feature_app(
                        ["anduinos-driver-center", "--page", "recovery"], rec_name
                    ),
                )
            else:
                _add_card(
                    0,
                    1,
                    "recovery",
                    feature_icon="drive-harddisk-symbolic",
                    badge_class="is-pro-gold",
                    label=rec_name,
                    subtitle=_("Not set up"),
                    action_label=_("Set Up…"),
                    on_click=lambda: self._launch_feature_app(
                        ["anduinos-driver-center", "--page", "recovery"], rec_name
                    ),
                )

            enc_name = _("Full-Disk Encryption")
            if entitlements.disk_encrypted:
                _add_card(
                    1,
                    1,
                    "encryption",
                    feature_icon="changes-prevent-symbolic",
                    badge_class="is-ready",
                    label=enc_name,
                    subtitle=_("Enabled"),
                    status_kind="ready",
                    tooltip=_("Manage…"),
                    on_click=lambda: self._launch_feature_app(
                        ["anduinos-driver-center", "--page", "encryption"], enc_name
                    ),
                )
            else:
                _add_card(
                    1,
                    1,
                    "encryption",
                    feature_icon="changes-prevent-symbolic",
                    badge_class="is-warning",
                    label=enc_name,
                    subtitle=_("Requires a fresh installation to configure"),
                    status_kind="warning",
                )

            kiosk_name = _("Kiosk Mode")
            if entitlements.kiosk_installed:
                _add_card(
                    0,
                    2,
                    "kiosk",
                    feature_icon="video-display-symbolic",
                    badge_class="is-ready",
                    label=kiosk_name,
                    subtitle=_("Installed"),
                    status_kind="ready",
                    tooltip=_("Open"),
                    on_click=lambda: self._launch_feature_app(
                        ["anduinos-kiosk"], kiosk_name
                    ),
                    width=2,
                )
            else:
                _add_card(
                    0,
                    2,
                    "kiosk",
                    feature_icon="video-display-symbolic",
                    badge_class="is-pro-gold",
                    label=kiosk_name,
                    subtitle=_("Not installed"),
                    action_label=_("Install…"),
                    on_click=lambda: self._start_package_install(
                        "anduinos-kiosk", kiosk_name
                    ),
                    install_package="anduinos-kiosk",
                    width=2,
                )

            section.append(grid)
            return section

        def _build_collapsible_license_card(self, env: LicenseEnvelope) -> Gtk.Box:
            """Single-line collapsed license summary with one-click copy and expand."""
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            card.add_css_class("aosver-license-card")

            summary_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=8,
                valign=Gtk.Align.CENTER,
            )
            key_icon = Gtk.Image.new_from_icon_name("dialog-password-symbolic")
            key_icon.set_pixel_size(14)
            key_icon.add_css_class("dim-label")
            summary_row.append(key_icon)

            validity = format_expiration_display(env)
            summary_text = (
                f"{_('License')}  ·  {format_masked_code(env.license_code_suffix)}"
                f"  ·  {env.short_device_id}"
            )
            summary_lbl = Gtk.Label(
                label=summary_text,
                xalign=0,
                hexpand=True,
                ellipsize=3,
            )
            summary_lbl.add_css_class("aosver-license-summary")
            summary_lbl.add_css_class("monospace")
            summary_row.append(summary_lbl)

            if not env.is_permanent_display():
                change_btn = Gtk.Button(
                    label=_("Change Code…"),
                    tooltip_text=_("Change Activation Code"),
                    valign=Gtk.Align.CENTER,
                )
                change_btn.add_css_class("aosver-license-action")
                change_btn.connect(
                    "clicked", lambda _b: self.open_activation_dialog()
                )
                self.change_code_button = change_btn
                summary_row.append(change_btn)

            copy_btn = Gtk.Button(
                icon_name="edit-copy-symbolic",
                tooltip_text=_("Copy Device ID"),
                valign=Gtk.Align.CENTER,
            )
            copy_btn.add_css_class("flat")
            copy_btn.connect(
                "clicked",
                lambda _b, sid=env.short_device_id: self._copy_device_id(sid),
            )
            summary_row.append(copy_btn)

            revealer = Gtk.Revealer(
                transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                transition_duration=160,
                reveal_child=False,
            )
            self.license_revealer = revealer

            toggle_btn = Gtk.Button(
                icon_name="pan-down-symbolic",
                tooltip_text=_("License Details"),
                valign=Gtk.Align.CENTER,
            )
            toggle_btn.add_css_class("flat")

            def _toggle_details(_btn: Gtk.Button) -> None:
                expanded = not revealer.get_reveal_child()
                revealer.set_reveal_child(expanded)
                toggle_btn.set_icon_name(
                    "pan-up-symbolic" if expanded else "pan-down-symbolic"
                )

            toggle_btn.connect("clicked", _toggle_details)
            self.license_toggle_button = toggle_btn
            summary_row.append(toggle_btn)
            card.append(summary_row)

            details_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=8,
                margin_top=8,
                margin_bottom=4,
            )
            details_box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

            meta_grid = Gtk.Grid(
                column_spacing=24,
                row_spacing=8,
                column_homogeneous=True,
            )

            def _meta_col(key: str, value: str, *, monospace: bool = False) -> Gtk.Box:
                col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
                k_lbl = Gtk.Label(label=key, xalign=0)
                k_lbl.add_css_class("aosver-meta-key")
                v_lbl = Gtk.Label(label=value, xalign=0, selectable=True)
                v_lbl.add_css_class("aosver-meta-val")
                if monospace:
                    v_lbl.add_css_class("monospace")
                col.append(k_lbl)
                col.append(v_lbl)
                return col

            meta_grid.attach(
                _meta_col(
                    _("Activation Code"),
                    format_masked_code(env.license_code_suffix),
                    monospace=True,
                ),
                0,
                0,
                1,
                1,
            )
            meta_grid.attach(
                _meta_col(_("Device ID"), env.short_device_id, monospace=True),
                1,
                0,
                1,
                1,
            )
            meta_grid.attach(
                _meta_col(
                    _("Activated On"),
                    format_activated_timestamp(env.activated_at),
                ),
                0,
                1,
                1,
                1,
            )
            meta_grid.attach(
                _meta_col(_("Valid Until"), validity),
                1,
                1,
                1,
                1,
            )
            details_box.append(meta_grid)
            revealer.set_child(details_box)
            card.append(revealer)
            return card

        def refresh(self) -> None:
            """Re-read local license files (zero network calls) and rebuild UI."""
            self._clear_content()
            status = self._status_reader()
            overview = self._overview_reader()
            self.current_status = status

            is_pro = bool(status.is_pro_edition or status.licensed)
            if is_pro:
                self.add_css_class("aosver-pro")
            else:
                self.remove_css_class("aosver-pro")

            # 1. Clean Hero Nameplate (Pro obsidian box + gold badge vs Standard logo)
            hero = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=16,
                margin_start=26,
                margin_end=26,
                margin_top=6,
                margin_bottom=14,
                valign=Gtk.Align.CENTER,
            )
            hero.append(_make_logo(62 if is_pro else 52, is_pro=is_pro))

            hero_text = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=4,
                hexpand=True,
                valign=Gtk.Align.CENTER,
            )
            title_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=8,
                valign=Gtk.Align.CENTER,
            )
            brand = Gtk.Label(label=format_banner_brand(overview), xalign=0)
            brand.add_css_class("aosver-brand")
            title_row.append(brand)

            if is_pro:
                pro_tag = Gtk.Label(label="PRO", valign=Gtk.Align.CENTER)
                pro_tag.add_css_class("aosver-pro-tag")
                title_row.append(pro_tag)

            title_row.append(Gtk.Box(hexpand=True))

            if status.state is SystemLicenseState.PRO_ACTIVATED:
                title_row.append(_make_pill(_("Activated"), "aosver-pill-success"))
            elif status.state in (
                SystemLicenseState.PRO_OFFLINE_UNSIGNED,
                SystemLicenseState.PRO_UNACTIVATED,
            ):
                title_row.append(_make_pill(_("Not Activated"), "aosver-pill-warning"))

            hero_text.append(title_row)

            # Single concise hardware & version line (zero repeated edition strings)
            meta_parts = [overview.os_version]
            if status.state is SystemLicenseState.PRO_ACTIVATED and status.envelope:
                meta_parts.append(format_expiration_display(status.envelope))
            meta_parts.extend([overview.hardware_model, overview.kernel])
            hw_label = Gtk.Label(
                label="  ·  ".join(part for part in meta_parts if part),
                xalign=0,
                wrap=True,
            )
            hw_label.add_css_class("caption")
            hw_label.add_css_class("dim-label")
            hero_text.append(hw_label)
            hero.append(hero_text)
            self.content_box.append(hero)

            # 2. Focused Body (no redundant paragraphs)
            body = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=12,
                margin_start=26,
                margin_end=26,
                margin_bottom=14,
                vexpand=True,
            )

            if status.state is SystemLicenseState.PRO_ACTIVATED and status.envelope:
                env = status.envelope
                entitlements = self._entitlements_reader()
                self.current_entitlements = entitlements
                body.append(self._build_entitlements_section(entitlements))
                body.append(self._build_collapsible_license_card(env))
            else:
                self.current_entitlements = None
                notice = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL,
                    spacing=8,
                )
                notice.add_css_class("aosver-notice-card")
                if status.state is SystemLicenseState.COMMUNITY:
                    body_paragraphs = [
                        _(
                            "AnduinOS components are GPLv3 open source; third-party packages and firmware keep their own licenses."
                        ),
                        _(
                            "Enjoy complete security updates, full system performance, and snapshot capabilities."
                        ),
                    ]
                elif status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
                    notice.add_css_class("is-warning")
                    body_paragraphs = [
                        _(
                            "AnduinOS 2 Pro is installed on this device, and your activation code has been saved. Connect to the internet to complete online activation."
                        )
                    ]
                elif status.hardware_mismatch:
                    notice.add_css_class("is-warning")
                    body_paragraphs = [
                        _(
                            "Major hardware changes were detected on this device. Visit licenses.anduinos.com to transfer your license, or activate online again with your activation code."
                        )
                    ]
                else:
                    notice.add_css_class("is-warning")
                    body_paragraphs = [
                        _(
                            "AnduinOS 2 Pro is installed on this device, but online activation has not been completed yet. Activate online to enable Pro features."
                        )
                    ]

                for paragraph in body_paragraphs:
                    license_label = Gtk.Label(
                        label=paragraph,
                        xalign=0,
                        wrap=True,
                        width_chars=1,
                        max_width_chars=64,
                    )
                    notice.append(license_label)
                body.append(notice)

            self.content_box.append(body)

            # 3. Clean Footer Bar (GPL Open Source link + contextual actions + OK)
            footer = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=6,
                valign=Gtk.Align.CENTER,
                margin_top=14,
                margin_bottom=16,
                margin_start=24,
                margin_end=24,
            )
            footer.add_css_class("aosver-footer")

            if status.state is SystemLicenseState.COMMUNITY:
                self.upgrade_button = Gtk.Button(label=_("Switch to Pro…"))
                self.upgrade_button.add_css_class("aosver-pill-btn")
                self.upgrade_button.connect(
                    "clicked", lambda _b: self.open_activation_dialog()
                )
                footer.append(self.upgrade_button)

                self.learn_button = Gtk.Button(label=_("Learn More"))
                self.learn_button.add_css_class("flat")
                self.learn_button.add_css_class("aosver-footer-link")
                self.learn_button.connect(
                    "clicked", lambda _b: _open_url(self, PURCHASE_URL)
                )
                footer.append(self.learn_button)
            elif status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
                self.activate_button = Gtk.Button(label=_("Activate Online…"))
                self.activate_button.add_css_class("aosver-pill-btn")
                self.activate_button.add_css_class("aosver-pro-cta")
                self.activate_button.connect(
                    "clicked", lambda _b: self.open_activation_dialog()
                )
                footer.append(self.activate_button)
            elif status.state is SystemLicenseState.PRO_UNACTIVATED:
                self.activate_button = Gtk.Button(label=_("Activate Pro…"))
                self.activate_button.add_css_class("aosver-pill-btn")
                self.activate_button.add_css_class("aosver-pro-cta")
                self.activate_button.connect(
                    "clicked", lambda _b: self.open_activation_dialog()
                )
                footer.append(self.activate_button)

                self.manage_button = Gtk.Button(label=_("Manage Devices"))
                self.manage_button.add_css_class("flat")
                self.manage_button.add_css_class("aosver-footer-link")
                self.manage_button.connect(
                    "clicked", lambda _b: _open_url(self, PORTAL_MY_LICENSES_URL)
                )
                footer.append(self.manage_button)
            else:
                self.manage_button = Gtk.Button(label=_("Manage Devices"))
                self.manage_button.add_css_class("flat")
                self.manage_button.add_css_class("aosver-footer-link")
                self.manage_button.connect(
                    "clicked", lambda _b: _open_url(self, PORTAL_MY_LICENSES_URL)
                )
                footer.append(self.manage_button)

                self.support_button = Gtk.Button(label=_("Official Support"))
                self.support_button.add_css_class("flat")
                self.support_button.add_css_class("aosver-footer-link")
                self.support_button.connect(
                    "clicked", lambda _b: _open_url(self, PORTAL_MY_SUPPORT_URL)
                )
                footer.append(self.support_button)

            self.oss_button = Gtk.Button(label=_("Open Source (GPL)"))
            self.oss_button.add_css_class("flat")
            self.oss_button.add_css_class("aosver-footer-link")
            self.oss_button.connect("clicked", lambda _b: _open_url(self, OSS_URL))
            footer.append(self.oss_button)

            footer.append(Gtk.Box(hexpand=True))

            self.ok_button = Gtk.Button(label=_("OK"))
            self.ok_button.add_css_class("aosver-pill-btn")
            self.ok_button.set_size_request(88, -1)
            if status.state is SystemLicenseState.PRO_ACTIVATED:
                self.ok_button.add_css_class("aosver-pro-cta")
            elif status.state is SystemLicenseState.COMMUNITY:
                self.ok_button.add_css_class("suggested-action")
            self.ok_button.connect("clicked", lambda _b: self.close())
            footer.append(self.ok_button)
            self.set_default_widget(self.ok_button)

            self.content_box.append(footer)
            if status.state is SystemLicenseState.PRO_ACTIVATED:
                self.set_default_size(680, -1)
            else:
                self.set_default_size(640, 326)
            self.ok_button.grab_focus()

    class AboutAnduinOSApplication(Adw.Application):
        def __init__(self, etc_dir: Path | None = None) -> None:
            super().__init__(
                application_id=APP_ID,
                flags=Gio.ApplicationFlags.FLAGS_NONE,
            )
            self._etc_dir = etc_dir
            self._window: AboutAnduinOSWindow | None = None

        def do_activate(self) -> None:
            Gtk.Window.set_default_icon_name(APP_ID)
            if self._window is None:
                self._window = AboutAnduinOSWindow(self, etc_dir=self._etc_dir)
            else:
                self._window.refresh()
            self._window.present()

    return AboutAnduinOSWindow, AboutAnduinOSApplication


def main(argv: list[str] | None = None) -> int:
    """Entry point for the ``aosver`` command."""
    parser = argparse.ArgumentParser(
        prog="aosver",
        description="About AnduinOS — view system version and manage AnduinOS 2 Pro activation.",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Print system & license status in the terminal without opening the window.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON status in the terminal without opening the window.",
    )
    parser.add_argument(
        "--etc-dir",
        type=Path,
        default=None,
        help="Override /etc/anduinos path (testing only).",
    )
    args = parser.parse_args(argv)
    etc_dir = args.etc_dir or _default_etc_dir()

    if args.cli or args.json:
        return _print_cli_status(etc_dir, as_json=args.json)

    try:
        _, app_cls = _build_gtk_app()
    except Exception as exc:
        print(f"aosver: could not start graphical interface ({exc}); falling back to CLI.", file=sys.stderr)
        return _print_cli_status(etc_dir, as_json=False)

    app = app_cls(etc_dir=etc_dir)
    return int(app.run([]))


if __name__ == "__main__":
    raise SystemExit(main())
