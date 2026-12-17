#!/usr/bin/env python3
"""Verify symbolic icon references stay compatible with both Adwaita and Fluent."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]

# Symbolic icons removed in GNOME 46+/50 Adwaita or missing from system themes.
# Always enforced, even on headless CI runners without icon themes installed.
FORBIDDEN_SYMBOLIC_ICONS: dict[str, str] = {
    "emblem-ok-symbolic": "object-select-symbolic",
    "emblem-default-symbolic": "object-select-symbolic",
    "emblem-important-symbolic": "dialog-warning-symbolic",
    "emblem-readonly-symbolic": "changes-prevent-symbolic",
    "emblem-unreadable-symbolic": "dialog-error-symbolic",
    "emblem-synchronizing-symbolic": "view-refresh-symbolic",
    "utilities-system-monitor-symbolic": "computer-symbolic",
    "network-wireless-disconnected-symbolic": "network-wireless-offline-symbolic",
    "drive-removable-media-usb-symbolic": "drive-removable-media-symbolic",
    "external-link-symbolic": "adw-external-link-symbolic",
    "hourglass-symbolic": "document-open-recent-symbolic",
    "network-firewall-symbolic": "security-high-symbolic",
    "location-active-symbolic": "location-services-active-symbolic",
    "system-location-symbolic": "find-location-symbolic",
}

# Symbolic icons embedded directly in libadwaita / libgtk-4 GResources.
BUILTIN_TOOLKIT_ICONS: frozenset[str] = frozenset(
    {
        "adw-adaptive-preview-symbolic",
        "adw-application-exit-symbolic",
        "adw-avatar-default-symbolic",
        "adw-entry-apply-symbolic",
        "adw-entry-edit-symbolic",
        "adw-expander-arrow-symbolic",
        "adw-external-link-symbolic",
        "adw-mail-send-symbolic",
        "adw-rotate-acw-symbolic",
        "adw-rotate-cw-symbolic",
        "adw-screenshot-symbolic",
        "adw-sidebar-symbolic",
        "adw-tab-counter-symbolic",
        "adw-tab-icon-missing-symbolic",
        "adw-tab-new-symbolic",
        "adw-tab-overflow-symbolic",
        "adw-tab-unpin-symbolic",
        "bullet-symbolic",
        "check-symbolic",
        "dash-symbolic",
        "devel-symbolic",
        "info-outline-symbolic",
        "object-select-symbolic",
    }
)


def collect_toolkit_gresource_icons() -> set[str]:
    names = set(BUILTIN_TOOLKIT_ICONS)
    for lib_glob in ("/usr/lib/*/libadwaita-1.so*", "/usr/lib/*/libgtk-4.so*"):
        for lib_path in sorted(Path("/").glob(lib_glob.lstrip("/"))):
            if not lib_path.is_file():
                continue
            try:
                proc = subprocess.run(
                    ["gresource", "list", str(lib_path)],
                    check=False,
                    capture_output=True,
                    text=True,
                )
            except OSError:
                return names
            if proc.returncode != 0:
                continue
            for line in proc.stdout.splitlines():
                if line.endswith("-symbolic.svg"):
                    names.add(Path(line).name[:-4])
            break
    return names

ICON_PATTERNS = (
    re.compile(r"""["']([a-zA-Z0-9][a-zA-Z0-9._-]*-symbolic)["']"""),
    re.compile(r"""<icon_name>([a-zA-Z0-9][a-zA-Z0-9._-]*-symbolic)</icon_name>"""),
)

SCAN_SUFFIXES = {".py", ".rs", ".blp", ".ui", ".js", ".policy"}
SKIP_DIR_NAMES = {".git", "obj", "target", "po", "tests", "__pycache__", "node_modules"}
FIRST_PARTY_PREFIXES = ("anduinos-", "gnome-shell-extension-anduinos-")


def is_first_party_package(pkg_dir: Path) -> bool:
    return pkg_dir.is_dir() and pkg_dir.name.startswith(FIRST_PARTY_PREFIXES)


