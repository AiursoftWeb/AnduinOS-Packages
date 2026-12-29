"""Domain models, JSON IPC schema v1 serialization, and byte formatting helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from typing import Any

from . import SCHEMA_VERSION


@dataclass(frozen=True)
class UpgradablePackage:
    """One APT package eligible for online upgrade (`apt-get upgrade --with-new-pkgs`)."""

    name: str
    current_version: str
    candidate_version: str
    download_bytes: int = 0
    is_security: bool = False
    summary: str = ""
    origin: str = ""
    section: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "current_version": self.current_version,
            "candidate_version": self.candidate_version,
            "download_bytes": max(0, int(self.download_bytes)),
            "is_security": bool(self.is_security),
            "summary": self.summary,
            "origin": self.origin,
            "section": self.section,
        }


@dataclass(frozen=True)
class EnvironmentStatus:
    """Host runtime guards and policy state (all read-only, zero GUI)."""

    on_metered_network: bool = False
    low_battery: bool = False
    battery_percent: int | None = None
    apt_busy: bool = False
    reboot_required: bool = False
    reboot_packages: tuple[str, ...] = ()
    btrfs_snapshots_active: bool = False
    unattended_enabled: bool = False
    last_refresh_timestamp: int = 0


@dataclass(frozen=True)
class SystemUpdateStatus:
    """Complete read-only status snapshot exposed by `--status-json` (schema v1)."""

    upgradable: tuple[UpgradablePackage, ...] = ()
    kept_back: tuple[str, ...] = ()
    environment: EnvironmentStatus = field(default_factory=EnvironmentStatus)
    checked_at: int = 0

    @property
    def update_count(self) -> int:
        return len(self.upgradable)

    @property
    def security_count(self) -> int:
        return sum(1 for p in self.upgradable if p.is_security)

    @property
    def total_download_bytes(self) -> int:
        return sum(max(0, p.download_bytes) for p in self.upgradable)

    def fingerprint(self) -> str:
        """Stable content hash of pending packages + reboot state for notification deduplication."""
        parts = [f"reboot={int(self.environment.reboot_required)}"]
        for pkg in sorted(self.upgradable, key=lambda p: p.name):
            parts.append(f"{pkg.name}={pkg.candidate_version}:{int(pkg.is_security)}")
        return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        env = self.environment
        return {
            "schema_version": SCHEMA_VERSION,
            "checked_at": int(self.checked_at),
            "update_count": self.update_count,
            "security_count": self.security_count,
            "total_download_bytes": self.total_download_bytes,
            "upgradable": [p.to_dict() for p in self.upgradable],
            "kept_back": list(self.kept_back),
            "reboot_required": bool(env.reboot_required),
            "reboot_packages": list(env.reboot_packages),
            "btrfs_snapshots_active": bool(env.btrfs_snapshots_active),
            "unattended_enabled": bool(env.unattended_enabled),
            "apt_busy": bool(env.apt_busy),
            "last_refresh_timestamp": int(env.last_refresh_timestamp),
            "on_metered_network": bool(env.on_metered_network),
            "low_battery": bool(env.low_battery),
            "battery_percent": env.battery_percent,
        }


@dataclass(frozen=True)
class NotificationDecision:
    """Outcome of evaluating whether and how to display a desktop update notification."""

    action: str  # "notify", "clear", "skip"
    reason: str
    kind: str = ""  # "reboot", "updates", ""
    title: str = ""
    body: str = ""
    route: str = ""  # "store_gtk", "fdo_terminal", ""
    fingerprint: str = ""


def format_bytes(size: int) -> str:
    """Format byte counts cleanly for human-readable CLI and notification output."""
    if size <= 0:
        return "0 B"
    if size >= 1_000_000_000:
        return f"{size / 1_000_000_000:.2f} GB"
    if size >= 1_000_000:
        return f"{size / 1_000_000:.1f} MB"
    if size >= 1_000:
        return f"{max(1, round(size / 1_000))} KB"
    return f"{size} B"
