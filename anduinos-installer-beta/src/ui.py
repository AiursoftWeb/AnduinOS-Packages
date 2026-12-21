"""Shared visual components for the native installer."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")

from gi.repository import Adw, Gdk, GdkPixbuf, Gtk, Pango, PangoCairo

from i18n import _, N_
from languages import DEFAULT_LANGUAGE, LANGUAGES


_SOURCE_ROOT = Path(__file__).resolve().parent.parent
_ICON_DIRS = (
    _SOURCE_ROOT / "assets" / "icons",
    _SOURCE_ROOT.parent / "lib" / "icons",
    Path("/usr/share/anduinos-installer-beta/icons"),
)
_STYLE_FILES = (
    _SOURCE_ROOT / "assets" / "style.css",
    Path("/usr/share/anduinos-installer-beta/style.css"),
)


@dataclass(frozen=True)
class WizardStage:
    """One user-facing milestone shown in the left installer step sidebar."""

    key: str
    title: str
    icon_name: str
    page_tags: tuple[str, ...]


# Strictly aligned with the real _planned_page_route order in pages.py.
WIZARD_STAGES: tuple[WizardStage, ...] = (
    WizardStage(
        key="language",
        title=N_("Welcome & Language"),
        icon_name="preferences-desktop-locale-symbolic",
        page_tags=("welcome",),
    ),
    WizardStage(
        key="setup",
        title=N_("Keyboard & Network"),
        icon_name="input-keyboard-symbolic",
        page_tags=(
            "low-battery",
            "firmware-check",
            "uefi-recommendation",
            "secure-boot-recommendation",
            "keyboard",
            "network",
        ),
    ),
    WizardStage(
        key="software",
        title=N_("Software & Edition"),
        icon_name="system-software-install-symbolic",
        page_tags=("software", "edition"),
    ),
    WizardStage(
        key="storage",
        title=N_("Disk & Storage"),
        icon_name="drive-harddisk-symbolic",
        page_tags=(
            "disk",
            "storage-strategy",
            "disk-layout",
            "guided-storage",
            "alongside-windows",
            "advanced-storage",
        ),
    ),
    WizardStage(
        key="account",
        title=N_("Account & Region"),
        icon_name="avatar-default-symbolic",
        page_tags=("user", "advanced-options", "timezone", "china-sources"),
    ),
    WizardStage(
        key="review",
        title=N_("Review & Install"),
        icon_name="view-paged-symbolic",
        page_tags=("summary",),
    ),
)

_SIDEBAR_HIDDEN_PAGES = frozenset({"progress"})
_LANGUAGE_BY_CODE = {item.code: item for item in LANGUAGES}


def stage_index_for_page(page_tag: str | None) -> int | None:
    """Return the 0-based milestone index owning page_tag, or None."""

    if not page_tag:
        return None
    for index, stage in enumerate(WIZARD_STAGES):
        if page_tag in stage.page_tags:
            return index
    return None


def sidebar_visible_for_page(page_tag: str | None) -> bool:
    """Show the step sidebar on all wizard pages except installation slides."""

    if not page_tag or page_tag in _SIDEBAR_HIDDEN_PAGES:
        return False
    return stage_index_for_page(page_tag) is not None


def load_visual_style(display: Gdk.Display | None = None) -> None:
    """Load the package-local stylesheet once for the current display."""

    display = display or Gdk.Display.get_default()
    if display is None:
        return
    style_file = next((path for path in _STYLE_FILES if path.is_file()), None)
    if style_file is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_path(str(style_file))
    Gtk.StyleContext.add_provider_for_display(
        display,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )


def bind_window_theme(window: Gtk.Window) -> None:
    """Keep installer-dark / installer-light in sync with Adw.StyleManager."""

    window.add_css_class("installer-window")
    manager = Adw.StyleManager.get_default()

    def _sync(*_args):
        is_dark = bool(manager.get_dark())
        if is_dark:
            window.add_css_class("installer-dark")
            window.remove_css_class("installer-light")
        else:
            window.add_css_class("installer-light")
            window.remove_css_class("installer-dark")

    _sync()
    handler_id = manager.connect("notify::dark", _sync)
    window.connect("destroy", lambda _w: manager.disconnect(handler_id))


def icon_path(name: str) -> Path | None:
    filename = name if name.endswith(".svg") else f"{name}.svg"
    return next(
        (
            directory / filename
            for directory in _ICON_DIRS
            if (directory / filename).is_file()
        ),
        None,
    )


def icon_picture(name: str, size: int) -> Gtk.Picture:
    picture = Gtk.Picture(
        width_request=size,
        height_request=size,
        content_fit=Gtk.ContentFit.CONTAIN,
        can_shrink=True,
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
    )
    path = icon_path(name)
    if path is not None:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
            str(path), size, size, True
        )
        picture.set_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
    else:
        picture.set_paintable(
            Gtk.IconTheme.get_for_display(picture.get_display()).lookup_icon(
                name,
                None,
                size,
                1,
                Gtk.TextDirection.NONE,
                Gtk.IconLookupFlags.PRELOAD,
            )
        )
    return picture


def fixed_icon(name: str, size: int) -> Gtk.Image:
    """Return a fixed size×size icon widget immune to GTK4 height-for-width growth."""

    image = Gtk.Image(
        pixel_size=size,
        width_request=size,
        height_request=size,
        hexpand=False,
        vexpand=False,
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
    )
    path = icon_path(name)
    if path is not None:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
            str(path), size, size, True
        )
        image.set_from_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
    else:
        image.set_from_icon_name(name)
    return image


def page_hero(title: str, subtitle: str, icon: str) -> Gtk.Box:
    """Create the calm, borderless heading shared by wizard pages."""

    header = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=14,
        valign=Gtk.Align.CENTER,
    )
    header.add_css_class("installer-page-header")

    emblem = Gtk.Box(
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
    )
    emblem.add_css_class("installer-page-header-icon")
    emblem.append(fixed_icon(icon, 28))

    copy = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=3,
        hexpand=True,
        valign=Gtk.Align.CENTER,
    )
    title_label = Gtk.Label(
        label=title,
        halign=Gtk.Align.START,
        xalign=0,
        wrap=True,
    )
    title_label.add_css_class("installer-page-header-title")
    subtitle_label = Gtk.Label(
        label=subtitle,
        halign=Gtk.Align.START,
        xalign=0,
        wrap=True,
    )
    subtitle_label.add_css_class("installer-page-header-subtitle")
    copy.append(title_label)
    copy.append(subtitle_label)
    header.append(emblem)
    header.append(copy)
    header._icon_box = emblem
    header._title_label = title_label
    header._subtitle_label = subtitle_label
    return header


def _stage_summary(stage_key: str, shared: dict, lang: str, state: str) -> str:
    """Return a concise live summary for a milestone row."""

    if state == "active":
        return _("Current step", lang)
    if state == "upcoming":
        if stage_key == "review":
            return _("Ready to review", lang)
        return _("Not configured yet", lang)

    # Completed stage summaries reflect real choices already made.
    if stage_key == "language":
        code = str(shared.get("lang") or DEFAULT_LANGUAGE)
        entry = _LANGUAGE_BY_CODE.get(code)
        return entry.native_name if entry is not None else code

    if stage_key == "setup":
        parts = []
        kb = str(shared.get("keyboard") or "").strip()
        if kb:
            parts.append(kb)
        if shared.get("network_connected") or not shared.get("_network_page_planned"):
            parts.append(_("Online", lang))
        else:
            parts.append(_("Offline", lang))
        return " · ".join(parts)

    if stage_key == "software":
        edition = (
            "AnduinOS Pro"
            if shared.get("has_pro_entitlement")
            else _("Community", lang)
        )
        return edition

    if stage_key == "storage":
        parts = []
        disk_path = str(shared.get("disk") or "").strip()
        if disk_path:
            parts.append(Path(disk_path).name)
        fs = str(shared.get("filesystem") or "").strip()
        if fs:
            parts.append(fs.upper() if fs != "btrfs" else "Btrfs")
        return " · ".join(parts) if parts else _("Configured", lang)

    if stage_key == "account":
        parts = []
        username = str(shared.get("username") or "").strip()
        if username:
            parts.append(username)
        tz = str(shared.get("timezone") or "").strip()
        if tz:
            parts.append(tz.split("/")[-1].replace("_", " "))
        return " · ".join(parts) if parts else _("Configured", lang)

    return _("Ready to review", lang)


def read_os_version_text(os_release_path: Path = Path("/etc/os-release")) -> str:
    """Read a concise OS version label from /etc/os-release without raising."""

    fields: dict[str, str] = {}
    try:
        for raw_line in os_release_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            fields[key.strip()] = value.strip()
    except OSError:
        return ""
    pretty = fields.get("PRETTY_NAME", "")
    if pretty:
        return pretty
    name = fields.get("NAME", "")
    version_id = fields.get("VERSION_ID", "")
    combined = " ".join(part for part in (name, version_id) if part)
    if combined:
        return combined
    return fields.get("VERSION", "")


def _platform_footer_text(shared: dict, lang: str) -> str:
    """Return quiet factual firmware info for the sidebar footer."""

    platform = shared.get("_platform_probe_result")
    if platform is None:
        return ""
    arch = getattr(getattr(platform, "architecture", None), "value", "")
    firmware = getattr(getattr(platform, "firmware", None), "value", "")
    sb = getattr(getattr(platform, "secure_boot", None), "value", "")
    parts = [p for p in (arch, firmware.upper() if firmware else "") if p]
    if sb:
        parts.append(f"Secure Boot: {sb}")
    return " · ".join(parts)


def build_sidebar_start_controls(sidebar: Gtk.Widget, css_class: str) -> tuple[Gtk.WindowHandle, Gtk.WindowControls]:
    """Host start-side window buttons at the top of an OverlaySplitView sidebar."""
    handle = Gtk.WindowHandle(hexpand=True)
    handle.add_css_class(css_class)
    controls = Gtk.WindowControls(side=Gtk.PackType.START)
    controls.set_halign(Gtk.Align.START)
    controls.set_valign(Gtk.Align.CENTER)
    handle.set_child(controls)

    def _sync_visible(*_args) -> None:
        has_controls = not controls.get_empty()
        handle.set_visible(has_controls)
        if has_controls:
            sidebar.add_css_class("has-start-controls")
        else:
            sidebar.remove_css_class("has-start-controls")

    controls.connect("notify::empty", _sync_visible)
    _sync_visible()
    return handle, controls


class WizardStepSidebar(Gtk.Box):
    """Left 6-stage milestone sidebar with click-to-jump-back support."""

    def __init__(self, shared: dict, nav_view: Adw.NavigationView, *, on_navigate=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, width_request=252)
        self.add_css_class("installer-step-sidebar")
        self._shared = shared
        self._nav_view = nav_view
        self._on_navigate = on_navigate
        self._rows: list[tuple[WizardStage, Gtk.Button, Gtk.Image, Gtk.Label, Gtk.Label]] = []

        self._start_controls_handle, self._start_controls = build_sidebar_start_controls(
            self, "installer-sidebar-controls"
        )
        self.append(self._start_controls_handle)

        header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=11,
            valign=Gtk.Align.CENTER,
        )
        header.add_css_class("installer-sidebar-header")
        brand_icon = fixed_icon("anduinos-logo", 30)
        brand_icon.set_valign(Gtk.Align.CENTER)
        brand_icon.add_css_class("installer-sidebar-brand-icon")

        self._brand_title = Gtk.Label(
            xalign=0,
            ellipsize=3,
            valign=Gtk.Align.CENTER,
            hexpand=True,
        )
        self._brand_title.add_css_class("installer-sidebar-title")
        header.append(brand_icon)
        header.append(self._brand_title)
        self.append(header)

        steps_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=3,
            vexpand=True,
        )
        for index, stage in enumerate(WIZARD_STAGES):
            btn = Gtk.Button(hexpand=True)
            btn.add_css_class("flat")
            btn.add_css_class("installer-step-row")
            btn.connect("clicked", self._on_stage_clicked, index)

            row_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=11,
                valign=Gtk.Align.CENTER,
            )
            icon = Gtk.Image.new_from_icon_name(stage.icon_name)
            icon.set_pixel_size(16)
            icon.set_valign(Gtk.Align.CENTER)
            icon.add_css_class("installer-step-icon")

            text_col = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=2,
                valign=Gtk.Align.CENTER,
                hexpand=True,
            )
            title_lbl = Gtk.Label(xalign=0, ellipsize=3)
            title_lbl.add_css_class("installer-step-title")
            summary_lbl = Gtk.Label(xalign=0, ellipsize=3)
            summary_lbl.add_css_class("installer-step-summary")
            text_col.append(title_lbl)
            text_col.append(summary_lbl)

            row_box.append(icon)
            row_box.append(text_col)
            btn.set_child(row_box)
            steps_box.append(btn)
            self._rows.append((stage, btn, icon, title_lbl, summary_lbl))

        self.append(steps_box)

        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        footer.add_css_class("installer-sidebar-footer")
        self._version_label = Gtk.Label(xalign=0, ellipsize=3, visible=False)
        self._version_label.add_css_class("installer-sidebar-footer-text")
        self._version_label.add_css_class("numeric")
        self._platform_label = Gtk.Label(xalign=0, ellipsize=3, visible=False)
        self._platform_label.add_css_class("installer-sidebar-footer-text")
        self._platform_label.add_css_class("numeric")
        footer.append(self._version_label)
        footer.append(self._platform_label)
        self.append(footer)

    def _find_stage_target_page(self, stage: WizardStage):
        """Return the earliest page belonging to stage present in nav_view."""

        stack = self._nav_view.get_navigation_stack()
        if stack is None:
            return None
        for pos in range(stack.get_n_items()):
            page = stack.get_item(pos)
            tag = page.get_tag() if page is not None else None
            if tag in stage.page_tags:
                return page
        return None

    def _on_stage_clicked(self, _button, stage_index: int) -> None:
        if self._shared.get("installation_running"):
            return
        visible = self._nav_view.get_visible_page()
        active_idx = stage_index_for_page(visible.get_tag() if visible is not None else "")
        if active_idx is None or stage_index >= active_idx:
            return
        stage = WIZARD_STAGES[stage_index]
        target = self._find_stage_target_page(stage)
        if target is None:
            return
        if visible is target:
            return
        self._nav_view.pop_to_page(target)
        if callable(self._on_navigate):
            self._on_navigate()

    def refresh(self, active_tag: str | None = None) -> None:
        lang = str(self._shared.get("lang") or DEFAULT_LANGUAGE)
        if active_tag is None:
            visible = self._nav_view.get_visible_page()
            active_tag = visible.get_tag() if visible is not None else ""
        active_idx = stage_index_for_page(active_tag)
        if active_idx is None:
            active_idx = 0

        self._brand_title.set_label(_("AnduinOS Installer", lang))
        version_text = read_os_version_text()
        self._version_label.set_label(version_text)
        self._version_label.set_visible(bool(version_text))
        platform_text = _platform_footer_text(self._shared, lang)
        self._platform_label.set_label(platform_text)
        self._platform_label.set_visible(bool(platform_text))

        for index, (stage, btn, icon, title_lbl, summary_lbl) in enumerate(self._rows):
            title_lbl.set_label(_(stage.title, lang))
            for cls in ("installer-step-done", "installer-step-active", "installer-step-upcoming"):
                btn.remove_css_class(cls)
            for cls in ("installer-step-icon-done", "installer-step-icon-active", "installer-step-icon-upcoming"):
                icon.remove_css_class(cls)

            if index < active_idx:
                state = "done"
                target = self._find_stage_target_page(stage)
                clickable = target is not None
                btn.add_css_class("installer-step-done")
                btn.set_sensitive(clickable)
                btn.set_can_target(clickable)
                btn.set_focusable(clickable)
                icon.add_css_class("installer-step-icon-done")
                icon.set_from_icon_name("object-select-symbolic")
            elif index == active_idx:
                state = "active"
                btn.add_css_class("installer-step-active")
                # Keep full brightness on the active milestone while making it non-interactive.
                btn.set_sensitive(True)
                btn.set_can_target(False)
                btn.set_focusable(False)
                icon.add_css_class("installer-step-icon-active")
                icon.set_from_icon_name(stage.icon_name)
            else:
                state = "upcoming"
                btn.add_css_class("installer-step-upcoming")
                btn.set_sensitive(True)
                btn.set_can_target(False)
                btn.set_focusable(False)
                icon.add_css_class("installer-step-icon-upcoming")
                icon.set_from_icon_name(stage.icon_name)

            summary_lbl.set_label(_stage_summary(stage.key, self._shared, lang, state))


def clamp_content(child: Gtk.Widget, maximum_size: int = 920) -> Adw.Clamp:
    clamp = Adw.Clamp(maximum_size=maximum_size, tightening_threshold=720)
    clamp.set_child(child)
    return clamp


def card(*, spacing: int = 12) -> Gtk.Box:
    box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=spacing,
    )
    box.add_css_class("installer-card")
    return box


@dataclass(frozen=True)
class PartitionSegment:
    """One proportional slice rendered inside a disk card's PartitionBar."""

    size_bytes: int
    kind: str  # "efi" | "windows" | "linux" | "swap" | "other" | "free"
    label: str = ""


