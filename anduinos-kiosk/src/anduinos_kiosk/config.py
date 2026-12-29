"""Declarative Kiosk v2 configuration model: 3 runtime primitives (session x launch_mode x command),
recipe compiler, 5 scenario presets, and scrypt exit-password verification.

Runtime code reads ONLY ``session``, ``launch_mode``, and ``command`` (plus storage/power/behavior).
``recipe`` is pure UI wizard metadata used to compile friendly beginner options into those 3 primitives.
"""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, field
import hashlib
import hmac
import json
import os
from pathlib import Path
import shlex
import shutil
from typing import Any

CONFIG_PATH = Path("/etc/anduinos/kiosk.json")
PUBLIC_CONFIG_PATH = Path("/etc/anduinos/kiosk-public.json")

SYSTEM_PROTECTION_MODES = ("none", "btrfs_rollback", "overlayfs")
SESSION_TYPES = ("kiosk", "desktop")
LAUNCH_MODES = ("keepalive", "once", "none")
RECIPE_KINDS = ("web", "video", "photo", "music", "ppt", "app", "desktop", "custom")
WEB_BROWSERS = ("firefox", "chrome", "chromium")

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32


class ConfigValidationError(ValueError):
    """Raised when a Kiosk configuration fails schema or security validation."""


@dataclass
class RecipeConfig:
    """UI-only metadata describing the beginner recipe that compiled into (session, launch_mode, command)."""

    kind: str = "web"  # "web" | "video" | "photo" | "music" | "ppt" | "app" | "desktop" | "custom"
    desktop_id: str = ""
    exec_argv: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    browser: str = "firefox"
    web_fullscreen_video: bool = False
    media_dir: str = ""
    media_shuffle: bool = False
    media_mute: bool = False
    image_seconds: int = 8
    ppt_file: str = ""
    ppt_seconds: int = 8
    ppt_loop: bool = True
    steam_big_picture: bool = True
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
    hide_window_buttons: bool = True
    updates_paused: bool = True
    hide_cursor: bool = False
    block_shortcuts: bool = True
    rotation_degrees: int = 0  # 0, 90, 180, 270


def resolve_browser_argv(browser: str, url: str) -> list[str]:
    """Build concrete fullscreen kiosk browser argv for a URL."""
    target_url = url.strip() or "about:blank"
    if browser == "firefox":
        return ["firefox", "--kiosk", target_url]
    if browser == "chrome":
        flags = ["--kiosk", "--no-first-run", "--disable-infobars", "--autoplay-policy=no-user-gesture-required"]
        if shutil.which("google-chrome"):
            return ["google-chrome", *flags, target_url]
        if shutil.which("google-chrome-stable"):
            return ["google-chrome-stable", *flags, target_url]
        return ["flatpak", "run", "com.google.Chrome", *flags, target_url]
    if browser == "chromium":
        flags = ["--kiosk", "--no-first-run", "--disable-infobars", "--autoplay-policy=no-user-gesture-required"]
        if shutil.which("chromium"):
            return ["chromium", *flags, target_url]
        if shutil.which("chromium-browser"):
            return ["chromium-browser", *flags, target_url]
        return ["flatpak", "run", "org.chromium.Chromium", *flags, target_url]
    return ["firefox", "--kiosk", target_url]


def is_steam_app(desktop_id: str, exec_argv: list[str] | tuple[str, ...]) -> bool:
    """Return True only when the selected desktop entry is Steam (native or Flatpak)."""
    if exec_argv:
        bin_name = Path(exec_argv[0]).name.lower()
        if bin_name in ("steam", "steam-runtime", "steam-native"):
            return True
    did = desktop_id.lower()
    return (
        did in ("steam.desktop", "com.valvesoftware.steam.desktop")
        or did.startswith("steam.")
        or did.endswith(".steam.desktop")
    )


