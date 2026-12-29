"""Data models for `anduinos-apt-apps-manager` (ZERO GTK4 import)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any


@dataclass(frozen=True)
class PackageChange:
    """Additional APT package that would be removed alongside the target application."""

    name: str
    current_version: str = ""
    size_bytes: int = 0


@dataclass(frozen=True)
class RemovalImpact:
    """Result of simulating `apt` removal for an installed APT package."""

    package_name: str
    is_protected: bool = False
    protected_by: str = ""
    protection_reason: str = ""
    also_removes: tuple[PackageChange, ...] = ()
    freed_bytes: int = 0
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_name": self.package_name,
            "is_protected": self.is_protected,
            "protected_by": self.protected_by,
            "protection_reason": self.protection_reason,
            "also_removes": [asdict(c) for c in self.also_removes],
            "freed_bytes": self.freed_bytes,
            "error_message": self.error_message,
        }


@dataclass(frozen=True)
class SystemAppEntry:
    """Metadata and protection state for one installed APT desktop application."""

    desktop_id: str
    package_name: str
    name: str
    summary: str = ""
    description: str = ""
    icon_name: str = ""
    version: str = ""
    architecture: str = ""
    installed_size_bytes: int = 0
    maintainer: str = ""
    homepage: str = ""
    section: str = ""
    origin: str = ""
    categories: tuple[str, ...] = ()
    desktop_path: str = ""
    has_appstream: bool = False
    launchable: bool = True
    is_protected: bool = False
    protected_by: str = ""
    protection_reason: str = ""
    also_removes: tuple[PackageChange, ...] = ()
    freed_bytes: int = 0
    impact_verified: bool = False
    all_desktop_ids: tuple[str, ...] = ()

    @property
    def can_remove(self) -> bool:
        return bool(self.package_name) and not self.is_protected

    def with_impact(self, impact: RemovalImpact) -> SystemAppEntry:
        """Return a copy enriched with exact `python3-apt` removal simulation results."""
        return replace(
            self,
            is_protected=impact.is_protected,
            protected_by=impact.protected_by,
            protection_reason=impact.protection_reason,
            also_removes=impact.also_removes,
            freed_bytes=impact.freed_bytes or self.installed_size_bytes,
            impact_verified=True,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "desktop_id": self.desktop_id,
            "package_name": self.package_name,
            "name": self.name,
            "summary": self.summary,
            "description": self.description,
            "icon_name": self.icon_name,
            "version": self.version,
            "architecture": self.architecture,
            "installed_size_bytes": self.installed_size_bytes,
            "maintainer": self.maintainer,
            "homepage": self.homepage,
            "section": self.section,
            "origin": self.origin,
            "categories": list(self.categories),
            "desktop_path": self.desktop_path,
            "has_appstream": self.has_appstream,
            "launchable": self.launchable,
            "is_protected": self.is_protected,
            "can_remove": self.can_remove,
            "protected_by": self.protected_by,
            "protection_reason": self.protection_reason,
            "also_removes": [asdict(c) for c in self.also_removes],
            "freed_bytes": self.freed_bytes,
            "impact_verified": self.impact_verified,
            "all_desktop_ids": list(self.all_desktop_ids),
        }