_PARTITION_RGB = {
    "efi": (0.898, 0.647, 0.039),           # #e5a50a warm amber
    "windows": (0.208, 0.518, 0.894),       # #3584e4 calm blue
    "linux": (0.180, 0.761, 0.494),         # #2ec27e emerald (existing Linux)
    "anduin_root": (0.024, 0.714, 0.831),   # #06b6d4 vibrant sky-cyan (new AnduinOS root)
    "swap": (0.569, 0.255, 0.675),          # #9141ac muted violet
    "other": (0.467, 0.463, 0.482),         # #77767b cool steel
}


def classify_partition_kind(
    filesystem_type: str,
    flags: tuple[str, ...] = (),
    size_bytes: int = 0,
) -> str:
    """Map filesystem metadata to a calm visual category."""

    fs = (filesystem_type or "").strip().lower()
    flag_set = {f.strip().lower() for f in flags}
    if "esp" in flag_set or "boot" in flag_set and fs in ("vfat", "fat32", "fat16"):
        return "efi"
    if fs in ("vfat", "fat32", "fat16") and 0 < size_bytes <= 2 * 1024**3:
        return "efi"
    if fs in ("ntfs", "exfat"):
        return "windows"
    if fs in ("btrfs", "ext4", "ext3", "ext2", "xfs", "f2fs", "zfs", "crypto_luks"):
        return "linux"
    if "swap" in fs:
        return "swap"
    return "other"


