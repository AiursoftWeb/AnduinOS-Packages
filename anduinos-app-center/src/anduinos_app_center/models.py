"""Core domain models, category definitions, and formatting helpers for App Center."""

from __future__ import annotations

from dataclasses import dataclass, field
import html as html_mod
import re
from typing import Any

from .i18n import N_, _

FLATHUB_API_BASE = "https://flathub.org/api/v2"

CATEGORY_MAP: dict[str, tuple[str, ...]] = {
    "work": (
        "Office",
        "Finance",
        "Calendar",
        "Spreadsheet",
        "WordProcessor",
        "Presentation",
        "Publishing",
        "Dictionary",
    ),
    "create": (
        "AudioVideo",
        "Graphics",
        "Photography",
        "Music",
        "Audio",
        "Video",
        "2DGraphics",
        "3DGraphics",
        "Recorder",
        "Player",
        "RasterGraphics",
        "VectorGraphics",
    ),
    "develop": (
        "Development",
        "IDE",
        "Debugger",
        "RevisionControl",
        "WebDevelopment",
        "Building",
    ),
    "play": (
        "Game",
        "Emulator",
        "ActionGame",
        "AdventureGame",
        "ArcadeGame",
        "RolePlaying",
        "Simulation",
        "StrategyGame",
        "BoardGame",
        "CardGame",
        "LogicGame",
        "SportsGame",
    ),
    "chat": (
        "Network",
        "Chat",
        "InstantMessaging",
        "Email",
        "IRCClient",
        "VideoConference",
        "WebBrowser",
        "News",
        "Feed",
        "P2P",
        "FileTransfer",
    ),
    "utilities": (
        "Utility",
        "System",
        "Settings",
        "Archiving",
        "Calculator",
        "Clock",
        "FileManager",
        "FileTools",
        "Monitor",
        "Security",
        "TerminalEmulator",
        "Accessibility",
        "Education",
        "Science",
    ),
}

FLATHUB_CATEGORY_API_MAP: dict[str, tuple[str, ...]] = {
    "work": ("Office",),
    "create": ("Graphics", "AudioVideo"),
    "develop": ("Development",),
    "play": ("Game",),
    "chat": ("Network",),
    "utilities": ("Utility", "System"),
}

# (chart_key, translatable_title, translatable_subtitle, flathub_endpoint)
CHART_TABS: tuple[tuple[str, str, str, str], ...] = (
    (
        "popular",
        N_("Most Popular"),
        N_("Most installed Flatpak applications worldwide over the past 30 days"),
        "/collection/popular",
    ),
    (
        "trending",
        N_("Trending"),
        N_("Fastest-rising apps gaining momentum across Flathub right now"),
        "/collection/trending",
    ),
    (
        "favorites",
        N_("Community Favorites"),
        N_("Beloved apps favored and starred by Linux users worldwide"),
        "/collection/favorites",
    ),
    (
        "recently-added",
        N_("New Arrivals"),
        N_("Brand-new applications freshly published to Flathub"),
        "/collection/recently-added",
    ),
    (
        "recently-updated",
        N_("Recently Updated"),
        N_("Apps with fresh releases and recent feature improvements"),
        "/collection/recently-updated",
    ),
)

CURATED_HERO_IDS: tuple[str, ...] = (
    "org.blender.Blender",
    "com.obsproject.Studio",
    "org.kde.krita",
    "md.obsidian.Obsidian",
)

CURATED_GLOBAL_ESSENTIALS: tuple[str, ...] = (
    "org.libreoffice.LibreOffice",
    "md.obsidian.Obsidian",
    "org.telegram.desktop",
    "com.discordapp.Discord",
    "com.bitwarden.desktop",
    "com.valvesoftware.Steam",
    "com.usebottles.bottles",
    "org.gimp.GIMP",
    "org.kde.kdenlive",
    "org.videolan.VLC",
    "com.spotify.Client",
    "org.mozilla.Thunderbird",
    "com.github.tchx84.Flatseal",
    "com.obsproject.Studio",
    "org.blender.Blender",
    "org.kde.krita",
    "io.github.peazip.PeaZip",
    "org.qbittorrent.qBittorrent",
)

