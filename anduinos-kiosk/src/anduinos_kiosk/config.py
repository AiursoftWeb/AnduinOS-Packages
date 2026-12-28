"""Declarative Kiosk configuration model, 5 scenario presets, and scrypt password verification."""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, field
import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any

CONFIG_PATH = Path("/etc/anduinos/kiosk.json")
PUBLIC_CONFIG_PATH = Path("/etc/anduinos/kiosk-public.json")

SYSTEM_PROTECTION_MODES = ("none", "btrfs_rollback", "overlayfs")
TARGET_TYPES = ("web", "video", "music", "app", "desktop", "custom")
WEB_BROWSERS = ("firefox", "chrome", "chromium")
SESSION_MODES = ("single_app", "desktop")

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32


class ConfigValidationError(ValueError):
    """Raised when a Kiosk configuration fails schema or security validation."""


@dataclass
class TargetConfig:
    type: str = "web"
    desktop_id: str = ""
    exec_argv: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    browser: str = "firefox"
    media_dir: str = ""
    media_shuffle: bool = False
    media_mute: bool = False
    carousel_seconds: int = 0
    auto_reload_on_reconnect: bool = True
    custom_command: str = ""


@dataclass
class StorageConfig:
    system_protection: str = "btrfs_rollback"  # "none" | "btrfs_rollback" | "overlayfs"
    rollback_home: bool = False


@dataclass
class PowerConfig:
    inhibit_idle_ac: bool = True
    allow_battery_sleep: bool = True
    daily_reboot_time: str | None = None  # e.g. "04:00" or None


@dataclass
class BehaviorConfig:
    watchdog_restart: bool = True
    hide_window_buttons: bool = True
    updates_paused: bool = True
    hide_cursor: bool = False
    block_shortcuts: bool = True
    rotation_degrees: int = 0  # 0, 90, 180, 270