def _rounded_rect_path(cr, x: float, y: float, w: float, h: float, r: float) -> None:
    import math

    r = min(r, w / 2.0, h / 2.0)
    if r <= 0:
        cr.rectangle(x, y, w, h)
        return
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


class PartitionBar(Gtk.DrawingArea):
    """Proportional rounded-pill partition layout bar drawn via Cairo.

    When *annotations* is supplied (sequence of ``(segment_index, text, kind)``),
    the bar reserves a compact callout strip above the track with non-overlapping
    pills and pointer arrows aimed at each annotated segment's exact center.
    """

    def __init__(
        self,
        segments: tuple[PartitionSegment, ...],
        total_bytes: int,
        *,
        annotations: tuple[tuple[int, str, str], ...] = (),
    ):
        super().__init__(hexpand=True)
        self._segments = tuple(s for s in segments if s.size_bytes > 0)
        self._total_bytes = max(int(total_bytes), 1)
        self._annotations = tuple(
            (idx, str(text), str(kind))
            for idx, text, kind in annotations
            if 0 <= idx < len(self._segments) and str(text).strip()
        )
        self._bar_height = 14
        self._callout_height = 34 if self._annotations else 0
        self.set_content_height(self._bar_height + self._callout_height)
        self.add_css_class("partition-bar")
        self.set_draw_func(self._on_draw)

    def _on_draw(self, _area, cr, width: int, height: int) -> None:
        if width <= 4 or height <= 2:
            return
        sm = Adw.StyleManager.get_default()
        is_dark = sm.get_dark()
        track_rgba = (1.0, 1.0, 1.0, 0.09) if is_dark else (0.0, 0.0, 0.0, 0.08)
        free_rgba = (1.0, 1.0, 1.0, 0.14) if is_dark else (0.0, 0.0, 0.0, 0.11)

        bar_h = float(min(self._bar_height, height))
        bar_y = float(height) - bar_h
        radius = min(bar_h / 2.0, 6.0)

        # Compute exact proportional segment geometry once for both bar and callouts.
        rects: list[tuple[PartitionSegment, float, float]] = []
        if self._segments:
            gap = 2.0 if len(self._segments) > 1 else 0.0
            usable = max(1.0, float(width) - gap * (len(self._segments) - 1))
            total_seg_bytes = max(self._total_bytes, sum(s.size_bytes for s in self._segments))
            min_px = 6.0 if usable >= 12.0 * len(self._segments) else 2.0
            raw_widths = [max(min_px, usable * (s.size_bytes / total_seg_bytes)) for s in self._segments]
            total_raw = sum(raw_widths)
            scale = usable / total_raw if total_raw > usable else 1.0
            widths = [w * scale for w in raw_widths]
            x = 0.0
            for seg, seg_w in zip(self._segments, widths):
                rects.append((seg, x, seg_w))
                x += seg_w + gap

        # Draw optional callout pills + pointer arrows above the bar.
        if self._annotations and rects and bar_y >= 26.0:
            pill_h = 20.0
            pill_y = 0.0
            pad_x = 8.0
            min_gap = 6.0
            font = Pango.FontDescription.from_string("Sans Bold 8.5")

            measured: list[dict] = []
            for idx, text, kind in sorted(self._annotations, key=lambda item: item[0]):
                _seg, sx, sw = rects[idx]
                cx = sx + sw / 2.0
                layout = PangoCairo.create_layout(cr)
                layout.set_font_description(font)
                layout.set_text(text, -1)
                tw, th = layout.get_pixel_size()
                pw = min(float(width), tw + pad_x * 2.0)
                px = max(0.0, min(float(width) - pw, cx - pw / 2.0))
                measured.append({
                    "cx": cx,
                    "px": px,
                    "pw": pw,
                    "tw": tw,
                    "th": th,
                    "layout": layout,
                    "kind": kind,
                })

            # De-overlap left-to-right, then gently clamp right-to-left if needed.
            for i in range(1, len(measured)):
                prev_right = measured[i - 1]["px"] + measured[i - 1]["pw"] + min_gap
                if measured[i]["px"] < prev_right:
                    measured[i]["px"] = prev_right
            if measured:
                overflow = (measured[-1]["px"] + measured[-1]["pw"]) - float(width)
                if overflow > 0:
                    measured[-1]["px"] = max(0.0, measured[-1]["px"] - overflow)
                    for i in range(len(measured) - 2, -1, -1):
                        max_x = measured[i + 1]["px"] - min_gap - measured[i]["pw"]
                        if measured[i]["px"] > max_x:
                            measured[i]["px"] = max(0.0, max_x)

            for item in measured:
                r, g, b = _PARTITION_RGB.get(item["kind"], _PARTITION_RGB["other"])
                px, pw, cx = item["px"], item["pw"], item["cx"]

                # Pill background + crisp rim
                _rounded_rect_path(cr, px, pill_y, pw, pill_h, pill_h / 2.0)
                cr.set_source_rgba(r, g, b, 0.22 if is_dark else 0.16)
                cr.fill_preserve()
                cr.set_source_rgba(r, g, b, 0.58 if is_dark else 0.48)
                cr.set_line_width(1.0)
                cr.stroke()

                # Pill label
                if is_dark:
                    cr.set_source_rgba(1.0, 1.0, 1.0, 0.94)
                else:
                    cr.set_source_rgba(r * 0.42, g * 0.42, b * 0.42, 0.96)
                tx = px + (pw - item["tw"]) / 2.0
                ty = pill_y + (pill_h - item["th"]) / 2.0
                cr.move_to(tx, ty)
                PangoCairo.show_layout(cr, item["layout"])

                # Pointer stem + arrowhead down to exact segment center
                anchor_x = max(px + 8.0, min(px + pw - 8.0, cx))
                stem_top = pill_y + pill_h + 1.0
                tip_y = bar_y - 2.0
                mid_y = stem_top + (tip_y - stem_top) * 0.45
                cr.set_source_rgba(r, g, b, 0.85 if is_dark else 0.78)
                cr.set_line_width(1.5)
                cr.move_to(anchor_x, stem_top)
                if abs(anchor_x - cx) > 1.0:
                    cr.line_to(anchor_x, mid_y)
                    cr.line_to(cx, mid_y)
                cr.line_to(cx, tip_y)
                cr.stroke()

                # Tiny downward chevron arrowhead
                cr.move_to(cx - 3.5, tip_y - 3.5)
                cr.line_to(cx, tip_y + 0.5)
                cr.line_to(cx + 3.5, tip_y - 3.5)
                cr.stroke()

        # Clip and paint the proportional pill bar track.
        cr.save()
        _rounded_rect_path(cr, 0.0, bar_y, float(width), bar_h, radius)
        cr.set_source_rgba(*track_rgba)
        cr.fill_preserve()
        cr.clip()

        for seg, sx, seg_w in rects:
            if seg.kind == "free":
                cr.set_source_rgba(*free_rgba)
            else:
                r, g, b = _PARTITION_RGB.get(seg.kind, _PARTITION_RGB["other"])
                cr.set_source_rgba(r, g, b, 0.92 if is_dark else 0.88)
            cr.rectangle(sx, bar_y, seg_w, bar_h)
            cr.fill()
            if seg.kind == "anduin_root" and seg_w >= 8.0:
                cr.save()
                cr.rectangle(sx, bar_y, seg_w, bar_h)
                cr.clip()
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.22 if is_dark else 0.26)
                cr.set_line_width(2.0)
                step = 8.0
                x_pos = sx - bar_h
                while x_pos < sx + seg_w + bar_h:
                    cr.move_to(x_pos, bar_y + bar_h)
                    cr.line_to(x_pos + bar_h, bar_y)
                    x_pos += step
                cr.stroke()
                cr.restore()
        cr.restore()

