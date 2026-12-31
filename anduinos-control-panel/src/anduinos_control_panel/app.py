"""GTK4/libadwaita frontend for AnduinOS Control Panel."""

from __future__ import annotations

import gettext
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from . import __version__
from .glass import apply_glass_window, set_window_tab_tint
from .model import (
    ANDUINOS_APP_CENTER_EXECUTABLE,
    BOOTLOADER_UPGRADE_DOCS_URL,
    BOTTLES_APP_ID,
    DEJA_DUP_APP_ID,
    FLATSEAL_APP_ID,
    GRUB_DISPLAY_LARGE_TEXT,
    GRUB_DISPLAY_HIGH_RESOLUTION,
    GRUB_DISPLAY_AUTOMATIC,
    GRUB_DISPLAY_TEXT_CONSOLE,
    KIOSK_PACKAGE,
    OFFLINE_UPDATER_PACKAGE,
    SNAPSHOT_PACKAGE,
    VOICE_TYPING_PACKAGE,
    WHY_AI_PACKAGE,
    WHY_PLACEHOLDER_PACKAGE,
    app_center_command,
    app_center_installed,
    apply_saved_choice_to_inspection,
    command_available,
    flatpak_installed,
    inspect_boot_policy,
    is_btrfs_root,
    is_x86_64_host,
    legacy_bootloader_upgrade_recommended,
    package_installed,
    preview_boot_policy,
    read_boot_display_state,
    read_grub_display_mode,
    request_special_reboot,
    store_details_command,
    store_installed_apps_command,
)
from .topics import ControlPanelTopic, PRO_ONLY_TOPICS, get_topic, topics
from .software_sources import SoftwareSourceWindow

try:
    from anduinos_license.state import is_system_licensed
except ModuleNotFoundError:
    _license_src = Path(__file__).resolve().parents[3] / "anduinos-about" / "src"
    if str(_license_src) not in sys.path:
        sys.path.insert(0, str(_license_src))
    from anduinos_license.state import is_system_licensed


APP_ID = "com.anduinos.ControlPanel"
LOCALE_DIR = "/usr/share/locale"
FLATHUB_REMOTE = "flathub"
_BYPASS_PAYMENT_CHILD_BINARIES = frozenset(
    {
        "anduinos-driver-center",
        "anduinos-kiosk",
        "anduinos-offline-updater",
        "anduinos-oobe",
    }
)


def _window_pro_licensed(window: object) -> bool:
    return (getattr(window, "_bypass_payment", False) is True) or is_system_licensed()


def _bypass_payment_notice() -> str:
    return _(
        "Friend, using this option lets you skip payment and use AnduinOS's "
        "paid features directly, and doing so is completely legal. AnduinOS "
        "itself respects the GPL license. If you are going through hard times "
        "or urgently need these features, you are welcome to do this. "
        "However, it leaves our team without return for our development work. "
        "So if things go better for you in the future, please come back and "
        "purchase a Pro license (https://www.anduinos.com/pro). We truly "
        "thank you for choosing our system."
    )


def _emit_bypass_payment_notice(stream=None) -> None:
    target = sys.stderr if stream is None else stream
    notice = _bypass_payment_notice()
    use_color = (
        hasattr(target, "isatty")
        and target.isatty()
        and os.environ.get("NO_COLOR") is None
        and os.environ.get("TERM") != "dumb"
    )
    if use_color:
        target.write(f"\033[1;31m{notice}\033[0m\n")
    else:
        target.write(f"{notice}\n")
    target.flush()
FLATHUB_REPOSITORY = "https://dl.flathub.org/repo/flathub.flatpakrepo"
BOOT_SETTINGS_HELPER = "/usr/libexec/anduinos-control-panel/boot-settings-helper"
gettext.bindtextdomain("anduinos-control-panel", LOCALE_DIR)
gettext.textdomain("anduinos-control-panel")
_ = gettext.gettext
ngettext = gettext.ngettext

ControlAction = tuple[str, str, Callable[[], None], tuple[str, ...]]


def _icon_path(name: str) -> Path:
    installed = Path("/usr/share/anduinos-control-panel/icons", name)
    if installed.is_file():
        return installed
    return Path(__file__).resolve().parents[2] / "resources" / "icons" / name


def _category_picture(name: str, size: int = 34) -> Gtk.Image:
    """Render bundled SVGs at 2x scale into a fixed-size HiDPI Gtk.Image."""

    pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
        str(_icon_path(name)), size * 2, size * 2, True
    )
    texture = Gdk.Texture.new_for_pixbuf(pixbuf)
    image = Gtk.Image.new_from_paintable(texture)
    image.set_pixel_size(size)
    image.set_halign(Gtk.Align.CENTER)
    image.set_valign(Gtk.Align.CENTER)
    return image


def _applet_icon_widget(
    icon_name: str,
    fallback_svg: str,
    display: Gdk.Display | None,
    size: int = 26,
) -> Gtk.Widget:
    """Resolve an applet icon cleanly across bundled SVGs and system themes."""

    if icon_name:
        bundled = _icon_path(f"{icon_name}.svg")
        if bundled.is_file():
            return _category_picture(f"{icon_name}.svg", size=size)
        if display is not None:
            theme = Gtk.IconTheme.get_for_display(display)
            if theme.has_icon(icon_name):
                image = Gtk.Image.new_from_icon_name(icon_name)
                image.set_pixel_size(
                    20 if icon_name.endswith("-symbolic") else size
                )
                image.set_halign(Gtk.Align.CENTER)
                image.set_valign(Gtk.Align.CENTER)
                return image
            if not icon_name.endswith("-symbolic"):
                symbolic_name = f"{icon_name}-symbolic"
                if theme.has_icon(symbolic_name):
                    image = Gtk.Image.new_from_icon_name(symbolic_name)
                    image.set_pixel_size(20)
                    image.set_halign(Gtk.Align.CENTER)
                    image.set_valign(Gtk.Align.CENTER)
                    return image
    return _category_picture(fallback_svg, size=size)


_CATEGORY_SIDEBAR_ICONS: dict[str, str] = {
    "preferences-system.svg": "security-high-symbolic",
    "system-software-update.svg": "software-update-available-symbolic",
    "preferences-system-backup.svg": "drive-harddisk-symbolic",
    "com.anduinos.AppCenter.svg": "view-app-grid-symbolic",
    "gnome-software.svg": "view-app-grid-symbolic",
    "com.anduinos.DriverCenter.svg": "computer-symbolic",
    "preferences-system-network-connection.svg": "network-wired-symbolic",
    "applications-science.svg": "audio-input-microphone-symbolic",
    "anduinos-exe-runner.svg": "input-gaming-symbolic",
    "anduinos-appearance.svg": "preferences-desktop-wallpaper-symbolic",
    "cs-user-accounts.svg": "system-users-symbolic",
}

_CATEGORY_TAB_TINTS: dict[str, str] = {
    "preferences-system.svg": "security",
    "system-software-update.svg": "components",
    "preferences-system-backup.svg": "recovery",
    "com.anduinos.AppCenter.svg": "programs",
    "gnome-software.svg": "programs",
    "com.anduinos.DriverCenter.svg": "hardware",
    "preferences-system-network-connection.svg": "network",
    "applications-science.svg": "ai",
    "anduinos-exe-runner.svg": "compatibility",
    "anduinos-appearance.svg": "appearance",
    "cs-user-accounts.svg": "accounts",
}


def _read_system_summary() -> tuple[str, str]:
    """Read OS pretty name and compact host/kernel line without subprocesses."""
    pretty = "AnduinOS"
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                value = line.split("=", 1)[1].strip().strip('"').strip("'")
                if value:
                    pretty = value
                    break
    except OSError:
        pass
    host = socket.gethostname() or "localhost"
    try:
        kernel = os.uname().release
    except OSError:
        kernel = ""
    meta = f"{host} · Linux {kernel}" if kernel else host
    return pretty, meta


def _centered_symbolic(
    icon_name: str, pixel_size: int, box_size: int, *css_classes: str
) -> Gtk.CenterBox:
    box = Gtk.CenterBox(
        width_request=box_size,
        height_request=box_size,
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
        hexpand=False,
        vexpand=False,
    )
    for cls in css_classes:
        box.add_css_class(cls)
    img = Gtk.Image.new_from_icon_name(icon_name)
    img.set_pixel_size(pixel_size)
    img.set_halign(Gtk.Align.CENTER)
    img.set_valign(Gtk.Align.CENTER)
    box.set_center_widget(img)
    return box


def _status_pill(text: str, css_class: str) -> Gtk.Label:
    pill = Gtk.Label(label=text)
    pill.add_css_class("cp-pill")
    pill.add_css_class(css_class)
    pill.set_valign(Gtk.Align.CENTER)
    return pill