CURATED_REGIONAL_ZH: tuple[str, ...] = (
    "com.tencent.WeChat",
    "com.qq.QQ",
    "com.wps.Office",
    "org.localsend.localsend_app",
    "com.obsproject.Studio",
    "com.valvesoftware.Steam",
    "md.obsidian.Obsidian",
    "com.bitwarden.desktop",
    "org.telegram.desktop",
    "org.kde.kdenlive",
    "org.videolan.VLC",
    "com.usebottles.bottles",
    "org.gimp.GIMP",
    "io.github.peazip.PeaZip",
    "org.blender.Blender",
    "org.qbittorrent.qBittorrent",
    "com.github.tchx84.Flatseal",
    "com.visualstudio.code",
    "org.libreoffice.LibreOffice",
    "org.kde.krita",
)

CURATED_CATEGORY_BOOST: dict[str, tuple[str, ...]] = {
    "work": (
        "org.libreoffice.LibreOffice",
        "md.obsidian.Obsidian",
        "com.wps.Office",
        "org.mozilla.Thunderbird",
        "com.logseq.Logseq",
        "org.zotero.Zotero",
        "net.ankiweb.Anki",
        "com.calibre_ebook.calibre",
        "com.xournalpp.xournalpp",
    ),
    "create": (
        "org.gimp.GIMP",
        "com.bambulab.BambuStudio",
        "org.kde.krita",
        "org.blender.Blender",
        "com.obsproject.Studio",
        "org.kde.kdenlive",
        "org.inkscape.Inkscape",
        "org.audacityteam.Audacity",
        "org.videolan.VLC",
    ),
    "develop": (
        "com.visualstudio.code",
        "com.vscodium.codium",
        "io.podman_desktop.PodmanDesktop",
        "rest.insomnia.Insomnia",
        "com.getpostman.Postman",
        "io.dbeaver.DBeaverCommunity",
        "org.gnome.Builder",
        "org.meldmerge.Meld",
        "com.jetbrains.PyCharm-Community",
    ),
    "play": (
        "com.valvesoftware.Steam",
        "com.heroicgameslauncher.hgl",
        "org.prismlauncher.PrismLauncher",
        "com.usebottles.bottles",
        "net.lutris.Lutris",
        "org.libretro.RetroArch",
        "org.DolphinEmu.dolphin-emu",
        "net.davidotek.pupgui2",
        "com.play0ad.zeroad",
    ),
    "chat": (
        "org.telegram.desktop",
        "com.discordapp.Discord",
        "com.tencent.WeChat",
        "com.qq.QQ",
        "org.signal.Signal",
        "im.riot.Riot",
        "com.slack.Slack",
        "us.zoom.Zoom",
        "com.brave.Browser",
        "org.localsend.localsend_app",
    ),
    "utilities": (
        "com.bitwarden.desktop",
        "org.keepassxc.KeePassXC",
        "com.github.tchx84.Flatseal",
        "io.github.peazip.PeaZip",
        "org.localsend.localsend_app",
        "org.flameshot.Flameshot",
        "org.qbittorrent.qBittorrent",
        "com.rustdesk.RustDesk",
        "io.missioncenter.MissionCenter",
    ),
}