def collect_bundled_icons() -> set[str]:
    bundled: set[str] = set()
    for svg in ROOT.rglob("*-symbolic.svg"):
        if any(part in SKIP_DIR_NAMES for part in svg.parts):
            continue
        bundled.add(svg.name[:-4])
    for aosproj in ROOT.glob("*/*.aosproj"):
        try:
            tree = ET.parse(aosproj).getroot()
        except ET.ParseError:
            continue
        for elem in tree.iter("IncludeFile"):
            target = elem.attrib.get("Target", "")
            if target.endswith("-symbolic.svg"):
                bundled.add(Path(target).name[:-4])
    return bundled


def collect_theme_icons(theme_dir: Path) -> set[str]:
    names: set[str] = set()
    if not theme_dir.is_dir():
        return names
    for path in theme_dir.rglob("*"):
        if not path.is_file() and not path.is_symlink():
            continue
        name = path.name
        for suffix in (".symbolic.png", ".svg", ".png"):
            if name.endswith(suffix):
                names.add(name[: -len(suffix)])
                break
    return names


def is_scannable_file(path: Path) -> bool:
    if any(part in SKIP_DIR_NAMES for part in path.parts):
        return False
    if path.suffix in SCAN_SUFFIXES:
        return True
    if path.suffix == "" and path.is_file():
        try:
            with path.open("rb") as fh:
                head = fh.read(64)
            return head.startswith(b"#!") and b"python" in head
        except OSError:
            return False
    return False


def scan_references() -> list[tuple[Path, int, str]]:
    refs: list[tuple[Path, int, str]] = []
    for pkg_dir in sorted(ROOT.iterdir()):
        if not is_first_party_package(pkg_dir):
            continue
        for file_path in sorted(pkg_dir.rglob("*")):
            if not is_scannable_file(file_path):
                continue
            try:
                text = file_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for lineno, line in enumerate(text.splitlines(), start=1):
                for pattern in ICON_PATTERNS:
                    for match in pattern.finditer(line):
                        icon = match.group(1)
                        if icon.endswith(".svg"):
                            continue
                        refs.append((file_path, lineno, icon))
    return refs


def main() -> int:
    refs = scan_references()
    bundled = collect_bundled_icons()
    toolkit_icons = collect_toolkit_gresource_icons()
    errors: list[str] = []

    for path, lineno, icon in refs:
        replacement = FORBIDDEN_SYMBOLIC_ICONS.get(icon)
        if replacement:
            rel = path.relative_to(ROOT)
            errors.append(
                f"{rel}:{lineno}: deprecated/missing symbolic icon '{icon}' "
                f"(use '{replacement}' instead)"
            )

    adwaita_dir = Path("/usr/share/icons/Adwaita")
    hicolor_dir = Path("/usr/share/icons/hicolor")

    checked_themes: list[str] = []
    if (adwaita_dir / "symbolic").is_dir():
        # GTK4 always falls back to Adwaita after the active icon theme (such as
        # Fluent-*), so verifying against Adwaita + hicolor + bundled/toolkit
        # icons guarantees icons render in both AnduinOS Fluent and App Defaults.
        adwaita_icons = (
            collect_theme_icons(adwaita_dir)
            | collect_theme_icons(hicolor_dir)
            | bundled
            | toolkit_icons
        )
        checked_themes.append("Adwaita")
        for path, lineno, icon in refs:
            if icon not in adwaita_icons and icon not in FORBIDDEN_SYMBOLIC_ICONS:
                rel = path.relative_to(ROOT)
                errors.append(
                    f"{rel}:{lineno}: symbolic icon '{icon}' not found in installed Adwaita theme"
                )

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    unique_icons = len({icon for _, _, icon in refs})
    themes_note = f", live-checked themes: {', '.join(checked_themes)}" if checked_themes else ""
    print(
        f"Symbolic icon policy verified: {len(refs)} references "
        f"({unique_icons} unique icons{themes_note})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
