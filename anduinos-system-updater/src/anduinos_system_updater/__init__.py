"""AnduinOS System Updater (`anduinos-system-updater`) — zero-daemon headless APT update engine."""

from __future__ import annotations

from .i18n import N_

APP_NAME = N_("System Updates")
__version__ = "0.2.0"
SCHEMA_VERSION = 1

__all__ = ["APP_NAME", "SCHEMA_VERSION", "__version__"]
