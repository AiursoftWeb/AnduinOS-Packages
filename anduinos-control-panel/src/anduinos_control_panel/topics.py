"""Shared catalog of Control Panel topics and their search metadata."""

from __future__ import annotations

from dataclasses import dataclass
import gettext
from functools import lru_cache
import unicodedata


LOCALE_DIR = "/usr/share/locale"
TEXT_DOMAIN = "anduinos-control-panel"
gettext.bindtextdomain(TEXT_DOMAIN, LOCALE_DIR)

# Topics gated strictly on active AnduinOS Pro licensing (invisible on Community).
PRO_ONLY_TOPICS: frozenset[str] = frozenset(
    {
        "security.disk-encryption",
        "recovery.environment",
    }
)


def N_(message: str) -> str:
    """Mark a deferred topic string for extraction without translating it."""

    return message


def _(message: str) -> str:
    return gettext.dgettext(TEXT_DOMAIN, message)


@dataclass(frozen=True)
class ControlPanelTopic:
    """One stable, searchable destination exposed by the Control Panel."""

    identifier: str
    category: str
    title: str
    description: str
    keywords: tuple[str, ...]
    icon: str
    command: tuple[str, ...] = ()
    handler: str = ""
    install_package: str = ""
    availability_command: str = ""


def _topic(
    identifier: str,
    category: str,
    title: str,
    description: str,
    keywords: tuple[str, ...],
    icon: str,
    *,
    command: tuple[str, ...] = (),
    handler: str = "",
    install_package: str = "",
    availability_command: str = "",
) -> ControlPanelTopic:
    return ControlPanelTopic(
        identifier=identifier,
        category=category,
        title=_(title),
        description=_(description),
        keywords=keywords,
        icon=icon,
        command=command,
        handler=handler,
        install_package=install_package,
        availability_command=availability_command,
    )


