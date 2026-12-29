"""Immutable data models for local Debian (.deb) package inspection reports."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class PackageChange:
    """Single APT dependency transaction item required by a `.deb` package."""

    name: str
    action: str  # "install", "upgrade", "remove"
    current_version: str = ""
    target_version: str = ""
    size_bytes: int = 0


@dataclass(frozen=True)
class DebReport:
    """Complete inspection result for a local `.deb` package."""

    file_path: str
    file_name: str
    file_size_bytes: int
    status: str  # "install", "upgrade", "reinstall", "downgrade", "incompatible_arch", "broken_deps", "invalid"
    package_name: str = ""
    version: str = ""
    architecture: str = ""
    host_architecture: str = ""
    supported_architectures: tuple[str, ...] = ()
    installed_version: str = ""
    is_protected: bool = False
    summary: str = ""
    description: str = ""
    maintainer: str = ""
    homepage: str = ""
    section: str = ""
    sha256: str = ""
    installed_size_bytes: int = 0
    download_size_bytes: int = 0
    extra_disk_bytes: int = 0
    to_install: tuple[PackageChange, ...] = ()
    to_upgrade: tuple[PackageChange, ...] = ()
    to_remove: tuple[PackageChange, ...] = ()
    missing_deps: tuple[str, ...] = ()
    error_message: str = ""
    warning_message: str = ""

    @property
    def can_install(self) -> bool:
        return self.status in ("install", "upgrade", "reinstall", "downgrade")

    @property
    def can_remove_installed(self) -> bool:
        return bool(self.installed_version) and self.status in ("upgrade", "reinstall", "downgrade")

    @property
    def total_extra_changes(self) -> int:
        return len(self.to_install) + len(self.to_upgrade) + len(self.to_remove)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["can_install"] = self.can_install
        data["can_remove_installed"] = self.can_remove_installed
        data["total_extra_changes"] = self.total_extra_changes
        return data