@dataclass
class KioskConfig:
    version: int = 1
    preset: str = "personal_dashboard"
    user: str = ""
    session_mode: str = "single_app"
    target: TargetConfig = field(default_factory=TargetConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    power: PowerConfig = field(default_factory=PowerConfig)
    behavior: BehaviorConfig = field(default_factory=BehaviorConfig)
    exit_password_salt: str = ""
    exit_password_hash: str = ""

    def validate(self, *, require_password_hash: bool = True) -> None:
        if not self.user or not self.user.strip():
            raise ConfigValidationError("A non-sudo Kiosk user must be selected.")
        if self.session_mode not in SESSION_MODES:
            raise ConfigValidationError(f"Invalid session_mode: {self.session_mode}")
        if self.target.type not in TARGET_TYPES:
            raise ConfigValidationError(f"Invalid target.type: {self.target.type}")
        if self.session_mode != "desktop" and self.target.type != "desktop":
            if self.target.type == "web":
                if self.target.browser not in WEB_BROWSERS:
                    raise ConfigValidationError(f"Invalid web browser: {self.target.browser}")
                if not [u for u in self.target.urls if u.strip()]:
                    raise ConfigValidationError("At least one URL is required for Web Kiosk mode.")
            elif self.target.type in ("video", "music"):
                if not self.target.media_dir.strip() and not [u for u in self.target.urls if u.strip()]:
                    raise ConfigValidationError("Select a media folder (or URL) for media playback.")
            elif self.target.type == "app":
                if not self.target.exec_argv and not self.target.desktop_id:
                    raise ConfigValidationError("Select an application to launch in Kiosk mode.")
            elif self.target.type == "custom":
                if not self.target.custom_command.strip() and not self.target.exec_argv:
                    raise ConfigValidationError("Enter a command to execute in custom Kiosk mode.")
        if self.storage.system_protection not in SYSTEM_PROTECTION_MODES:
            raise ConfigValidationError(
                f"Invalid system_protection: {self.storage.system_protection}"
            )
        if self.behavior.rotation_degrees not in (0, 90, 180, 270):
            raise ConfigValidationError("rotation_degrees must be 0, 90, 180, or 270.")
        if require_password_hash and (not self.exit_password_salt or not self.exit_password_hash):
            raise ConfigValidationError("Kiosk exit password must be set.")

    def planned_snapshots(self, *, btrfs_available: bool = True) -> list[str]:
        """Return the exact golden snapshots required by the 3x2 storage matrix.

        - 'none': no root snapshot
        - 'btrfs_rollback': 'golden-root'
        - 'overlayfs': 'golden-root' on Btrfs (mounted ro directly as lowerdir for 0 disk write)
        - rollback_home=True: 'golden-home' on Btrfs
        """
        if not btrfs_available:
            return []
        snaps: list[str] = []
        if self.storage.system_protection in ("btrfs_rollback", "overlayfs"):
            snaps.append("golden-root")
        if self.storage.rollback_home:
            snaps.append("golden-home")
        return snaps

    def to_dict(self, *, include_secrets: bool = True) -> dict[str, Any]:
        data = asdict(self)
        if not include_secrets:
            data.pop("exit_password_salt", None)
            data.pop("exit_password_hash", None)
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> KioskConfig:
        target_raw = raw.get("target") or {}
        # Accept legacy 'exec' key seamlessly
        if "exec" in target_raw and "exec_argv" not in target_raw:
            target_raw = dict(target_raw)
            target_raw["exec_argv"] = target_raw.pop("exec")
        storage_raw = raw.get("storage") or {}
        power_raw = raw.get("power") or {}
        behavior_raw = raw.get("behavior") or {}
        return cls(
            version=int(raw.get("version", 1)),
            preset=str(raw.get("preset", "advanced")),
            user=str(raw.get("user", "")),
            session_mode=str(raw.get("session_mode", "single_app")),
            target=TargetConfig(**{k: v for k, v in target_raw.items() if k in TargetConfig.__dataclass_fields__}),
            storage=StorageConfig(**{k: v for k, v in storage_raw.items() if k in StorageConfig.__dataclass_fields__}),
            power=PowerConfig(**{k: v for k, v in power_raw.items() if k in PowerConfig.__dataclass_fields__}),
            behavior=BehaviorConfig(**{k: v for k, v in behavior_raw.items() if k in BehaviorConfig.__dataclass_fields__}),
            exit_password_salt=str(raw.get("exit_password_salt", "")),
            exit_password_hash=str(raw.get("exit_password_hash", "")),
        )


def hash_exit_password(password: str) -> tuple[str, str]:
    """Return (base64_salt, base64_scrypt_hash) for a Kiosk exit password."""
    if not password or len(password) < 4:
        raise ConfigValidationError("Exit password must be at least 4 characters.")
    salt = os.urandom(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return base64.b64encode(salt).decode("ascii"), base64.b64encode(digest).decode("ascii")


def verify_exit_password(password: str, salt_b64: str, hash_b64: str) -> bool:
    """Constant-time verification of a Kiosk exit password."""
    if not password or not salt_b64 or not hash_b64:
        return False
    try:
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
    except Exception:
        return False
    actual = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return hmac.compare_digest(actual, expected)


@dataclass(frozen=True)
class PresetSpec:
    id: str
    title: str
    subtitle: str
    icon_name: str
    default_target_type: str
    session_mode: str
    system_protection: str
    rollback_home: bool
    inhibit_idle_ac: bool
    allow_battery_sleep: bool
    updates_paused: bool
    watchdog_restart: bool
    hide_window_buttons: bool
    hide_cursor: bool
    block_shortcuts: bool
    expand_advanced: bool = False


PRESETS: tuple[PresetSpec, ...] = (
    PresetSpec(
        id="gaming_console",
        title="Gaming Handheld / Sim Cockpit / TV Console",
        subtitle="Steam Big Picture, flight & train simulators, Kodi. Keeps game installs & saves writable; never blanks on AC power.",
        icon_name="input-gaming-symbolic",
        default_target_type="app",
        session_mode="single_app",
        system_protection="none",
        rollback_home=False,
        inhibit_idle_ac=True,
        allow_battery_sleep=True,
        updates_paused=False,
        watchdog_restart=True,
        hide_window_buttons=True,
        hide_cursor=False,
        block_shortcuts=False,
        expand_advanced=False,
    ),
    PresetSpec(
        id="personal_dashboard",
        title="Personal Dashboard / Fridge Display / Home Player",
        subtitle="Home Assistant, Grafana, family photos, music player. Resets system cleanly on boot while preserving login cookies.",
        icon_name="video-display-symbolic",
        default_target_type="web",
        session_mode="single_app",
        system_protection="btrfs_rollback",
        rollback_home=False,
        inhibit_idle_ac=True,
        allow_battery_sleep=True,
        updates_paused=True,
        watchdog_restart=True,
        hide_window_buttons=True,
        hide_cursor=True,
        block_shortcuts=True,
        expand_advanced=False,
    ),
    PresetSpec(
        id="digital_signage",
        title="Digital Signage / Storefront Display",
        subtitle="Looping videos, posters, digital menus. OverlayFS read-only protection prevents disk wear and survives sudden power cuts.",
        icon_name="applications-multimedia-symbolic",
        default_target_type="video",
        session_mode="single_app",
        system_protection="overlayfs",
        rollback_home=False,
        inhibit_idle_ac=True,
        allow_battery_sleep=False,
        updates_paused=True,
        watchdog_restart=True,
        hide_window_buttons=True,
        hide_cursor=True,
        block_shortcuts=True,
        expand_advanced=False,
    ),
    PresetSpec(
        id="public_terminal",
        title="Public Terminal / Library / Classroom",
        subtitle="Unattended public access. Resets both system and visitor home directory on every reboot to wipe cookies and downloads.",
        icon_name="computer-symbolic",
        default_target_type="desktop",
        session_mode="desktop",
        system_protection="btrfs_rollback",
        rollback_home=True,
        inhibit_idle_ac=True,
        allow_battery_sleep=False,
        updates_paused=True,
        watchdog_restart=True,
        hide_window_buttons=False,
        hide_cursor=False,
        block_shortcuts=True,
        expand_advanced=False,
    ),
    PresetSpec(
        id="advanced",
        title="Advanced Mode (Full Control)",
        subtitle="Expose all storage protection, snapshot, power, shortcut, and custom command options directly without hiding anything.",
        icon_name="preferences-system-symbolic",
        default_target_type="custom",
        session_mode="single_app",
        system_protection="overlayfs",
        rollback_home=False,
        inhibit_idle_ac=True,
        allow_battery_sleep=True,
        updates_paused=True,
        watchdog_restart=True,
        hide_window_buttons=True,
        hide_cursor=False,
        block_shortcuts=True,
        expand_advanced=True,
    ),
)

PRESET_BY_ID: dict[str, PresetSpec] = {p.id: p for p in PRESETS}


def apply_preset(cfg: KioskConfig, preset_id: str) -> KioskConfig:
    """Apply a preset's declarative defaults onto a KioskConfig."""
    preset = PRESET_BY_ID[preset_id]
    cfg.preset = preset.id
    cfg.session_mode = preset.session_mode
    cfg.target.type = preset.default_target_type
    cfg.storage.system_protection = preset.system_protection
    cfg.storage.rollback_home = preset.rollback_home
    cfg.power.inhibit_idle_ac = preset.inhibit_idle_ac
    cfg.power.allow_battery_sleep = preset.allow_battery_sleep
    cfg.behavior.updates_paused = preset.updates_paused
    cfg.behavior.watchdog_restart = preset.watchdog_restart
    cfg.behavior.hide_window_buttons = preset.hide_window_buttons
    cfg.behavior.hide_cursor = preset.hide_cursor
    cfg.behavior.block_shortcuts = preset.block_shortcuts
    return cfg


def load_config(path: Path = CONFIG_PATH) -> KioskConfig | None:
    if not path.is_file():
        return None
    return KioskConfig.from_dict(json.loads(path.read_text(encoding="utf-8")))


def load_public_config(path: Path = PUBLIC_CONFIG_PATH) -> KioskConfig | None:
    if not path.is_file():
        return None
    return KioskConfig.from_dict(json.loads(path.read_text(encoding="utf-8")))


def save_configs(
    cfg: KioskConfig,
    *,
    private_path: Path = CONFIG_PATH,
    public_path: Path = PUBLIC_CONFIG_PATH,
) -> None:
    cfg.validate(require_password_hash=True)
    private_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_priv = private_path.with_suffix(".json.tmp")
    tmp_priv.write_text(
        json.dumps(cfg.to_dict(include_secrets=True), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.chmod(tmp_priv, 0o600)
    os.replace(tmp_priv, private_path)

    public_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_pub = public_path.with_suffix(".json.tmp")
    tmp_pub.write_text(
        json.dumps(cfg.to_dict(include_secrets=False), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.chmod(tmp_pub, 0o644)
    os.replace(tmp_pub, public_path)