@lru_cache(maxsize=1)
def topics() -> tuple[ControlPanelTopic, ...]:
    """Return the canonical topic catalog in its preferred search order."""

    return (
        _topic(
            "system.about",
            "system",
            N_("About AnduinOS"),
            N_("View OS version, hardware details, and Pro activation"),
            (
                "about",
                "aosver",
                "version",
                "edition",
                "pro",
                "license",
                "activate",
                "activation",
                "system info",
                "关于",
                "版本",
                "激活",
                "许可证",
                "专业版",
            ),
            "com.anduinos.AboutAnduinOS",
            command=("aosver",),
        ),
        _topic(
            "system.settings",
            "system",
            N_("System Settings"),
            N_("Display, sound, power, privacy, and more"),
            ("settings", "display", "sound", "power", "privacy", "系统设置"),
            "preferences-system",
            command=("gnome-control-center",),
        ),
        _topic(
            "system.startup-boot",
            "system",
            N_("Startup and Boot"),
            N_("Change the boot menu wait time"),
            ("boot", "startup", "grub", "timeout", "default operating system", "dual boot", "uefi", "firmware", "recovery", "启动", "引导", "延时", "默认操作系统", "双系统"),
            "system-reboot",
            handler="boot-settings",
        ),
        _topic(
            "system.virtual-memory",
            "system",
            N_("Virtual Memory Settings"),
            N_("Configure Zram, Zswap, swap, and memory pressure"),
            (
                "swap",
                "zram",
                "zswap",
                "swappiness",
                "memory",
                "virtual memory",
                "ram",
                "resource",
                "uresourced",
                "priority",
                "oom",
                "cpu",
                "desktop protection",
                "memory protection",
                "memory reservation",
                "虚拟内存",
                "交换空间",
                "内存",
                "内存保留",
                "内存保护",
                "资源",
                "分配",
                "资源分配",
                "优先级",
                "桌面保护",
            ),
            "com.anduinos.swapcontrol",
            command=("swapcontrol-gtk",),
        ),
        _topic(
            "system.kiosk",
            "system",
            N_("Kiosk Mode"),
            N_("Turn this PC into a dedicated TV, signage, or appliance"),
            (
                "kiosk",
                "signage",
                "tv",
                "appliance",
                "fullscreen",
                "digital signage",
                "dedicated",
                "专机",
                "专机模式",
                "广告牌",
                "电视",
                "全屏",
                "展厅",
                "机顶盒",
            ),
            "com.anduinos.Kiosk",
            command=("anduinos-kiosk", "gui"),
        ),
        _topic(
            "security.secure-boot",
            "security",
            N_("Secure Boot Status"),
            N_("Inspect firmware trust and signed drivers"),
            ("secure boot", "uefi", "mok", "firmware", "安全启动", "固件"),
            "security-high",
            command=("anduinos-driver-center", "--page", "secure-boot"),
        ),
        _topic(
            "security.disk-encryption",
            "security",
            N_("Disk Encryption"),
            N_("Manage LUKS encryption and recovery keys"),
            (
                "disk encryption",
                "encryption",
                "luks",
                "luks2",
                "bitlocker",
                "recovery key",
                "passphrase",
                "full disk encryption",
                "磁盘加密",
                "加密",
                "恢复密钥",
            ),
            "preferences-desktop-cryptography",
            command=("anduinos-driver-center", "--page", "encryption"),
        ),
        _topic(
            "security.passwords-keys",
            "security",
            N_("Passwords and Keys"),
            N_("Manage passwords, encryption keys, and certificates"),
            ("seahorse", "password", "key", "certificate", "密码", "密钥", "证书"),
            "org.gnome.seahorse.Application",
            command=("seahorse",),
            availability_command="seahorse",
        ),
        _topic(
            "network.firewall",
            "network",
            N_("Firewall"),
            N_("Review connections, rules, and network protection"),
            ("firewall", "ufw", "network", "security", "防火墙", "网络", "安全"),
            "com.anduinos.ufwall",
            command=("ufwall-gtk",),
        ),
        _topic(
            "network.wireless-region",
            "network",
            N_("Wireless Region"),
            N_("View and configure Wi-Fi regulatory domain and channels"),
            (
                "wifi",
                "wi-fi",
                "wireless",
                "region",
                "country",
                "regulatory",
                "regdomain",
                "5ghz",
                "6ghz",
                "channels",
                "iw",
                "无线",
                "区域",
                "监管域",
                "信道",
                "国家",
            ),
            "network-wireless",
            handler="wireless-region",
        ),
        _topic(
            "network.advanced",
            "network",
            N_("Advanced Network Configuration"),
            N_("Configure NetworkManager connection profiles"),
            (
                "network",
                "networkmanager",
                "nm-connection-editor",
                "connection",
                "wifi",
                "ethernet",
                "vpn",
                "高级网络",
                "网络连接",
            ),
            "preferences-system-network",
            command=("nm-connection-editor",),
            install_package="network-manager-gnome",
        ),
        _topic(
            "accounts.users",
            "accounts",
            N_("User Account Settings"),
            N_("Manage users, passwords, and account details"),
            ("user", "account", "password", "login", "用户", "账户", "密码"),
            "system-users",
            command=("gnome-control-center", "system", "users"),
        ),
        _topic(
            "accounts.yubikey",
            "accounts",
            N_("YubiKey Settings"),
            N_("Configure sign-in, sudo, SSH keys, and Git signing"),
            ("yubikey", "fido2", "u2f", "sudo", "ssh", "git signing", "安全密钥"),
            "com.anduinos.yubikeymanager",
            command=("anduinos-yubikey-manager",),
        ),
        _topic(
            "ai.bash-predictions",
            "ai",
            N_("Bash Command Predictions"),
            N_("Predict commands locally from history and current context"),
            ("bash", "terminal", "prediction", "autocomplete", "shell", "命令预测", "补全"),
            "utilities-terminal",
            handler="bash-predictions",
        ),
        _topic(
            "accessibility.voice-typing",
            "ai",
            N_("Voice Typing"),
            N_("Configure private, offline speech-to-text"),
            ("voice", "typing", "speech", "microphone", "whisper", "语音输入", "语音识别"),
            "audio-input-microphone",
            handler="voice-typing",
        ),
        _topic(
            "hardware.drivers",
            "hardware",
            N_("Driver Center"),
            N_("Graphics, audio, printers, controllers, and firmware"),
            ("driver", "firmware", "nvidia", "graphics", "audio", "驱动", "固件", "显卡"),
            "com.anduinos.DriverCenter",
            command=("anduinos-driver-center",),
        ),
        _topic(
            "hardware.printers",
            "hardware",
            N_("Printers"),
            N_("Add, remove, and configure printers"),
            ("printer", "printing", "cups", "打印机", "打印"),
            "printer",
            command=("gnome-control-center", "printers"),
        ),
        _topic(
            "hardware.scanners",
            "hardware",
            N_("Scanners"),
            N_("Scan documents and add or select a scanner"),
            ("scanner", "scan", "sane", "simple-scan", "扫描仪", "扫描"),
            "scanner",
            command=("simple-scan",),
            install_package="simple-scan",
        ),
        _topic(
            "appearance.anduinos",
            "appearance",
            N_("AnduinOS Appearance Settings"),
            N_("Configure the taskbar, panel widgets, and desktop"),
            ("appearance", "theme", "taskbar", "panel", "desktop", "外观", "主题", "任务栏"),
            "anduinos-appearance",
            command=("anduinos-appearance",),
        ),
        _topic(
            "appearance.wallpaper",
            "appearance",
            N_("Wallpaper and Accent Color"),
            N_("Choose the desktop background, style, and accent color"),
            ("wallpaper", "background", "accent", "color", "壁纸", "背景", "强调色"),
            "preferences-desktop-wallpaper",
            command=("gnome-control-center", "background"),
        ),
        _topic(
            "programs.software-source",
            "components",
            N_("Software Source"),
            N_("Security patches and the latest features are just a click away."),
            (
                "software source",
                "mirror",
                "repository",
                "apt",
                "update",
                "软件源",
                "镜像源",
                "更新",
            ),
            "yast-upgrade",
            handler="software-source",
        ),
        _topic(
            "programs.system-updates",
            "components",
            N_("System Updates"),
            N_("Check and install system and security updates"),
            (
                "system updates",
                "updates",
                "upgrade",
                "apt",
                "security",
                "patches",
                "os update",
                "系统更新",
                "安全更新",
                "更新",
                "升级",
            ),
            "system-software-update",
            command=("anduinos-app-center", "--page=updates"),
            availability_command="anduinos-system-updater",
        ),
        _topic(
            "programs.app-center",
            "programs",
            N_("App Center"),
            N_("Browse and install applications"),
            (
                "app center",
                "store",
                "software",
                "apps",
                "install",
                "flatpak",
                "flathub",
                "应用中心",
                "应用商店",
                "软件",
                "安装应用",
            ),
            "com.anduinos.AppCenter",
            handler="app-center",
        ),
        _topic(
            "programs.uninstall",
            "programs",
            N_("Uninstall Applications"),
            N_("Review and remove installed applications"),
            ("uninstall", "remove", "application", "software", "卸载", "删除", "应用"),
            "org.gnome.Software",
            handler="uninstall-applications",
        ),
        _topic(
            "programs.system-apps",
            "components",
            N_("System Apps"),
            N_("View and safely remove preinstalled APT applications"),
            (
                "system apps",
                "apt",
                "preinstalled",
                "uninstall",
                "remove",
                "packages",
                "system applications",
                "系统应用",
                "预装应用",
                "卸载",
                "删除",
            ),
            "com.anduinos.AptAppsManager",
            command=("anduinos-apt-apps-manager",),
            availability_command="anduinos-apt-apps-manager",
        ),
        _topic(
            "programs.permissions",
            "programs",
            N_("Permission Settings"),
            N_("Manage application permissions with Flatseal"),
            ("permission", "flatpak", "flatseal", "sandbox", "权限", "沙盒"),
            "com.github.tchx84.Flatseal",
            handler="flatseal",
        ),
        _topic(
            "programs.offline-update",
            "components",
            N_("Offline Update"),
            N_("Open an offline update package"),
            ("offline", "update", "atgz", "离线更新", "離線更新"),
            "com.anduinos.offlineupdater",
            command=("anduinos-offline-updater", "gui"),
        ),
        _topic(
            "ai.on-device",
            "ai",
            N_("On-device AI"),
            N_("Configure private AI features that run on this device"),
            ("ai", "on-device", "local ai", "why", "人工智能", "本地 AI", "设备端 AI"),
            "applications-science",
            handler="on-device-ai",
        ),
        _topic(
            "compatibility.windows",
            "compatibility",
            N_("Configure Bottles"),
            N_("Run Windows applications in compatibility environments"),
            ("windows", "wine", "bottles", "exe", "compatibility", "兼容层", "Windows 应用"),
            "com.usebottles.bottles",
            handler="bottles",
        ),
        _topic(
            "compatibility.gaming",
            "compatibility",
            N_("Gaming Mode"),
            N_("Check gaming readiness, optional tools, and Game Mode"),
            (
                "gaming",
                "game",
                "games",
                "game mode",
                "gamemode",
                "steam",
                "proton",
                "protonup",
                "ntsync",
                "split-lock",
                "split lock",
                "controller",
                "vulkan",
                "游戏",
                "游戏模式",
                "游戏环境",
                "手柄",
                "显卡",
            ),
            "input-gaming",
            handler="gaming",
        ),
        _topic(
            "recovery.snapshots",
            "recovery",
            N_("System Snapshots"),
            N_("Create, browse, and roll back system snapshots"),
            ("snapshot", "btrfs", "rollback", "restore", "快照", "回滚", "恢复"),
            "org.anduinos.BtrfsSnapshotsManager",
            command=("anduinos-btrfs-snapshots-manager",),
        ),
        _topic(
            "recovery.environment",
            "recovery",
            N_("Recovery Environment"),
            N_("Manage the independent offline recovery environment"),
            (
                "recovery environment",
                "offline recovery",
                "independent recovery",
                "aos_recovery",
                "recovery partition",
                "rescue",
                "恢复环境",
                "独立恢复环境",
                "离线恢复",
                "恢复分区",
            ),
            "drive-harddisk",
            command=("anduinos-driver-center", "--page", "recovery"),
        ),
        _topic(
            "recovery.factory-reset",
            "recovery",
            N_("Factory Reset"),
            N_("Return system files and applications to their initial state"),
            (
                "factory reset",
                "reset",
                "reinstall",
                "recovery",
                "btrfs",
                "恢复出厂设置",
                "重置系统",
            ),
            "preferences-system-backup",
            handler="factory-reset",
        ),
        _topic(
            "recovery.backup",
            "recovery",
            N_("Back Up Home Folder"),
            N_("Protect personal files with Deja Dup backups"),
            ("backup", "deja dup", "restore", "home", "备份", "恢复", "主目录"),
            "org.gnome.DejaDup",
            handler="backup",
        ),
    )


