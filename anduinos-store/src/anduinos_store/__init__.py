"""AnduinOS App Center (`anduinos-store`) production package."""

from __future__ import annotations

from .i18n import N_

APP_ID = "com.anduinos.Store"
APP_NAME = N_("App Center")
__version__ = "0.5.0"

__all__ = ["APP_ID", "APP_NAME", "__version__"]