class ControlPanelWindow(Adw.ApplicationWindow):
    """Glass Card split-view Control Panel with Windows 7 Home and category drill-down."""

    def __init__(self, app: Adw.Application, *, bypass_payment: bool = False):
        super().__init__(application=app, title=_("Control Panel"))
        self._bypass_payment = bool(bypass_payment)
        self.set_default_size(1080, 720)
        self.set_size_request(780, 560)
        self._category_children: list[Gtk.Widget] = []
        self._icon_children: list[Gtk.Widget] = []
        self._category_pages: dict[str, tuple[str, Gtk.Widget]] = {}
        self._page_tints: dict[str, str] = {"home": "home"}
        self._active_tab_tint: str = "home"
        self._nav_rows: dict[str, Gtk.ListBoxRow] = {}
        self._syncing_nav_selection: bool = False
        self._all_item_records: list[dict[str, object]] = []
        self._action_badges: dict[str, tuple[str, str]] = {}
        self._active_page: str = "home"
        self._last_non_search_page: str = "home"
        self._topic_icons_by_title: dict[str, str] = {
            item.title: item.icon for item in topics()
        }
        self._topic_icons_by_title[_("Software")] = "gnome-software"
        self._ai_window: Adw.Window | None = None
        self._prediction_window: Adw.Window | None = None
        self._wireless_region_window: Adw.Window | None = None
        self._gaming_window: Adw.Window | None = None
        self._flatseal_window: Adw.Window | None = None
        self._bottles_window: Adw.Window | None = None
        self._voice_install_window: Adw.Window | None = None
        self._boot_settings_window: Adw.Window | None = None
        self._software_source_window: Adw.Window | None = None
        self._bootloader_prompt_dialog: Adw.MessageDialog | None = None

        self._install_css()

        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        self.split = Adw.OverlaySplitView()
        self.split.set_min_sidebar_width(236)
        self.split.set_max_sidebar_width(256)
        self.split.set_sidebar_width_fraction(0.23)
        self.split.set_enable_show_gesture(True)
        self.split.set_enable_hide_gesture(True)
        self.toast_overlay.set_child(self.split)

        breakpoint = Adw.Breakpoint.new(
            Adw.BreakpointCondition.parse("max-width: 760sp")
        )
        breakpoint.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(breakpoint)

        self._build_sidebar()
        self._build_content_shell()

        key_controller = Gtk.EventControllerKey()
        key_controller.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_controller)

        self._rebuild_categories()
        self.navigate_to("home")

    def _build_sidebar(self) -> None:
        sidebar = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=0,
            margin_start=12,
            margin_end=12,
            margin_bottom=12,
        )
        sidebar.add_css_class("cp-sidebar")
        self.sidebar = sidebar

        # Host start-side window controls (macOS/left-side mode) cleanly with 0px overhead on right-side mode.
        self.sidebar_controls_handle = Gtk.WindowHandle()
        self.sidebar_controls_handle.add_css_class("cp-sidebar-controls")
        self.sidebar_start_controls = Gtk.WindowControls(side=Gtk.PackType.START)
        self.sidebar_start_controls.set_halign(Gtk.Align.START)
        self.sidebar_controls_handle.set_child(self.sidebar_start_controls)

        def _sync_start_controls(*_args) -> None:
            has_controls = not self.sidebar_start_controls.get_empty()
            self.sidebar_controls_handle.set_visible(has_controls)
            if has_controls:
                sidebar.add_css_class("has-start-controls")
            else:
                sidebar.remove_css_class("has-start-controls")

        self.sidebar_start_controls.connect("notify::empty", _sync_start_controls)
        _sync_start_controls()
        sidebar.append(self.sidebar_controls_handle)

        # Brand header matching Appearance Settings & Welcome Center
        brand_handle = Gtk.WindowHandle()
        brand_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            margin_top=14,
            margin_bottom=10,
            margin_start=6,
            margin_end=6,
        )
        brand_box.add_css_class("cp-sidebar-header")
        brand_box.append(_category_picture("com.anduinos.ControlPanel.svg", size=28))
        brand_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        brand_title = Gtk.Label(label=_("AnduinOS"), xalign=0)
        brand_title.add_css_class("heading")
        brand_title.add_css_class("cp-sidebar-title")
        brand_sub = Gtk.Label(label=_("Control Panel"), xalign=0)
        brand_sub.add_css_class("dim-label")
        brand_sub.add_css_class("caption")
        brand_sub.add_css_class("cp-sidebar-subtitle")
        brand_text.append(brand_title)
        brand_text.append(brand_sub)
        brand_box.append(brand_text)
        brand_handle.set_child(brand_box)
        sidebar.append(brand_handle)

        # Inline frosted search entry right inside the sidebar
        self.search = Gtk.SearchEntry(
            placeholder_text=_("Search settings"),
            tooltip_text=_("Search Control Panel"),
            margin_bottom=10,
        )
        self.search.add_css_class("cp-sidebar-search")
        self.search.connect("search-changed", self._search_changed)
        sidebar.append(self.search)

        # Scrollable standard Gtk.ListBox (.navigation-sidebar)
        nav_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
        )
        nav_scroll.set_vexpand(True)
        self._nav_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self._nav_list.add_css_class("navigation-sidebar")
        self._nav_list.add_css_class("cp-nav-list")
        self._nav_list.set_header_func(self._nav_header_func)
        self._nav_list.connect("row-selected", self._on_nav_row_selected)

        self._sidebar_home_row = self._make_nav_row(
            "home", _("Control Panel Home"), "go-home-symbolic", count=None
        )
        self._nav_list.append(self._sidebar_home_row)
        nav_scroll.set_child(self._nav_list)
        sidebar.append(nav_scroll)

        # Subtle OS version footer button (opens About AnduinOS)
        os_pretty, _os_meta = _read_system_summary()
        footer_text = f"{os_pretty} Pro" if _window_pro_licensed(self) else os_pretty
        footer_btn = Gtk.Button(label=footer_text, margin_top=6)
        footer_btn.add_css_class("flat")
        footer_btn.add_css_class("dim-label")
        footer_btn.add_css_class("caption")
        footer_btn.add_css_class("cp-sidebar-footer-btn")
        footer_btn.set_halign(Gtk.Align.START)
        footer_btn.set_cursor_from_name("pointer")
        footer_btn.set_tooltip_text(_("About AnduinOS"))
        footer_btn.connect("clicked", lambda _b: self._activate_topic("system.about"))
        sidebar.append(footer_btn)

        self.split.set_sidebar(sidebar)

    @staticmethod
    def _nav_header_func(
        row: Gtk.ListBoxRow, before: Gtk.ListBoxRow | None
    ) -> None:
        if before is not None and getattr(before, "_nav_key", None) == "home":
            sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            sep.add_css_class("cp-sidebar-divider")
            row.set_header(sep)
        else:
            row.set_header(None)

    def _on_nav_row_selected(
        self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None
    ) -> None:
        if self._syncing_nav_selection or row is None:
            return
        key = getattr(row, "_nav_key", None)
        if key:
            self._on_nav_clicked(key)

    def _make_nav_row(
        self,
        key: str,
        label: str,
        icon_name: str,
        *,
        count: int | None,
    ) -> Gtk.ListBoxRow:
        lb_row = Gtk.ListBoxRow()
        lb_row._nav_key = key  # type: ignore[attr-defined]
        lb_row.set_cursor_from_name("pointer")

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        row.append(_centered_symbolic(icon_name, 14, 26, "cp-nav-badge"))

        lbl = Gtk.Label(label=label, xalign=0)
        lbl.set_hexpand(True)
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
        lbl.add_css_class("cp-nav-label")
        row.append(lbl)

        if count is not None:
            cnt = Gtk.Label(label=str(count))
            cnt.add_css_class("cp-nav-count")
            cnt.set_valign(Gtk.Align.CENTER)
            row.append(cnt)

        lb_row.set_child(row)
        self._nav_rows[key] = lb_row
        return lb_row

    def _build_content_shell(self) -> None:
        toolbar = Adw.ToolbarView()
        self.split.set_content(toolbar)

        header = Adw.HeaderBar()
        self.header_title_label = Gtk.Label(label=_("Control Panel Home"))
        self.header_title_label.add_css_class("cp-header-title")
        header.set_title_widget(self.header_title_label)

        self._sidebar_toggle = Gtk.ToggleButton(
            icon_name="sidebar-show-symbolic",
            tooltip_text=_("Control Panel"),
        )
        self._sidebar_toggle.set_visible(False)
        self.split.bind_property(
            "collapsed",
            self._sidebar_toggle,
            "visible",
            GObject.BindingFlags.SYNC_CREATE,
        )
        self.split.bind_property(
            "show-sidebar",
            self._sidebar_toggle,
            "active",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )
        header.pack_start(self._sidebar_toggle)

        menu = Gio.Menu()
        menu.append(_("About AnduinOS"), "app.about_anduinos")
        menu.append(_("About Control Panel"), "app.about")
        self.main_menu = menu
        menu_button = Gtk.MenuButton(
            icon_name="open-menu-symbolic", tooltip_text=_("Main Menu")
        )
        menu_button.set_menu_model(menu)
        self.menu_button = menu_button
        header.pack_end(menu_button)
        toolbar.add_top_bar(header)

        self.content_stack = Gtk.Stack()
        self.content_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.content_stack.set_transition_duration(150)
        toolbar.set_content(self.content_stack)

        # ── Home page (System Overview Banner + Win7 Balanced Categories / Large Icons) ──
        home_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
        )
        home_scroll.set_overlay_scrolling(False)
        home_clamp = Adw.Clamp(maximum_size=790, tightening_threshold=620)
        home_scroll.set_child(home_clamp)

        home_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        home_page.set_margin_top(10)
        home_page.set_margin_bottom(22)
        home_page.set_margin_start(22)
        home_page.set_margin_end(22)
        home_clamp.set_child(home_page)

        home_page.append(self._build_system_banner())

        command_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        command_bar.set_valign(Gtk.Align.CENTER)
        section_title = Gtk.Label(
            label=_("Adjust your computer's settings"), xalign=0
        )
        section_title.set_hexpand(True)
        section_title.add_css_class("cp-section-heading")
        command_bar.append(section_title)

        view_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        view_bar.set_valign(Gtk.Align.CENTER)
        view_label = Gtk.Label(label=_("View by:"))
        view_label.add_css_class("cp-view-label")
        view_bar.append(view_label)

        switcher = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        switcher.add_css_class("cp-view-switcher")
        self.btn_view_category = Gtk.ToggleButton(label=_("Category"))
        self.btn_view_category.set_active(True)
        self.btn_view_category.set_cursor_from_name("pointer")
        self.btn_view_icons = Gtk.ToggleButton(label=_("Large Icons"))
        self.btn_view_icons.set_group(self.btn_view_category)
        self.btn_view_icons.set_cursor_from_name("pointer")
        self.btn_view_category.connect(
            "toggled", self._on_view_mode_toggled, "category"
        )
        self.btn_view_icons.connect(
            "toggled", self._on_view_mode_toggled, "icons"
        )
        switcher.append(self.btn_view_category)
        switcher.append(self.btn_view_icons)
        view_bar.append(switcher)
        command_bar.append(view_bar)
        home_page.append(command_bar)

        self.view_stack = Gtk.Stack()
        self.view_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.view_stack.set_transition_duration(150)
        self.view_stack.set_vhomogeneous(False)
        home_page.append(self.view_stack)

        self.grid = Gtk.Grid(
            column_homogeneous=True,
            column_spacing=12,
            row_spacing=10,
        )
        self.grid.set_valign(Gtk.Align.START)
        self.view_stack.add_named(self.grid, "category")

        self.icons_grid = Gtk.Grid(
            column_homogeneous=True,
            column_spacing=10,
            row_spacing=8,
        )
        self.icons_grid.set_valign(Gtk.Align.START)
        self.view_stack.add_named(self.icons_grid, "icons")
        self.view_stack.set_visible_child_name("category")

        self.content_stack.add_named(home_scroll, "home")

        # ── Live Search Results page ──
        search_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
        )
        search_scroll.set_overlay_scrolling(False)
        search_clamp = Adw.Clamp(maximum_size=790, tightening_threshold=620)
        self.search_clamp = search_clamp
        search_scroll.set_child(search_clamp)

        search_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        search_page.set_margin_top(14)
        search_page.set_margin_bottom(22)
        search_page.set_margin_start(22)
        search_page.set_margin_end(22)
        search_clamp.set_child(search_page)

        self.search_results_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=9
        )
        search_page.append(self.search_results_box)

        self.empty = Adw.StatusPage(
            title=_("No settings found"),
            description=_("Try a different search."),
            icon_name="system-search-symbolic",
        )
        self.empty.set_visible(False)
        search_page.append(self.empty)

        self.content_stack.add_named(search_scroll, "search")

    def _build_system_banner(self) -> Gtk.Box:
        banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        banner.add_css_class("cp-system-banner")
        banner.set_valign(Gtk.Align.CENTER)

        os_pretty, os_meta = _read_system_summary()
        logo_well = Gtk.CenterBox(
            width_request=44,
            height_request=44,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
            hexpand=False,
            vexpand=False,
        )
        logo_well.add_css_class("cp-cat-icon-well")
        logo_well.set_center_widget(
            _category_picture("com.anduinos.AboutAnduinOS.svg", size=28)
        )
        banner.append(logo_well)

        info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        info_box.set_hexpand(True)
        info_box.set_valign(Gtk.Align.CENTER)

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name_lbl = Gtk.Label(label=os_pretty, xalign=0)
        name_lbl.add_css_class("cp-system-name")
        title_row.append(name_lbl)
        if _window_pro_licensed(self):
            title_row.append(_status_pill("PRO", "cp-pill-pro"))
        info_box.append(title_row)

        meta_lbl = Gtk.Label(label=os_meta, xalign=0)
        meta_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        meta_lbl.add_css_class("cp-system-meta")
        info_box.append(meta_lbl)
        banner.append(info_box)

        about_btn = Gtk.Button()
        about_btn.add_css_class("flat")
        about_btn.add_css_class("cp-banner-btn")
        about_btn.set_valign(Gtk.Align.CENTER)
        about_btn.set_cursor_from_name("pointer")
        about_btn.connect("clicked", lambda _b: self._activate_topic("system.about"))
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_row.append(Gtk.Label(label=_("About AnduinOS")))
        arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
        arrow.set_pixel_size(12)
        btn_row.append(arrow)
        about_btn.set_child(btn_row)
        banner.append(about_btn)

        return banner

    @property
    def active_page(self) -> str:
        return self._active_page

    @property
    def active_tab_tint(self) -> str:
        return self._active_tab_tint

    def _apply_page_tint(self, key: str) -> None:
        slug = self._page_tints.get(key, "home")
        self._active_tab_tint = set_window_tab_tint(self, slug)

    @property
    def view_mode(self) -> str:
        return self.view_stack.get_visible_child_name() or "category"

    def set_view_mode(self, mode: str) -> None:
        if mode == "icons":
            self.btn_view_icons.set_active(True)
        else:
            self.btn_view_category.set_active(True)

    def _on_view_mode_toggled(self, button: Gtk.ToggleButton, mode: str) -> None:
        if button.get_active():
            self.view_stack.set_visible_child_name(mode)

    def _on_nav_clicked(self, key: str) -> None:
        if self.search.get_text().strip():
            self.search.set_text("")
        self.navigate_to(key)
        if self.split.get_collapsed():
            self.split.set_show_sidebar(False)

    def navigate_to(self, key: str) -> None:
        if key != "home" and key not in self._category_pages:
            key = "home"
        self._active_page = key
        self._last_non_search_page = key
        self.content_stack.set_visible_child_name(key)
        if key == "home":
            self.header_title_label.set_label(_("Control Panel Home"))
        else:
            self.header_title_label.set_label(self._category_pages[key][0])
        self._apply_page_tint(key)
        target_row = self._nav_rows.get(key)
        if target_row is not None and self._nav_list.get_selected_row() is not target_row:
            self._syncing_nav_selection = True
            try:
                self._nav_list.select_row(target_row)
            finally:
                self._syncing_nav_selection = False

    def _on_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (
            Gdk.KEY_f,
            Gdk.KEY_F,
        ):
            if self.split.get_collapsed():
                self.split.set_show_sidebar(True)
            self.search.grab_focus()
            return True
        if keyval == Gdk.KEY_Escape and self.search.get_text():
            self.search.set_text("")
            return True
        return False

    def _install_css(self) -> None:
        apply_glass_window(self)

    def _clear_grid(self) -> None:
        for grid in (self.grid, self.icons_grid):
            child = grid.get_first_child()
            while child is not None:
                next_child = child.get_next_sibling()
                grid.remove(child)
                child = next_child
        self._syncing_nav_selection = True
        try:
            child = self._nav_list.get_first_child()
            while child is not None:
                next_child = child.get_next_sibling()
                if child is not self._sidebar_home_row:
                    self._nav_list.remove(child)
                child = next_child
        finally:
            self._syncing_nav_selection = False
        for _title, page_widget in self._category_pages.values():
            self.content_stack.remove(page_widget)
        self._category_pages.clear()
        self._page_tints = {"home": "home"}
        self._nav_rows = {"home": self._sidebar_home_row}
        self._category_children.clear()
        self._icon_children.clear()
        self._all_item_records.clear()

    def _rebuild_categories(self) -> None:
        self._clear_grid()
        why_installed = package_installed(WHY_AI_PACKAGE)
        bash_pred_installed = package_installed("anduinos-bash-guess-command")
        network_tweaks_installed = package_installed("anduinos-network-tweaks")
        bottles_installed = flatpak_installed(BOTTLES_APP_ID)
        bottles_available = is_x86_64_host() or bottles_installed
        flatseal_installed = package_installed("flatseal") or flatpak_installed(
            FLATSEAL_APP_ID
        )
        deja_dup_installed = command_available("deja-dup") or flatpak_installed(
            DEJA_DUP_APP_ID
        )
        seahorse_installed = command_available("seahorse")
        apt_apps_manager_installed = command_available("anduinos-apt-apps-manager")
        has_app_center = app_center_installed(
            lambda cmd: cmd if command_available(cmd) else None
        )
        system_updates_available = command_available(
            "anduinos-system-updater"
        ) and has_app_center
        voice_typing_installed = package_installed(VOICE_TYPING_PACKAGE)
        pro_licensed = _window_pro_licensed(self)
        pro_offline_available = pro_licensed and package_installed(
            OFFLINE_UPDATER_PACKAGE
        )
        pro_kiosk_available = pro_licensed and package_installed(KIOSK_PACKAGE)
        gamemode_installed = package_installed("gamemode") and package_installed(
            "gamemode-daemon"
        )

        # Meaningful live status pills shown on detail/search/icons views
        badges: dict[str, tuple[str, str]] = {}
        for tid, is_on in (
            ("ai.on-device", why_installed),
            ("ai.bash-predictions", bash_pred_installed),
            ("network.wireless-region", network_tweaks_installed),
            ("accessibility.voice-typing", voice_typing_installed),
            ("programs.permissions", flatseal_installed),
            ("compatibility.windows", bottles_installed),
            ("recovery.backup", deja_dup_installed),
        ):
            t = get_topic(tid)
            if t is not None:
                badges[t.title] = (
                    (_("Installed"), "cp-pill-installed")
                    if is_on
                    else (_("Not installed"), "cp-pill-muted")
                )
        snap_topic = get_topic("recovery.snapshots")
        if snap_topic is not None:
            badges[snap_topic.title] = ("Btrfs", "cp-pill-accent")
        for tid in ("programs.offline-update", "system.kiosk", *PRO_ONLY_TOPICS):
            pro_topic = get_topic(tid)
            if pro_topic is not None:
                badges[pro_topic.title] = ("PRO", "cp-pill-pro")
        gaming_topic = get_topic("compatibility.gaming")
        if gaming_topic is not None and gamemode_installed:
            badges[gaming_topic.title] = (_("GameMode"), "cp-pill-installed")
        self._action_badges = badges

        def action(
            identifier: str, subtitle: str | None = None
        ) -> ControlAction:
            topic = get_topic(identifier)
            if topic is None:
                raise ValueError(f"Unknown Control Panel topic: {identifier}")
            return (
                topic.title,
                subtitle if subtitle is not None else topic.description,
                lambda topic_id=identifier: self._activate_topic(topic_id),
                topic.keywords,
            )

        # 10 balanced Windows 7-inspired categories paired by item count across 5 rows (2x5)
        system_security_actions = [
            action("system.about"),
            action("system.settings"),
            action("system.startup-boot"),
            action("security.secure-boot"),
        ]
        if pro_licensed:
            system_security_actions.append(action("security.disk-encryption"))
        system_security_actions.append(action("system.virtual-memory"))
        if pro_kiosk_available:
            system_security_actions.append(action("system.kiosk"))

        system_components_actions = [
            action("programs.software-source"),
        ]
        if system_updates_available:
            system_components_actions.append(action("programs.system-updates"))
        if apt_apps_manager_installed:
            system_components_actions.append(action("programs.system-apps"))
        if pro_offline_available:
            system_components_actions.append(action("programs.offline-update"))

        app_center_topic = get_topic("programs.app-center")
        if app_center_topic is None:
            raise ValueError("Unknown Control Panel topic: programs.app-center")
        user_applications_actions: list[ControlAction] = [
            (
                app_center_topic.title if has_app_center else _("Software"),
                app_center_topic.description,
                lambda: self._activate_topic("programs.app-center"),
                app_center_topic.keywords,
            ),
            action("programs.uninstall"),
            action(
                "programs.permissions",
                (
                    _("Manage application permissions with Flatseal")
                    if flatseal_installed
                    else _("Install Flatseal to manage application permissions")
                ),
            ),
        ]

        hardware_actions = [
            action("hardware.drivers"),
            action("hardware.printers"),
            action(
                "hardware.scanners",
                (
                    _("Scan documents and select a scanner")
                    if command_available("simple-scan")
                    else _("Install Document Scanner")
                ),
            ),
        ]

        compatibility_actions: list[ControlAction] = []
        if bottles_available:
            compatibility_actions.append(
                action(
                    "compatibility.windows",
                    (
                        _("Open your Windows application environments")
                        if bottles_installed
                        else _("Install Bottles to run Windows applications")
                    ),
                )
            )
        compatibility_actions.append(action("compatibility.gaming"))

        ai_actions = [
            action("ai.on-device"),
            action("ai.bash-predictions"),
            action(
                "accessibility.voice-typing",
                (
                    _("Configure microphone, language, shortcut, and microphone test")
                    if voice_typing_installed
                    else _("Install private, offline speech-to-text")
                ),
            ),
        ]

        accounts_actions = [
            action("accounts.users"),
            action("accounts.yubikey"),
        ]
        if seahorse_installed:
            accounts_actions.append(action("security.passwords-keys"))

        network_actions = [
            action("network.firewall"),
            action("network.wireless-region"),
            action(
                "network.advanced",
                (
                    _("Configure NetworkManager connection profiles")
                    if command_available("nm-connection-editor")
                    else _("Install Advanced Network Configuration")
                ),
            ),
        ]

        appearance_actions = [
            action("appearance.anduinos"),
            action("appearance.wallpaper"),
        ]

        categories = [
            (_("System and Security"), "preferences-system.svg", system_security_actions),
            (_("System Components"), "system-software-update.svg", system_components_actions),
            (_("Backup and Recovery"), "preferences-system-backup.svg", self._backup_actions(deja_dup_installed, pro_licensed=pro_licensed)),
            (
                _("User Applications"),
                "com.anduinos.AppCenter.svg" if has_app_center else "gnome-software.svg",
                user_applications_actions,
            ),
            (_("Hardware and Drivers"), "com.anduinos.DriverCenter.svg", hardware_actions),
            (_("Network and Internet"), "preferences-system-network-connection.svg", network_actions),
            (_("AI Stack"), "applications-science.svg", ai_actions),
            (_("Compatibility and Performance"), "anduinos-exe-runner.svg", compatibility_actions),
            (_("Appearance"), "anduinos-appearance.svg", appearance_actions),
            (_("User Accounts"), "cs-user-accounts.svg", accounts_actions),
        ]

        for title, icon, actions in categories:
            self._append_category(title, icon, actions)
        self._search_changed(self.search)

    def _backup_actions(
        self, deja_dup_installed: bool, *, pro_licensed: bool | None = None
    ) -> list[ControlAction]:
        if pro_licensed is None:
            pro_licensed = _window_pro_licensed(self)
        actions: list[ControlAction] = []
        if package_installed(SNAPSHOT_PACKAGE):
            topic = get_topic("recovery.snapshots")
            if topic is not None:
                actions.append(
                    (
                        topic.title,
                        topic.description,
                        lambda: self._activate_topic("recovery.snapshots"),
                        topic.keywords,
                    )
                )
        if pro_licensed:
            recovery_env = get_topic("recovery.environment")
            if recovery_env is not None:
                actions.append(
                    (
                        recovery_env.title,
                        recovery_env.description,
                        lambda: self._activate_topic("recovery.environment"),
                        recovery_env.keywords,
                    )
                )
        factory_reset = get_topic("recovery.factory-reset")
        if factory_reset is not None:
            actions.append(
                (
                    factory_reset.title,
                    factory_reset.description,
                    lambda: self._activate_topic("recovery.factory-reset"),
                    factory_reset.keywords,
                )
            )
        backup = get_topic("recovery.backup")
        if backup is None:
            return actions
        actions.append(
            (
                backup.title,
                (
                    _("Open Deja Dup backups")
                    if deja_dup_installed
                    else _("Install Deja Dup from the app store")
                ),
                lambda: self._activate_topic("recovery.backup"),
                backup.keywords,
            )
        )
        return actions

    def _activate_topic(self, identifier: str) -> None:
        topic = get_topic(identifier)
        if topic is None:
            self._show_error(_("Setting not found"), identifier)
            return
        if identifier == "programs.offline-update" and not (
            _window_pro_licensed(self) and package_installed(OFFLINE_UPDATER_PACKAGE)
        ):
            self._show_error(_("Setting not found"), topic.title)
            return
        if identifier == "system.kiosk" and not (
            _window_pro_licensed(self) and package_installed(KIOSK_PACKAGE)
        ):
            self._show_error(_("Setting not found"), topic.title)
            return
        if identifier in PRO_ONLY_TOPICS and not _window_pro_licensed(self):
            self._show_error(_("Setting not found"), topic.title)
            return
        if identifier == "compatibility.windows" and not (
            is_x86_64_host() or flatpak_installed(BOTTLES_APP_ID)
        ):
            self._show_error(_("Setting not found"), topic.title)
            return
        if topic.availability_command and not command_available(
            topic.availability_command
        ):
            self._show_error(_("Setting not found"), topic.title)
            return
        if identifier == "programs.system-updates" and not command_available(
            ANDUINOS_APP_CENTER_EXECUTABLE
        ):
            self._show_error(_("Setting not found"), topic.title)
            return

        handlers: dict[str, Callable[[], None]] = {
            "boot-settings": self._show_boot_settings,
            "software-source": self._open_software_source,
            "app-center": self._open_app_center,
            "uninstall-applications": self._open_uninstall_applications,
            "voice-typing": self._open_voice_typing,
            "flatseal": self._open_flatseal,
            "bash-predictions": self._open_bash_predictions,
            "wireless-region": self._open_wireless_region,
            "gaming": self._open_gaming,
            "on-device-ai": self._show_ai_settings,
            "bottles": self._open_bottles,
            "backup": self._open_deja_dup,
            "factory-reset": self._open_factory_reset,
        }
        if topic.handler:
            handler = handlers.get(topic.handler)
            if handler is None:
                self._show_error(_("Setting not found"), topic.title)
                return
            handler()
            return

        if topic.install_package and topic.command:
            if not command_available(topic.command[0]):
                self._offer_recommended_install(topic)
                return

        if topic.command:
            cmd = list(topic.command)
            if (
                getattr(self, "_bypass_payment", False) is True
                and cmd
                and Path(cmd[0]).name in _BYPASS_PAYMENT_CHILD_BINARIES
                and "--bypass-payment" not in cmd
            ):
                cmd.append("--bypass-payment")
            self._launch(cmd)
            return

        self._show_error(_("Setting not found"), topic.title)

    def _open_software_source(self) -> None:
        if self._software_source_window is None:
            self._software_source_window = SoftwareSourceWindow(self)

            def closed(*_args) -> bool:
                self._software_source_window = None
                return False

            self._software_source_window.connect("close-request", closed)
        self._software_source_window.present()

    def _open_app_center(self) -> None:
        self._launch(app_center_command())

    def _open_uninstall_applications(self) -> None:
        self._launch(store_installed_apps_command())

    def _append_category(
        self,
        title: str,
        icon_name: str,
        actions: list[ControlAction],
    ) -> None:
        cat_index = len(self._category_children)
        cat_key = f"cat:{cat_index}"

        # 1. Sidebar navigation row with count pill
        sidebar_icon = _CATEGORY_SIDEBAR_ICONS.get(icon_name, "preferences-other-symbolic")
        nav_row = self._make_nav_row(
            cat_key, title, sidebar_icon, count=len(actions)
        )
        self._nav_list.append(nav_row)

        # 2. Home Category Glass Card (clickable header drills into category page!)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("cp-cat-card")
        card.set_hexpand(True)
        card.set_halign(Gtk.Align.FILL)
        card.set_valign(Gtk.Align.FILL)

        head_btn = Gtk.Button()
        head_btn.add_css_class("flat")
        head_btn.add_css_class("cp-cat-head")
        head_btn.set_hexpand(True)
        head_btn.set_cursor_from_name("pointer")
        head_btn.connect("clicked", lambda _b, k=cat_key: self.navigate_to(k))

        head_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        head_row.set_hexpand(True)
        icon_well = Gtk.CenterBox(
            width_request=36,
            height_request=36,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
            hexpand=False,
            vexpand=False,
        )
        icon_well.add_css_class("cp-cat-icon-well")
        icon_well.set_center_widget(_category_picture(icon_name, size=24))
        head_row.append(icon_well)

        heading = Gtk.Label(label=title, xalign=0)
        heading.set_hexpand(True)
        heading.set_ellipsize(Pango.EllipsizeMode.END)
        heading.add_css_class("cp-cat-title")
        head_row.append(heading)

        head_arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
        head_arrow.set_pixel_size(13)
        head_arrow.add_css_class("cp-cat-head-arrow")
        head_row.append(head_arrow)
        head_btn.set_child(head_row)
        card.append(head_btn)

        divider = Gtk.Box()
        divider.add_css_class("cp-cat-divider")
        card.append(divider)

        tasks_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        task_buttons: list[Gtk.Button] = []

        # 3. Dedicated Category Detail Workbench Page (Transfers-style full-width Glass Cards)
        detail_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
        )
        detail_scroll.set_overlay_scrolling(False)
        detail_clamp = Adw.Clamp(maximum_size=790, tightening_threshold=620)
        detail_scroll.set_child(detail_clamp)
        detail_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        detail_page.set_margin_top(14)
        detail_page.set_margin_bottom(24)
        detail_page.set_margin_start(22)
        detail_page.set_margin_end(22)
        detail_clamp.set_child(detail_page)

        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        hero.set_valign(Gtk.Align.CENTER)
        hero_well = Gtk.CenterBox(
            width_request=52,
            height_request=52,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
            hexpand=False,
            vexpand=False,
        )
        hero_well.add_css_class("cp-detail-hero-well")
        hero_well.set_center_widget(_category_picture(icon_name, size=34))
        hero.append(hero_well)

        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hero_text.set_valign(Gtk.Align.CENTER)
        hero_title = Gtk.Label(label=title, xalign=0)
        hero_title.add_css_class("cp-detail-hero-title")
        hero_text.append(hero_title)
        hero.append(hero_text)
        detail_page.append(hero)

        detail_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        detail_page.append(detail_list)

        for action_title, subtitle, callback, keywords in actions:
            badge = self._action_badges.get(action_title)
            topic_icon = self._topic_icons_by_title.get(action_title, "")
            haystack = " ".join(
                (title, action_title, subtitle, *keywords)
            ).casefold()

            # Home quick-action row
            btn = self._action_button(action_title, subtitle, callback)
            btn._task_search_text = haystack
            tasks_box.append(btn)
            task_buttons.append(btn)

            # Detail page full-width Transfers-style Glass Card
            detail_list.append(
                self._detail_card(
                    action_title,
                    subtitle,
                    callback,
                    topic_icon,
                    icon_name,
                    badge=badge,
                )
            )

            # Home Large Icons 2-column Glass Applet Card
            applet_card = self._applet_card(
                action_title,
                subtitle,
                callback,
                topic_icon,
                icon_name,
                badge=badge,
            )
            self._icon_children.append(applet_card)

            # Global search record
            self._all_item_records.append(
                {
                    "category_title": title,
                    "title": action_title,
                    "title_cf": action_title.casefold(),
                    "subtitle": subtitle,
                    "callback": callback,
                    "topic_icon": topic_icon,
                    "fallback_svg": icon_name,
                    "badge": badge,
                    "search_text": haystack,
                }
            )

        card.append(tasks_box)
        card._cat_key = cat_key
        card._head_btn = head_btn
        card._task_buttons = task_buttons
        self._category_children.append(card)
        self.grid.attach(card, cat_index % 2, cat_index // 2, 1, 1)

        self._category_pages[cat_key] = (title, detail_scroll)
        self._page_tints[cat_key] = _CATEGORY_TAB_TINTS.get(icon_name, "home")
        self.content_stack.add_named(detail_scroll, cat_key)

    def _action_button(
        self, title: str, subtitle: str, callback: Callable[[], None]
    ) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("flat")
        button.add_css_class("cp-task-row")
        button.set_hexpand(True)
        button.set_halign(Gtk.Align.FILL)
        button.set_cursor_from_name("pointer")
        button.set_tooltip_text(subtitle)
        button.connect("clicked", lambda _button: callback())

        row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row_box.set_hexpand(True)
        name = Gtk.Label(label=title, xalign=0)
        name.set_hexpand(True)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.add_css_class("cp-task-label")
        row_box.append(name)

        chevron = Gtk.Image.new_from_icon_name("go-next-symbolic")
        chevron.set_pixel_size(11)
        chevron.add_css_class("cp-task-chevron")
        row_box.append(chevron)

        button.set_child(row_box)
        return button

    def _detail_card(
        self,
        title: str,
        subtitle: str,
        callback: Callable[[], None],
        topic_icon: str,
        fallback_svg: str,
        *,
        badge: tuple[str, str] | None = None,
        category_tag: str | None = None,
    ) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("flat")
        button.add_css_class("cp-detail-card")
        button.set_hexpand(True)
        button.set_halign(Gtk.Align.FILL)
        button.set_cursor_from_name("pointer")
        button.connect("clicked", lambda _b: callback())

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        row.set_hexpand(True)
        row.set_valign(Gtk.Align.CENTER)

        icon_well = Gtk.CenterBox(
            width_request=44,
            height_request=44,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
            hexpand=False,
            vexpand=False,
        )
        icon_well.add_css_class("cp-detail-icon-well")
        icon_well.set_center_widget(
            _applet_icon_widget(
                topic_icon, fallback_svg, self.get_display(), size=26
            )
        )
        row.append(icon_well)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text_box.set_hexpand(True)
        text_box.set_valign(Gtk.Align.CENTER)
        title_lbl = Gtk.Label(label=title, xalign=0)
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        title_lbl.add_css_class("cp-detail-title")
        desc_lbl = Gtk.Label(label=subtitle, xalign=0, wrap=True)
        desc_lbl.set_lines(2)
        desc_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        desc_lbl.add_css_class("cp-detail-desc")
        text_box.append(title_lbl)
        text_box.append(desc_lbl)
        row.append(text_box)

        if category_tag:
            row.append(_status_pill(category_tag, "cp-pill-muted"))
        if badge is not None:
            row.append(_status_pill(badge[0], badge[1]))

        arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
        arrow.set_pixel_size(14)
        arrow.add_css_class("cp-detail-arrow")
        row.append(arrow)

        button.set_child(row)
        return button

    def _applet_card(
        self,
        title: str,
        subtitle: str,
        callback: Callable[[], None],
        topic_icon: str,
        fallback_svg: str,
        *,
        badge: tuple[str, str] | None = None,
    ) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("flat")
        button.add_css_class("cp-applet-card")
        button.set_hexpand(True)
        button.set_halign(Gtk.Align.FILL)
        button.set_valign(Gtk.Align.FILL)
        button.set_cursor_from_name("pointer")
        button.set_tooltip_text(subtitle)
        button.connect("clicked", lambda _button: callback())

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.set_hexpand(True)
        row.set_valign(Gtk.Align.CENTER)

        icon_well = Gtk.CenterBox(
            width_request=40,
            height_request=40,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
            hexpand=False,
            vexpand=False,
        )
        icon_well.add_css_class("cp-applet-icon-well")
        icon_well.set_center_widget(
            _applet_icon_widget(
                topic_icon, fallback_svg, self.get_display(), size=26
            )
        )
        row.append(icon_well)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_hexpand(True)
        text_box.set_valign(Gtk.Align.CENTER)
        title_lbl = Gtk.Label(label=title, xalign=0)
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        title_lbl.add_css_class("cp-applet-title")
        subtitle_lbl = Gtk.Label(label=subtitle, xalign=0)
        subtitle_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        subtitle_lbl.add_css_class("cp-applet-subtitle")
        text_box.append(title_lbl)
        text_box.append(subtitle_lbl)
        row.append(text_box)

        if badge is not None:
            row.append(_status_pill(badge[0], badge[1]))

        button.set_child(row)
        return button

    def _search_changed(self, entry: Gtk.SearchEntry) -> None:
        # Ensure icons_grid is populated on Home
        if self.icons_grid.get_first_child() is None:
            for index, applet in enumerate(self._icon_children):
                self.icons_grid.attach(applet, index % 2, index // 2, 1, 1)

        query = entry.get_text().strip().casefold()
        if not query:
            if self._active_page == "search":
                self.navigate_to(self._last_non_search_page)
            return

        terms = query.split()
        child = self.search_results_box.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            self.search_results_box.remove(child)
            child = next_child

        ranked: list[tuple[int, int, dict[str, object]]] = []
        for idx, rec in enumerate(self._all_item_records):
            if all(term in str(rec["search_text"]) for term in terms):
                title_cf = str(rec["title_cf"])
                if title_cf.startswith(query):
                    rank = 0
                elif query in title_cf:
                    rank = 1
                else:
                    rank = 2
                ranked.append((rank, idx, rec))
        ranked.sort(key=lambda item: (item[0], item[1]))

        for _rank, _idx, rec in ranked:
            self.search_results_box.append(
                self._detail_card(
                    str(rec["title"]),
                    str(rec["subtitle"]),
                    rec["callback"],
                    str(rec["topic_icon"]),
                    str(rec["fallback_svg"]),
                    badge=rec["badge"],
                    category_tag=str(rec["category_title"]),
                )
            )

        has_results = bool(ranked)
        self.search_results_box.set_visible(has_results)
        self.empty.set_visible(not has_results)
        self._active_page = "search"
        self.content_stack.set_visible_child_name("search")
        self.header_title_label.set_label(_("Search Results"))
        self._apply_page_tint("home")
        self._syncing_nav_selection = True
        try:
            self._nav_list.unselect_all()
        finally:
            self._syncing_nav_selection = False

    def _launch(self, arguments: list[str]) -> None:
        try:
            process = Gio.Subprocess.new(
                arguments,
                Gio.SubprocessFlags.STDOUT_PIPE
                | Gio.SubprocessFlags.STDERR_PIPE,
            )
        except GLib.Error as error:
            self._show_error(_("Could not open this setting"), str(error))
            return

        def launch_completed(
            launched_process: Gio.Subprocess, result: Gio.AsyncResult
        ) -> None:
            try:
                _communicated, stdout, stderr = launched_process.communicate_utf8_finish(
                    result
                )
            except GLib.Error as error:
                self._show_error(_("Could not open this setting"), str(error))
                return

            if launched_process.get_successful():
                return

            details = (stderr or stdout or "").strip()
            if not details:
                details = _("The application exited before it could be opened.")
            self._show_error(_("Could not open this setting"), details)

        process.communicate_utf8_async(None, None, launch_completed)

    def _show_error(self, heading: str, body: str = "") -> None:
        dialog = Adw.MessageDialog(transient_for=self, heading=heading, body=body)
        dialog.add_response("ok", _("OK"))
        dialog.present()

    def _offer_recommended_install(self, topic: ControlPanelTopic) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=_("Install %s?") % topic.title,
            body=_(
                "%s is a recommended component, but it is not installed. "
                "You can reinstall it now."
            )
            % topic.title,
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("install", _("Install"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("install")
        dialog.set_response_appearance("install", Adw.ResponseAppearance.SUGGESTED)

        def response_received(_dialog: Adw.MessageDialog, response: str) -> None:
            if response != "install":
                return
            window = Adw.Window(transient_for=self, modal=True,
                                title=_("Install %s?") % topic.title,
                                default_width=640, default_height=360)
            apply_glass_window(window)
            window.set_deletable(False)
            running = True
            window.connect("close-request", lambda *_: running)
            parent_guard = self.connect("close-request", lambda *_: running)
            application = self.get_application()
            application.hold()
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            page.append(Adw.HeaderBar())
            status = Gtk.Label(label=_("Installing %s…") % topic.title, wrap=True)
            page.append(status)
            progress = Gtk.ProgressBar()
            page.append(progress)
            output = Gtk.TextView(editable=False, cursor_visible=False, monospace=True,
                                  wrap_mode=Gtk.WrapMode.WORD_CHAR)
            scroll = Gtk.ScrolledWindow(vexpand=True, min_content_height=180)
            scroll.set_child(output)
            advanced = Gtk.Expander(label=_("Advanced Output"), vexpand=True)
            advanced.set_child(scroll)
            page.append(advanced)
            close = Gtk.Button(label=_("Close"), sensitive=False)
            close.connect("clicked", lambda *_: window.close())
            page.append(close)
            for widget in (status, progress, advanced, close):
                widget.set_margin_start(20)
                widget.set_margin_end(20)
            close.set_margin_bottom(20)
            window.set_content(page)
            window.present()

            def pulse() -> bool:
                progress.pulse()
                return GLib.SOURCE_CONTINUE

            timer = GLib.timeout_add(100, pulse)

            def completed(error: str | None = None) -> None:
                nonlocal running
                running = False
                GLib.source_remove(timer)
                self.disconnect(parent_guard)
                window.set_deletable(True)
                close.set_sensitive(True)
                progress.set_fraction(0.0 if error else 1.0)
                try:
                    if error:
                        status.set_label(_("Installation failed"))
                        self._append_package_output(output.get_buffer(), output, error + "\n")
                        advanced.set_expanded(True)
                    elif topic.command and command_available(topic.command[0]):
                        status.set_label(_("%s installed") % topic.title)
                        self._rebuild_categories()
                        self._launch(list(topic.command))
                    else:
                        status.set_label(_("The recommended component could not be installed."))
                        progress.set_fraction(0.0)
                finally:
                    application.release()

            self._run_streaming_package_change(
                topic.install_package, output.get_buffer(), output,
                completed, completed,
            )

        dialog.connect("response", response_received)
        dialog.present()

    @staticmethod
    def _build_timeout_choices(
        inspection: dict,
    ) -> tuple[list[str], list[str], str]:
        requested = inspection.get("requested") or {}
        mode = requested.get("mode", "automatic")
        seconds = requested.get("seconds")

        explicit_values = {0, 3, 5, 10, 30}
        if (
            mode == "explicit"
            and isinstance(seconds, int)
            and 0 <= seconds <= 300
        ):
            explicit_values.add(seconds)

        specs: list[str] = ["automatic"]
        labels: list[str] = [_("Automatic")]
        for value in sorted(explicit_values):
            specs.append(str(value))
            labels.append(ngettext("%d second", "%d seconds", value) % value)
        specs.append("indefinite")
        labels.append(_("Wait indefinitely"))

        if mode == "automatic":
            initial_spec = "automatic"
        elif mode == "indefinite":
            initial_spec = "indefinite"
        elif (
            mode == "explicit"
            and isinstance(seconds, int)
            and 0 <= seconds <= 300
        ):
            initial_spec = str(seconds)
        elif mode == "legacy-pending":
            specs.insert(0, "unchanged")
            labels.insert(0, _("Legacy setting (pending confirmation)"))
            initial_spec = "unchanged"
        else:
            specs.insert(0, "unchanged")
            labels.insert(0, _("Custom setting (unchanged)"))
            initial_spec = "unchanged"

        return specs, labels, initial_spec

    def _confirm_special_reboot(
        self, parent: Adw.Window, target: str, heading: str, body: str
    ) -> None:
        dialog = Adw.MessageDialog(
            transient_for=parent,
            heading=heading,
            body=body + "\n\n" + _("Save or close any open work before restarting."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("restart", _("Restart Now"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("cancel")
        dialog.set_response_appearance(
            "restart", Adw.ResponseAppearance.DESTRUCTIVE
        )

        def on_response(_dialog: Adw.MessageDialog, response: str) -> None:
            if response != "restart":
                return
            try:
                result = request_special_reboot(target)
            except (OSError, ValueError) as error:
                self._show_error(_("Could not schedule restart"), str(error))
                return
            if result.returncode != 0:
                detail = (
                    (result.stderr or "").strip()
                    or (result.stdout or "").strip()
                    or _("The application exited before it could be opened.")
                )
                self._show_error(_("Could not schedule restart"), detail)

        dialog.connect("response", on_response)
        dialog.present()

    def _show_boot_settings(self) -> None:
        if self._boot_settings_window is not None:
            self._boot_settings_window.present()
            return

        initial_inspection = inspect_boot_policy()
        initial_display_state = read_boot_display_state()
        current_display_mode = str(
            initial_display_state.get("effective_mode") or read_grub_display_mode()
        )
        timeout_specs, timeout_labels, initial_timeout_spec = (
            self._build_timeout_choices(initial_inspection)
        )
        state: dict[str, object] = {
            "timeout_spec": initial_timeout_spec,
            "display_mode": current_display_mode,
            "default_id": None,
            "inspection": initial_inspection,
        }

        window = Adw.Window(
            transient_for=self,
            modal=True,
            title=_("Startup and Boot"),
            default_width=600,
            default_height=680,
        )
        apply_glass_window(window)
        self._boot_settings_window = window
        window.connect("close-request", self._boot_settings_window_closed)

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        window.set_content(toolbar)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        toolbar.set_content(outer)

        scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
        )
        scroll.set_overlay_scrolling(False)
        outer.append(scroll)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        page.set_margin_top(24)
        page.set_margin_bottom(18)
        page.set_margin_start(24)
        page.set_margin_end(24)
        scroll.set_child(page)

        group = Adw.PreferencesGroup(
            title=_("Boot menu"),
            description=_(
                "Choose how long the boot menu waits before starting the default system."
            ),
        )
        system_ids: list[str | None] = [None]
        system_row = Adw.ComboRow(
            title=_("Default operating system"),
            subtitle=_("Starts automatically when the boot menu wait time ends."),
        )
        system_row.set_model(Gtk.StringList.new([_("Current setting (unchanged)")]))
        system_row.set_sensitive(False)
        system_row.add_prefix(Gtk.Image.new_from_icon_name("computer-symbolic"))
        group.add(system_row)

        load_systems = Gtk.Button(label=_("Retry"))
        load_systems.set_visible(False)
        load_systems.set_halign(Gtk.Align.START)
        load_systems.set_valign(Gtk.Align.CENTER)
        load_systems.set_tooltip_text(
            _("Authentication is required to read the boot menu.")
        )
        group.set_header_suffix(load_systems)

        timeout_row = Adw.ComboRow(
            title=_("Boot menu wait time"),
            subtitle=_("Time before starting the default operating system."),
        )
        timeout_row.add_prefix(
            Gtk.Image.new_from_icon_name("system-reboot-symbolic")
        )
        timeout_row.set_model(Gtk.StringList.new(timeout_labels))
        timeout_row.set_selected(timeout_specs.index(initial_timeout_spec))
        group.add(timeout_row)
        page.append(group)

        policy_notice = Gtk.Label(xalign=0, wrap=True)
        policy_notice.add_css_class("warning")
        policy_notice.set_visible(False)
        page.append(policy_notice)

        info_group = Adw.PreferencesGroup(title=_("System information"))

        def make_info_row(title: str, *, emphasize: bool = False) -> tuple[Adw.ActionRow, Gtk.Label]:
            row = Adw.ActionRow(title=title)
            value = Gtk.Label(valign=Gtk.Align.CENTER)
            if emphasize:
                value.add_css_class("heading")
            else:
                value.add_css_class("dim-label")
            row.add_suffix(value)
            info_group.add(row)
            return row, value

        _os_row, os_value = make_info_row(_("Operating systems"))
        failure_row, failure_value = make_info_row(_("Boot failure detection"))
        _effective_row, effective_value = make_info_row(
            _("Effective boot menu timeout"), emphasize=True
        )
        _visibility_row, visibility_value = make_info_row(_("Menu visibility"))
        page.append(info_group)

        display_modes = [
            GRUB_DISPLAY_HIGH_RESOLUTION,
            GRUB_DISPLAY_AUTOMATIC,
            GRUB_DISPLAY_LARGE_TEXT,
            GRUB_DISPLAY_TEXT_CONSOLE,
        ]
        display_group = Adw.PreferencesGroup(
            title=_("Boot display"),
            description=_(
                "Choose the size of the GRUB menu and startup logo."
            )
            + " "
            + _(
                "High resolution can make menu text small on 4K displays; the screen's native resolution is not guaranteed at boot."
            ),
        )
        display_row = Adw.ComboRow(
            title=_("Display mode"),
            use_subtitle=True,
        )
        display_row.add_prefix(
            Gtk.Image.new_from_icon_name("video-display-symbolic")
        )
        display_row.set_model(
            Gtk.StringList.new(
                [
                    _("High resolution (if available)"),
                    _("Automatic"),
                    _("Large text mode"),
                    _("Text console (compatibility)"),
                ]
            )
        )
        display_row.set_selected(
            display_modes.index(current_display_mode)
            if current_display_mode in display_modes
            else display_modes.index(GRUB_DISPLAY_LARGE_TEXT)
        )
        display_group.add(display_row)
        page.append(display_group)

        next_startup_group = Adw.PreferencesGroup(title=_("Next startup"))
        boot_menu_reboot_row = Adw.ActionRow(
            title=_("Restart to Boot Loader Menu"),
            subtitle=_("Open the boot loader menu once on the next restart."),
        )
        boot_menu_reboot_row.set_activatable(True)
        boot_menu_reboot_row.add_suffix(
            Gtk.Image.new_from_icon_name("go-next-symbolic")
        )
        boot_menu_reboot_row.connect(
            "activated",
            lambda _row: self._confirm_special_reboot(
                window,
                "boot-loader-menu",
                _("Restart to Boot Loader Menu"),
                _("Open the boot loader menu once on the next restart."),
            ),
        )
        next_startup_group.add(boot_menu_reboot_row)

        firmware_reboot_row = Adw.ActionRow(
            title=_("Restart to UEFI Firmware Settings"),
            subtitle=_(
                "Open motherboard UEFI settings on the next restart. Does not open the GRUB recovery menu."
            ),
        )
        firmware_reboot_row.set_activatable(True)
        firmware_reboot_row.add_suffix(
            Gtk.Image.new_from_icon_name("go-next-symbolic")
        )
        firmware_reboot_row.connect(
            "activated",
            lambda _row: self._confirm_special_reboot(
                window,
                "firmware-setup",
                _("Restart to UEFI Firmware Settings"),
                _(
                    "Open motherboard UEFI settings on the next restart. Does not open the GRUB recovery menu."
                ),
            ),
        )
        next_startup_group.add(firmware_reboot_row)
        next_startup_group.set_visible(False)
        page.append(next_startup_group)

        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        footer.set_margin_top(6)
        footer.set_margin_bottom(24)
        footer.set_margin_start(24)
        footer.set_margin_end(24)
        outer.append(footer)

        status_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        spinner = Gtk.Spinner()
        spinner.set_halign(Gtk.Align.START)
        spinner.set_valign(Gtk.Align.CENTER)
        spinner.set_visible(False)
        status_bar.append(spinner)

        status = Gtk.Label(xalign=0, wrap=True)
        status.add_css_class("dim-label")
        status.set_hexpand(True)
        status.set_visible(False)
        status_bar.append(status)
        footer.append(status_bar)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_halign(Gtk.Align.END)
        close = Gtk.Button(label=_("Close"))
        close.connect("clicked", lambda _button: window.close())
        apply = Gtk.Button(label=_("Apply"))
        apply.add_css_class("suggested-action")

        def refresh_policy_summary(selected_spec: str) -> None:
            inspection = state["inspection"]
            assert isinstance(inspection, dict)
            capabilities = inspection.get("capabilities") or {}
            os_known = bool(inspection.get("operating_systems_known", False))
            entries = inspection.get("entries") or ()
            multiple_os = any(
                isinstance(item, dict) and bool(item.get("is_foreign_os", False))
                for item in entries
            )

            if not os_known:
                os_value.set_label(_("Unknown"))
            elif multiple_os:
                os_value.set_label(_("Multiple detected"))
            else:
                os_value.set_label(_("Single system"))

            bfd = capabilities.get("boot_failure_detection", "unknown")
            if bfd == "available":
                failure_value.set_label(_("Available"))
                failure_row.set_subtitle("")
            elif bfd == "unavailable":
                failure_value.set_label(_("Unavailable"))
                failure_row.set_subtitle(
                    _(
                        "Not supported when /boot/grub is on Btrfs, encrypted storage, or LVM."
                    )
                )
            else:
                failure_value.set_label(_("Unknown"))
                failure_row.set_subtitle("")

            can_boot_menu = (
                capabilities.get("reboot_to_boot_menu") == "available"
            )
            can_firmware = (
                capabilities.get("reboot_to_firmware") == "available"
            )
            boot_menu_reboot_row.set_visible(can_boot_menu)
            firmware_reboot_row.set_visible(can_firmware)
            next_startup_group.set_visible(can_boot_menu or can_firmware)

            preview = preview_boot_policy(inspection, selected_spec)
            boot_state = inspection.get("boot_state", "unknown")
            if preview.status == "externally_managed":
                effective_value.set_label(_("Externally managed"))
                visibility_value.set_label(_("Externally managed"))
            elif preview.status != "resolved" or preview.effective is None:
                effective_value.set_label(_("Unknown"))
                visibility_value.set_label(_("Unknown"))
            else:
                eff = preview.effective
                predicted = eff.predicted_timeout
                if predicted is None:
                    effective_value.set_label(_("Unknown"))
                elif boot_state == "failed":
                    if predicted == -1:
                        effective_value.set_label(
                            _("Wait indefinitely (recovery)")
                        )
                    else:
                        effective_value.set_label(
                            ngettext(
                                "%d second (recovery)",
                                "%d seconds (recovery)",
                                predicted,
                            )
                            % predicted
                        )
                elif predicted == -1:
                    effective_value.set_label(_("Wait indefinitely"))
                else:
                    effective_value.set_label(
                        ngettext("%d second", "%d seconds", predicted) % predicted
                    )

                if eff.menu_visibility.value == "visible":
                    visibility_value.set_label(_("Visible"))
                elif eff.menu_visibility.value == "hidden":
                    visibility_value.set_label(_("Hidden"))
                else:
                    visibility_value.set_label(_("Unknown"))

            notices: list[str] = []
            requested_raw = inspection.get("requested") or {}
            safety_raw = inspection.get("safety_constraints") or {}
            min_timeout = safety_raw.get("min_timeout")
            if boot_state == "failed":
                fail_seconds = (
                    preview.effective.failure_timeout
                    if preview.effective is not None
                    else int(requested_raw.get("recordfail_timeout") or 30)
                )
                if fail_seconds > 0:
                    notices.append(
                        ngettext(
                            "An interrupted startup was detected. The next boot will show the recovery menu for %d second.",
                            "An interrupted startup was detected. The next boot will show the recovery menu for %d seconds.",
                            fail_seconds,
                        )
                        % fail_seconds
                    )
            if (
                preview.effective is not None
                and preview.effective.safety_constrained
                and isinstance(min_timeout, int)
                and min_timeout > 0
            ):
                notices.append(
                    ngettext(
                        "An active driver safety policy enforces a visible boot menu for at least %d second.",
                        "An active driver safety policy enforces a visible boot menu for at least %d seconds.",
                        min_timeout,
                    )
                    % min_timeout
                )
            if (
                selected_spec == "unchanged"
                and requested_raw.get("mode") == "legacy-pending"
            ):
                notices.append(
                    _(
                        "Your previous effective wait time was preserved after upgrading. Choose Automatic or a specific wait time to confirm your preference."
                    )
                )
            if inspection.get("policy_engine_installed") is False:
                notices.append(
                    _(
                        "Your system uses the standard GRUB boot loader. Switch to the AnduinOS boot loader in Secure Boot Status for unified automatic boot policy."
                    )
                )
            if inspection.get("grub_cfg_status") == "stale":
                notices.append(
                    _(
                        "Boot configuration files changed on disk and have not been applied to the boot menu yet."
                    )
                )
            if selected_spec == "0" and not (
                preview.effective is not None
                and preview.effective.safety_constrained
            ):
                if os_known and multiple_os:
                    notices.append(
                        _(
                            "With 0 seconds, the boot menu is skipped on normal startup and other operating systems cannot be chosen from GRUB."
                        )
                    )
                elif bfd == "unavailable":
                    notices.append(
                        _(
                            "With 0 seconds, the boot menu is skipped on normal startup. Automatic boot failure detection is unavailable on this storage layout."
                        )
                    )
                else:
                    notices.append(
                        _(
                            "With 0 seconds, the boot menu is skipped on normal startup."
                        )
                    )

            if notices:
                policy_notice.set_label(" ".join(notices))
                policy_notice.set_visible(True)
            else:
                policy_notice.set_label("")
                policy_notice.set_visible(False)

        def selection_changed(_row: Adw.ComboRow, _parameter) -> None:
            item = system_row.get_selected_item()
            system_row.set_tooltip_text(item.get_string() if item else None)
            selected_spec = timeout_specs[timeout_row.get_selected()]
            display_mode = display_modes[display_row.get_selected()]
            refresh_policy_summary(selected_spec)
            inspection = state["inspection"]
            cfg_stale = (
                isinstance(inspection, dict)
                and inspection.get("grub_cfg_status") == "stale"
            )
            apply.set_sensitive(
                selected_spec != state["timeout_spec"]
                or display_mode != state["display_mode"]
                or system_ids[system_row.get_selected()] != state["default_id"]
                or cfg_stale
            )

        system_row.connect("notify::selected", selection_changed)
        timeout_row.connect("notify::selected", selection_changed)
        display_row.connect("notify::selected", selection_changed)
        selection_changed(timeout_row, None)
        apply.connect(
            "clicked",
            lambda _button: self._apply_boot_settings(
                timeout_specs[timeout_row.get_selected()],
                display_modes[display_row.get_selected()],
                window,
                timeout_row,
                timeout_specs,
                display_row,
                apply,
                close,
                status,
                spinner,
                state,
                system_ids[system_row.get_selected()],
                system_row,
                load_systems,
                system_ids,
                selection_changed,
            ),
        )

        def load_completed(return_code: int, output: str) -> bool:
            spinner.stop()
            spinner.set_visible(False)
            timeout_row.set_sensitive(True)
            display_row.set_sensitive(True)
            close.set_sensitive(True)
            window.set_deletable(True)
            load_systems.set_sensitive(True)
            load_systems.set_visible(True)
            if return_code == 0:
                try:
                    data = json.loads(output)
                    entries = data["entries"]
                    current_id = data["current"]
                    if isinstance(data.get("inspection"), dict):
                        state["inspection"] = data["inspection"]
                    boot_display = data.get("boot_display")
                    if isinstance(boot_display, dict):
                        loaded_effective = boot_display.get("effective_mode")
                        if isinstance(loaded_effective, str) and loaded_effective in display_modes:
                            state["display_mode"] = loaded_effective
                            display_row.handler_block_by_func(selection_changed)
                            display_row.set_selected(display_modes.index(loaded_effective))
                            display_row.handler_unblock_by_func(selection_changed)
                    labels = [entry["title"] for entry in entries]
                    identifiers = [entry["id"] for entry in entries]
                    if current_id is None:
                        labels.insert(0, _("Custom setting (unchanged)"))
                        identifiers.insert(0, None)
                    if not entries:
                        labels = [_("Current setting (unchanged)")]
                        identifiers = [None]
                    # Block change notifications until the model and IDs agree.
                    system_row.handler_block_by_func(selection_changed)
                    system_ids[:] = identifiers
                    state["default_id"] = current_id
                    system_row.set_model(Gtk.StringList.new(labels))
                    system_row.set_selected(identifiers.index(current_id))
                    system_row.handler_unblock_by_func(selection_changed)
                    system_row.set_sensitive(bool(entries))
                    load_systems.set_visible(False)
                    status.set_label(
                        _("Only operating systems already in the boot menu are listed.")
                        if entries
                        else _(
                            "No supported operating systems were found in the boot menu."
                        )
                    )
                except (ValueError, KeyError, TypeError):
                    status.set_label(_("The boot menu could not be read."))
            else:
                status.set_label(
                    _("Authentication was cancelled.")
                    if return_code == 126
                    else _("The boot menu could not be read.")
                )
            selection_changed(timeout_row, None)
            return GLib.SOURCE_REMOVE

        def load_clicked(_button: Gtk.Button) -> None:
            load_systems.set_visible(False)
            for widget in (load_systems, timeout_row, display_row, apply, close):
                widget.set_sensitive(False)
            window.set_deletable(False)
            status.set_visible(True)
            status.set_label(_("Reading the boot menu…"))
            spinner.set_visible(True)
            spinner.start()

            def worker() -> None:
                try:
                    result = subprocess.run(
                        ["/usr/bin/pkexec", BOOT_SETTINGS_HELPER, "list-systems"],
                        capture_output=True,
                        text=True,
                        timeout=120,
                        check=False,
                    )
                    GLib.idle_add(load_completed, result.returncode, result.stdout)
                except (OSError, subprocess.TimeoutExpired):
                    GLib.idle_add(load_completed, 1, "")

            threading.Thread(target=worker, daemon=True).start()

        load_systems.connect("clicked", load_clicked)
        buttons.append(close)
        buttons.append(apply)
        footer.append(buttons)
        window.present()
        load_clicked(load_systems)

    def _boot_settings_window_closed(self, _window: Adw.Window) -> bool:
        self._boot_settings_window = None
        return False

    def _apply_boot_settings(
        self,
        timeout_spec: str,
        display_mode: str,
        window: Adw.Window,
        timeout_row: Adw.ComboRow,
        timeout_specs: list[str],
        display_row: Adw.ComboRow,
        apply: Gtk.Button,
        close: Gtk.Button,
        status: Gtk.Label,
        spinner: Gtk.Spinner,
        state: dict[str, object],
        default_id: str | None,
        system_row: Adw.ComboRow,
        load_systems: Gtk.Button,
        system_ids: list[str | None],
        selection_changed: Callable[[Adw.ComboRow, object], None],
    ) -> None:
        system_was_sensitive = system_row.get_sensitive()
        system_row.set_sensitive(False)
        load_systems.set_sensitive(False)
        timeout_row.set_sensitive(False)
        display_row.set_sensitive(False)
        apply.set_sensitive(False)
        close.set_sensitive(False)
        window.set_deletable(False)
        spinner.set_visible(True)
        spinner.start()
        status.set_visible(True)
        status.set_label(_("Updating the boot menu…"))

        def completed(return_code: int, output: str) -> bool:
            spinner.stop()
            spinner.set_visible(False)
            timeout_row.set_sensitive(True)
            display_row.set_sensitive(True)
            system_row.set_sensitive(system_was_sensitive)
            load_systems.set_sensitive(True)
            close.set_sensitive(True)
            window.set_deletable(True)
            if return_code == 0:
                state["timeout_spec"] = timeout_spec
                state["display_mode"] = display_mode
                state["default_id"] = default_id
                if isinstance(state.get("inspection"), dict):
                    state["inspection"] = apply_saved_choice_to_inspection(
                        state["inspection"], timeout_spec
                    )
                if timeout_spec != "unchanged" and "unchanged" in timeout_specs:
                    # The former unconfirmed/custom placeholder is now confirmed.
                    timeout_row.handler_block_by_func(selection_changed)
                    placeholder_idx = timeout_specs.index("unchanged")
                    timeout_specs.pop(placeholder_idx)
                    timeout_row.get_model().remove(placeholder_idx)
                    timeout_row.set_selected(timeout_specs.index(timeout_spec))
                    timeout_row.handler_unblock_by_func(selection_changed)
                if default_id is not None and None in system_ids:
                    # The former custom value is no longer a selectable setting.
                    system_row.handler_block_by_func(selection_changed)
                    system_ids.remove(None)
                    system_row.get_model().remove(0)
                    system_row.set_selected(system_ids.index(default_id))
                    system_row.handler_unblock_by_func(selection_changed)
                selection_changed(timeout_row, None)
                status.set_label(
                    _("Boot settings updated. The change applies on the next startup.")
                )
                self.toast_overlay.add_toast(
                    Adw.Toast.new(_("Boot settings updated"))
                )
            else:
                message = output.strip()
                if return_code == 126:
                    message = _("Authentication was cancelled.")
                elif not message:
                    message = _("The boot setting could not be changed.")
                status.set_label(message)
                apply.set_sensitive(True)
            return GLib.SOURCE_REMOVE

        def worker() -> None:
            try:
                result = subprocess.run(
                    [
                        "/usr/bin/pkexec",
                        BOOT_SETTINGS_HELPER,
                        "set-settings",
                        timeout_spec,
                        display_mode,
                        *(
                            [default_id]
                            if default_id is not None
                            and default_id != state["default_id"]
                            else []
                        ),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=300,
                    check=False,
                )
                output = result.stderr or result.stdout
                GLib.idle_add(completed, result.returncode, output)
            except (OSError, subprocess.TimeoutExpired) as error:
                GLib.idle_add(completed, 1, str(error))

        threading.Thread(target=worker, daemon=True).start()

    def maybe_prompt_bootloader_upgrade(self) -> bool:
        """Show the bootloader upgrade prompt when this system uses a legacy stack."""

        if not legacy_bootloader_upgrade_recommended():
            return False
        self._show_bootloader_upgrade_prompt()
        return True

    def _show_bootloader_upgrade_prompt(self) -> None:
        if self._bootloader_prompt_dialog is not None:
            self._bootloader_prompt_dialog.present()
            return

        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=_("Bootloader Upgrade Recommended"),
            body=_(
                "This computer is still using the legacy Ubuntu bootloader, "
                "which is no longer recommended for AnduinOS. Upstream Ubuntu "
                "bootloader updates have limitations, such as dropping Btrfs "
                "boot support in future releases. Switch to the AnduinOS "
                "bootloader in Driver Center to keep your system ready for "
                "future updates."
            ),
        )
        link = Gtk.LinkButton.new_with_label(
            BOOTLOADER_UPGRADE_DOCS_URL,
            _("Learn why this upgrade is recommended"),
        )
        link.set_halign(Gtk.Align.CENTER)
        dialog.set_extra_child(link)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("fix", _("Upgrade"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("fix")
        dialog.set_response_appearance(
            "fix", Adw.ResponseAppearance.SUGGESTED
        )

        dialog.connect("response", self._on_bootloader_prompt_response)
        dialog.connect("close-request", self._on_bootloader_prompt_closed)
        self._bootloader_prompt_dialog = dialog
        self.run_when_surface_ready(
            lambda target=dialog: target.present()
            if self._bootloader_prompt_dialog is target
            else None
        )

    def run_when_surface_ready(self, callback: Callable[[], None]) -> None:
        """Invoke ``callback`` once this window has a mapped non-zero surface.

        Presenting a modal ``transient_for`` child before Wayland configures
        and paints the parent window causes GNOME Shell / Mutter to render a
        0x0 backdrop framebuffer (``cogl_framebuffer_set_viewport: assertion
        'width > 0 && height > 0' failed``).
        """
        if self.get_mapped() and self.get_width() > 0 and self.get_height() > 0:
            callback()
            return

        ready_frames = 0

        def _invoke_if_ready() -> bool:
            if (
                self.get_mapped()
                and self.get_width() > 0
                and self.get_height() > 0
            ):
                callback()
            return False

        def _on_tick(
            widget: Gtk.Widget, _frame_clock: Gdk.FrameClock
        ) -> bool:
            nonlocal ready_frames
            if (
                widget.get_mapped()
                and widget.get_width() > 0
                and widget.get_height() > 0
            ):
                ready_frames += 1
                if ready_frames >= 2:
                    GLib.idle_add(_invoke_if_ready)
                    return False
            return True

        self.add_tick_callback(_on_tick)

    def _on_bootloader_prompt_response(
        self, dialog: Adw.MessageDialog, response: str
    ) -> None:
        if self._bootloader_prompt_dialog is dialog:
            self._bootloader_prompt_dialog = None
        if response == "fix":
            self._activate_topic("security.secure-boot")

    def _on_bootloader_prompt_closed(self, dialog: Adw.MessageDialog) -> bool:
        if self._bootloader_prompt_dialog is dialog:
            self._bootloader_prompt_dialog = None
        return False

    def _show_store_prompt(self, application_name: str, software_id: str) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=_("Install %s?") % application_name,
            body=_("This application is available from the app store."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("store", _("Open App Store"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("store")
        dialog.set_response_appearance("store", Adw.ResponseAppearance.SUGGESTED)
        dialog.connect(
            "response",
            lambda _dialog, response: self._launch(
                store_details_command(software_id)
            )
            if response == "store"
            else None,
        )
        dialog.present()

    def _open_bottles(self) -> None:
        if flatpak_installed(BOTTLES_APP_ID):
            self._launch(["flatpak", "run", BOTTLES_APP_ID])
            return

        if self._bottles_window is not None:
            self._bottles_window.present()
            return

        window = Adw.Window(
            transient_for=self,
            modal=True,
            title=_("Windows Compatibility"),
            default_width=560,
            default_height=360,
        )
        apply_glass_window(window)
        self._bottles_window = window
        window.connect("close-request", self._bottles_window_closed)

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        window.set_content(toolbar)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        page.set_margin_top(24)
        page.set_margin_bottom(24)
        page.set_margin_start(24)
        page.set_margin_end(24)
        toolbar.set_content(page)

        group = Adw.PreferencesGroup(
            title=_("Bottles"),
            description=_(
                "Run Windows applications in isolated compatibility environments "
                "powered by Wine and Bottles."
            ),
        )
        install_row = Adw.ActionRow(
            title=_("Install Bottles"),
            subtitle=_("Downloads Bottles and its runtime from Flathub"),
        )
        install_row.add_prefix(
            Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
        )
        group.add(install_row)
        page.append(group)

        status_label = Gtk.Label(xalign=0, wrap=True)
        status_label.add_css_class("dim-label")
        page.append(status_label)

        progress = Gtk.ProgressBar()
        progress.set_visible(False)
        page.append(progress)

        expander = Gtk.Expander(label=_("Advanced Output"))
        expander.set_hexpand(True)
        output_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            min_content_height=180,
        )
        output_scroll.set_overlay_scrolling(False)
        output = Gtk.TextView(
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
        )
        output.add_css_class("card")
        output_scroll.set_child(output)
        expander.set_child(output_scroll)

        def advanced_output_toggled(row: Gtk.Expander, _parameter) -> None:
            window.set_default_size(
                680 if row.get_expanded() else 560,
                560 if row.get_expanded() else 360,
            )

        expander.connect("notify::expanded", advanced_output_toggled)
        page.append(expander)

        spacer = Gtk.Box()
        spacer.set_vexpand(True)
        page.append(spacer)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda _button: window.close())
        start = Gtk.Button(label=_("Start"))
        start.add_css_class("suggested-action")
        state = {"installed": False}

        def start_clicked(_button: Gtk.Button) -> None:
            if state["installed"]:
                window.close()
                self._launch(["flatpak", "run", BOTTLES_APP_ID])
                return
            self._install_bottles(
                window,
                start,
                cancel,
                status_label,
                progress,
                output,
                state,
            )

        start.connect("clicked", start_clicked)
        buttons.append(cancel)
        buttons.append(start)
        page.append(buttons)
        window.present()

    def _bottles_window_closed(self, _window: Adw.Window) -> bool:
        self._bottles_window = None
        return False

    def _install_bottles(
        self,
        window: Adw.Window,
        start: Gtk.Button,
        cancel: Gtk.Button,
        status_label: Gtk.Label,
        progress: Gtk.ProgressBar,
        output: Gtk.TextView,
        state: dict[str, bool],
    ) -> None:
        start.set_sensitive(False)
        cancel.set_sensitive(False)
        window.set_deletable(False)
        start.set_label(_("Installing…"))
        status_label.set_label(
            _("Downloading and installing Bottles… This may take a few minutes.")
        )
        progress.set_visible(True)
        progress.pulse()
        buffer = output.get_buffer()
        buffer.set_text(_("Preparing Flathub and Bottles installation…") + "\n\n")

        def pulse() -> bool:
            if progress.get_visible():
                progress.pulse()
                return GLib.SOURCE_CONTINUE
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(100, pulse)

        def completed() -> None:
            progress.set_visible(False)
            window.set_deletable(True)
            state["installed"] = True
            status_label.set_label(_("✓ Bottles is ready."))
            self._append_package_output(
                buffer,
                output,
                "\n" + _("✓ Installation completed successfully.") + "\n",
            )
            start.set_label(_("Open Bottles"))
            start.set_sensitive(True)
            cancel.set_label(_("Close"))
            cancel.set_sensitive(True)
            self._rebuild_categories()
            self.toast_overlay.add_toast(Adw.Toast.new(_("Bottles installed")))

        def failed(message: str) -> None:
            progress.set_visible(False)
            window.set_deletable(True)
            status_label.set_label(
                _("✗ Installation failed. Review Advanced Output.")
            )
            self._append_package_output(
                buffer,
                output,
                "\n" + _("✗ Operation failed: ") + message + "\n",
            )
            start.set_label(_("Retry"))
            start.set_sensitive(True)
            cancel.set_sensitive(True)

        commands = [
            [
                "/usr/bin/flatpak",
                "remote-add",
                "--if-not-exists",
                "--system",
                FLATHUB_REMOTE,
                FLATHUB_REPOSITORY,
            ],
            [
                "/usr/bin/flatpak",
                "install",
                "--system",
                "--assumeyes",
                FLATHUB_REMOTE,
                BOTTLES_APP_ID,
            ],
        ]
        self._run_streaming_commands(
            commands, buffer, output, completed, failed
        )

    def _open_deja_dup(self) -> None:
        if flatpak_installed(DEJA_DUP_APP_ID):
            self._launch(["flatpak", "run", DEJA_DUP_APP_ID])
            return
        if command_available("deja-dup"):
            self._launch(["deja-dup"])
            return
        self._show_store_prompt(_("Deja Dup Backups"), f"{DEJA_DUP_APP_ID}.desktop")

    def _open_factory_reset(self) -> None:
        if command_available("anduinos-btrfs-snapshots-manager"):
            self._launch(
                ["anduinos-btrfs-snapshots-manager", "--factory-reset"]
            )
            return
        if is_btrfs_root():
            self._show_error(
                _("Factory Reset Is Not Available"),
                _(
                    "This system uses Btrfs, but anduinos-btrfs-snapshots-manager is not installed. Install or repair it to enable factory reset."
                ),
            )
            return
        self._show_error(
            _("Factory Reset Is Not Available"),
            _(
                "This system does not support factory reset. Reinstall AnduinOS and choose the Btrfs filesystem to enable it."
            ),
        )

    def _open_flatseal(self) -> None:
        if flatpak_installed(FLATSEAL_APP_ID):
            self._launch(["flatpak", "run", FLATSEAL_APP_ID])
            return
        if package_installed("flatseal"):
            self._launch(["com.github.tchx84.Flatseal"])
            return

        if self._flatseal_window is not None:
            self._flatseal_window.present()
            return

        window = Adw.Window(
            transient_for=self,
            modal=True,
            title=_("Permission Settings"),
            default_width=560,
            default_height=360,
        )
        apply_glass_window(window)
        self._flatseal_window = window
        window.connect("close-request", self._flatseal_window_closed)

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        window.set_content(toolbar)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        page.set_margin_top(24)
        page.set_margin_bottom(24)
        page.set_margin_start(24)
        page.set_margin_end(24)
        toolbar.set_content(page)

        group = Adw.PreferencesGroup(
            title=_("Flatseal"),
            description=_(
                "Review and control what files, devices, network connections, "
                "and services Flatpak applications can access."
            ),
        )
        install_row = Adw.ActionRow(
            title=_("Install Flatseal"),
            subtitle=_(
                "Administrator authentication is required when installation starts"
            ),
        )
        install_row.add_prefix(Gtk.Image.new_from_icon_name("security-high-symbolic"))
        group.add(install_row)
        page.append(group)

        status_label = Gtk.Label(xalign=0, wrap=True)
        status_label.add_css_class("dim-label")
        page.append(status_label)

        progress = Gtk.ProgressBar()
        progress.set_visible(False)
        page.append(progress)

        expander = Gtk.Expander(label=_("Advanced Output"))
        expander.set_hexpand(True)
        output_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            min_content_height=180,
        )
        output_scroll.set_overlay_scrolling(False)
        output = Gtk.TextView(
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
        )
        output.add_css_class("card")
        output_scroll.set_child(output)
        expander.set_child(output_scroll)

        def advanced_output_toggled(row: Gtk.Expander, _parameter) -> None:
            window.set_default_size(
                680 if row.get_expanded() else 560,
                560 if row.get_expanded() else 360,
            )

        expander.connect("notify::expanded", advanced_output_toggled)
        page.append(expander)

        spacer = Gtk.Box()
        spacer.set_vexpand(True)
        page.append(spacer)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda _button: window.close())
        start = Gtk.Button(label=_("Start"))
        start.add_css_class("suggested-action")
        state = {"installed": False}

        def start_clicked(_button: Gtk.Button) -> None:
            if state["installed"]:
                window.close()
                self._launch(["com.github.tchx84.Flatseal"])
                return
            self._install_flatseal(
                window,
                start,
                cancel,
                status_label,
                progress,
                output,
                state,
            )

        start.connect("clicked", start_clicked)
        buttons.append(cancel)
        buttons.append(start)
        page.append(buttons)
        window.present()

    def _flatseal_window_closed(self, _window: Adw.Window) -> bool:
        self._flatseal_window = None
        return False

    def _install_flatseal(
        self,
        window: Adw.Window,
        start: Gtk.Button,
        cancel: Gtk.Button,
        status_label: Gtk.Label,
        progress: Gtk.ProgressBar,
        output: Gtk.TextView,
        state: dict[str, bool],
    ) -> None:
        start.set_sensitive(False)
        cancel.set_sensitive(False)
        window.set_deletable(False)
        start.set_label(_("Installing…"))
        status_label.set_label(_("Downloading and installing Flatseal…"))
        progress.set_visible(True)
        progress.pulse()
        buffer = output.get_buffer()
        buffer.set_text(
            _("Preparing Flatseal installation…") + "\n\n"
        )

        def pulse() -> bool:
            if progress.get_visible():
                progress.pulse()
                return GLib.SOURCE_CONTINUE
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(100, pulse)

        def completed() -> None:
            progress.set_visible(False)
            window.set_deletable(True)
            state["installed"] = True
            status_label.set_label(_("✓ Flatseal is ready."))
            self._append_package_output(
                buffer,
                output,
                "\n" + _("✓ Installation completed successfully.") + "\n",
            )
            start.set_label(_("Open Flatseal"))
            start.set_sensitive(True)
            cancel.set_label(_("Close"))
            cancel.set_sensitive(True)
            self._rebuild_categories()
            self.toast_overlay.add_toast(Adw.Toast.new(_("Flatseal installed")))

        def failed(message: str) -> None:
            progress.set_visible(False)
            window.set_deletable(True)
            status_label.set_label(
                _("✗ Installation failed. Review Advanced Output.")
            )
            self._append_package_output(
                buffer,
                output,
                "\n" + _("✗ Operation failed: ") + message + "\n",
            )
            start.set_label(_("Retry"))
            start.set_sensitive(True)
            cancel.set_sensitive(True)

        self._run_streaming_package_change(
            "flatseal", buffer, output, completed, failed
        )

    def _open_bash_predictions(self) -> None:
        from .prediction_settings import PredictionSettingsWindow
        if self._prediction_window is None:
            self._prediction_window = PredictionSettingsWindow(self)
            def closed(_window):
                self._prediction_window = None
                return False
            self._prediction_window.connect("close-request", closed)
        self._prediction_window.present()

    def _open_wireless_region(self) -> None:
        from .wireless_region import create_wireless_region_window
        if self._wireless_region_window is None:
            self._wireless_region_window = create_wireless_region_window(self)
            def closed(_window):
                self._wireless_region_window = None
                return False
            self._wireless_region_window.connect("close-request", closed)
        else:
            self._wireless_region_window.refresh()
        self._wireless_region_window.present()

    def _open_gaming(self) -> None:
        from .gaming import create_gaming_window
        if self._gaming_window is None:
            self._gaming_window = create_gaming_window(self)
            def closed(_window):
                self._gaming_window = None
                return False
            self._gaming_window.connect("close-request", closed)
        else:
            self._gaming_window.refresh()
        self._gaming_window.present()

    def _open_voice_typing(self) -> None:
        if package_installed(VOICE_TYPING_PACKAGE):
            self._launch(["anduinos-whisper-gtk"])
            return
        if self._voice_install_window is not None:
            self._voice_install_window.present()
            return

        window = Adw.Window(
            transient_for=self,
            modal=True,
            title=_("Install Voice Typing"),
            default_width=580,
            default_height=430,
        )
        apply_glass_window(window)
        self._voice_install_window = window
        window.connect("close-request", self._voice_install_window_closed)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        window.set_content(toolbar)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        page.set_margin_top(24)
        page.set_margin_bottom(24)
        page.set_margin_start(24)
        page.set_margin_end(24)
        toolbar.set_content(page)

        group = Adw.PreferencesGroup(
            title=_("Offline Voice Typing"),
            description=_(
                "Press Super + H to dictate into browsers, editors, messages, "
                "terminals, and other applications. Audio stays on this computer."
            ),
        )
        privacy = Adw.ActionRow(
            title=_("Private by default"),
            subtitle=_("Speech is recognized locally with whisper.cpp"),
        )
        privacy.add_prefix(Gtk.Image.new_from_icon_name("security-high-symbolic"))
        group.add(privacy)
        download = Adw.ActionRow(
            title=_("About 180 MB to download"),
            subtitle=_(
                "Includes the multilingual Base model; optional models are available later"
            ),
        )
        download.add_prefix(Gtk.Image.new_from_icon_name("folder-download-symbolic"))
        group.add(download)
        page.append(group)

        status_label = Gtk.Label(
            label=_(
                "Administrator authentication is required when installation starts."
            ),
            xalign=0,
            wrap=True,
        )
        status_label.add_css_class("dim-label")
        page.append(status_label)
        progress = Gtk.ProgressBar()
        progress.set_visible(False)
        page.append(progress)

        expander = Gtk.Expander(label=_("Advanced Output"))
        output_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            min_content_height=170,
        )
        output = Gtk.TextView(
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
        )
        output.add_css_class("card")
        output_scroll.set_child(output)
        expander.set_child(output_scroll)

        def advanced_output_toggled(row: Gtk.Expander, _parameter) -> None:
            window.set_default_size(
                700 if row.get_expanded() else 580,
                620 if row.get_expanded() else 430,
            )

        expander.connect("notify::expanded", advanced_output_toggled)
        page.append(expander)
        spacer = Gtk.Box()
        spacer.set_vexpand(True)
        page.append(spacer)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda _button: window.close())
        install = Gtk.Button(label=_("Install"))
        install.add_css_class("suggested-action")
        install.connect(
            "clicked",
            lambda button: (
                self._launch(["anduinos-whisper-gtk"])
                if package_installed(VOICE_TYPING_PACKAGE)
                else self._install_voice_typing(
                    window,
                    button,
                    cancel,
                    status_label,
                    progress,
                    expander,
                    output,
                )
            ),
        )
        buttons.append(cancel)
        buttons.append(install)
        page.append(buttons)
        window.present()

    def _voice_install_window_closed(self, _window: Adw.Window) -> bool:
        self._voice_install_window = None
        return False

    def _install_voice_typing(
        self,
        window: Adw.Window,
        install: Gtk.Button,
        cancel: Gtk.Button,
        status_label: Gtk.Label,
        progress: Gtk.ProgressBar,
        expander: Gtk.Expander,
        output: Gtk.TextView,
    ) -> None:
        install.set_label(_("Installing…"))
        install.set_sensitive(False)
        cancel.set_sensitive(False)
        window.set_deletable(False)
        status_label.set_label(
            _("Downloading the local engine and multilingual speech model…")
        )
        progress.set_visible(True)
        progress.pulse()
        expander.set_expanded(True)
        buffer = output.get_buffer()
        buffer.set_text(_("Preparing Voice Typing installation…") + "\n\n")

        def pulse() -> bool:
            if progress.get_visible():
                progress.pulse()
                return GLib.SOURCE_CONTINUE
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(100, pulse)

        def completed() -> None:
            progress.set_visible(False)
            window.set_deletable(True)
            self._append_package_output(
                buffer,
                output,
                "\n" + _("✓ Installation completed successfully.") + "\n",
            )
            shell_settings = Gio.Settings.new("org.gnome.shell")
            extension_uuid = "voice-typing@anduinos.com"
            enabled_extensions = shell_settings.get_strv("enabled-extensions")
            if extension_uuid not in enabled_extensions:
                shell_settings.set_strv(
                    "enabled-extensions", [*enabled_extensions, extension_uuid]
                )
            disabled_extensions = shell_settings.get_strv("disabled-extensions")
            if extension_uuid in disabled_extensions:
                shell_settings.set_strv(
                    "disabled-extensions",
                    [item for item in disabled_extensions if item != extension_uuid],
                )
            try:
                subprocess.run(
                    ["gnome-extensions", "enable", "--quiet", extension_uuid],
                    check=False,
                    timeout=3,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
            status_label.set_label(
                _(
                    "✓ Installed. Sign out and back in once, then press "
                    "Super + H to start Voice Typing."
                )
            )
            install.set_label(_("Open Settings"))
            install.set_sensitive(True)
            cancel.set_label(_("Close"))
            cancel.set_sensitive(True)
            self._rebuild_categories()
            self.toast_overlay.add_toast(
                Adw.Toast.new(_("Voice Typing installed — sign out to finish"))
            )

        def failed(message: str) -> None:
            progress.set_visible(False)
            window.set_deletable(True)
            status_label.set_label(
                _("✗ Installation failed. Review Advanced Output.")
            )
            self._append_package_output(
                buffer,
                output,
                "\n" + _("✗ Operation failed: ") + message + "\n",
            )
            install.set_label(_("Retry"))
            install.set_sensitive(True)
            cancel.set_sensitive(True)

        self._run_streaming_package_change(
            VOICE_TYPING_PACKAGE, buffer, output, completed, failed
        )

    def _show_ai_settings(self) -> None:
        if self._ai_window is not None:
            self._ai_window.present()
            return

        installed = package_installed(WHY_AI_PACKAGE)
        window = Adw.Window(
            transient_for=self,
            modal=True,
            title=_("On-device AI"),
            default_width=560,
            default_height=360,
        )
        apply_glass_window(window)
        self._ai_window = window
        window.connect("close-request", self._ai_window_closed)

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        window.set_content(toolbar)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        page.set_margin_top(24)
        page.set_margin_bottom(24)
        page.set_margin_start(24)
        page.set_margin_end(24)
        toolbar.set_content(page)

        group = Adw.PreferencesGroup(
            title=_("Why AI"),
            description=_(
                "Run the Why AI assistant locally. Enabling downloads about 3.1 GB; "
                "turning it off removes the local Why AI package."
            ),
        )
        toggle = Adw.SwitchRow(
            title=_("Install on-device AI"),
            subtitle=_("Install or remove the local Why AI package (about 3.1 GB)"),
        )
        toggle.set_active(installed)
        group.add(toggle)
        page.append(group)

        status_label = Gtk.Label(xalign=0, wrap=True)
        status_label.add_css_class("dim-label")
        page.append(status_label)

        progress = Gtk.ProgressBar()
        progress.set_visible(False)
        page.append(progress)

        expander = Gtk.Expander(label=_("Advanced Output"))
        expander.set_hexpand(True)
        output_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            min_content_height=180,
        )
        output_scroll.set_overlay_scrolling(False)
        output = Gtk.TextView(
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
        )
        output.add_css_class("card")
        output_scroll.set_child(output)
        expander.set_child(output_scroll)

        def advanced_output_toggled(row: Gtk.Expander, _parameter) -> None:
            window.set_default_size(
                680 if row.get_expanded() else 560,
                560 if row.get_expanded() else 360,
            )

        expander.connect("notify::expanded", advanced_output_toggled)
        page.append(expander)

        spacer = Gtk.Box()
        spacer.set_vexpand(True)
        page.append(spacer)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda _button: window.close())
        apply = Gtk.Button(label=_("Apply"))
        apply.add_css_class("suggested-action")
        apply.set_sensitive(False)
        def toggle_changed(row: Adw.SwitchRow, _parameter) -> None:
            apply.set_label(_("Apply"))
            apply.set_sensitive(row.get_active() != installed)

        toggle.connect("notify::active", toggle_changed)
        apply.connect(
            "clicked",
            lambda button: self._apply_ai_setting(
                window,
                toggle,
                button,
                cancel,
                status_label,
                progress,
                expander,
                output,
            ),
        )
        buttons.append(cancel)
        buttons.append(apply)
        page.append(buttons)
        window.present()

    def _ai_window_closed(self, _window: Adw.Window) -> bool:
        self._ai_window = None
        return False

    def _apply_ai_setting(
        self,
        window: Adw.Window,
        toggle: Adw.SwitchRow,
        apply: Gtk.Button,
        cancel: Gtk.Button,
        status_label: Gtk.Label,
        progress: Gtk.ProgressBar,
        expander: Gtk.Expander,
        output: Gtk.TextView,
    ) -> None:
        enabled = toggle.get_active()
        apply.set_sensitive(False)
        cancel.set_sensitive(False)
        toggle.set_sensitive(False)
        window.set_deletable(False)
        apply.set_label(_("Applying…"))
        status_label.set_label(
            _("Downloading and installing Why AI (about 3.1 GB)… This may take about 10 minutes.")
            if enabled
            else _("Removing the local Why AI package…")
        )
        progress.set_visible(True)
        progress.pulse()
        expander.set_expanded(True)
        package = WHY_AI_PACKAGE if enabled else WHY_PLACEHOLDER_PACKAGE
        buffer = output.get_buffer()
        buffer.set_text(_("Preparing package operation…") + "\n\n")

        def pulse() -> bool:
            if progress.get_visible():
                progress.pulse()
                return GLib.SOURCE_CONTINUE
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(100, pulse)

        def completed() -> None:
            progress.set_visible(False)
            window.set_deletable(True)
            status_label.set_label(
                _("✓ On-device AI is ready.")
                if enabled
                else _("✓ Local Why AI package removed.")
            )
            self._append_package_output(
                buffer,
                output,
                "\n"
                + (_("✓ Installation completed successfully.") if enabled else _("✓ Change completed successfully."))
                + "\n",
            )
            apply.set_visible(False)
            cancel.set_label(_("Close"))
            cancel.set_sensitive(True)
            self._rebuild_categories()
            self.toast_overlay.add_toast(
                Adw.Toast.new(
                    _("On-device AI enabled")
                    if enabled
                    else _("Local Why AI removed")
                )
            )

        def failed(message: str) -> None:
            progress.set_visible(False)
            window.set_deletable(True)
            toggle.set_sensitive(True)
            status_label.set_label(_("✗ Package operation failed. Review Advanced Output."))
            self._append_package_output(
                buffer,
                output,
                "\n" + _("✗ Operation failed: ") + message + "\n",
            )
            apply.set_label(_("Retry"))
            apply.set_sensitive(True)
            cancel.set_sensitive(True)

        self._run_streaming_package_change(
            package, buffer, output, completed, failed
        )

    @staticmethod
    def _append_package_output(
        buffer: Gtk.TextBuffer, output: Gtk.TextView, text: str
    ) -> bool:
        buffer.insert(buffer.get_end_iter(), text)
        if buffer.get_char_count() > 200000:
            buffer.delete(buffer.get_start_iter(), buffer.get_iter_at_offset(buffer.get_char_count() - 150000))
        mark = buffer.create_mark(None, buffer.get_end_iter(), False)
        output.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)
        return GLib.SOURCE_REMOVE

    def _run_streaming_package_change(
        self,
        package: str,
        buffer: Gtk.TextBuffer,
        output: Gtk.TextView,
        success: Callable[[], None],
        failure: Callable[[str], None],
    ) -> None:
        arguments = [
            "/usr/bin/pkexec",
            "/usr/bin/apt-get",
            "install",
            "--yes",
            package,
        ]
        self._run_streaming_commands(
            [arguments], buffer, output, success, failure
        )

    def _run_streaming_commands(
        self,
        commands: list[list[str]],
        buffer: Gtk.TextBuffer,
        output: Gtk.TextView,
        success: Callable[[], None],
        failure: Callable[[str], None],
    ) -> None:

        def worker() -> None:
            try:
                for arguments in commands:
                    GLib.idle_add(
                        self._append_package_output,
                        buffer,
                        output,
                        "$ " + " ".join(arguments) + "\n",
                    )
                    process = subprocess.Popen(
                        arguments,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1,
                    )
                    if process.stdout is not None:
                        for line in iter(process.stdout.readline, ""):
                            GLib.idle_add(
                                self._append_package_output, buffer, output, line
                            )
                        process.stdout.close()
                    return_code = process.wait()
                    if return_code != 0:
                        GLib.idle_add(
                            failure,
                            _("Authentication was cancelled.")
                            if return_code == 126 and Path(arguments[0]).name == "pkexec"
                            else _("{command} exited with status {status}").format(
                                command=Path(arguments[0]).name,
                                status=return_code,
                            ),
                        )
                        return
                    GLib.idle_add(
                        self._append_package_output, buffer, output, "\n"
                    )
                GLib.idle_add(success)
            except Exception as error:
                GLib.idle_add(failure, str(error))

        threading.Thread(target=worker, daemon=True).start()


class ControlPanelApplication(Adw.Application):
    def __init__(self, *, bypass_payment: bool = False):
        self._bypass_payment = bool(bypass_payment)
        flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        if self._bypass_payment:
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(
            application_id=APP_ID,
            flags=flags,
        )
        self._suppress_startup_prompt = False
        self.add_main_option(
            "topic",
            ord("t"),
            GLib.OptionFlags.NONE,
            GLib.OptionArg.STRING,
            _("Open a Control Panel topic"),
            _("TOPIC"),
        )
        self.add_main_option(
            "search",
            ord("s"),
            GLib.OptionFlags.NONE,
            GLib.OptionArg.STRING,
            _("Search Control Panel"),
            _("TERMS"),
        )
        self.add_main_option(
            "bypass-payment",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            _("Skip offline Pro license gating (respects GPL)"),
            None,
        )

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        about_anduinos = Gio.SimpleAction.new("about_anduinos", None)
        about_anduinos.connect("activate", self._open_about_anduinos)
        self.add_action(about_anduinos)
        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", self._show_about)
        self.add_action(about)

    def do_activate(self) -> None:
        existing = self.get_active_window()
        window = existing or ControlPanelWindow(self, bypass_payment=self._bypass_payment)
        window.present()
        if (
            existing is None
            and isinstance(window, ControlPanelWindow)
            and not self._suppress_startup_prompt
        ):
            window.maybe_prompt_bootloader_upgrade()

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        options = command_line.get_options_dict()
        topic_value = options.lookup_value("topic", GLib.VariantType.new("s"))
        search_value = options.lookup_value("search", GLib.VariantType.new("s"))

        self._suppress_startup_prompt = topic_value is not None
        try:
            self.activate()
        finally:
            self._suppress_startup_prompt = False
        window = self.get_active_window()
        if not isinstance(window, ControlPanelWindow):
            return 1

        if search_value is not None:
            window.search.set_text(search_value.unpack())
            window.search.grab_focus()

        if topic_value is not None:
            identifier = topic_value.unpack()
            if get_topic(identifier) is None:
                window.run_when_surface_ready(
                    lambda ident=identifier: window._show_error(
                        _("Setting not found"), ident
                    )
                )
                return 2
            window.run_when_surface_ready(
                lambda ident=identifier: window._activate_topic(ident)
            )
        return 0

    def _open_about_anduinos(self, _action: Gio.SimpleAction, _parameter) -> None:
        window = self.get_active_window()
        if isinstance(window, ControlPanelWindow):
            window._launch(["aosver"])
            return
        try:
            Gio.Subprocess.new(["aosver"], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            pass

    def _show_about(self, _action: Gio.SimpleAction, _parameter) -> None:
        dialog = Adw.AboutDialog()
        dialog.set_application_name(_("AnduinOS Control Panel"))
        dialog.set_application_icon(APP_ID)
        dialog.set_developer_name(_("AnduinOS Team"))
        dialog.set_version(__version__)
        dialog.set_comments(_("Find and manage AnduinOS system settings."))
        dialog.set_website("https://www.anduinos.com")
        dialog.set_issue_url(
            "https://github.com/AiursoftWeb/AnduinOS-Packages/issues"
        )
        dialog.set_license_type(Gtk.License.GPL_3_0)
        dialog.set_copyright("© 2026 AnduinOS Team")
        dialog.present(self.get_active_window())


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv if argv is None else argv)
    bypass_payment = "--bypass-payment" in raw_argv[1:]
    if bypass_payment:
        _emit_bypass_payment_notice()
        raw_argv = [raw_argv[0], *[a for a in raw_argv[1:] if a != "--bypass-payment"]]
    Adw.init()
    return ControlPanelApplication(bypass_payment=bypass_payment).run(raw_argv)
