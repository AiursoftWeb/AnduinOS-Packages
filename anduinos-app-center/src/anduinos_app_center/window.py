"""AnduinOS App Center main GTK4/Libadwaita window and application lifecycle."""

from __future__ import annotations

import argparse
import os
import pathlib
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from . import APP_ID, APP_NAME, __version__, resolve_package_version
from .charts_page import ChartsPageBuilder
from .detail_drawer import DetailDrawerController
from .discover import DiscoverFeedBuilder
from .engine import StoreEngine
from .flathub_source_dialog import FlathubSourceDialog
from .i18n import _
from .installed_page import InstalledPageBuilder
from .models import (
    CURATED_COLLECTIONS,
    AppEntry,
    ExerunnerMatch,
    LiveDiscoverFeeds,
    SystemAppItem,
    SystemUpdateSnapshot,
    SystemUpgradeProgress,
    format_count,
)
from .integrations import SystemUpgradeClient
from .queue_dialog import DownloadQueueDialog
from .showcase_page import ShowcasePageBuilder
from .system_apps_page import SystemAppsPageBuilder
from .updates_page import UpdatesPageBuilder
from .theme import apply_store_theme, set_window_category_tint
from .transactions import FlatpakTask, FlatpakTransactionQueue, parse_incoming_target
from .widgets import (
    CATEGORIES,
    attach_card_activation,
    ellipsize_label,
    make_brand_emblem,
)


def build_about_dialog(*, version: str | None = None) -> Adw.AboutDialog:
    """Build the standard Libadwaita About dialog matching AnduinOS Control Panel."""
    dialog = Adw.AboutDialog()
    dialog.set_application_name(_(APP_NAME))
    dialog.set_application_icon(APP_ID)
    dialog.set_developer_name(_("AnduinOS Team"))
    dialog.set_version(version if version else resolve_package_version())
    dialog.set_comments(_("Discover, install, and manage applications on AnduinOS."))
    dialog.set_website("https://www.anduinos.com")
    dialog.set_issue_url("https://github.com/AiursoftWeb/AnduinOS-Packages/issues")
    dialog.set_license_type(Gtk.License.GPL_3_0)
    dialog.set_copyright("© 2026 AnduinOS Team")
    return dialog