CURATED_COLLECTIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "creator-studio",
        "eyebrow": N_("CREATOR STUDIO"),
        "title": N_("Everything You Need to Create"),
        "subtitle": N_("3D modeling, painting, video editing & live streaming"),
        "css": "collection-card-purple",
        "tint": "create",
        "apps": (
            "org.blender.Blender",
            "org.kde.krita",
            "com.obsproject.Studio",
            "org.kde.kdenlive",
            "org.inkscape.Inkscape",
            "org.gimp.GIMP",
            "org.audacityteam.Audacity",
            "com.bambulab.BambuStudio",
        ),
    },
    {
        "id": "linux-gaming",
        "eyebrow": N_("PLAY ON LINUX"),
        "title": N_("Gaming Powerhouse"),
        "subtitle": N_("Steam, Epic, Minecraft, Proton & classic emulators"),
        "css": "collection-card-green",
        "tint": "play",
        "apps": (
            "com.valvesoftware.Steam",
            "com.heroicgameslauncher.hgl",
            "org.prismlauncher.PrismLauncher",
            "com.usebottles.bottles",
            "net.lutris.Lutris",
            "org.libretro.RetroArch",
            "org.DolphinEmu.dolphin-emu",
            "net.davidotek.pupgui2",
            "net.supertuxkart.SuperTuxKart",
            "com.play0ad.zeroad",
            "org.ppsspp.PPSSPP",
        ),
    },
    {
        "id": "windows-switchers",
        "eyebrow": N_("NEW TO ANDUINOS"),
        "title": N_("Windows Switcher Essentials"),
        "subtitle": N_("Fast, trusted native tools for work, notes & files"),
        "css": "collection-card-blue",
        "tint": "chat",
        "apps": (
            "org.libreoffice.LibreOffice",
            "md.obsidian.Obsidian",
            "org.localsend.localsend_app",
            "io.github.peazip.PeaZip",
            "com.bitwarden.desktop",
            "org.videolan.VLC",
            "org.qbittorrent.qBittorrent",
            "com.github.tchx84.Flatseal",
            "org.mozilla.Thunderbird",
            "org.keepassxc.KeePassXC",
        ),
    },
)


@dataclass(frozen=True)
class FlatpakRemote:
    name: str
    url: str
    title: str = ""
    scope: str = "system"  # "system" or "user"
    disabled: bool = False

    @property
    def is_flathub_compatible(self) -> bool:
        """True for official Flathub and Flathub mirrors (e.g. USTC, SJTU)."""
        return self.name.lower() == "flathub" or "flathub" in self.url.lower()


@dataclass(frozen=True)
class InstalledFlatpak:
    app_id: str
    scope: str  # "system" or "user"
    version: str = ""
    size: str = ""
    origin: str = "flathub"


@dataclass
class AppEntry:
    app_id: str
    name: str
    summary: str
    description: str
    developer: str
    license: str
    homepage: str
    version: str
    release_date: str
    verified: bool
    verified_by: str
    remote_name: str = "flathub"
    categories: list[str] = field(default_factory=list)
    icon_path: str = ""
    thumb_url: str = ""
    screenshots: list[str] = field(default_factory=list)
    installed: bool = False
    install_scope: str = ""
    installed_size: str = ""
    installed_version: str = ""
    update_available: bool = False
    monthly_installs: int = 0


@dataclass(frozen=True)
class ExerunnerMatch:
    app_id: str
    app_name: str
    target: str
    template: str
    is_alternative: bool
    heading: str
    reason: str
    match_kind: str = ""
    score: int = 0


@dataclass(frozen=True)
class SystemAppItem:
    """Read-only summary of an installed APT desktop app returned by `anduinos-apt-apps-manager --list-json`."""

    desktop_id: str
    package_name: str
    name: str
    summary: str = ""
    icon_name: str = ""
    version: str = ""
    installed_size_bytes: int = 0
    is_protected: bool = False
    protection_reason: str = ""
    origin: str = ""
    section: str = ""
    launchable: bool = True


@dataclass(frozen=True)
class SystemUpdatePackage:
    """One pending APT package upgrade reported by `anduinos-system-updater --status-json`."""

    name: str
    current_version: str
    candidate_version: str
    download_bytes: int = 0
    is_security: bool = False
    summary: str = ""
    origin: str = ""
    section: str = ""


@dataclass(frozen=True)
class SystemUpdateSnapshot:
    """Schema-v1 read-only status snapshot from `anduinos-system-updater --status-json`."""

    checked_at: int = 0
    update_count: int = 0
    security_count: int = 0
    total_download_bytes: int = 0
    upgradable: tuple[SystemUpdatePackage, ...] = ()
    kept_back: tuple[str, ...] = ()
    reboot_required: bool = False
    reboot_packages: tuple[str, ...] = ()
    btrfs_snapshots_active: bool = False
    unattended_enabled: bool = False
    apt_busy: bool = False
    last_refresh_timestamp: int = 0
    on_metered_network: bool = False
    low_battery: bool = False
    battery_percent: int | None = None