@lru_cache(maxsize=1)
def topic_map() -> dict[str, ControlPanelTopic]:
    return {topic.identifier: topic for topic in topics()}


def get_topic(identifier: str) -> ControlPanelTopic | None:
    return topic_map().get(identifier)


def _normalize(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold().strip()


def _score(topic: ControlPanelTopic, query: str) -> int | None:
    normalized_query = _normalize(query)
    if not normalized_query:
        return None

    title = _normalize(topic.title)
    description = _normalize(topic.description)
    keywords = tuple(_normalize(keyword) for keyword in topic.keywords)
    terms = normalized_query.split()
    haystack = " ".join((title, description, *keywords))
    if any(term not in haystack for term in terms):
        return None

    if title == normalized_query:
        return 1000
    if title.startswith(normalized_query):
        return 900
    if normalized_query in keywords:
        return 850
    if any(keyword.startswith(normalized_query) for keyword in keywords):
        return 800
    if normalized_query in title:
        return 700

    exact_keyword_terms = sum(term in keywords for term in terms)
    title_terms = sum(term in title for term in terms)
    return 400 + exact_keyword_terms * 40 + title_terms * 20


def search_topics(
    terms: tuple[str, ...] | list[str],
    candidates: tuple[str, ...] | list[str] | None = None,
) -> list[ControlPanelTopic]:
    """Return matching topics, ranked deterministically for GNOME Shell."""

    query = " ".join(terms)
    allowed = set(candidates) if candidates is not None else None
    ranked: list[tuple[int, int, ControlPanelTopic]] = []
    for index, topic in enumerate(topics()):
        if allowed is not None and topic.identifier not in allowed:
            continue
        score = _score(topic, query)
        if score is not None:
            ranked.append((-score, index, topic))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in ranked]