class StoreWindow(Adw.ApplicationWindow):
    """Main Glass Card v1.3 Airy window for AnduinOS App Center."""

    def __init__(
        self,
        app: Adw.Application,
        *,
        engine: StoreEngine | None = None,
        tx_queue: FlatpakTransactionQueue | None = None,
        auto_load: bool = True,
        initial_page: str = "discover",
        initial_target: str | None = None,
        initial_search: str | None = None,
        initial_notice: str | None = None,
    ) -> None:
        super().__init__(
            application=app,
            title=_(APP_NAME),
            default_width=1320,
            default_height=860,
        )
        self.set_size_request(780, 560)

        self.engine = engine or StoreEngine()
        self._owns_engine = engine is None
        self.companions = self.engine.probe_companions()

        self.tx_queue = tx_queue or FlatpakTransactionQueue(
            on_progress=lambda t: GLib.idle_add(self._on_tx_progress, t),
            on_state_change=lambda t: GLib.idle_add(self._on_tx_state_change, t),
            on_queue_change=lambda: GLib.idle_add(self._on_tx_queue_change),
        )
        if tx_queue is not None:
            # Bind UI callbacks onto injected queue as well (e.g. deterministic GUI tests)
            tx_queue._on_progress = lambda t: GLib.idle_add(self._on_tx_progress, t)
            tx_queue._on_state_change = lambda t: GLib.idle_add(self._on_tx_state_change, t)
            tx_queue._on_queue_change = lambda: GLib.idle_add(self._on_tx_queue_change)

        self._sync_theme = apply_store_theme(self)

        self.current_nav: str = initial_page
        if self.current_nav == "system_apps" and not self.companions.apt_apps_manager:
            self.current_nav = "discover"
        if self.current_nav == "updates" and not self.companions.system_updater:
            self.current_nav = "installed"
        self.active_tint: str | None = None
        self._nav_rows: dict[str, Gtk.ListBoxRow] = {}
        self._row_keys: dict[Gtk.ListBoxRow, str] = {}
        self._syncing_nav_selection: bool = False
        self._search_timer: int = 0
        self._destroyed: bool = False
        self._catalog_loaded: bool = False
        self._syncing_appstream: bool = False
        self._appstream_sync_attempted: bool = False
        self._appstream_sync_error: str = ""
        self._checking_updates: bool = False
        self._updates_checked: bool = False
        self._flatpak_updates_error: bool = False
        self._system_updates: SystemUpdateSnapshot | None = None
        self._system_updates_loading: bool = False
        self._system_updates_error: bool = False
        self._system_updates_loaded_at: float = 0.0
        self._system_upgrade_progress: SystemUpgradeProgress = SystemUpgradeProgress()
        self._active_sys_client: SystemUpgradeClient | None = None
        self._toggling_unattended: bool = False
        self._system_apps: list[SystemAppItem] | None = None
        self._system_apps_loading: bool = False
        self._system_apps_error: bool = False
        self._system_apps_loaded_at: float = 0.0
        self._pending_target: str | None = initial_target
        self._pending_search: str | None = initial_search
        self._pending_notice: str | None = initial_notice
        self._confirm_dialog: Adw.AlertDialog | None = None
        self._queue_dialog: DownloadQueueDialog | None = None
        self._active_toast: Adw.Toast | None = None
        self._progress_pills: dict[str, list[Gtk.Label]] = {}
        self._active_chart_key: str = "popular"
        self._loading_charts: set[str] = set()
        self._errored_charts: set[str] = set()

        self.discover_builder = DiscoverFeedBuilder(
            self.engine,
            on_open_app=self.open_app_detail,
            on_quick_action=self._on_quick_action,
            on_select_nav=self.select_nav,
            on_scroll_to_widget=self._scroll_to_widget,
            get_active_progress=self.tx_queue.get_progress,
            get_task_status=self.tx_queue.get_status,
        )

        self.showcase_builder = ShowcasePageBuilder(
            self.engine,
            on_open_app=self.open_app_detail,
            on_quick_action=self._on_quick_action,
            on_select_nav=self.select_nav,
            get_active_progress=self.tx_queue.get_progress,
            get_task_status=self.tx_queue.get_status,
            on_slide_changed=self._index_progress_pills,
        )

        self.charts_builder = ChartsPageBuilder(
            self.engine,
            on_open_app=self.open_app_detail,
            on_quick_action=self._on_quick_action,
            on_select_chart=self.select_chart,
            on_load_more=self.load_more_chart,
            get_active_progress=self.tx_queue.get_progress,
            get_task_status=self.tx_queue.get_status,
            is_chart_loading=lambda ck: ck in self._loading_charts,
            has_chart_error=lambda ck: ck in self._errored_charts,
        )

        self.installed_builder = InstalledPageBuilder(
            self.engine,
            on_open_app=self.open_app_detail,
            on_quick_action=self._on_quick_action,
            on_update_app=self._enqueue_update_app,
            on_check_updates=self.check_flatpak_updates_async,
            on_update_all=self.enqueue_update_all_flatpaks,
            get_active_progress=self.tx_queue.get_progress,
            get_task_status=self.tx_queue.get_status,
            is_update_all_active=lambda: self.tx_queue.is_update_all_active,
            is_checking_updates=lambda: self._checking_updates,
            has_checked_updates=lambda: self._updates_checked,
            show_flatpak_updates_card=not self.companions.system_updater,
            show_system_apps_card=self.companions.apt_apps_manager,
            on_open_system_apps=lambda: self.select_nav("system_apps"),
        )

        self.system_apps_builder = SystemAppsPageBuilder(
            on_open_manager=self.open_system_apps_manager,
            on_inspect_app=self.inspect_system_app,
            on_refresh=lambda: self.load_system_apps_async(force=True),
            get_apps=lambda: self._system_apps,
            is_loading=lambda: self._system_apps_loading,
            has_error=lambda: self._system_apps_error,
        )

        self.updates_builder = UpdatesPageBuilder(
            self.engine,
            on_check_all=self.check_all_updates_async,
            on_upgrade_system=self.start_system_upgrade,
            on_cancel_system_upgrade=self.cancel_system_upgrade,
            on_toggle_unattended=self.toggle_unattended_updates_async,
            on_request_reboot=self.confirm_and_reboot,
            on_open_app=self.open_app_detail,
            on_update_app=self._enqueue_update_app,
            on_update_all_flatpaks=self.enqueue_update_all_flatpaks,
            get_system_status=lambda: self._system_updates,
            is_system_loading=lambda: self._system_updates_loading,
            has_system_error=lambda: self._system_updates_error,
            get_system_progress=lambda: self._system_upgrade_progress,
            is_toggling_unattended=lambda: self._toggling_unattended,
            get_active_flatpak_progress=self.tx_queue.get_progress,
            get_flatpak_task_status=self.tx_queue.get_status,
            is_flatpak_update_all_active=lambda: self.tx_queue.is_update_all_active,
            is_checking_flatpaks=lambda: self._checking_updates,
            has_checked_flatpaks=lambda: self._updates_checked,
            has_flatpak_error=lambda: self._flatpak_updates_error,
        )

        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        # Outer 248px Frosted Airy Sidebar Split
        self.left_split = Adw.OverlaySplitView(
            min_sidebar_width=242,
            max_sidebar_width=264,
            sidebar_width_fraction=0.19,
        )
        self.left_split.connect("notify::collapsed", lambda *_a: self._sync_task_pill())
        self.toast_overlay.set_child(self.left_split)
        self.left_split.set_sidebar(self._build_sidebar())

        # Inner 590px Right-Side Glass Detail Drawer Split
        self.drawer_split = Adw.OverlaySplitView()
        self.drawer_split.set_sidebar_position(Gtk.PackType.END)
        self.drawer_split.set_collapsed(True)
        self.drawer_split.set_show_sidebar(False)
        self.drawer_split.set_min_sidebar_width(540)
        self.drawer_split.set_max_sidebar_width(600)
        self.drawer_split.set_content(self._build_main_area())

        self.drawer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.drawer_box.add_css_class("drawer-glass-pane")
        self.drawer_split.set_sidebar(self.drawer_box)
        self.left_split.set_content(self.drawer_split)

        self.detail_drawer = DetailDrawerController(
            self,
            self.engine,
            self.drawer_split,
            self.drawer_box,
            on_action=self._on_drawer_action,
            get_active_progress=self.tx_queue.get_progress,
            get_task_status=self.tx_queue.get_status,
        )

        # Responsive narrow-window breakpoint collapses sidebar and exposes toggle button
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 840sp"))
        bp.add_setter(self.left_split, "collapsed", True)
        bp.add_setter(self._sidebar_toggle, "visible", True)
        bp.add_setter(self._header_bar, "show-start-title-buttons", True)
        self.add_breakpoint(bp)

        key_ctrl = Gtk.EventControllerKey.new()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

        self.connect("close-request", self._on_close_request)
        self.connect("destroy", self._on_destroy)

        if auto_load:
            self._load_catalog_async()
        else:
            self.refresh_from_loaded_catalog(fetch_live=False)

    def _on_close_request(self, *_args: object) -> bool:
        if self._system_upgrade_progress.active and not self._system_upgrade_progress.cancellable:
            self.show_toast(_("Please wait until the system upgrade finishes."), timeout=4)
            return True
        if self._system_upgrade_progress.active and self._active_sys_client is not None:
            self._active_sys_client.cancel()
        return False

    def _on_destroy(self, *_args: object) -> None:
        self._destroyed = True
        app = self.get_application()
        if app is not None and getattr(app, "window", None) is self:
            app.window = None
        self.detail_drawer.mark_destroyed()
        self.updates_builder.stop_timers()
        if self._search_timer:
            GLib.source_remove(self._search_timer)
            self._search_timer = 0
        self.tx_queue.shutdown()
        if self._owns_engine:
            self.engine.close()

    def _on_key_pressed(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self.detail_drawer.active_lightbox is not None:
                self.detail_drawer.close_lightbox()
                return True
            if self.drawer_split.get_show_sidebar():
                self.close_app_detail()
                return True
            if self.search_entry.get_text():
                self.search_entry.set_text("")
                return True
        elif (state & Gdk.ModifierType.ALT_MASK) and keyval == Gdk.KEY_Left:
            if self.detail_drawer.is_open and self.detail_drawer.active_lightbox is None:
                if self.detail_drawer.go_back():
                    return True
        elif (state & Gdk.ModifierType.CONTROL_MASK) and keyval == Gdk.KEY_f:
            self.search_entry.grab_focus()
            return True
        return False

    # ── Sidebar Construction ────────────────────────────────────────────────
    def _build_sidebar(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.add_css_class("store-sidebar")
        outer.set_margin_top(6)
        outer.set_margin_bottom(14)
        outer.set_margin_start(12)
        outer.set_margin_end(12)

        # Host start-side window controls (macOS/left-side mode) cleanly with 0px overhead on right-side mode.
        self._start_controls_handle = Gtk.WindowHandle()
        self._start_controls_handle.add_css_class("store-sidebar-controls")
        self._start_controls = Gtk.WindowControls(side=Gtk.PackType.START)
        self._start_controls.set_halign(Gtk.Align.START)
        self._start_controls_handle.set_child(self._start_controls)

        def _sync_start_controls(*_args: object) -> None:
            has_controls = not self._start_controls.get_empty()
            self._start_controls_handle.set_visible(has_controls)

        self._start_controls.connect("notify::empty", _sync_start_controls)
        _sync_start_controls()
        outer.append(self._start_controls_handle)

        # Wrap brand header in WindowHandle so left sidebar header aligns cleanly with right HeaderBar
        self._brand_handle = Gtk.WindowHandle()
        brand = Gtk.Box(spacing=10)
        brand.set_margin_top(6)
        brand.set_margin_bottom(12)
        brand.set_margin_start(6)
        brand.append(make_brand_emblem(30))
        tb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        tb.set_valign(Gtk.Align.CENTER)
        tb.append(ellipsize_label(_(APP_NAME), css=["store-brand-title"]))
        tb.append(ellipsize_label(_("Flathub · AnduinOS"), css=["store-subtle"]))
        brand.append(tb)
        self._brand_handle.set_child(brand)
        outer.append(self._brand_handle)

        self.nav_list = Gtk.ListBox()
        self.nav_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.nav_list.set_activate_on_single_click(True)
        self.nav_list.add_css_class("navigation-sidebar")
        self.nav_list.add_css_class("store-nav-list")
        # Drive navigation strictly via `row-activated` (never `row-selected`), because GTK4
        # auto-emits `row-selected` on focus restore / AdwOverlaySplitView uncollapse on resize.
        self.nav_list.connect("row-activated", self._on_nav_row_activated)
        self.nav_list.connect("row-selected", self._on_nav_row_selected_guard)

        self._add_nav_row("discover", _("Discover"), "starred-symbolic")
        self._add_nav_row("charts", _("Top Charts"), "view-list-symbolic")

        self.installed_badge = Gtk.Label(label="0")
        self.installed_badge.set_valign(Gtk.Align.CENTER)
        self.installed_badge.set_halign(Gtk.Align.END)
        self.installed_badge.add_css_class("badge-tag-pill")
        self.installed_badge.add_css_class("store-nav-badge")
        self._add_nav_row("installed", _("Installed"), "folder-download-symbolic", badge=self.installed_badge)

        # Runtime-probed optional companion tabs (hidden completely when companions are not installed)
        self.updates_badge: Gtk.Label | None = None
        if self.companions.system_updater:
            self.updates_badge = Gtk.Label(label="")
            self.updates_badge.set_valign(Gtk.Align.CENTER)
            self.updates_badge.set_halign(Gtk.Align.END)
            self.updates_badge.add_css_class("badge-updates-alert")
            self.updates_badge.add_css_class("store-nav-badge")
            self.updates_badge.set_visible(False)
            self._add_nav_row(
                "updates",
                _("Updates"),
                "software-update-available-symbolic",
                badge=self.updates_badge,
            )
        if self.companions.apt_apps_manager:
            self._add_nav_row("system_apps", _("System Apps"), "applications-system-symbolic")

        # Categories header (non-selectable separator row inside navigation list)
        sep_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        div = Gtk.Box()
        div.add_css_class("store-sidebar-divider")
        sep_box.append(div)
        cat_hdr = ellipsize_label(_("CATEGORIES"), css=["store-nav-cat-hdr"])
        cat_hdr.set_margin_start(8)
        cat_hdr.set_margin_bottom(2)
        sep_box.append(cat_hdr)
        hdr_row = Gtk.ListBoxRow()
        hdr_row.set_selectable(False)
        hdr_row.set_activatable(False)
        hdr_row.set_child(sep_box)
        self.nav_list.append(hdr_row)

        for key, label, icon, _subtitle in CATEGORIES:
            self._add_nav_row(f"cat:{key}", _(label), icon)

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self.nav_list)
        outer.append(scroller)

        # Merged Bottom-Left Transaction Progress Pill (clickable to open Download Queue!)
        self.task_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.task_box.add_css_class("glass-card-interactive")
        self.task_box.set_margin_top(10)
        self.task_box.set_visible(False)
        self.task_box.set_tooltip_text(_("Click to open Download Queue"))
        ti = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        ti.set_margin_top(9)
        ti.set_margin_bottom(9)
        ti.set_margin_start(11)
        ti.set_margin_end(9)
        th = Gtk.Box(spacing=4)
        task_info_click = Gtk.Box(spacing=4)
        task_info_click.set_hexpand(True)
        attach_card_activation(task_info_click, self.open_download_queue)
        self.task_label = ellipsize_label(_("Working..."), css=["store-card-title"])
        self.task_label.set_hexpand(True)
        self.task_label.set_valign(Gtk.Align.CENTER)
        task_info_click.append(self.task_label)
        th.append(task_info_click)
        self.task_queue_btn = Gtk.Button(icon_name="view-list-symbolic")
        self.task_queue_btn.add_css_class("flat")
        self.task_queue_btn.set_tooltip_text(_("Open Download Queue"))
        self.task_queue_btn.connect("clicked", lambda _b: self.open_download_queue())
        th.append(self.task_queue_btn)
        self.task_cancel_btn = Gtk.Button(icon_name="process-stop-symbolic")
        self.task_cancel_btn.add_css_class("flat")
        self.task_cancel_btn.set_tooltip_text(_("Cancel active task"))
        self.task_cancel_btn.connect("clicked", lambda _b: self._on_cancel_active_task())
        th.append(self.task_cancel_btn)
        ti.append(th)
        bar_click = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        attach_card_activation(bar_click, self.open_download_queue)
        self.task_bar = Gtk.ProgressBar()
        bar_click.append(self.task_bar)
        self.task_sub_lbl = ellipsize_label("", css=["store-subtle"])
        bar_click.append(self.task_sub_lbl)
        ti.append(bar_click)
        self.task_box.append(ti)
        outer.append(self.task_box)

        self.footer_lbl = ellipsize_label(_("Flathub · AnduinOS"), css=["store-subtle"])
        self.footer_lbl.set_margin_top(10)
        self.footer_lbl.set_margin_start(6)
        outer.append(self.footer_lbl)

        self._sync_sidebar_selection(self.current_nav)
        return outer

    def _add_nav_row(
        self,
        key: str,
        label: str,
        icon_name: str,
        *,
        badge: Gtk.Widget | None = None,
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_focus_on_click(False)
        box = Gtk.Box(spacing=10)
        ic = Gtk.Image.new_from_icon_name(icon_name)
        ic.set_pixel_size(16)
        box.append(ic)
        lbl = ellipsize_label(label, css=["store-nav-label"])
        lbl.set_hexpand(True)
        lbl.set_valign(Gtk.Align.CENTER)
        box.append(lbl)
        if badge is not None:
            badge.set_valign(Gtk.Align.CENTER)
            badge.set_halign(Gtk.Align.END)
            box.append(badge)
        row.set_child(box)
        self.nav_list.append(row)
        self._nav_rows[key] = row
        self._row_keys[row] = key
        return row

    def _sync_sidebar_selection(self, key: str) -> None:
        self._syncing_nav_selection = True
        try:
            row = self._nav_rows.get(key)
            if row is not None:
                if self.nav_list.get_selected_row() is not row:
                    self.nav_list.select_row(row)
            elif not key.startswith("col:"):
                self.nav_list.unselect_all()
        finally:
            self._syncing_nav_selection = False

    def _clear_sidebar_selection(self) -> None:
        self._syncing_nav_selection = True
        try:
            self.nav_list.unselect_all()
        finally:
            self._syncing_nav_selection = False

    def _clear_sidebar_selection_if_searching(self) -> bool:
        if not self._destroyed and self.search_entry.get_text().strip():
            self._clear_sidebar_selection()
        return False

    def _on_nav_row_selected_guard(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        # Keep sidebar visually unselected if GTK4 focus restoration tries to select a row
        # (e.g. when un-collapsing the sidebar during a window resize while search is active).
        if self._syncing_nav_selection or row is None:
            return
        if self.search_entry.get_text().strip():
            GLib.idle_add(self._clear_sidebar_selection_if_searching)

    def _on_nav_row_activated(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if self._syncing_nav_selection or row is None:
            return
        key = self._row_keys.get(row)
        if key:
            self.select_nav(key)
            if self.left_split.get_collapsed():
                self.left_split.set_show_sidebar(False)

    # ── Main Area & HeaderBar ───────────────────────────────────────────────
    def _build_main_area(self) -> Gtk.Widget:
        tb = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        hb.set_show_start_title_buttons(False)
        hb.set_show_end_title_buttons(True)
        self._header_bar = hb

        self._sidebar_toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic")
        self._sidebar_toggle.set_tooltip_text(_("Toggle Sidebar"))
        self._sidebar_toggle.set_visible(False)
        self.left_split.bind_property(
            "show-sidebar",
            self._sidebar_toggle,
            "active",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )
        hb.pack_start(self._sidebar_toggle)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.add_css_class("spotlight-search")
        placeholder = (
            _("Search Flathub apps or Windows software...")
            if self.companions.exe_runner
            else _("Search Flathub apps...")
        )
        self.search_entry.set_placeholder_text(placeholder)
        self.search_entry.connect("search-changed", self._on_search_changed)
        hb.set_title_widget(self.search_entry)

        main_menu = Gio.Menu()
        main_menu.append(_("Flathub Software Source…"), "app.flathub-source")
        main_menu.append(_("About App Center"), "app.about")
        self.main_menu = main_menu
        self.menu_button = Gtk.MenuButton(
            icon_name="open-menu-symbolic",
            tooltip_text=_("Main Menu"),
        )
        self.menu_button.set_menu_model(main_menu)
        hb.pack_end(self.menu_button)

        tb.add_top_bar(hb)

        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_vexpand(True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1100)
        clamp.set_tightening_threshold(760)
        clamp.set_margin_top(12)
        clamp.set_margin_bottom(36)
        clamp.set_margin_start(20)
        clamp.set_margin_end(20)

        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=26)
        self.content_box.append(Gtk.Spinner(spinning=True, margin_top=90))
        clamp.set_child(self.content_box)
        self.scroll.set_child(clamp)
        tb.set_content(self.scroll)

        # Compact top progress strip shown ONLY when sidebar is collapsed (narrow window)
        # Placed under the HeaderBar so bottom Adw.Toasts never overlap progress or Cancel.
        self.narrow_task_box = Gtk.Box(spacing=10)
        self.narrow_task_box.add_css_class("glass-card-interactive")
        self.narrow_task_box.set_margin_top(4)
        self.narrow_task_box.set_margin_bottom(4)
        self.narrow_task_box.set_margin_start(14)
        self.narrow_task_box.set_margin_end(14)
        self.narrow_task_box.set_visible(False)

        ni = Gtk.Box(spacing=10)
        ni.set_margin_top(6)
        ni.set_margin_bottom(6)
        ni.set_margin_start(12)
        ni.set_margin_end(8)
        ni.set_hexpand(True)
        narrow_click = Gtk.Box(spacing=10)
        narrow_click.set_hexpand(True)
        attach_card_activation(narrow_click, self.open_download_queue)
        self.narrow_task_label = ellipsize_label(_("Working..."), css=["store-card-title"], max_chars=24)
        self.narrow_task_label.set_valign(Gtk.Align.CENTER)
        narrow_click.append(self.narrow_task_label)

        self.narrow_task_bar = Gtk.ProgressBar()
        self.narrow_task_bar.set_hexpand(True)
        self.narrow_task_bar.set_valign(Gtk.Align.CENTER)
        narrow_click.append(self.narrow_task_bar)

        self.narrow_task_sub_lbl = ellipsize_label("", css=["store-subtle"])
        self.narrow_task_sub_lbl.set_valign(Gtk.Align.CENTER)
        narrow_click.append(self.narrow_task_sub_lbl)
        ni.append(narrow_click)

        self.narrow_task_queue_btn = Gtk.Button(icon_name="view-list-symbolic")
        self.narrow_task_queue_btn.add_css_class("flat")
        self.narrow_task_queue_btn.set_tooltip_text(_("Open Download Queue"))
        self.narrow_task_queue_btn.connect("clicked", lambda _b: self.open_download_queue())
        ni.append(self.narrow_task_queue_btn)

        self.narrow_task_cancel_btn = Gtk.Button(icon_name="process-stop-symbolic")
        self.narrow_task_cancel_btn.add_css_class("flat")
        self.narrow_task_cancel_btn.set_tooltip_text(_("Cancel active task"))
        self.narrow_task_cancel_btn.connect("clicked", lambda _b: self._on_cancel_active_task())
        ni.append(self.narrow_task_cancel_btn)
        self.narrow_task_box.append(ni)
        tb.add_top_bar(self.narrow_task_box)
        return tb

    # ── Async Catalog & Live Feeds ──────────────────────────────────────────
    def _load_catalog_async(self) -> None:
        def _worker() -> None:
            count = self.engine.ensure_catalog()
            GLib.idle_add(self._on_catalog_ready, count)

        threading.Thread(target=_worker, daemon=True, name="store-catalog-load").start()

    def on_flathub_source_changed(self, _uri: str) -> None:
        """Refresh remotes and catalog after system Flathub mirror changes."""
        if self._destroyed:
            return
        try:
            self.engine.remotes = self.engine.flatpak_env.list_remotes(
                include_user=True, include_disabled=False
            )
        except Exception:
            pass
        active_task, _queued, _history = self.tx_queue.snapshot()
        if active_task is None:
            self._appstream_sync_attempted = False
            self._load_catalog_async()

    def _on_catalog_ready(self, _count: int) -> bool:
        if self._destroyed:
            return False
        self.refresh_from_loaded_catalog(fetch_live=True)
        return False

    def refresh_from_loaded_catalog(self, *, fetch_live: bool = True) -> None:
        """Render immediately from local catalog and optionally refresh live Flathub API v2 feeds."""
        self._catalog_loaded = True
        count = len(self.engine.apps)
        self.installed_badge.set_text(str(len(self.engine.installed_map)))
        self._sync_updates_badge()
        if (
            count == 0
            and fetch_live
            and self.engine.remotes
            and not self._syncing_appstream
            and not self._appstream_sync_attempted
        ):
            self._appstream_sync_attempted = True
            self.sync_appstream_async(rerender_now=False)

        if self._syncing_appstream:
            self.footer_lbl.set_text(_("Syncing Flathub catalog..."))
        elif self.engine.feeds.total_downloads > 0 and count > 0:
            self.footer_lbl.set_text(
                _("%(downloads)s downloads · %(verified)s verified")
                % {
                    "downloads": format_count(self.engine.feeds.total_downloads),
                    "verified": f"{self.engine.feeds.verified_apps:,}",
                }
            )
        else:
            self.footer_lbl.set_text(_("Flathub · %s apps") % f"{count:,}")
        self._render_current()
        if self._pending_notice:
            notice = self._pending_notice
            self._pending_notice = None
            self.show_system_app_notice(notice)
        if not self._syncing_appstream:
            self._flush_pending_requests()
        if fetch_live:
            if count > 0:
                self.engine.fetch_live_discover_async(
                    lambda feeds: GLib.idle_add(self._on_live_feeds_ready, feeds)
                )
            if self.companions.system_updater and self._system_updates is None:
                self.load_system_updates_async(force=True, rerender_now=(self.current_nav == "updates"))

    def _flush_pending_requests(self) -> None:
        if self._pending_target:
            pending = self._pending_target
            self._pending_target = None
            self.handle_incoming_target(pending)
        if self._pending_search:
            q = self._pending_search
            self._pending_search = None
            self.search_entry.set_text(q)
            self.run_search_now()

    def sync_appstream_async(self, *, rerender_now: bool = True) -> None:
        """Download Flatpak AppStream metadata in the background when the local catalog is empty."""
        if self._syncing_appstream:
            return
        self._syncing_appstream = True
        self._appstream_sync_error = ""
        self.footer_lbl.set_text(_("Syncing Flathub catalog..."))
        if rerender_now and not self.search_entry.get_text().strip():
            self._render_current()

        def _worker() -> None:
            count, ok, err = self.engine.sync_appstream_and_reload()
            GLib.idle_add(self._on_appstream_synced, count, ok, err)

        threading.Thread(target=_worker, daemon=True, name="store-appstream-sync").start()

    def _on_appstream_synced(self, count: int, ok: bool, err: str) -> bool:
        if self._destroyed:
            return False
        self._syncing_appstream = False
        if count > 0:
            self._appstream_sync_error = ""
            self.installed_badge.set_text(str(len(self.engine.installed_map)))
            self._sync_updates_badge()
            self.footer_lbl.set_text(_("Flathub · %s apps") % f"{count:,}")
            if self.search_entry.get_text().strip():
                self.run_search_now()
            elif not (self.current_nav == "updates" and self._system_upgrade_progress.active):
                self._rerender_preserving_scroll()
            self._flush_pending_requests()
            self.engine.fetch_live_discover_async(
                lambda feeds: GLib.idle_add(self._on_live_feeds_ready, feeds)
            )
            return False

        self._appstream_sync_error = err if not ok else ""
        self.footer_lbl.set_text(_("Flathub · %s apps") % "0")
        self._flush_pending_requests()
        if not self.search_entry.get_text().strip() and (
            self.current_nav in ("discover", "charts") or self.current_nav.startswith("cat:")
        ):
            self._render_current()
        return False

    def _build_empty_catalog_state(self) -> Gtk.Widget:
        """Render a calm Glass Card syncing / offline-retry / no-remote state when catalog is empty."""
        clamp = Adw.Clamp(maximum_size=540)
        clamp.set_margin_top(52)
        clamp.set_margin_bottom(24)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        card.add_css_class("glass-card")

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        inner.set_margin_top(34)
        inner.set_margin_bottom(34)
        inner.set_margin_start(32)
        inner.set_margin_end(32)

        if self._syncing_appstream:
            sp = Gtk.Spinner(spinning=True)
            sp.set_size_request(36, 36)
            sp.set_halign(Gtk.Align.CENTER)
            inner.append(sp)

            title = Gtk.Label(label=_("Setting up Flathub catalog..."))
            title.add_css_class("store-section-title")
            title.set_wrap(True)
            title.set_justify(Gtk.Justification.CENTER)
            inner.append(title)

            desc = Gtk.Label(
                label=_("Downloading the application catalog for the first time. This only happens once.")
            )
            desc.add_css_class("store-card-summary")
            desc.set_wrap(True)
            desc.set_justify(Gtk.Justification.CENTER)
            desc.set_max_width_chars(46)
            inner.append(desc)
        elif self.engine.remotes:
            ic = Gtk.Image.new_from_icon_name("network-offline-symbolic")
            ic.set_pixel_size(44)
            ic.add_css_class("store-subtle")
            ic.set_halign(Gtk.Align.CENTER)
            inner.append(ic)

            title = Gtk.Label(label=_("App Catalog Not Downloaded Yet"))
            title.add_css_class("store-section-title")
            title.set_wrap(True)
            title.set_justify(Gtk.Justification.CENTER)
            inner.append(title)

            desc = Gtk.Label(
                label=_("Connect to the internet and sync the catalog to browse and install Flathub apps.")
            )
            desc.add_css_class("store-card-summary")
            desc.set_wrap(True)
            desc.set_justify(Gtk.Justification.CENTER)
            desc.set_max_width_chars(46)
            inner.append(desc)

            if self._appstream_sync_error:
                err_lbl = Gtk.Label(label=self._appstream_sync_error)
                err_lbl.add_css_class("store-subtle")
                err_lbl.set_wrap(True)
                err_lbl.set_justify(Gtk.Justification.CENTER)
                err_lbl.set_max_width_chars(50)
                inner.append(err_lbl)

            sync_btn = Gtk.Button(label=_("Sync App Catalog"))
            sync_btn.add_css_class("btn-primary-pill")
            sync_btn.set_halign(Gtk.Align.CENTER)
            sync_btn.set_margin_top(6)
            sync_btn.connect("clicked", lambda _b: self.sync_appstream_async())
            inner.append(sync_btn)
        else:
            ic = Gtk.Image.new_from_icon_name("folder-download-symbolic")
            ic.set_pixel_size(44)
            ic.add_css_class("store-subtle")
            ic.set_halign(Gtk.Align.CENTER)
            inner.append(ic)

            title = Gtk.Label(label=_("No Flatpak Remotes Configured"))
            title.add_css_class("store-section-title")
            title.set_wrap(True)
            title.set_justify(Gtk.Justification.CENTER)
            inner.append(title)

            desc = Gtk.Label(
                label=_("Add a Flatpak remote such as Flathub to browse and install applications.")
            )
            desc.add_css_class("store-card-summary")
            desc.set_wrap(True)
            desc.set_justify(Gtk.Justification.CENTER)
            desc.set_max_width_chars(46)
            inner.append(desc)

        card.append(inner)
        clamp.set_child(card)
        return clamp

    def _on_live_feeds_ready(self, feeds: LiveDiscoverFeeds) -> bool:
        if self._destroyed:
            return False
        if feeds.total_downloads > 0:
            self.footer_lbl.set_text(
                _("%(downloads)s downloads · %(verified)s verified")
                % {
                    "downloads": format_count(feeds.total_downloads),
                    "verified": f"{feeds.verified_apps:,}",
                }
            )
        if self.current_nav == "discover" and not self.search_entry.get_text().strip():
            vpos = self.scroll.get_vadjustment().get_value()
            self._render_current()
            GLib.idle_add(self._restore_scroll_pos, vpos)
        return False

    def _restore_scroll_pos(self, vpos: float) -> bool:
        if not self._destroyed:
            self.scroll.get_vadjustment().set_value(vpos)
        return False

    # ── Navigation & Dynamic Category Tinting ───────────────────────────────
    def select_nav(self, key: str) -> None:
        if key == "system_apps" and not self.companions.apt_apps_manager:
            self.show_toast(_("System Apps Manager is not installed."))
            key = "discover"
        elif key == "updates" and not self.companions.system_updater:
            key = "installed"
        self.current_nav = key
        if not key.startswith("col:"):
            self._sync_sidebar_selection(key)
        if self.search_entry.get_text():
            self.search_entry.set_text("")

        cat_key = key.split(":", 1)[1] if key.startswith("cat:") else None
        if key.startswith("col:"):
            cid = key.split(":", 1)[1]
            col = next((c for c in CURATED_COLLECTIONS if c["id"] == cid), None)
            self.active_tint = set_window_category_tint(self, col["tint"] if col else None)
        else:
            self.active_tint = set_window_category_tint(self, cat_key)

        if key == "system_apps":
            stale = self._system_apps is None or (time.monotonic() - self._system_apps_loaded_at) > 5.0
            if stale:
                self.load_system_apps_async(force=True, rerender_now=False)
        elif key == "updates":
            stale = self._system_updates is None or (time.monotonic() - self._system_updates_loaded_at) > 5.0
            if stale and not self._system_upgrade_progress.active:
                self.load_system_updates_async(force=True, rerender_now=False)
        elif key == "charts":
            if self.engine.chart_loaded_pages.get(self._active_chart_key, 0) == 0:
                self._load_chart_page_async(self._active_chart_key, 1, rerender_now=False)

        self._render_current()
        self.scroll.get_vadjustment().set_value(0)

        if cat_key and cat_key not in self.engine.category_live_order:
            self.engine.fetch_category_live_async(
                cat_key,
                lambda ck, _apps: GLib.idle_add(self._on_category_live_ready, ck),
            )

    def _on_category_live_ready(self, cat_key: str) -> bool:
        if self._destroyed:
            return False
        if self.current_nav == f"cat:{cat_key}" and not self.search_entry.get_text().strip():
            self._render_current()
        return False

    def set_dark_mode(self, dark: bool) -> None:
        """Force dark or light color scheme (used by CLI flag and GUI tests)."""
        sm = Adw.StyleManager.get_default()
        sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT)
        self._sync_theme()

    def _scroll_to_widget(self, widget: Gtk.Widget) -> None:
        ok, rect = widget.compute_bounds(self.content_box)
        if ok:
            self.scroll.get_vadjustment().set_value(max(0.0, rect.origin.y - 8.0))

    # ── Spotlight Search (Local FTS5 + Optional EXE Runner Banner) ──────────
    def _on_search_changed(self, _entry: Gtk.SearchEntry) -> None:
        if self._search_timer:
            GLib.source_remove(self._search_timer)
        self._search_timer = GLib.timeout_add(110, self._run_search_callback)

    def _run_search_callback(self) -> bool:
        self._search_timer = 0
        self.run_search_now()
        return False

    def run_search_now(self) -> None:
        q = self.search_entry.get_text().strip()
        if not q:
            self._sync_sidebar_selection(self.current_nav)
            self._apply_tint_for_current_nav()
            self._render_current()
            return
        self._clear_sidebar_selection()
        self.active_tint = set_window_category_tint(self, None)
        exe_matches, apps = self.engine.search_apps(
            q,
            limit=48,
            include_windows_alternatives=self.companions.exe_runner,
        )
        self._clear_content()
        if self.companions.exe_runner and exe_matches:
            self.content_box.append(self._build_exe_banner(q, exe_matches))
        if not apps and not (self.companions.exe_runner and exe_matches):
            empty_desc = (
                _(
                    "Try another name or search a Windows app like Photoshop, Notepad++, CPU-Z, IDM, or 7-Zip."
                )
                if self.companions.exe_runner
                else _("Try a different search term or browse categories.")
            )
            self.content_box.append(
                Adw.StatusPage(
                    icon_name="edit-find-symbolic",
                    title=_("No matching Flathub apps"),
                    description=empty_desc,
                )
            )
        elif apps:
            heading = (
                _('1 result for "%(query)s"') % {"query": q}
                if len(apps) == 1
                else _('%(count)d results for "%(query)s"') % {"count": len(apps), "query": q}
            )
            self.content_box.append(
                self.discover_builder.build_3col_section(heading, apps)
            )
        self._index_progress_pills()

    def _apply_tint_for_current_nav(self) -> None:
        if self.current_nav.startswith("cat:"):
            self.active_tint = set_window_category_tint(self, self.current_nav.split(":", 1)[1])
        elif self.current_nav.startswith("col:"):
            cid = self.current_nav.split(":", 1)[1]
            col = next((c for c in CURATED_COLLECTIONS if c["id"] == cid), None)
            self.active_tint = set_window_category_tint(self, col["tint"] if col else None)
        else:
            self.active_tint = set_window_category_tint(self, None)

    def _build_exe_banner(self, query: str, matches: list[ExerunnerMatch]) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("exe-banner-card")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        inner.set_margin_top(14)
        inner.set_margin_bottom(14)
        inner.set_margin_start(16)
        inner.set_margin_end(16)

        hdr = Gtk.Box(spacing=8)
        hdr.append(Gtk.Image.new_from_icon_name("dialog-information-symbolic"))
        hdr.append(
            ellipsize_label(
                _('Looking for a Windows app matching "%s"?') % query,
                css=["store-card-title"],
            )
        )
        inner.append(hdr)

        for m in matches:
            row = Gtk.Box(spacing=10)
            app = self.engine.apps.get(m.app_id)
            app_label = app.name if app is not None else m.app_name
            desc = _("%(target)s → Native Linux app on Flathub: %(app)s") % {
                "target": m.target,
                "app": app_label,
            }
            lbl = ellipsize_label(desc, css=["store-muted"])
            lbl.set_hexpand(True)
            row.append(lbl)
            if app is not None:
                b = Gtk.Button(label=_("Inspect"))
                b.add_css_class("btn-get-soft")
                b.connect("clicked", lambda _b, a=app: self.open_app_detail(a))
                row.append(b)
            inner.append(row)

        card.append(inner)
        return card

    # ── Page Rendering ──────────────────────────────────────────────────────
    def _clear_content(self) -> None:
        self.updates_builder.stop_timers()
        self._progress_pills.clear()
        while c := self.content_box.get_first_child():
            self.content_box.remove(c)

    def _index_progress_pills(self) -> None:
        """Index visible card progress labels (`tx-prog:<app_id>`) for O(1) zero-rebuild ticks."""
        self._progress_pills.clear()

        def _walk(w: Gtk.Widget) -> None:
            if isinstance(w, Gtk.Label):
                name = w.get_name() or ""
                if name.startswith("tx-prog:"):
                    self._progress_pills.setdefault(name[8:], []).append(w)
            child = w.get_first_child()
            while child is not None:
                _walk(child)
                child = child.get_next_sibling()

        _walk(self.content_box)

    def _render_current(self) -> None:
        self._clear_content()
        if self.current_nav == "discover":
            if not self.engine.apps:
                self.content_box.append(self._build_empty_catalog_state())
            else:
                self.discover_builder.populate_discover(self.content_box)
        elif self.current_nav == "charts":
            if not self.engine.apps:
                self.content_box.append(self._build_empty_catalog_state())
            else:
                if (
                    self.engine.chart_loaded_pages.get(self._active_chart_key, 0) == 0
                    and self._active_chart_key not in self._loading_charts
                    and self._active_chart_key not in self._errored_charts
                ):
                    self._load_chart_page_async(self._active_chart_key, 1, rerender_now=False)
                self.charts_builder.populate(self.content_box, self._active_chart_key)
        elif self.current_nav == "installed":
            count = self.installed_builder.populate(self.content_box)
            self.installed_badge.set_text(str(count))
        elif self.current_nav.startswith("col:"):
            cid = self.current_nav.split(":", 1)[1]
            col = next((c for c in CURATED_COLLECTIONS if c["id"] == cid), None)
            if col is not None:
                self.showcase_builder.populate_collection(self.content_box, col)
            else:
                self.select_nav("discover")
        elif self.current_nav.startswith("cat:"):
            ck = self.current_nav.split(":", 1)[1]
            if not self.engine.apps:
                self.content_box.append(self._build_empty_catalog_state())
            else:
                apps = self.engine.get_category_apps(ck, limit=36)
                self.showcase_builder.populate_category(
                    self.content_box,
                    ck,
                    apps,
                    is_live_ranked=(ck in self.engine.category_live_order),
                )
        elif self.current_nav == "updates" and self.companions.system_updater:
            if (
                self._system_updates is None
                and not self._system_updates_loading
                and not self._system_updates_error
                and not self._system_upgrade_progress.active
            ):
                self.load_system_updates_async(force=True, rerender_now=False)
            self.updates_builder.populate(self.content_box)
            self._sync_updates_badge()
        elif self.current_nav == "system_apps" and self.companions.apt_apps_manager:
            if self._system_apps is None and not self._system_apps_loading and not self._system_apps_error:
                self.load_system_apps_async(force=True, rerender_now=False)
            self.system_apps_builder.populate(self.content_box)
        else:
            self.select_nav("discover")
            return
        self._index_progress_pills()

    # ── Top Charts Pagination (Step 13.5) ───────────────────────────────────
    def select_chart(self, chart_key: str) -> None:
        self._active_chart_key = chart_key
        self._errored_charts.discard(chart_key)
        if self.engine.chart_loaded_pages.get(chart_key, 0) == 0:
            self._load_chart_page_async(chart_key, 1, rerender_now=False)
        if self.current_nav == "charts" and not self.search_entry.get_text().strip():
            self._render_current()
            self.scroll.get_vadjustment().set_value(0)

    def load_more_chart(self, chart_key: str) -> None:
        next_page = self.engine.chart_loaded_pages.get(chart_key, 0) + 1
        self._load_chart_page_async(chart_key, next_page, rerender_now=True)

    def _load_chart_page_async(self, chart_key: str, page: int, *, rerender_now: bool = True) -> None:
        if chart_key in self._loading_charts:
            return
        self._loading_charts.add(chart_key)
        self._errored_charts.discard(chart_key)
        if rerender_now and self.current_nav == "charts" and not self.search_entry.get_text().strip():
            self._rerender_preserving_scroll()

        self.engine.fetch_chart_page_async(
            chart_key,
            page,
            lambda ck, pg, ok: GLib.idle_add(self._on_chart_page_ready, ck, pg, ok),
        )

    def _on_chart_page_ready(self, chart_key: str, _page: int, ok: bool) -> bool:
        if self._destroyed:
            return False
        self._loading_charts.discard(chart_key)
        if not ok:
            self._errored_charts.add(chart_key)
        if (
            self.current_nav == "charts"
            and self._active_chart_key == chart_key
            and not self.search_entry.get_text().strip()
        ):
            self._rerender_preserving_scroll()
        return False

    # ── System Apps Companion Integration (Step 13, zero APT imports) ──────
    def load_system_apps_async(self, *, force: bool = False, rerender_now: bool = True) -> None:
        if not self.companions.apt_apps_manager or self._system_apps_loading:
            return
        if not force and self._system_apps is not None:
            return
        self._system_apps_loading = True
        self._system_apps_error = False
        if rerender_now and self.current_nav == "system_apps" and not self.search_entry.get_text().strip():
            if self.system_apps_builder._grid_host is not None:
                self.system_apps_builder.set_loading_indicator(True)
            else:
                self._render_current()

        def _worker() -> None:
            items, ok = self.engine.fetch_system_apps()
            GLib.idle_add(self._on_system_apps_loaded, items, ok)

        threading.Thread(target=_worker, daemon=True, name="store-system-apps-load").start()

    def _on_system_apps_loaded(self, items: list[SystemAppItem], ok: bool) -> bool:
        if self._destroyed:
            return False
        self._system_apps_loading = False
        if ok:
            changed = items != self._system_apps
            self._system_apps = items
            self._system_apps_error = False
            self._system_apps_loaded_at = time.monotonic()
            if self.current_nav == "system_apps" and not self.search_entry.get_text().strip():
                if changed or self.system_apps_builder._grid_host is None:
                    self._render_current()
                else:
                    self.system_apps_builder.set_loading_indicator(False)
        else:
            self._system_apps_error = True
            if self.current_nav == "system_apps" and not self.search_entry.get_text().strip():
                if self.system_apps_builder._grid_host is not None:
                    self.system_apps_builder.set_loading_indicator(False)
                else:
                    self._render_current()
            if self._system_apps is not None:
                self.show_toast(_("Could not refresh system apps."))
        return False

    def open_system_apps_manager(self) -> None:
        ok, err = self.engine.open_system_apps_manager()
        if not ok:
            self.show_toast(_("Could not open System Apps: %s") % err, timeout=5)

    def inspect_system_app(self, item: SystemAppItem) -> None:
        ok, err = self.engine.open_system_apps_manager(desktop_id=item.desktop_id)
        if ok:
            self.show_toast(_("Opening %s in System Apps...") % item.name, timeout=2)
        else:
            self.show_toast(_("Could not open %(app)s: %(err)s") % {"app": item.name, "err": err}, timeout=5)

    # ── Unified System + App Updates Integration (Step 16, zero APT imports) ──
    def _sync_updates_badge(self) -> None:
        badge = self.updates_badge
        if badge is None:
            return
        sys_count = self._system_updates.update_count if self._system_updates is not None else 0
        fp_count = sum(1 for a in self.engine.get_installed_apps() if a.update_available)
        total = sys_count + fp_count
        reboot_req = bool(self._system_updates is not None and self._system_updates.reboot_required)
        if total > 0:
            badge.set_text(str(total))
            badge.set_visible(True)
        elif reboot_req:
            badge.set_text("!")
            badge.set_visible(True)
        else:
            badge.set_visible(False)

    def load_system_updates_async(self, *, force: bool = False, rerender_now: bool = True) -> None:
        """Read current APT update status without Polkit prompts (`--status-json`)."""
        if not self.companions.system_updater or self._system_updates_loading:
            return
        if not force and self._system_updates is not None:
            return
        self._system_updates_loading = True
        self._system_updates_error = False
        if rerender_now and self.current_nav == "updates" and not self.search_entry.get_text().strip():
            self._rerender_preserving_scroll()

        def _worker() -> None:
            snap, ok = self.engine.fetch_system_updates()
            GLib.idle_add(self._on_system_updates_loaded, snap, ok)

        threading.Thread(target=_worker, daemon=True, name="store-sys-updates-load").start()

    def _on_system_updates_loaded(self, snap: SystemUpdateSnapshot | None, ok: bool) -> bool:
        if self._destroyed:
            return False
        self._system_updates_loading = False
        if ok and snap is not None:
            self._system_updates = snap
            self._system_updates_error = False
            self._system_updates_loaded_at = time.monotonic()
            if snap.update_count == 0 and not snap.reboot_required:
                threading.Thread(
                    target=self.engine.withdraw_update_notification,
                    daemon=True,
                    name="store-withdraw-notif",
                ).start()
        else:
            self._system_updates_error = True
        self._sync_updates_badge()
        if self.current_nav == "updates" and not self.search_entry.get_text().strip():
            self._rerender_preserving_scroll()
        return False

    def check_all_updates_async(self) -> None:
        """Refresh both APT package indexes (via Polkit) and Flatpak updates on user click."""
        if self._system_upgrade_progress.active:
            return
        self.check_flatpak_updates_async(quiet=True, report_errors=True)
        if not self.companions.system_updater or self._system_updates_loading:
            return
        self._system_updates_loading = True
        self._system_updates_error = False
        if self.current_nav == "updates" and not self.search_entry.get_text().strip():
            self._rerender_preserving_scroll()

        def _worker() -> None:
            client = self.engine.create_system_upgrade_client()
            res = client.run_refresh()
            # Whether refresh succeeded or Polkit was cancelled, re-read fresh local status cleanly
            snap, ok = self.engine.fetch_system_updates()
            GLib.idle_add(self._on_admin_refresh_done, res, snap, ok)

        threading.Thread(target=_worker, daemon=True, name="store-sys-admin-refresh").start()

    def _on_admin_refresh_done(
        self,
        res: dict[str, object],
        snap: SystemUpdateSnapshot | None,
        ok: bool,
    ) -> bool:
        if self._destroyed:
            return False
        self._system_updates_loading = False
        if ok and snap is not None:
            self._system_updates = snap
            self._system_updates_error = False
            self._system_updates_loaded_at = time.monotonic()
        else:
            self._system_updates_error = True
        self._sync_updates_badge()
        if self.current_nav == "updates" and not self.search_entry.get_text().strip():
            self._rerender_preserving_scroll()

        if res.get("ok"):
            if snap is not None and snap.update_count > 0:
                msg = (
                    _("1 system update available")
                    if snap.update_count == 1
                    else _("%d system updates available") % snap.update_count
                )
                self.show_toast(msg)
            else:
                self.show_toast(_("Update check complete"))
        elif not res.get("cancelled"):
            err = str(res.get("error") or _("Could not refresh APT package lists"))
            self.show_toast(err, timeout=5)
        return False

    def start_system_upgrade(self) -> None:
        """Execute Polkit-authorized online APT system upgrade with live JSONL progress."""
        if not self.companions.system_updater or self._system_upgrade_progress.active:
            return
        self._system_upgrade_progress = SystemUpgradeProgress(
            active=True,
            phase="authenticating",
            percent=0.0,
            cancellable=True,
            log_lines=[],
        )
        client = self.engine.create_system_upgrade_client()
        self._active_sys_client = client
        if self.current_nav == "updates" and not self.search_entry.get_text().strip():
            self._rerender_preserving_scroll()

        def _on_event(ev: dict[str, object]) -> None:
            GLib.idle_add(self._on_system_upgrade_event, ev)

        def _worker() -> None:
            res = client.run_upgrade(on_event=_on_event)
            snap, ok = self.engine.fetch_system_updates()
            if res.get("ok"):
                self.engine.withdraw_update_notification()
            GLib.idle_add(self._on_system_upgrade_done, res, snap, ok)

        threading.Thread(target=_worker, daemon=True, name="store-sys-upgrade").start()

    def cancel_system_upgrade(self) -> None:
        if self._active_sys_client is not None and self._active_sys_client.cancel():
            self.show_toast(_("Cancelling system upgrade..."))

    def _on_system_upgrade_event(self, ev: dict[str, object]) -> bool:
        if self._destroyed or not self._system_upgrade_progress.active:
            return False
        prog = self._system_upgrade_progress
        kind = str(ev.get("type") or "")
        if "cancellable" in ev:
            prog.cancellable = bool(ev["cancellable"])
        if kind == "log":
            line = str(ev.get("line") or "")
            if line:
                prog.log_lines.append(line)
                if len(prog.log_lines) > 300:
                    del prog.log_lines[:100]
        elif kind == "lock_wait":
            prog.phase = "lock_wait"
            prog.holder = str(ev.get("holder") or "")
            prog.elapsed = int(ev.get("elapsed") or 0)
            prog.cancellable = True
        elif kind == "snapshot":
            prog.phase = "snapshot"
            prog.snapshot_id = str(ev.get("transaction_id") or "") or prog.snapshot_id
            prog.percent = float(ev.get("percent") or 34.0)
            prog.cancellable = False
        elif kind in ("phase", "progress"):
            prog.phase = str(ev.get("phase") or prog.phase)
            prog.package = str(ev.get("package") or "")
            prog.detail = str(ev.get("detail") or "")
            prog.percent = float(ev.get("percent") or prog.percent)

        if self.current_nav == "updates" and not self.search_entry.get_text().strip():
            if not self.updates_builder.update_system_progress_in_place(prog):
                self._rerender_preserving_scroll()
        return False

    def _on_system_upgrade_done(
        self,
        res: dict[str, object],
        snap: SystemUpdateSnapshot | None,
        ok: bool,
    ) -> bool:
        if self._destroyed:
            return False
        self._active_sys_client = None
        self._system_upgrade_progress = SystemUpgradeProgress(active=False)
        if ok and snap is not None:
            self._system_updates = snap
            self._system_updates_error = False
            self._system_updates_loaded_at = time.monotonic()
        self._sync_updates_badge()
        if self.current_nav == "updates" and not self.search_entry.get_text().strip():
            self._rerender_preserving_scroll()

        if res.get("ok"):
            if res.get("reboot_required"):
                self.show_toast(_("System updates installed. Restart required to finish."), timeout=6)
            else:
                self.show_toast(_("System updates installed"), timeout=4)
        elif res.get("cancelled"):
            self.show_toast(_("System upgrade cancelled"), timeout=3)
        elif res.get("auth_failed"):
            self.show_toast(_("Administrator authentication failed."), timeout=5)
        else:
            err = str(res.get("error") or _("System upgrade failed"))
            self.show_toast(_("System upgrade failed: %s") % err, timeout=6)
        return False

    def toggle_unattended_updates_async(self, desired: bool) -> None:
        if not self.companions.system_updater or self._toggling_unattended:
            return
        self._toggling_unattended = True
        self.updates_builder.sync_unattended_switch(desired, sensitive=False)

        def _worker() -> None:
            ok, eff, cancelled, err = self.engine.toggle_unattended_updates(desired)
            snap, snap_ok = self.engine.fetch_system_updates()
            GLib.idle_add(self._on_unattended_toggled, desired, ok, eff, cancelled, err, snap, snap_ok)

        threading.Thread(target=_worker, daemon=True, name="store-unattended-toggle").start()

    def _on_unattended_toggled(
        self,
        desired: bool,
        ok: bool,
        eff: bool | None,
        cancelled: bool,
        err: str,
        snap: SystemUpdateSnapshot | None,
        snap_ok: bool,
    ) -> bool:
        if self._destroyed:
            return False
        self._toggling_unattended = False
        if snap_ok and snap is not None:
            self._system_updates = snap
            actual = snap.unattended_enabled
        elif eff is not None:
            actual = eff
        else:
            actual = not desired

        self.updates_builder.sync_unattended_switch(actual, sensitive=not self._system_upgrade_progress.active)
        if ok:
            self.show_toast(
                _("Automatic security updates enabled")
                if actual
                else _("Automatic security updates disabled")
            )
        elif not cancelled:
            self.show_toast(err or _("Could not update automatic security update setting."), timeout=5)
        return False

    def confirm_and_reboot(self) -> Adw.AlertDialog:
        """Ask for explicit confirmation before calling `login1.Manager.Reboot`."""
        dlg = Adw.AlertDialog.new(
            _("Restart Computer Now?"),
            _("Save any open work before restarting. Your computer will restart to finish applying system updates."),
        )
        dlg.add_response("cancel", _("Later"))
        dlg.add_response("restart", _("Restart Now"))
        dlg.set_response_appearance("restart", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def _on_response(_d: Adw.AlertDialog, response: str) -> None:
            if self._confirm_dialog is dlg:
                self._confirm_dialog = None
            if response == "restart":
                self._trigger_reboot_async()

        dlg.connect("response", _on_response)
        self._confirm_dialog = dlg
        dlg.present(self)
        return dlg

    def _trigger_reboot_async(self) -> None:
        def _worker() -> None:
            ok, err = self.engine.trigger_system_reboot()
            if not ok:
                GLib.idle_add(self._on_reboot_failed, err)

        threading.Thread(target=_worker, daemon=True, name="store-system-reboot").start()

    def _on_reboot_failed(self, err: str) -> bool:
        if not self._destroyed:
            self.show_toast(_("Could not restart computer: %s") % (err or _("Permission denied")), timeout=5)
        return False

    # ── 590px Glass Detail Drawer & Flatpak Transaction Wiring (Step 07) ───
    @property
    def selected_app(self) -> AppEntry | None:
        return self.detail_drawer.selected_app

    def open_app_detail(self, app: AppEntry, *, fetch_live: bool = True) -> None:
        """Open the right-side 590px glass detail drawer for `app`."""
        self.detail_drawer.open_app(app, push_history=False, fetch_live=fetch_live)

    def close_app_detail(self) -> None:
        self.detail_drawer.close()

    def show_toast(self, message: str, *, timeout: int = 3) -> None:
        if not self._destroyed:
            if self._active_toast is not None:
                try:
                    self._active_toast.dismiss()
                except Exception:
                    pass
            toast = Adw.Toast.new(message)
            toast.set_timeout(timeout)
            self._active_toast = toast
            self.toast_overlay.add_toast(toast)

    def _on_drawer_action(self, action: str, app: AppEntry) -> None:
        if action == "install":
            self._enqueue_install_app(app)
        elif action == "update":
            self._enqueue_update_app(app)
        elif action == "open":
            self._launch_installed_app(app)
        elif action == "uninstall":
            self.confirm_and_uninstall(app)
        elif action == "cancel":
            if self.tx_queue.cancel(app.app_id):
                self.show_toast(_("Cancelling %s...") % app.name)

    def _on_quick_action(self, app: AppEntry) -> None:
        if app.installed:
            self._launch_installed_app(app)
        else:
            self._enqueue_install_app(app)

    def _enqueue_install_app(self, app: AppEntry) -> None:
        was_busy = self.tx_queue.active_task is not None
        _task, added = self.tx_queue.enqueue_install(app)
        if not added:
            self.show_toast(_("%s is already in the queue") % app.name)
        elif was_busy:
            self.show_toast(_("Queued %s — open the download queue to manage") % app.name, timeout=2)

    def _enqueue_update_app(self, app: AppEntry) -> None:
        was_busy = self.tx_queue.active_task is not None
        _task, added = self.tx_queue.enqueue_update(app)
        if not added:
            self.show_toast(_("%s is already in the queue") % app.name)
        elif was_busy:
            self.show_toast(_("Queued %s — open the download queue to manage") % app.name, timeout=2)

    def open_download_queue(self) -> DownloadQueueDialog:
        """Present the interactive Glass Card Download Queue modal."""
        if self._queue_dialog is not None:
            self._queue_dialog.rebuild()
            return self._queue_dialog

        def _on_closed() -> None:
            self._queue_dialog = None

        dlg = DownloadQueueDialog(
            self.engine,
            self.tx_queue,
            on_launch_app=self._launch_installed_app,
            on_open_app=self.open_app_detail,
            on_cancel_task=self._on_cancel_specific_task,
            on_closed=_on_closed,
        )
        self._queue_dialog = dlg
        dlg.present(self)
        return dlg

    def _on_cancel_specific_task(self, task: FlatpakTask) -> None:
        if self.tx_queue.cancel(task.key):
            self.show_toast(_("Cancelling %s...") % task.app_name)

    def _launch_installed_app(self, app: AppEntry) -> None:
        ok, err = self.tx_queue.launch_app(app.app_id, app.install_scope)
        if ok:
            self.show_toast(_("Launching %s...") % app.name)
        else:
            self.show_toast(_("Could not launch %(app)s: %(err)s") % {"app": app.name, "err": err})

    def confirm_and_uninstall(self, app: AppEntry) -> Adw.AlertDialog:
        """Present a native Libadwaita confirmation dialog before uninstalling an app."""
        dlg = Adw.AlertDialog.new(
            _("Uninstall %s?") % app.name,
            _("This will remove %(app)s from your system. Your personal files and configuration are kept safe.")
            % {"app": app.name},
        )
        dlg.add_response("cancel", _("Cancel"))
        dlg.add_response("uninstall", _("Uninstall"))
        dlg.set_response_appearance("uninstall", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def _on_response(_d: Adw.AlertDialog, response: str) -> None:
            if self._confirm_dialog is dlg:
                self._confirm_dialog = None
            if response == "uninstall":
                self.tx_queue.enqueue_uninstall(app)

        dlg.connect("response", _on_response)
        self._confirm_dialog = dlg
        dlg.present(self)
        return dlg

    def check_flatpak_updates_async(self, *, quiet: bool = False, report_errors: bool = False) -> None:
        """Run on-demand Flatpak update check on a worker thread (0 background daemon)."""
        if self._checking_updates or self.tx_queue.is_update_all_active:
            return
        self._checking_updates = True
        self._flatpak_updates_error = False
        if self.current_nav in ("installed", "updates") and not self.search_entry.get_text().strip():
            self._render_current()

        def _worker() -> None:
            updates, ok = self.engine.refresh_updates_with_status()
            GLib.idle_add(self._on_updates_checked, len(updates), ok, quiet, report_errors)

        threading.Thread(target=_worker, daemon=True, name="store-check-updates").start()

    def _on_updates_checked(
        self,
        count: int,
        ok: bool = True,
        quiet: bool = False,
        report_errors: bool = False,
    ) -> bool:
        if self._destroyed:
            return False
        self._checking_updates = False
        if not ok:
            self._flatpak_updates_error = True
            self._updates_checked = False
            if self.current_nav in ("installed", "updates") and not self.search_entry.get_text().strip():
                self._render_current()
            if not quiet or report_errors:
                self.show_toast(_("Could not check for Flatpak updates."), timeout=5)
            return False
        self._flatpak_updates_error = False
        self._updates_checked = True
        self._sync_updates_badge()
        if self.current_nav in ("installed", "updates") and not self.search_entry.get_text().strip():
            self._render_current()
        if self.detail_drawer.is_open and self.selected_app is not None:
            self.detail_drawer.refresh_actions_in_place(self.selected_app.app_id)
        if not quiet:
            if count == 0:
                self.show_toast(_("All Flatpak apps are up to date"))
            elif count == 1:
                self.show_toast(_("1 Flatpak update available"))
            else:
                self.show_toast(_("%d Flatpak updates available") % count)
        return False

    def enqueue_update_all_flatpaks(self) -> None:
        include_user = any(inst.scope == "user" for inst in self.engine.installed_map.values())
        _task, added = self.tx_queue.enqueue_update_all(include_user=include_user)
        if not added:
            self.show_toast(_("Flatpak update is already in progress"))

    def _sync_task_pill(self) -> None:
        if self._destroyed or not hasattr(self, "task_box") or not hasattr(self, "narrow_task_box"):
            return
        active = self.tx_queue.active_task
        queued = self.tx_queue.pending_count
        if active is None:
            self.task_box.set_visible(False)
            self.narrow_task_box.set_visible(False)
            return
        collapsed = bool(self.left_split.get_collapsed())
        title = active.describe_action()
        frac = max(0.0, min(1.0, active.progress / 100.0))
        sub_parts = [f"{active.progress}%"]
        if active.speed_text:
            sub_parts.append(active.speed_text)
        if queued > 0:
            sub_parts.append(_("%d queued") % queued)
        sub = " · ".join(sub_parts)

        self.task_box.set_visible(not collapsed)
        self.task_label.set_text(title)
        self.task_bar.set_fraction(frac)
        self.task_sub_lbl.set_text(sub)

        self.narrow_task_box.set_visible(collapsed)
        self.narrow_task_label.set_text(title)
        self.narrow_task_bar.set_fraction(frac)
        self.narrow_task_sub_lbl.set_text(sub)

    def _on_tx_queue_change(self) -> bool:
        if self._destroyed:
            return False
        self._sync_task_pill()
        if self._queue_dialog is not None:
            self._queue_dialog.rebuild()
        return False

    def _on_tx_progress(self, task: FlatpakTask) -> bool:
        if self._destroyed:
            return False
        # Zero-rebuild fast path: mutate only progress bars & indexed card pills in place!
        self._sync_task_pill()
        if self._queue_dialog is not None:
            self._queue_dialog.update_active_progress(task)
        if task.app_id:
            self.detail_drawer.update_task_progress(task.app_id, task.progress)
            for lbl in self._progress_pills.get(task.app_id, ()):
                lbl.set_text(f"{task.progress}%")
        return False

    def _on_cancel_active_task(self) -> None:
        active = self.tx_queue.active_task
        if active is not None and self.tx_queue.cancel_active():
            self.show_toast(_("Cancelling %s...") % active.app_name)

    def _rerender_preserving_scroll(self) -> None:
        vpos = self.scroll.get_vadjustment().get_value()
        if self.search_entry.get_text().strip():
            self.run_search_now()
        else:
            self._render_current()
        GLib.idle_add(self._restore_scroll_pos, vpos)

    def _on_tx_state_change(self, task: FlatpakTask) -> bool:
        if self._destroyed:
            return False
        self._sync_task_pill()
        if self._queue_dialog is not None:
            self._queue_dialog.rebuild()

        if task.status in ("queued", "running"):
            if task.app_id:
                self.detail_drawer.refresh_actions_in_place(task.app_id)
            self._rerender_preserving_scroll()
            return False

        if task.status == "succeeded":
            self._refresh_installed_after_tx_async(task)
            return False

        if task.status == "cancelled":
            self.show_toast(_("Cancelled %s") % task.app_name)
        elif task.status == "failed":
            err = task.error or _("Operation failed")
            self.show_toast(
                _("%(action)s failed: %(err)s") % {"action": task.describe_action(), "err": err},
                timeout=5,
            )

        if task.app_id:
            self.detail_drawer.refresh_actions_in_place(task.app_id)
        elif self.selected_app is not None:
            self.detail_drawer.refresh_actions_in_place(self.selected_app.app_id)
        self._rerender_preserving_scroll()
        return False

    def _refresh_installed_after_tx_async(self, task: FlatpakTask) -> None:
        def _worker() -> None:
            if task.kind == "update_all":
                self.engine.available_updates.clear()
            elif task.kind == "update" and task.app_id:
                self.engine.available_updates.discard(task.app_id)
            self.engine.refresh_installed()
            GLib.idle_add(self._on_installed_refreshed_after_tx, task)

        threading.Thread(target=_worker, daemon=True, name="store-refresh-installed").start()

    def _on_installed_refreshed_after_tx(self, task: FlatpakTask) -> bool:
        if self._destroyed:
            return False
        self.installed_badge.set_text(str(len(self.engine.installed_map)))
        self._sync_updates_badge()
        if self.selected_app is not None and self.selected_app.app_id:
            inst = self.engine.installed_map.get(self.selected_app.app_id)
            self.selected_app.installed = inst is not None
            self.selected_app.install_scope = inst.scope if inst is not None else ""
            self.selected_app.installed_version = inst.version if inst is not None else ""
            self.selected_app.installed_size = inst.size if inst is not None else ""
            self.selected_app.update_available = (
                inst is not None and self.selected_app.app_id in self.engine.available_updates
            )

        if task.kind in ("install", "install_file"):
            self.show_toast(_("Installed %s") % task.app_name)
        elif task.kind == "uninstall":
            self.show_toast(_("Uninstalled %s") % task.app_name)
        elif task.kind == "update":
            self.show_toast(_("Updated %s") % task.app_name)
        elif task.kind == "update_all":
            self._updates_checked = True
            self.show_toast(_("All Flatpak apps updated"))

        if task.app_id:
            self.detail_drawer.refresh_actions_in_place(task.app_id)
        elif self.selected_app is not None:
            self.detail_drawer.refresh_actions_in_place(self.selected_app.app_id)
        if self.search_entry.get_text().strip():
            self.run_search_now()
        else:
            vpos = self.scroll.get_vadjustment().get_value()
            self._render_current()
            GLib.idle_add(self._restore_scroll_pos, vpos)
        return False

    def handle_incoming_target(self, raw: str) -> bool:
        """Open a `--details`, `appstream://`, `flatpak+https://`, `.flatpakref`, or `.flatpak` target."""
        target = parse_incoming_target(raw)
        if target is None:
            return False

        # Prefer opening the rich Glass Detail Drawer whenever the app is in our local catalog
        if target.app_id:
            app = self.engine.apps.get(target.app_id)
            if app is not None:
                self.open_app_detail(app)
                return True

        # Local .flatpakref / .flatpak bundle or remote flatpak+https:// URI not yet in catalog
        if target.kind in ("flatpakref", "flatpak_bundle", "flatpakref_url"):
            src = target.file_path or target.uri
            if src:
                self._confirm_install_file(src, target.title or src, target.app_id)
                return True

        # Fallback: run local Spotlight search for an unrecognized app ID
        if target.app_id:
            self.search_entry.set_text(target.app_id)
            self.run_search_now()
            return True
        return False

    def show_system_app_notice(self, app_name: str) -> None:
        """Inform the user cleanly when an APT system app is inspected without apt-apps-manager."""
        self.close_app_detail()
        label = (app_name or "").strip() or _("This application")
        self.show_toast(
            _("%s is a system app. Install System Apps Manager to manage it.") % label,
            timeout=5,
        )

    def _confirm_install_file(self, src: str, title: str, app_id: str) -> Adw.AlertDialog:
        dlg = Adw.AlertDialog.new(
            _("Install %s?") % title,
            _("Install %s from this local file? Only install files from sources you trust.") % src,
        )
        dlg.add_response("cancel", _("Cancel"))
        dlg.add_response("install", _("Install"))
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def _on_response(_d: Adw.AlertDialog, response: str) -> None:
            if self._confirm_dialog is dlg:
                self._confirm_dialog = None
            if response == "install":
                self.tx_queue.enqueue_install_file(src, display_name=title, app_id=app_id)

        dlg.connect("response", _on_response)
        self._confirm_dialog = dlg
        dlg.present(self)
        return dlg


def _parse_gui_command_line(
    argv: list[str],
    *,
    cwd: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Parse GUI invocation flags and resolve relative local file targets against `cwd`."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--page", default=None)
    parser.add_argument("--mode", default=None)
    parser.add_argument("--details", default=None)
    parser.add_argument("--details-flatpak", default=None)
    parser.add_argument("--search-gui", default=None)
    parser.add_argument("--system-app-notice", default=None)
    parser.add_argument("--color-scheme", choices=("dark", "light"), default=None)
    args, extra = parser.parse_known_args(argv)

    page = args.mode or args.page
    if page == "system-apps":
        page = "system_apps"

    target = args.details_flatpak or args.details
    if not target and not args.system_app_notice and not args.search_gui:
        for token in extra:
            if token and not token.startswith("-"):
                target = token
                break

    if target and cwd and "://" not in target and not target.startswith("appstream:") and not os.path.isabs(target):
        candidate = pathlib.Path(cwd) / target
        if candidate.is_file():
            target = str(candidate.resolve())

    return page, target, args.color_scheme


def _parse_gui_extras(argv: list[str]) -> tuple[str | None, str | None]:
    """Parse secondary GUI directives (`--search-gui`, `--system-app-notice`)."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--search-gui", default=None)
    parser.add_argument("--system-app-notice", default=None)
    args, _extra = parser.parse_known_args(argv)
    return args.search_gui, args.system_app_notice


def _is_real_activation_token(value: str) -> bool:
    """Return True for a compositor-issued Wayland activation token (not synthetic `_TIME<n>`)."""
    return bool(value) and not value.startswith("_TIME")


def _extract_command_line_activation(
    command_line: Gio.ApplicationCommandLine | None,
) -> tuple[str, int]:
    """Return `(wayland_activation_token, legacy_timestamp)` from a command-line invocation.

    GNOME Shell's `SearchProvider2` D-Bus protocol only passes a `uint32` timestamp (no
    `xdg_activation_v1` token). Legacy callers passing `DESKTOP_STARTUP_ID="_TIME<n>"` cause
    GLib >= 2.88 to mirror `"_TIME<n>"` into `platform_data["activation-token"]` as well;
    such synthetic `_TIME`-prefixed strings are not valid Mutter `xdg_activation_v1` tokens.
    Real compositor tokens (e.g. `<uuid>_TIME<n>` or opaque hex/UUID tokens) never start with
    `"_TIME"` and arrive via `platform_data["activation-token"]` or `XDG_ACTIVATION_TOKEN`.
    """
    if command_line is None:
        return "", 0

    platform: dict[str, object] = {}
    try:
        raw_platform = command_line.get_platform_data()
        if raw_platform is not None:
            unpacked = raw_platform.unpack()
            if isinstance(unpacked, dict):
                platform = unpacked
    except Exception:
        platform = {}

    def _str_val(val: object) -> str:
        return val.strip() if isinstance(val, str) else ""

    raw_token = _str_val(platform.get("activation-token"))
    if not _is_real_activation_token(raw_token):
        try:
            env_token = _str_val(command_line.getenv("XDG_ACTIVATION_TOKEN"))
            raw_token = env_token if _is_real_activation_token(env_token) else ""
        except Exception:
            raw_token = ""
    activation_token = raw_token if _is_real_activation_token(raw_token) else ""

    startup_id = _str_val(platform.get("desktop-startup-id"))
    if not startup_id:
        try:
            startup_id = _str_val(command_line.getenv("DESKTOP_STARTUP_ID"))
        except Exception:
            startup_id = ""

    timestamp = 0
    if "_TIME" in startup_id:
        try:
            parsed = int(startup_id.rsplit("_TIME", 1)[1])
            if 0 < parsed < 2**32:
                timestamp = parsed
        except ValueError:
            timestamp = 0

    if not activation_token and _is_real_activation_token(startup_id):
        # Non-synthetic desktop-startup-id can carry a compositor-issued Wayland activation token.
        activation_token = startup_id

    return activation_token, timestamp


def _is_wayland_display(display: Gdk.Display | None) -> bool:
    """Return True when the active GDK display uses the Wayland backend."""
    return display is not None and "wayland" in type(display).__name__.lower()


class StoreApplication(Adw.Application):
    """GTK4/Libadwaita single-instance application entry point for AnduinOS App Center."""

    _WAYLAND_REMAP_DELAY_MS = 40

    def __init__(
        self,
        *,
        color_scheme: str | None = None,
        initial_page: str = "discover",
        initial_target: str | None = None,
        initial_search: str | None = None,
        initial_notice: str | None = None,
        engine: StoreEngine | None = None,
    ) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._color_scheme = color_scheme
        self._initial_page = initial_page
        self._initial_target = initial_target
        self._initial_search = initial_search
        self._initial_notice = initial_notice
        self._engine = engine
        self.window: StoreWindow | None = None
        self.about_dialog: Adw.AboutDialog | None = None
        self.flathub_source_dialog: FlathubSourceDialog | None = None
        self._remap_source_id: int = 0
        self._remap_holding: bool = False
        self._remap_was_maximized: bool = False

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        open_updates_act = Gio.SimpleAction.new("open-updates", None)
        open_updates_act.connect("activate", self._on_action_open_updates)
        self.add_action(open_updates_act)
        flathub_source_act = Gio.SimpleAction.new("flathub-source", None)
        flathub_source_act.connect("activate", self._on_action_flathub_source)
        self.add_action(flathub_source_act)
        about_act = Gio.SimpleAction.new("about", None)
        about_act.connect("activate", self._on_action_about)
        self.add_action(about_act)

    def show_flathub_source_dialog(self, *, auto_load: bool = True) -> FlathubSourceDialog:
        """Present the native 2-Tab Flathub Software Source PreferencesDialog."""
        if self.flathub_source_dialog is not None and not self.flathub_source_dialog._destroyed:
            return self.flathub_source_dialog
        parent = self.get_active_window() or (self.window if self._has_live_window() else None)
        on_changed = (
            self.window.on_flathub_source_changed
            if self._has_live_window() and self.window is not None
            else None
        )
        dialog = FlathubSourceDialog(on_source_changed=on_changed, auto_load=auto_load)
        self.flathub_source_dialog = dialog

        def _clear_ref(_dlg: Adw.PreferencesDialog) -> None:
            if self.flathub_source_dialog is dialog:
                self.flathub_source_dialog = None

        dialog.connect("closed", _clear_ref)
        dialog.present(parent)
        return dialog

    def _on_action_flathub_source(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        self.show_flathub_source_dialog()

    def show_about_dialog(self, *, version: str | None = None) -> Adw.AboutDialog:
        """Present the standard Libadwaita About dialog on the active window."""
        dialog = build_about_dialog(version=version)
        self.about_dialog = dialog
        parent = self.get_active_window() or (self.window if self._has_live_window() else None)
        dialog.present(parent)
        return dialog

    def _on_action_about(self, _action: Gio.SimpleAction, _param: GLib.Variant | None) -> None:
        self.show_about_dialog()

    def _on_action_open_updates(self, _action: Gio.SimpleAction, _param: GLib.Variant | None) -> None:
        """Handle GNOME persistent `org.gtk.Notifications` click (`app.open-updates`)."""
        if not self._has_live_window():
            self.window = None
            self._initial_page = "updates"
            self.activate()
        else:
            assert self.window is not None
            self.window.close_app_detail()
            self.window.select_nav("updates")
            self.window.present()

    def _has_live_window(self) -> bool:
        return (
            self.window is not None
            and not self.window._destroyed
            and self.window.get_application() is not None
        )

    def _cancel_pending_remap(self, *, preserve_maximized: bool = False) -> None:
        if self._remap_source_id:
            GLib.source_remove(self._remap_source_id)
            self._remap_source_id = 0
        if self._remap_holding:
            self._remap_holding = False
            self.release()
        if not preserve_maximized:
            self._remap_was_maximized = False

    def _present_existing_window(
        self,
        command_line: Gio.ApplicationCommandLine | None = None,
    ) -> None:
        """Bring an already-open App Center window top-most cleanly on Wayland and X11.

        When a real compositor `XDG_ACTIVATION_TOKEN` is present (e.g. `org.gnome.Software`
        bridge or desktop notification), GTK4 consumes it natively on `window.present()`.
        When invoked via GNOME Shell `SearchProvider2` (which only supplies a legacy `uint32`
        timestamp and no Wayland activation token), Mutter blocks `present()` on an already-
        mapped background surface. Flushing a brief unmap + re-present for an inactive Wayland
        window creates a fresh `xdg_toplevel` that Mutter raises and focuses immediately while
        preserving maximized state and keeping the application alive across the remap.
        """
        if not self._has_live_window() or self.window is None:
            return
        win = self.window
        activation_token, _timestamp = _extract_command_line_activation(command_line)

        if activation_token or not _is_wayland_display(win.get_display()):
            self._cancel_pending_remap()
            win.present()
            return

        if win.is_active() and self._remap_source_id == 0:
            win.present()
            return

        was_maximized = self._remap_was_maximized or win.is_maximized()
        self._cancel_pending_remap(preserve_maximized=True)
        self._remap_was_maximized = was_maximized
        self.hold()
        self._remap_holding = True
        win.set_visible(False)
        display = win.get_display()
        if display is not None:
            display.flush()

        def _finish_remap() -> bool:
            self._remap_source_id = 0
            restore_maximized = self._remap_was_maximized
            self._remap_was_maximized = False
            try:
                if self._has_live_window() and self.window is not None:
                    self.window.present()
                    if restore_maximized:
                        self.window.maximize()
            finally:
                if self._remap_holding:
                    self._remap_holding = False
                    self.release()
            return False

        self._remap_source_id = GLib.timeout_add(self._WAYLAND_REMAP_DELAY_MS, _finish_remap)

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        argv = list(command_line.get_arguments())[1:]
        page, target, color_scheme = _parse_gui_command_line(argv, cwd=command_line.get_cwd())
        search_q, sys_notice = _parse_gui_extras(argv)
        if color_scheme is not None:
            self._color_scheme = color_scheme

        if not self._has_live_window():
            self.window = None
            if page is not None:
                self._initial_page = page
            if target is not None:
                self._initial_target = target
            if search_q is not None:
                self._initial_search = search_q
            if sys_notice is not None:
                self._initial_notice = sys_notice
            self.activate()
        else:
            assert self.window is not None
            if page is not None:
                self.window.close_app_detail()
                self.window.select_nav(page)
            if target is not None:
                if self.window._catalog_loaded:
                    self.window.handle_incoming_target(target)
                else:
                    self.window._pending_target = target
            if search_q is not None:
                self.window.close_app_detail()
                if self.window._catalog_loaded:
                    self.window.search_entry.set_text(search_q)
                    self.window.run_search_now()
                else:
                    self.window._pending_search = search_q
            if sys_notice is not None:
                if self.window._catalog_loaded:
                    self.window.show_system_app_notice(sys_notice)
                else:
                    self.window._pending_notice = sys_notice
            self._present_existing_window(command_line)
        return 0

    def do_activate(self) -> None:
        if self._color_scheme == "dark":
            Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        elif self._color_scheme == "light":
            Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)

        if not self._has_live_window():
            self.window = StoreWindow(
                self,
                engine=self._engine,
                initial_page=self._initial_page,
                initial_target=self._initial_target,
                initial_search=self._initial_search,
                initial_notice=self._initial_notice,
            )
            self._initial_target = None
            self._initial_search = None
            self._initial_notice = None
        else:
            assert self.window is not None
            if self._initial_target:
                if self.window._catalog_loaded:
                    self.window.handle_incoming_target(self._initial_target)
                else:
                    self.window._pending_target = self._initial_target
                self._initial_target = None
            if self._initial_search:
                self.window.close_app_detail()
                if self.window._catalog_loaded:
                    self.window.search_entry.set_text(self._initial_search)
                    self.window.run_search_now()
                else:
                    self.window._pending_search = self._initial_search
                self._initial_search = None
            if self._initial_notice:
                if self.window._catalog_loaded:
                    self.window.show_system_app_notice(self._initial_notice)
                else:
                    self.window._pending_notice = self._initial_notice
                self._initial_notice = None
        self.window.present()


def run_gui(
    *,
    color_scheme: str | None = None,
    initial_page: str = "discover",
    initial_target: str | None = None,
    initial_search: str | None = None,
    initial_notice: str | None = None,
    raw_argv: list[str] | None = None,
) -> int:
    """Launch the graphical AnduinOS App Center application."""
    Adw.init()
    app = StoreApplication(
        color_scheme=color_scheme,
        initial_page=initial_page,
        initial_target=initial_target,
        initial_search=initial_search,
        initial_notice=initial_notice,
    )
    return int(app.run(["anduinos-app-center", *(raw_argv or [])]))