@dataclass
class SystemUpgradeProgress:
    """Live progress state for an active `anduinos-system-updater` Polkit upgrade transaction."""

    active: bool = False
    phase: str = ""  # "refreshing", "lock_wait", "downloading", "snapshot", "upgrading", "configuring"
    percent: float = 0.0
    detail: str = ""
    package: str = ""
    holder: str = ""
    elapsed: int = 0
    cancellable: bool = True
    snapshot_id: str = ""
    log_lines: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PermissionBadge:
    level: str  # "safe", "standard", "broad"
    title: str
    detail: str
    icon_name: str


@dataclass
class LiveDiscoverFeeds:
    app_of_day_id: str = ""
    apps_of_week_ids: list[str] = field(default_factory=list)
    trending_ids: list[str] = field(default_factory=list)
    favorites_ids: list[str] = field(default_factory=list)
    recently_added_ids: list[str] = field(default_factory=list)
    recently_updated_ids: list[str] = field(default_factory=list)
    popular_ids: list[str] = field(default_factory=list)
    total_downloads: int = 0
    verified_apps: int = 0
    total_apps: int = 0
    monthly_counts: dict[str, int] = field(default_factory=dict)
    featured_fav_id: str = ""
    featured_fav_series: list[int] = field(default_factory=list)
    featured_fav_avg_daily: int = 0
    featured_fav_total: int = 0
    loaded_from_api: bool = False


@dataclass
class AppLiveDetail:
    download_bytes: int = 0
    installed_bytes: int = 0
    installs_total: int = 0
    daily_series: list[int] = field(default_factory=list)
    avg_daily: int = 0
    whats_new_version: str = ""
    whats_new_date: str = ""
    whats_new_text: str = ""
    real_permissions: list[PermissionBadge] = field(default_factory=list)
    more_by_dev_ids: list[str] = field(default_factory=list)
    developer_label: str = ""


def format_count(n: int) -> str:
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def format_bytes(b: int) -> str:
    if b <= 0:
        return "—"
    if b >= 1_000_000_000:
        return f"{b / 1_000_000_000:.2f} GB"
    if b >= 1_000_000:
        return f"{b / 1_000_000:.0f} MB"
    return f"{max(1, round(b / 1_000))} KB"


def format_license(raw: str) -> str:
    """Turn verbose SPDX / LicenseRef URL strings into clean human-readable license labels."""
    text = (raw or "").strip()
    if not text:
        return ""
    low = text.lower()
    if low.startswith("licenseref-proprietary"):
        return _("Proprietary")
    if low.startswith("licenseref-"):
        head = text.split("=", 1)[0].strip()
        label = head[len("LicenseRef-"):].replace("-", " ").replace("_", " ").strip()
        return label.title() if label else _("Custom License")
    return text


def truncate_text_clean(text: str, max_chars: int = 520) -> str:
    """Truncate multi-line release notes cleanly at a word or newline boundary with an ellipsis."""
    cleaned = (text or "").strip()
    if len(cleaned) <= max_chars:
        return cleaned
    window = cleaned[: max_chars - 1].rstrip()
    # Prefer cutting at the last line break or whitespace past 60% of the budget
    cut = max(window.rfind("\n"), window.rfind(" "))
    if cut >= int(max_chars * 0.6):
        window = window[:cut].rstrip(" ,;:-•\n\t")
    return f"{window}…"


def strip_html(raw: str) -> str:
    if not raw:
        return ""
    s = re.sub(r"<li[^>]*>", "\n• ", raw, flags=re.IGNORECASE)
    s = re.sub(r"</p>|<br\s*/?>|</li>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<[^>]+>", "", s)
    s = html_mod.unescape(s)
    lines = [" ".join(line.split()) for line in s.splitlines()]
    return "\n".join(line for line in lines if line).strip()