def compile_recipe_to_primitives(
    recipe: RecipeConfig,
    *,
    default_session: str = "kiosk",
    default_launch_mode: str = "keepalive",
) -> tuple[str, str, list[str]]:
    """Compile a user-friendly RecipeConfig into the 3 runtime primitives: (session, launch_mode, command)."""
    kind = recipe.kind
    if kind == "web":
        urls = [u.strip() for u in recipe.urls if u.strip()]
        if not urls:
            return ("kiosk", "keepalive", [])
        if recipe.web_fullscreen_video:
            browser = recipe.browser if recipe.browser in WEB_BROWSERS else "firefox"
            return (
                "kiosk",
                "keepalive",
                ["anduinos-kiosk-web", "--fullscreen-video", "--browser", browser, urls[0]],
            )
        return ("kiosk", "keepalive", resolve_browser_argv(recipe.browser, urls[0]))

    if kind == "video":
        media = recipe.media_dir.strip()
        if not media:
            return ("kiosk", "keepalive", [])
        args = ["mpv", "--fs", "--loop-playlist=inf", "--no-osd-bar", "--really-quiet"]
        if recipe.media_shuffle:
            args.append("--shuffle")
        if recipe.media_mute:
            args.append("--mute=yes")
        args.append(media)
        return ("kiosk", "keepalive", args)

    if kind == "photo":
        media = recipe.media_dir.strip()
        if not media:
            return ("kiosk", "keepalive", [])
        secs = max(1, int(recipe.image_seconds or 8))
        args = [
            "mpv",
            "--fs",
            "--loop-playlist=inf",
            f"--image-display-duration={secs}",
            "--no-osd-bar",
            "--really-quiet",
        ]
        if recipe.media_shuffle:
            args.append("--shuffle")
        args.append(media)
        return ("kiosk", "keepalive", args)

    if kind == "music":
        target = recipe.media_dir.strip() or next((u.strip() for u in recipe.urls if u.strip()), "")
        if not target:
            return ("kiosk", "keepalive", [])
        args = ["mpv", "--no-video", "--loop-playlist=inf", "--really-quiet"]
        if recipe.media_shuffle:
            args.append("--shuffle")
        if recipe.media_mute:
            args.append("--mute=yes")
        args.append(target)
        return ("kiosk", "keepalive", args)

    if kind == "ppt":
        deck = recipe.ppt_file.strip()
        if not deck:
            return ("kiosk", "keepalive", [])
        secs = max(0, int(recipe.ppt_seconds))
        args = [
            "anduinos-kiosk-ppt",
            "--seconds",
            str(secs),
            "--loop" if recipe.ppt_loop else "--no-loop",
            deck,
        ]
        return ("kiosk", "keepalive", args)

    if kind == "app":
        argv = list(recipe.exec_argv)
        if argv and recipe.steam_big_picture:
            if is_steam_app(recipe.desktop_id, argv) and "-tenfoot" not in argv and "-bigpicture" not in argv:
                argv.append("-tenfoot")
        sess = default_session if default_session in SESSION_TYPES else "kiosk"
        mode = default_launch_mode if default_launch_mode in ("keepalive", "once") else "keepalive"
        return (sess, mode, argv)

    if kind == "desktop":
        return ("desktop", "none", [])

    if kind == "custom":
        argv = list(recipe.exec_argv)
        if not argv and recipe.custom_command.strip():
            try:
                argv = shlex.split(recipe.custom_command.strip())
            except ValueError:
                argv = []
        sess = default_session if default_session in SESSION_TYPES else "kiosk"
        mode = default_launch_mode if default_launch_mode in LAUNCH_MODES else "keepalive"
        if mode == "none":
            return ("desktop", "none", [])
        return (sess, mode, argv)

    return (default_session, default_launch_mode, [])


@dataclass
class KioskConfig:
    version: int = 2
    preset: str = "personal_dashboard"
    user: str = ""
    session: str = "kiosk"  # "kiosk" | "desktop"
    launch_mode: str = "keepalive"  # "keepalive" | "once" | "none"
    command: list[str] = field(default_factory=list)
    recipe: RecipeConfig = field(default_factory=RecipeConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    power: PowerConfig = field(default_factory=PowerConfig)
    behavior: BehaviorConfig = field(default_factory=BehaviorConfig)
    exit_password_salt: str = ""
    exit_password_hash: str = ""

    def compile_from_recipe(self) -> None:
        """Update (session, launch_mode, command) from the current UI recipe."""
        sess, mode, argv = compile_recipe_to_primitives(
            self.recipe,
            default_session=self.session,
            default_launch_mode=self.launch_mode,
        )
        self.session = sess
        self.launch_mode = mode
        self.command = argv

    def validate(self, *, require_password_hash: bool = True) -> None:
        if not self.user or not self.user.strip():
            raise ConfigValidationError("A non-sudo Kiosk user must be selected.")
        if self.session not in SESSION_TYPES:
            raise ConfigValidationError(f"Invalid session: {self.session}")
        if self.launch_mode not in LAUNCH_MODES:
            raise ConfigValidationError(f"Invalid launch_mode: {self.launch_mode}")
        if self.session == "kiosk" and self.launch_mode == "none":
            raise ConfigValidationError(
                "Kiosk fullscreen session requires a command (use 'desktop' session for Desktop Only mode)."
            )
        if self.launch_mode != "none" and not [tok for tok in self.command if tok.strip()]:
            raise ConfigValidationError("A launch command is required unless launch mode is 'none'.")
        if self.storage.system_protection not in SYSTEM_PROTECTION_MODES:
            raise ConfigValidationError(
                f"Invalid system_protection: {self.storage.system_protection}"
            )
        if self.behavior.rotation_degrees not in (0, 90, 180, 270):
            raise ConfigValidationError("rotation_degrees must be 0, 90, 180, or 270.")
        if require_password_hash and (not self.exit_password_salt or not self.exit_password_hash):
            raise ConfigValidationError("Kiosk exit password must be set.")

    def planned_snapshots(self, *, btrfs_available: bool = True) -> list[str]:
        """Return the exact golden snapshots required by the 3x2 storage matrix."""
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
        ver = int(raw.get("version", 1))
        storage_raw = raw.get("storage") or {}
        power_raw = raw.get("power") or {}
        behavior_raw = raw.get("behavior") or {}

        storage = StorageConfig(
            **{k: v for k, v in storage_raw.items() if k in StorageConfig.__dataclass_fields__}
        )
        power = PowerConfig(
            **{k: v for k, v in power_raw.items() if k in PowerConfig.__dataclass_fields__}
        )
        behavior = BehaviorConfig(
            **{k: v for k, v in behavior_raw.items() if k in BehaviorConfig.__dataclass_fields__}
        )

        # v2 native payload
        if ver >= 2 or ("session" in raw and "launch_mode" in raw):
            recipe_raw = raw.get("recipe") or {}
            recipe = RecipeConfig(
                **{k: v for k, v in recipe_raw.items() if k in RecipeConfig.__dataclass_fields__}
            )
            cmd_raw = raw.get("command") or []
            if isinstance(cmd_raw, str):
                cmd_list = shlex.split(cmd_raw)
            else:
                cmd_list = [str(x) for x in cmd_raw]
            return cls(
                version=2,
                preset=str(raw.get("preset", "advanced")),
                user=str(raw.get("user", "")),
                session=str(raw.get("session", "kiosk")),
                launch_mode=str(raw.get("launch_mode", "keepalive")),
                command=cmd_list,
                recipe=recipe,
                storage=storage,
                power=power,
                behavior=behavior,
                exit_password_salt=str(raw.get("exit_password_salt", "")),
                exit_password_hash=str(raw.get("exit_password_hash", "")),
            )

        # Seamless v1 -> v2 migration
        target_raw = dict(raw.get("target") or {})
        if "exec" in target_raw and "exec_argv" not in target_raw:
            target_raw["exec_argv"] = target_raw.pop("exec")
        ttype = str(target_raw.get("type", "web"))
        recipe = RecipeConfig(
            kind=ttype if ttype in RECIPE_KINDS else "custom",
            desktop_id=str(target_raw.get("desktop_id", "")),
            exec_argv=[str(x) for x in (target_raw.get("exec_argv") or [])],
            urls=[str(x) for x in (target_raw.get("urls") or [])],
            browser=str(target_raw.get("browser", "firefox")),
            media_dir=str(target_raw.get("media_dir", "")),
            media_shuffle=bool(target_raw.get("media_shuffle", False)),
            media_mute=bool(target_raw.get("media_mute", False)),
            custom_command=str(target_raw.get("custom_command", "")),
        )
        legacy_session = "desktop" if str(raw.get("session_mode", "single_app")) == "desktop" else "kiosk"
        legacy_watchdog = bool(behavior_raw.get("watchdog_restart", True))
        default_mode = "keepalive" if legacy_watchdog else "once"
        sess, mode, argv = compile_recipe_to_primitives(
            recipe,
            default_session=legacy_session,
            default_launch_mode=default_mode,
        )
        if legacy_session == "desktop":
            sess = "desktop"
            if not argv:
                mode = "none"
        return cls(
            version=2,
            preset=str(raw.get("preset", "advanced")),
            user=str(raw.get("user", "")),
            session=sess,
            launch_mode=mode,
            command=argv,
            recipe=recipe,
            storage=storage,
            power=power,
            behavior=behavior,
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
    default_recipe_kind: str
    session: str
    launch_mode: str
    system_protection: str
    rollback_home: bool
    inhibit_idle_ac: bool
    allow_battery_sleep: bool
    updates_paused: bool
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
        default_recipe_kind="app",
        session="desktop",
        launch_mode="once",
        system_protection="none",
        rollback_home=False,
        inhibit_idle_ac=True,
        allow_battery_sleep=True,
        updates_paused=False,
        hide_window_buttons=False,
        hide_cursor=False,
        block_shortcuts=False,
        expand_advanced=False,
    ),
    PresetSpec(
        id="personal_dashboard",
        title="Personal Dashboard / Fridge Display / Home Player",
        subtitle="Home Assistant, Grafana, family photos, music player. Resets system cleanly on boot while preserving login cookies.",
        icon_name="video-display-symbolic",
        default_recipe_kind="web",
        session="kiosk",
        launch_mode="keepalive",
        system_protection="btrfs_rollback",
        rollback_home=False,
        inhibit_idle_ac=True,
        allow_battery_sleep=True,
        updates_paused=True,
        hide_window_buttons=True,
        hide_cursor=True,
        block_shortcuts=True,
        expand_advanced=False,
    ),
    PresetSpec(
        id="digital_signage",
        title="TV & Digital Signage",
        subtitle="Live TV set-top boxes, looping videos, posters, digital menus. OverlayFS read-only protection prevents disk wear and survives sudden power cuts.",
        icon_name="applications-multimedia-symbolic",
        default_recipe_kind="video",
        session="kiosk",
        launch_mode="keepalive",
        system_protection="overlayfs",
        rollback_home=False,
        inhibit_idle_ac=True,
        allow_battery_sleep=False,
        updates_paused=True,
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
        default_recipe_kind="desktop",
        session="desktop",
        launch_mode="none",
        system_protection="btrfs_rollback",
        rollback_home=True,
        inhibit_idle_ac=True,
        allow_battery_sleep=False,
        updates_paused=True,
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
        default_recipe_kind="custom",
        session="kiosk",
        launch_mode="keepalive",
        system_protection="overlayfs",
        rollback_home=False,
        inhibit_idle_ac=True,
        allow_battery_sleep=True,
        updates_paused=True,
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
    cfg.version = 2
    cfg.preset = preset.id
    cfg.session = preset.session
    cfg.launch_mode = preset.launch_mode
    cfg.recipe.kind = preset.default_recipe_kind
    cfg.storage.system_protection = preset.system_protection
    cfg.storage.rollback_home = preset.rollback_home
    cfg.power.inhibit_idle_ac = preset.inhibit_idle_ac
    cfg.power.allow_battery_sleep = preset.allow_battery_sleep
    cfg.behavior.updates_paused = preset.updates_paused
    cfg.behavior.hide_window_buttons = preset.hide_window_buttons
    cfg.behavior.hide_cursor = preset.hide_cursor
    cfg.behavior.block_shortcuts = preset.block_shortcuts
    if preset.launch_mode == "none":
        cfg.command = []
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
